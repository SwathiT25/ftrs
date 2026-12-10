"""Network-side ADS-B collector for one-way data diode architecture.

This module performs ONLY outbound HTTP/API collection (no database reads or
writes) and writes atomic JSON / JSON.GZ batch files into the diode spool
``inbox/`` directory via :mod:`diode_spool`.

It can be used in two ways:
1. Imported by ``ingest_shakti.py`` when ``ADSB_DIODE_MODE=spool`` (single-host
   production mode: collect -> JSON file -> consumer -> DB).
2. Run standalone on a network-connected collector server::

       python -u -m adsb_backend.ingestor.diode_collector

   whose ``inbox/`` directory is transferred one-way across a data diode to an
   air-gapped server running ``diode_consumer.py``.
"""

from __future__ import annotations

import argparse
import os
import sys
import concurrent.futures
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

_INGESTOR_DIR = os.path.dirname(os.path.abspath(__file__))
_ADSB_BACKEND_DIR = os.path.abspath(os.path.join(_INGESTOR_DIR, ".."))
for _p in (_ADSB_BACKEND_DIR, _INGESTOR_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from .diode_spool import DiodeSpool, make_envelope
except ImportError:
    from diode_spool import DiodeSpool, make_envelope


def _ingest_mod():
    try:
        from . import ingest_shakti
        return ingest_shakti
    except ImportError:
        import ingest_shakti
        return ingest_shakti


# Cadence knobs (env, V.2 06/12). Defaults = Shreya's original: 5 s tick, ADS-B every 6 ticks, FR24 every 3.
_TICK_SEC = float(os.getenv("ADSB_DIODE_TICK_SEC", "5"))
_ADSB_EVERY = max(1, int(os.getenv("ADSB_DIODE_ADSB_EVERY", "6")))
_FR24_EVERY = max(1, int(os.getenv("ADSB_DIODE_FR24_EVERY", "3")))
_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="diode-fetch")


