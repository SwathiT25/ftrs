"""End-to-end orchestration of the satellite change-detection NL pipeline.

Flow (exactly two LLM touchpoints; everything else is deterministic code):

  1. Extractor agent (Gemma) reads the query and calls `extract_query_intent`,
     returning ONLY {location_name, time_intent, params} — never a date it computed,
     never SQL, never prose.
  2. resolve_dates() resolves the location against the DB (fuzzy/ILIKE match,
     never "corrected" by the model) and snaps the requested time window to two
     real, DB-confirmed acquisition dates (never invented).
  3. get_mosaic_row() fetches the full metadata row for each resolved date via a
     single fixed, parameterized query template (no generative SQL).
  4. run_change_detection() posts the two mosaic paths to the Siamese-ResNet
     service (unique output_dir per request) and reads back its own computed
     area_km2 / changed_area_pct — the area figure is never model-generated.
  5. A fact object built ONLY from the values above is handed to the summarizer
     agent (Gemma), which is constrained to restate them in prose, never to
     compute, alter, or embellish them.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional

from geoint.modules.assistant.application.live_change_detection import ChangeDetectionError, run_change_detection
from geoint.modules.assistant.infrastructure.live_config import PipelineConfig, load_config
from geoint.modules.assistant.infrastructure.live_db import LocationNotFoundError, get_cached_change, get_mosaic_row
from geoint.modules.assistant.application.live_extractor import build_extractor_agent
from geoint.modules.assistant.application.live_resolver import DateResolutionError, resolve_dates
from geoint.modules.assistant.application.summarizer import build_live_summarizer_agent
from geoint.modules.assistant.domain.temporal import fmt

logger = logging.getLogger(__name__)


class PipelineError(RuntimeError):
    """Raised when the pipeline hits an unexpected (not user-facing-gracefully) failure."""


def _total_region_area_sqkm(radius_m: Optional[float]) -> Optional[float]:
    """Area of the monitored (circular) region, derived from the DB's own radius_m —
    plain geometry, never a model guess."""
    if radius_m is None:
        return None
    return round(math.pi * (radius_m / 1000.0) ** 2, 4)


def _approx_duration_months(pre_date, post_date) -> int:
    """Whole-month approximation of the pre->post span, from real dates only."""
    return max(round((post_date - pre_date).days / 30.44), 0)


def _duration_human(duration_days: int, duration_months_approx: int) -> str:
    """Plain-language duration string, picked deterministically (short spans read
    better in days, longer ones in whole months) so the model never has to phrase
    or compute the duration itself."""
    if duration_days < 60:
        return f"{duration_days} day{'s' if duration_days != 1 else ''}"
    return f"roughly {duration_months_approx} month{'s' if duration_months_approx != 1 else ''}"


_YEARLESS_MONTH_DAY_RE = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?\b",
    re.IGNORECASE,
)


def _yearless_month_day_range(query: str) -> Optional[list[str]]:
    """Extract two month/day endpoints without allowing an LLM year guess."""
    matches: list[str] = []
    text = str(query or "")
    for match in _YEARLESS_MONTH_DAY_RE.finditer(text):
        nearby = text[max(0, match.start() - 6):min(len(text), match.end() + 12)]
        if re.search(r"\b(?:19|20)\d{2}\b", nearby):
            continue
        matches.append(match.group(0))
    return matches[:2] if len(matches) >= 2 else None


class SatelliteChangeRAGPipeline:
    """Orchestrates Extractor -> resolve_dates -> get_mosaic_row -> change detection -> Summarizer."""

    def __init__(self, config: Optional[PipelineConfig] = None):
        self.config = config or load_config()
        logger.info(
            "Initializing pipeline: llm_backend=%r model=%r base_url=%r db_path=%r cd_service_url=%r",
            self.config.llm.backend, self.config.llm.model_name, self.config.llm.base_url,
            self.config.db.db_path, self.config.cd.service_url,
        )
        logger.info("Pipeline initialized.")

    @staticmethod
    def _extract_intent(run_result: Dict[str, Any]) -> Dict[str, Any]:
        for call in reversed(run_result.get("tool_calls") or []):
            if call.get("tool") == "extract_query_intent":
                tool_result = call["result"]
                if not tool_result.get("success"):
                    raise PipelineError(f"Extractor tool call failed: {tool_result.get('error')}")
                return tool_result["result"]
        # Fallback: inspect raw response if model output tool call as text tokens
        raw_resp = str(run_result.get("response") or "")
        match = re.search(r"extract_query_intent\{([^}]+)\}", raw_resp)
        if match:
            import json
            args_str = match.group(1).replace('<|"|>', '"').replace("'", '"')
            try:
                return json.loads("{" + args_str + "}")
            except Exception:
                pass
        if run_result.get("success") is False and run_result.get("error"):
            raise PipelineError(f"Extractor agent failed: {run_result['error']}")
        raise PipelineError(
            "The extractor agent did not call the extract_query_intent tool; "
            f"raw response: {run_result.get('response')!r}"
        )

    def run(self, user_query: str, on_progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        def progress(message: str) -> None:
            if on_progress is not None:
                on_progress(message)

        logger.info("Query received: %r", user_query)
        progress("Reading the query and extracting location + time window...")
        # A fresh agent per call -- Agent.messages is a shared mutable list with no
        # locking, so reusing one instance across concurrent requests can interleave
        # conversations between requests even with reset_conversation=True.
        extractor_agent = build_extractor_agent(self.config.llm)
        try:
            extractor_result = extractor_agent.run(user_message=user_query, reset_conversation=True)
        except Exception as exc:
            logger.exception("Extractor agent call failed for query %r", user_query)
            raise PipelineError(f"Could not understand the query (extractor call failed): {exc}") from exc
        intent = self._extract_intent(extractor_result)
        logger.debug("Extractor intent: %s", intent)

        # Preserve yearless phrases such as "May 26 and June 26" verbatim.
        # The deterministic resolver will choose real imagery, rather than
        # allowing the extractor to invent a year such as 2026.
        yearless_range = _yearless_month_day_range(user_query)
        if yearless_range:
            intent = dict(intent)
            intent.update({
                "time_intent": "explicit_range",
                "date_from": yearless_range[0],
                "date_to": yearless_range[1],
                "yearless_month_day": yearless_range,
            })
        return self.execute_intent(user_query, intent, on_progress=on_progress)

    def execute_intent(
        self,
        user_query: str,
        intent: Dict[str, Any],
        on_progress: Optional[Callable[[str], None]] = None,
        summarize: bool = True,
    ) -> Dict[str, Any]:
        """Resolve -> fetch mosaics -> change detection -> fact, from an already
        extracted intent. Shared by the legacy extractor flow and the unified
        agent's `run_live_change_detection` tool. With summarize=False the answer
        is the deterministic report (no LLM call)."""
        def progress(message: str) -> None:
            if on_progress is not None:
                on_progress(message)

        yearless_range = intent.get("yearless_month_day")
        location_name = (intent.get("location_name") or "").strip()
        time_intent = intent.get("time_intent") or "unknown"
        latitude = intent.get("latitude")
        longitude = intent.get("longitude")
        has_coords = latitude is not None and longitude is not None

        if time_intent == "unknown" or (not location_name and not has_coords):
            return {
                "answer": (
                    "I couldn't identify a region and a clear time window from that question. "
                    "Could you rephrase it with a specific region name (or latitude/longitude) and "
                    "either 'recent', a relative period (e.g. 'last 3 months'), or two explicit dates?"
                ),
                "intent": intent,
            }

        params: Dict[str, Any] = {}
        if time_intent == "relative_window":
            params = {"unit": intent.get("window_unit"), "n": intent.get("window_n")}
        elif time_intent == "explicit_range":
            params = {"date_from": intent.get("date_from"), "date_to": intent.get("date_to")}
            if yearless_range:
                params["yearless_month_day"] = yearless_range

        location_desc = f"{latitude}, {longitude}" if has_coords else location_name
        progress(f"Resolving {location_desc!r} and snapping to real acquisition dates...")
        try:
            resolved = resolve_dates(
                self.config.db, location_name, time_intent, params,
                latitude=latitude, longitude=longitude,
            )
        except LocationNotFoundError as exc:
            logger.warning("resolve_dates failed (LocationNotFoundError): %s", exc)
            return {"answer": str(exc), "intent": intent, "error_kind": "location",
                    "candidates": list(getattr(exc, "candidates", []) or [])}
        except DateResolutionError as exc:
            logger.warning("resolve_dates failed (DateResolutionError): %s", exc)
            return {"answer": str(exc), "intent": intent, "error_kind": "dates"}

        pre_row = get_mosaic_row(self.config.db, resolved.location_id, resolved.pre_date)
        post_row = get_mosaic_row(self.config.db, resolved.location_id, resolved.post_date)
        logger.debug("pre_row=%s", pre_row)
        logger.debug("post_row=%s", post_row)
        if pre_row is None or post_row is None:
            raise PipelineError(
                f"Resolved dates {fmt(resolved.pre_date)}/"
                f"{fmt(resolved.post_date)} for "
                f"{resolved.location_name!r} but no mosaic row was found for one of them."
            )

        request_id = uuid.uuid4().hex[:12]
        cached = get_cached_change(
            self.config.db,
            int(resolved.location_id),
            resolved.pre_date,
            resolved.post_date,
        )
        if cached is not None:
            logger.info(
                "Using completed cached change detection for %s: %s -> %s",
                resolved.location_name, resolved.pre_date, resolved.post_date,
            )
            progress(
                f"Loaded completed change detection: {fmt(resolved.pre_date)} -> "
                f"{fmt(resolved.post_date)} (no re-inference)"
            )
            cd_result = cached
        else:
            logger.info(
                "Running change detection for %s: %s -> %s (request_id=%s)",
                resolved.location_name, resolved.pre_date, resolved.post_date, request_id,
            )
            progress(
                f"Running change detection: {fmt(resolved.pre_date)} -> "
                f"{fmt(resolved.post_date)}..."
            )
            # A large place takes minutes on a shared GPU: tell the person it is still working instead of leaving one silent line on screen.
            started, done = time.monotonic(), threading.Event()

            def _heartbeat() -> None:
                while not done.wait(15.0):
                    progress(f"Still running change detection ({int(time.monotonic() - started)} s). Large places can take a few minutes...")

            beat = threading.Thread(target=_heartbeat, name="cd-heartbeat", daemon=True)
            beat.start()
            try:
                cd_result = run_change_detection(self.config.cd, pre_row, post_row, request_id)
            except ChangeDetectionError as exc:
                logger.error("run_change_detection failed: %s", exc)
                return {
                    "answer": f"Change detection could not be completed: {exc}",
                    "error_kind": "change_detection",
                    "intent": intent,
                    "location_name": resolved.location_name,
                    "pre_date": str(resolved.pre_date),
                    "post_date": str(resolved.post_date),
                }
            finally:
                done.set()
        logger.debug("cd_result=%s", {k: v for k, v in cd_result.items() if k != "output_files"})

        # The generated GeoJSON's own metadata.image/metadata.cloud/statistics blocks
        # (see change_detection.extract_geojson_stats) -- read verbatim, only unit
        # converted to sq km, never recomputed.
        geojson_stats = cd_result.get("geojson_stats") or {}

        fact = {
            "query": user_query,
            # Identity of the stored places/pictures, so the finished result can be kept in the database (see change_store.py).
            "location_id": int(resolved.location_id),
            "before_mosaic_id": pre_row.get("mosaic_id"),
            "after_mosaic_id": post_row.get("mosaic_id"),
            "location_name": resolved.location_name,
            "center_lat": resolved.center_lat,
            "center_lon": resolved.center_lon,
            # Real analyzed-tile area from the CD service takes precedence over the
            # generic circle-from-radius_m estimate, which is only a rough fallback.
            "total_region_area_sqkm": (
                cd_result.get("total_area_sq_km") or _total_region_area_sqkm(resolved.radius_m)
            ),
            "pre_date": str(resolved.pre_date),
            "post_date": str(resolved.post_date),
            # dd-mm-yyyy everywhere -- the users' convention, computed once here
            # (never by the summarizer LLM, which is told to use these verbatim).
            "pre_date_human": fmt(resolved.pre_date),
            "post_date_human": fmt(resolved.post_date),
            "pre_date_short": fmt(resolved.pre_date),
            "post_date_short": fmt(resolved.post_date),
            "comparison_period": (
                f"{fmt(resolved.pre_date)} \u2192 {fmt(resolved.post_date)}"
            ),
            "duration_days": (resolved.post_date - resolved.pre_date).days,
            "duration_months_approx": _approx_duration_months(resolved.pre_date, resolved.post_date),
            "duration_human": _duration_human(
                (resolved.post_date - resolved.pre_date).days,
                _approx_duration_months(resolved.pre_date, resolved.post_date),
            ),
            "area_changed_sqkm": cd_result.get("area_change_sq_km"),
            "area_changed_sqm": cd_result.get("area_change_sq_m"),
            "area_changed_sqm_formatted": (
                f"{cd_result['area_change_sq_m']:,.2f}" if cd_result.get("area_change_sq_m") is not None else None
            ),
            # Prefer the GeoJSON's own change_percentage (changed / valid-after-cloud-
            # exclusion area) over the whole-frame percentage -- it's the more accurate
            # figure whenever either image had cloud cover, and falls back to the
            # whole-frame figure only when the GeoJSON block is unavailable.
            "change_percentage": (
                geojson_stats.get("change_percentage_valid_area")
                if geojson_stats.get("change_percentage_valid_area") is not None
                else cd_result.get("change_percentage")
            ),
            "image_total_pixels": geojson_stats.get("image_total_pixels"),
            "changed_pixels": geojson_stats.get("changed_pixels"),
            "feature_count": geojson_stats.get("feature_count"),
            "significant_feature_count": geojson_stats.get("significant_feature_count"),
            "valid_pixels": geojson_stats.get("valid_pixels"),
            "valid_area_sqkm": geojson_stats.get("valid_area_sqkm"),
            "cloud_excluded_pixels": geojson_stats.get("cloud_excluded_pixels"),
            "cloud_excluded_area_sqkm": geojson_stats.get("cloud_excluded_area_sqkm"),
            "cloud_before_pixels": geojson_stats.get("cloud_before_pixels"),
            "cloud_before_area_sqkm": geojson_stats.get("cloud_before_area_sqkm"),
            "cloud_before_percentage": geojson_stats.get("cloud_before_percentage"),
            "cloud_after_pixels": geojson_stats.get("cloud_after_pixels"),
            "cloud_after_area_sqkm": geojson_stats.get("cloud_after_area_sqkm"),
            "cloud_after_percentage": geojson_stats.get("cloud_after_percentage"),
            "cloud_scenario": geojson_stats.get("cloud_scenario"),
            "cloud_data_quality": geojson_stats.get("cloud_data_quality"),
        }
        fact["notes"] = list(resolved.notes)
        fact["cached"] = cached is not None
        if summarize:
            progress("Summarizing the results...")
            answer = self._summarize(fact)
        else:
            answer = render_live_report(fact)

        logger.info(
            "Query complete: %r -> location=%r pre_date=%s post_date=%s change_pct=%s",
            user_query, resolved.location_name, resolved.pre_date, resolved.post_date,
            fact.get("change_percentage"),
        )
        return {
            "answer": answer,
            "intent": intent,
            "location_name": resolved.location_name,
            "pre_date": str(resolved.pre_date),
            "post_date": str(resolved.post_date),
            "fact": fact,
            "result": cd_result,
            "notes": list(resolved.notes),
        }

    def _summarize(self, fact: Dict[str, Any]) -> str:
        prompt = (
            "Fact object (JSON, all values already computed by deterministic code):\n"
            f"{fact}\n\n"
            "Write the answer to the user's question using only this data."
        )
        try:
            summarizer_agent = build_live_summarizer_agent(self.config.llm)
            response = summarizer_agent.invoke(prompt, use_llm=True)
        except Exception as exc:
            logger.exception("Summarizer agent call failed; fact=%s", fact)
            raise PipelineError(f"Could not summarize the change-detection result: {exc}") from exc
        return response if isinstance(response, str) else response.get("response", "")


def render_notes(notes) -> str:
    return "\n".join(f"> **Note:** {n}" for n in notes)


def _fmt_num(value: Any, digits: int = 4) -> Optional[str]:
    """Fixed decimals, but never collapse a small non-zero value to "0"."""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    if 0 < abs(v) < 10 ** -digits:
        digits = -math.floor(math.log10(abs(v))) + 1  # two significant figures
    return f"{v:,.{digits}f}".rstrip("0").rstrip(".")


def _magnitude(pct: Any) -> Optional[str]:
    """Same bands and words as the web details card (classifyChangeSeverity)."""
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return None
    if p < 1:
        return "minimal"
    if p < 5:
        return "minor"
    if p < 10:
        return "significant"
    return "major"


def _px(value: Any) -> str:
    return f" ({value:,} pixels)" if isinstance(value, int) else ""


def render_timeline(tl: Dict[str, Any], max_dates: int = 15, max_passes: int = 10) -> str:
    """Compact timeline: all dates/passes when short, otherwise a summary plus
    the largest recorded passes (in date order)."""
    from datetime import date as _date

    def _d(iso: str) -> str:
        return fmt(_date.fromisoformat(iso))

    lines = ["## Timeline"]
    acq = tl.get("acquisitions") or []
    if acq:
        if len(acq) <= max_dates:
            lines.append(f"{len(acq)} clear images: " + ", ".join(_d(a) for a in acq) + ".")
        else:
            first, last = _date.fromisoformat(acq[0]), _date.fromisoformat(acq[-1])
            months = max(1.0, (last - first).days / 30.44)
            lines.append(f"{len(acq)} clear images between {_d(acq[0])} and {_d(acq[-1])} "
                         f"(about {len(acq) / months:.1f} per month).")
    passes = tl.get("passes") or []
    if passes:
        total = sum(float(p.get("changed_km2") or 0) for p in passes)
        shown = passes
        if len(passes) > max_passes:
            shown = sorted(sorted(passes, key=lambda p: -(p.get("changed_km2") or 0))[:max_passes],
                           key=lambda p: p["after"])
            lines.append(f"\n{len(passes)} pass-by-pass changes are recorded in this window "
                         f"(together {_fmt_num(total, 4)} sq km); the {max_passes} largest:\n")
        else:
            lines.append(f"\nPass-by-pass changes recorded in this window (together {_fmt_num(total, 4)} sq km):\n")
        lines.append("| From | To | Changed (sq km) | Changed (%) |")
        lines.append("| --- | --- | --- | --- |")
        dash = "\u2014"
        for p in shown:
            km2 = _fmt_num(p.get("changed_km2"), 6) or dash
            pct = _fmt_num(p.get("changed_pct")) or dash
            lines.append(f"| {_d(p['before'])} | {_d(p['after'])} | {km2} | {pct} |")
    return "\n".join(lines)


def render_live_report(fact: Dict[str, Any]) -> str:
    """Deterministic change-detection report built only from `fact`.

    Same structure and wording the original summarizer produced, written by
    code so every figure is exactly the computed one and no LLM call is spent.
    Sentences whose values are missing are omitted rather than guessed. Notes
    travel separately (response `notes`); the timeline is included only when
    `fact["show_timeline"]` is set.
    """
    f = fact
    pre, post, loc = f.get("pre_date_human"), f.get("post_date_human"), f.get("location_name")
    parts = ["# Change Detection Summary"]

    intro = (f"Between {pre} and {post}, satellite imagery of {loc} was analyzed to identify changes "
             "within the selected region.")
    area = _fmt_num(f.get("total_region_area_sqkm"))
    if area:
        intro += f" The analysis covered a total area of {area} sq km{_px(f.get('image_total_pixels'))}"
        if f.get("center_lat") is not None and f.get("center_lon") is not None:
            intro += f", centered at {_fmt_num(f['center_lat'], 5)}\u00b0 N, {_fmt_num(f['center_lon'], 5)}\u00b0 E"
        intro += "."
    parts.append(intro)

    changed = _fmt_num(f.get("area_changed_sqkm"), 4)
    pct = f.get("change_percentage")
    if changed is not None:
        line = f"The analysis detected {changed} sq km of changed area{_px(f.get('changed_pixels'))}"
        if pct is not None:
            pct_text = "<0.01" if float(pct) == 0 and float(f.get("area_changed_sqkm") or 0) > 0 else _fmt_num(pct, 2)
            line += f", representing {pct_text}% of the valid (cloud-free) analyzed area."
            mag = _magnitude(pct)
            if mag:
                line += f" This represents a {mag} change in the region."
        else:
            line += "."
        parts.append(line)
    else:
        parts.append("The change-detection service did not report a changed-area figure for this run.")

    cb, ca = f.get("cloud_before_percentage"), f.get("cloud_after_percentage")
    if (cb or 0) > 0 or (ca or 0) > 0:
        cloud = "**Cloud Cover:**"
        if cb is not None:
            cloud += f" the before-image had {_fmt_num(cb, 2)}% cloud cover"
            if f.get("cloud_before_area_sqkm") is not None:
                cloud += f" ({_fmt_num(f['cloud_before_area_sqkm'])} sq km)"
        if ca is not None:
            cloud += f", the after-image had {_fmt_num(ca, 2)}%"
            if f.get("cloud_after_area_sqkm") is not None:
                cloud += f" ({_fmt_num(f['cloud_after_area_sqkm'])} sq km)"
        if f.get("cloud_excluded_area_sqkm") is not None:
            cloud += (f", and {_fmt_num(f['cloud_excluded_area_sqkm'])} sq km"
                      f"{_px(f.get('cloud_excluded_pixels'))} was excluded from analysis as a result")
            if f.get("valid_area_sqkm") is not None:
                cloud += (f", leaving {_fmt_num(f['valid_area_sqkm'])} sq km{_px(f.get('valid_pixels'))} "
                          "of validly analyzed area")
        cloud += "."
        if f.get("cloud_data_quality"):
            cloud += f" Cloud data quality is {f['cloud_data_quality']}."
        parts.append(cloud)

    parts.append(
        f"The comparison was performed using imagery acquired on {pre} (T1) and {post} (T2), spanning "
        f"{f.get('duration_human')}. Refer to the displayed Before (T1), After (T2), and Change Overlay "
        "images for a visual comparison of the detected changes and their locations within the region."
        + (" *(Loaded from a previously completed run.)*" if f.get("cached") else "")
    )

    if f.get("show_timeline") and f.get("timeline"):
        parts.append(render_timeline(f["timeline"]))
    return "\n\n".join(parts)


def run_pipeline(
    user_query: str,
    config: Optional[PipelineConfig] = None,
    on_progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Convenience one-shot entrypoint: builds a pipeline and runs a single query."""
    pipeline = SatelliteChangeRAGPipeline(config=config)
    return pipeline.run(user_query, on_progress=on_progress)