class DiodeCollector:
    """Stateless/cache-aware network fetcher that emits atomic JSON batches."""

    def __init__(self, spool: Optional[DiodeSpool] = None) -> None:
        self.spool = spool or DiodeSpool()
        self._last_adsb_list_id: Optional[int] = None
        self._last_fr24_fetch: Any = None
        self._last_opensky_list_id: Optional[int] = None
        self._last_emg_fi_t: float = 0.0
        self._emg_enrich_t: dict[str, float] = {}
        self._adsb_seeded = False
        self._fr24_seeded = False

    @staticmethod
    def _fetch_fr24_clickhandler(ing, fr24_id: str) -> Optional[dict[str, Any]]:
        """Fetch FR24 clickhandler metadata + pre-squawk trail in the crawler zone (honors HTTPS_PROXY)."""
        try:
            r = ing.requests.get(
                "https://data-live.flightradar24.com/clickhandler/",
                params={"version": "1.5", "flight": fr24_id},
                headers=ing._EMG_FR24_HEADERS,
                timeout=15,
            )
            if r.status_code == 200:
                return r.json()
        except Exception as exc:
            print(f"[diode_collector] FR24 clickhandler {fr24_id}: {exc}", flush=True)
        return None

    def collect_live_poll(self, poll_count: int = 0) -> Optional[Path]:
        """Fetch due network sources for ``poll_count`` and write one JSON batch.

        Returns the written ``Path`` in ``inbox/`` when at least one source
        refreshed, or ``None`` when no network poll was due on this tick.
        """
        ing = _ingest_mod()

        adsb_due = (poll_count % _ADSB_EVERY == 0) or not self._adsb_seeded
        fr24_due = bool(ing.FR24_ENABLED) and ((poll_count % _FR24_EVERY == 0) or not self._fr24_seeded)
        opensky_due = bool(ing.OPENSKY_ENABLED) and (poll_count % ing.OPENSKY_POLL_EVERY == 0)
        emg_due = (time.monotonic() - self._last_emg_fi_t) >= 60.0

        if not (adsb_due or fr24_due or opensky_due or emg_due):
            return None

        collected_at = datetime.now(timezone.utc)
        refreshed_sources: list[str] = []
        sources_payload: dict[str, list[dict[str, Any]]] = {}
        extra: dict[str, Any] = {}

        # ADS-B sweep and FR24 sweep are independent network calls: run them side by side so a tick costs the
        # slower of the two, not their sum (V.2 tuning, 06/12).
        futures = {}
        if adsb_due:
            futures["adsb"] = _POOL.submit(ing.fetch_adsb_sources, poll_count=poll_count)
        if fr24_due:
            futures["fr24"] = _POOL.submit(ing.fetch_fr24_worldwide, force=True)

        if adsb_due:
            adsb_pairs = futures["adsb"].result()
            self._adsb_seeded = True
            cur_list = (ing._adsb_cache or {}).get("ADSB_SWEEP") if isinstance(ing._adsb_cache, dict) else None
            cur_id = id(cur_list) if cur_list is not None else None
            if adsb_pairs and cur_id != self._last_adsb_list_id:
                self._last_adsb_list_id = cur_id
                refreshed_sources.append("adsb")
                sources_payload["adsb"] = [dict(ac) for ac, _src in adsb_pairs]

        if fr24_due:
            fr24_pairs = futures["fr24"].result()
            self._fr24_seeded = True
            if fr24_pairs and ing._fr24_last_fetch != self._last_fr24_fetch:
                self._last_fr24_fetch = ing._fr24_last_fetch
                refreshed_sources.append("fr24")
                sources_payload["fr24"] = [dict(ac) for ac, _src in fr24_pairs]

        if opensky_due:
            os_pairs = ing.fetch_opensky_api(force=True)
            cur_os_id = id(ing._opensky_cache) if ing._opensky_cache else None
            if os_pairs and cur_os_id != self._last_opensky_list_id:
                self._last_opensky_list_id = cur_os_id
                refreshed_sources.append("opensky")
                sources_payload["opensky"] = [dict(ac) for ac, _src in os_pairs]

        if emg_due:
            self._last_emg_fi_t = time.monotonic()
            ing._emg_fetch_fi()
            fi_rows = list(ing._EMG.get("fi_rows") or [])
            ing._EMG["fi_rows"] = []
            if fi_rows:
                refreshed_sources.append("emergency_7500")
                extra["emergency_7500"] = [
                    {"source": src, "ac": dict(ac)} for ac, src in fi_rows
                ]

        # FR24 clickhandler enrichment for civilian 7500 squawk aircraft (crawler zone only)
        if getattr(ing, "emg", None):
            enrich_every = float(getattr(ing, "_EMG_ENRICH_EVERY", 180))
            now_mono = time.monotonic()
            enrich_items: list[dict[str, Any]] = []
            candidates = list(sources_payload.get("fr24", [])) + [
                item["ac"] for item in extra.get("emergency_7500", []) if isinstance(item, dict) and item.get("ac")
            ]
            for ac in candidates:
                fr24_id = str(ac.get("fr24_id") or "").strip()
                hx = str(ac.get("hex") or "").strip().lower()
                if not fr24_id or not hx or not ing.emg.is_hijack_signal(ac):
                    continue
                if now_mono - self._emg_enrich_t.get(fr24_id, -1e9) < enrich_every:
                    continue
                self._emg_enrich_t[fr24_id] = now_mono
                data = self._fetch_fr24_clickhandler(ing, fr24_id)
                if data:
                    enrich_items.append({"hex": hx, "fr24_id": fr24_id, "data": data})
            if enrich_items:
                extra["emergency_enrich"] = enrich_items

        if not refreshed_sources:
            return None

        # Flatten into standard records list while preserving source provenance
        records: list[dict[str, Any]] = []
        for src_key in ("fr24", "adsb", "opensky"):
            src_label = {"fr24": "FR24", "adsb": "ADSB", "opensky": "opensky"}[src_key]
            for ac in sources_payload.get(src_key, []):
                records.append({"source": src_label, "source_group": src_key, "ac": ac})

        env = make_envelope(
            "live_poll",
            records,
            collected_at=collected_at,
            poll_count=poll_count,
            refreshed_sources=refreshed_sources,
            extra=extra or None,
        )
        return self.spool.write_batch(env)

    def collect_recovery_tracks(
        self,
        records: list[dict[str, Any]],
        *,
        source: str = "fr24_recovery",
        metadata: Optional[dict[str, Any]] = None,
    ) -> Path:
        """Write historical/recovered track waypoints to the diode inbox."""
        extra = {"recovery_source": source}
        if metadata:
            extra.update(metadata)
        env = make_envelope(
            "recovery_tracks",
            records,
            collected_at=datetime.now(timezone.utc),
            refreshed_sources=[source],
            extra=extra,
        )
        return self.spool.write_batch(env)

    def collect_registry_snapshot(
        self,
        sources: Optional[list[str]] = None,
        *,
        update_existing: bool = False,
    ) -> Path:
        """Download FAA/ADSB/OpenSky aircraft registry CSVs and spool a JSON snapshot."""
        try:
            from ..services import registry_sync
        except ImportError:
            from services import registry_sync

        req_sources = [s.lower() for s in (sources or ["faa", "adsb"])]
        import pandas as pd

        faa_df = registry_sync.fetch_faa() if "faa" in req_sources else pd.DataFrame(columns=["icao24"])
        adsb_df = registry_sync.fetch_adsb() if "adsb" in req_sources else pd.DataFrame(columns=["icao24"])
        os_df = registry_sync.fetch_opensky() if "opensky" in req_sources else None
        merged = registry_sync.merge_sources(faa_df, adsb_df, os_df)
        records = merged.where(pd.notna(merged), None).to_dict(orient="records")
        env = make_envelope(
            "registry_snapshot",
            records,
            collected_at=datetime.now(timezone.utc),
            refreshed_sources=req_sources,
            extra={"update_existing": update_existing},
        )
        return self.spool.write_batch(env)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Network-side ADS-B diode collector (no DB writes)")
    parser.add_argument("--spool-dir", default=None, help="Override ADSB_DIODE_SPOOL_DIR")
    parser.add_argument("--once", action="store_true", help="Collect one poll cycle and exit")
    parser.add_argument("--registry-snapshot", action="store_true", help="Fetch registry snapshot and exit")
    parser.add_argument("--registry-sources", default="faa,adsb", help="Comma-separated registry sources")
    args = parser.parse_args(argv)

    spool = DiodeSpool(args.spool_dir)
    collector = DiodeCollector(spool=spool)

    if args.registry_snapshot:
        srcs = [s.strip() for s in args.registry_sources.split(",") if s.strip()]
        out = collector.collect_registry_snapshot(sources=srcs)
        print(f"[diode_collector] Wrote registry snapshot -> {out}", flush=True)
        return 0

    ing = _ingest_mod()
    if args.once:
        out = collector.collect_live_poll(poll_count=0)
        print(f"[diode_collector] Collected once -> {out}", flush=True)
        return 0

    print(f"[diode_collector] Streaming raw feeds to {spool.inbox} (compress={spool.compress})", flush=True)
    print(f"[diode_collector] tick {_TICK_SEC}s, ADS-B every {_ADSB_EVERY} ticks, FR24 every {_FR24_EVERY} ticks", flush=True)
    poll_count = -1
    while True:
        poll_count += 1
        tick_start = time.monotonic()
        try:
            out = collector.collect_live_poll(poll_count=poll_count)
            if out is not None:
                print(f"[diode_collector] poll={poll_count} wrote {out.name}", flush=True)
        except KeyboardInterrupt:
            print("[diode_collector] Stopped by interrupt", flush=True)
            return 0
        except Exception as exc:
            print(f"[diode_collector] poll={poll_count} error: {exc}", flush=True)
        # Fixed cadence: sleep only what is left of the tick (the old loop slept a full tick AFTER the fetches,
        # so a "15 s" FR24 cycle took 22-25 s).
        time.sleep(max(0.5, _TICK_SEC - (time.monotonic() - tick_start)))


if __name__ == "__main__":
    raise SystemExit(main())

