"""Offline-side ADS-B diode consumer for one-way data diode architecture.

Reads atomic JSON / JSON.GZ batches from ``<spool_dir>/inbox/`` in strict
chronological order, runs all stateful/DB-dependent preprocessing (watchlist &
custom rule target watch, hijack 7500 tracking, commercial filtering,
tracking-scope filtering, anomaly detection, proximity enrichment, Pattern of
Life, border/zone state, daily rollups, and 90-day retention), and writes to
PostgreSQL (``flight_tracking_adsb``).

It can be used in two ways:
1. Invoked inline by ``ingest_shakti.py`` when ``ADSB_DIODE_MODE=spool``
   (single-host mode: network fetch -> JSON batch -> consumer -> DB).
2. Run standalone on an air-gapped offline server (with ``ADSB_DIODE_OFFLINE=true``)::

       python -u -m adsb_backend.ingestor.diode_consumer
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import psycopg2.extras

_INGESTOR_DIR = os.path.dirname(os.path.abspath(__file__))
_ADSB_BACKEND_DIR = os.path.abspath(os.path.join(_INGESTOR_DIR, ".."))
for _p in (_ADSB_BACKEND_DIR, _INGESTOR_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from .diode_spool import DiodeSpool, parse_iso_utc
except ImportError:
    from diode_spool import DiodeSpool, parse_iso_utc


def _ingest_mod():
    try:
        from . import ingest_shakti
        return ingest_shakti
    except ImportError:
        import ingest_shakti
        return ingest_shakti


def _is_offline_mode() -> bool:
    return os.getenv("ADSB_DIODE_OFFLINE", "false").strip().lower() in ("1", "true", "yes", "on")


def _hydrate_ac(ac: dict[str, Any]) -> dict[str, Any]:
    out = dict(ac)
    eta = out.get("eta")
    if isinstance(eta, str) and eta:
        try:
            dt = datetime.fromisoformat(eta.replace("Z", "+00:00"))
            out["eta"] = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            out["eta"] = None
    return out


class DiodeConsumer:
    """Consumes JSON batches from ``inbox/`` into ShaktiDB in chronological order."""

    def __init__(self, spool: Optional[DiodeSpool] = None) -> None:
        self.spool = spool or DiodeSpool()
        self.source_caches: dict[str, list[tuple[dict[str, Any], str]]] = {
            "fr24": [],
            "adsb": [],
            "opensky": [],
        }
        self._seen_batch_ids: set[str] = set()

    def _already_ingested(self, cur, batch_id: str) -> bool:
        if batch_id in self._seen_batch_ids:
            return True
        cur.execute(
            "SELECT 1 FROM flight_tracking_adsb.diode_ingest_log WHERE batch_id = %s LIMIT 1",
            (batch_id,),
        )
        exists = cur.fetchone() is not None
        if exists:
            self._seen_batch_ids.add(batch_id)
        return exists

    def _record_ingested(self, cur, env: dict[str, Any], filename: str) -> None:
        batch_id = str(env.get("batch_id") or filename)
        collected_at = parse_iso_utc(env.get("collected_at"))
        cur.execute(
            """
            INSERT INTO flight_tracking_adsb.diode_ingest_log
                (batch_id, feed_type, filename, collected_at, record_count)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (batch_id) DO NOTHING
            """,
            (
                batch_id,
                str(env.get("feed_type") or "unknown"),
                filename,
                collected_at,
                int(env.get("record_count") or len(env.get("records") or [])),
            ),
        )
        self._seen_batch_ids.add(batch_id)
        if len(self._seen_batch_ids) > 5000:
            self._seen_batch_ids = set(list(self._seen_batch_ids)[-2000:])

    def _merged_raw_pairs(self) -> list[tuple[dict[str, Any], str]]:
        """Merge cached sources in FR24 > ADSB > OpenSky order, matching fetch_all_sources()."""
        seen: set[str] = set()
        merged: list[tuple[dict[str, Any], str]] = []
        for grp in ("fr24", "adsb", "opensky"):
            for ac, src in self.source_caches.get(grp, []):
                hx = (ac.get("hex") or "").strip().upper()
                if hx and hx not in seen:
                    seen.add(hx)
                    merged.append((ac, src))
        return merged

    def _consume_live_poll(self, env: dict[str, Any], india_feat: Any) -> dict[str, int]:
        ing = _ingest_mod()
        collected_at = parse_iso_utc(env.get("collected_at"))
        refreshed = set(env.get("refreshed_sources") or [])

        grouped: dict[str, list[tuple[dict[str, Any], str]]] = {
            "fr24": [],
            "adsb": [],
            "opensky": [],
        }
        for item in env.get("records") or []:
            src = str(item.get("source") or "ADSB")
            grp = str(item.get("source_group") or "").lower()
            if grp not in grouped:
                s_low = src.lower()
                grp = "fr24" if "fr24" in s_low or "flightradar" in s_low else ("opensky" if "opensky" in s_low else "adsb")
            ac = _hydrate_ac(item.get("ac") or {})
            if ac.get("hex"):
                grouped[grp].append((ac, src))

        for grp in ("fr24", "adsb", "opensky"):
            if grp in refreshed or grouped[grp]:
                self.source_caches[grp] = grouped[grp]

        raw_ac = self._merged_raw_pairs()
        extra = env.get("extra") or {}
        fi_rows = [
            (_hydrate_ac(row.get("ac") or {}), str(row.get("source") or "ADSBFI"))
            for row in (extra.get("emergency_7500") or [])
            if isinstance(row, dict)
        ]

        records, predictions, anomalies = ing.process_raw_batch(
            raw_ac,
            india_feat,
            collected_at=collected_at,
            fi_rows=fi_rows,
            allow_emg_network=False,
        )
        ing.persist_processed_batch(
            records,
            predictions,
            anomalies,
            collected_at=collected_at,
        )
        enrich_items = extra.get("emergency_enrich") or []
        if enrich_items and getattr(ing, "emg", None):
            self._apply_emergency_enrich(ing, enrich_items)
        return {
            "raw_count": len(raw_ac),
            "tracked_count": len(records),
            "anomaly_count": len(anomalies),
        }

    @staticmethod
    def _apply_emergency_enrich(ing: Any, enrich_items: list[dict[str, Any]]) -> None:
        """Persist crawler-fetched FR24 clickhandler metadata and pre-squawk trail into emergency tables."""
        import json
        emg = ing.emg
        conn = ing.get_conn()
        try:
            with conn.cursor() as cur:
                for item in enrich_items:
                    if not isinstance(item, dict):
                        continue
                    hx = str(item.get("hex") or "").strip().lower()
                    fr24_id = str(item.get("fr24_id") or "").strip()
                    data = item.get("data")
                    if not hx or not isinstance(data, dict):
                        continue
                    cur.execute(
                        f"SELECT id FROM {emg.S}.emergency_episodes WHERE ended_at IS NULL AND (hex = %s OR fr24_id = %s) ORDER BY id DESC LIMIT 1",
                        (hx, fr24_id),
                    )
                    row = cur.fetchone()
                    if not row:
                        continue
                    ep_id = row[0]
                    cur.execute(
                        f"UPDATE {emg.S}.emergency_episodes SET meta = %s WHERE id = %s",
                        (json.dumps(emg.slim_meta(data)), ep_id),
                    )
                    obs = emg.trail_to_observations(
                        data.get("trail"),
                        lambda t: datetime.fromtimestamp(int(t), timezone.utc),
                    )
                    if obs:
                        psycopg2.extras.execute_values(
                            cur,
                            f"""INSERT INTO {emg.S}.emergency_observations
                                (episode_id, ts, lat, lon, altitude_ft, speed_kt, heading, vertical_rate, squawk, source, flag)
                                VALUES %s ON CONFLICT DO NOTHING""",
                            [
                                (ep_id, o["ts"], o["lat"], o["lon"], o["altitude_ft"], o["speed_kt"], o["heading"], None, None, o["source"], None)
                                for o in obs
                            ],
                        )
            conn.commit()
        except Exception as exc:
            print(f"[diode_consumer] emergency enrich warning: {exc}", flush=True)
            conn.rollback()

    def _consume_recovery_tracks(self, env: dict[str, Any]) -> dict[str, int]:
        ing = _ingest_mod()
        records = env.get("records") or []
        if not records:
            return {"inserted": 0}

        tuples = []
        touched_days = set()
        for r in records:
            ts = parse_iso_utc(r.get("timestamp"))
            touched_days.add(ts.date())
            rec_copy = dict(r)
            rec_copy["timestamp"] = ts
            tuples.append(ing._history_tuple(rec_copy))

        conn = ing.get_conn()
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, ing._INSERT_HISTORY_SQL, tuples)
        conn.commit()

        if ing.flight_summary and touched_days:
            for d in sorted(touched_days):
                try:
                    ing.flight_summary.rebuild_day(conn, d)
                    conn.commit()
                except Exception as exc:
                    print(f"[diode_consumer] summary rebuild warning for {d}: {exc}", flush=True)
                    conn.rollback()
        return {"inserted": len(tuples)}

    def _consume_registry_snapshot(self, env: dict[str, Any]) -> dict[str, int]:
        ing = _ingest_mod()
        records = env.get("records") or []
        if not records:
            return {"upserted": 0}

        update_existing = bool((env.get("extra") or {}).get("update_existing", False))
        tuples = []
        for r in records:
            icao24 = str(r.get("icao24") or "").strip().upper()
            if not icao24 or len(icao24) != 6:
                continue
            tuples.append(
                (
                    icao24,
                    r.get("registration"),
                    r.get("manufacturer"),
                    r.get("model"),
                    r.get("typecode"),
                    r.get("serial_number"),
                    r.get("owner"),
                    r.get("operator"),
                    r.get("icao_aircraft_type"),
                    r.get("category"),
                    r.get("year_built"),
                    r.get("country"),
                    r.get("source") or "diode_registry_snapshot",
                )
            )

        if not tuples:
            return {"upserted": 0}

        sql_conflict = (
            """
            ON CONFLICT (icao24) DO UPDATE SET
                registration = COALESCE(EXCLUDED.registration, classification_master_aircraft_registry.registration),
                manufacturer = COALESCE(EXCLUDED.manufacturer, classification_master_aircraft_registry.manufacturer),
                model = COALESCE(EXCLUDED.model, classification_master_aircraft_registry.model),
                typecode = COALESCE(EXCLUDED.typecode, classification_master_aircraft_registry.typecode),
                serial_number = COALESCE(EXCLUDED.serial_number, classification_master_aircraft_registry.serial_number),
                owner = COALESCE(EXCLUDED.owner, classification_master_aircraft_registry.owner),
                operator = COALESCE(EXCLUDED.operator, classification_master_aircraft_registry.operator),
                icao_aircraft_type = COALESCE(EXCLUDED.icao_aircraft_type, classification_master_aircraft_registry.icao_aircraft_type),
                category = CASE
                    WHEN classification_master_aircraft_registry.is_user_verified = TRUE THEN classification_master_aircraft_registry.category
                    ELSE COALESCE(EXCLUDED.category, classification_master_aircraft_registry.category)
                END,
                year_built = COALESCE(EXCLUDED.year_built, classification_master_aircraft_registry.year_built),
                country = COALESCE(EXCLUDED.country, classification_master_aircraft_registry.country),
                source = EXCLUDED.source
            """
            if update_existing
            else "ON CONFLICT (icao24) DO NOTHING"
        )

        conn = ing.get_conn()
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(
                cur,
                f"""
                INSERT INTO flight_tracking_adsb.classification_master_aircraft_registry (
                    icao24, registration, manufacturer, model, typecode,
                    serial_number, owner, operator, icao_aircraft_type,
                    category, year_built, country, source
                ) VALUES %s
                {sql_conflict}
                """,
                tuples,
                page_size=2000,
            )
        conn.commit()
        ing._load_registry_cache()
        return {"upserted": len(tuples)}

    def consume_file(self, path: Path, india_feat: Any) -> bool:
        """Consume a single JSON/JSON.GZ batch file into PostgreSQL. Returns True if ingested."""
        ing = _ingest_mod()
        try:
            env = self.spool.read_batch(path)
        except Exception as exc:
            print(f"[diode_consumer] Corrupt batch {path.name}: {exc}", flush=True)
            self.spool.mark_failed(path, f"read_error: {exc}")
            return False

        batch_id = str(env.get("batch_id") or path.name)
        try:
            conn = ing.get_conn()
            with conn.cursor() as cur:
                if self._already_ingested(cur, batch_id):
                    conn.commit()
                    self.spool.mark_processed(path)
                    return False

            feed_type = str(env.get("feed_type") or "live_poll")
            if feed_type == "live_poll":
                self._consume_live_poll(env, india_feat)
            elif feed_type == "recovery_tracks":
                self._consume_recovery_tracks(env)
            elif feed_type == "registry_snapshot":
                self._consume_registry_snapshot(env)
            else:
                raise ValueError(f"Unsupported feed_type: {feed_type}")

            conn = ing.get_conn()
            with conn.cursor() as cur:
                self._record_ingested(cur, env, path.name)
            conn.commit()
            self.spool.mark_processed(path)
            return True
        except Exception as exc:
            print(f"[diode_consumer] Failed batch {path.name}: {exc}", flush=True)
            try:
                ing.get_conn().rollback()
            except Exception:
                pass
            self.spool.mark_failed(path, str(exc))
            return False

    def drain_inbox(self, india_feat: Any, *, max_batches: Optional[int] = None) -> int:
        """Process all pending inbox files in chronological order."""
        count = 0
        for path in self.spool.list_inbox(limit=max_batches):
            if self.consume_file(path, india_feat):
                count += 1
        return count

    def tick_maintenance(self, poll_count: int) -> None:
        ing = _ingest_mod()
        if poll_count % ing.CLEANUP_EVERY_POLLS == 0:
            ing.cleanup_stale_live_data()
            ing.cleanup_3month_retention_data()
            removed = self.spool.prune_processed()
            if removed:
                print(f"[diode_consumer] Pruned {removed} expired spool batch(es)", flush=True)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Offline-side ADS-B diode consumer (reads JSON -> ShaktiDB)")
    parser.add_argument("--spool-dir", default=None, help="Override ADSB_DIODE_SPOOL_DIR")
    parser.add_argument("--once", action="store_true", help="Drain current inbox once and exit")
    parser.add_argument("--poll-sec", type=float, default=1.0, help="Inbox polling interval in seconds")
    args = parser.parse_args(argv)

    ing = _ingest_mod()
    spool = DiodeSpool(args.spool_dir)
    consumer = DiodeConsumer(spool=spool)

    ing.run_migrations()
    ing._area_track_start()
    if ing.alert_delivery and ing.alert_delivery.enabled():
        import threading
        import psycopg2

        def _delivery_conn(_state={}):
            c = _state.get("c")
            if c is None or c.closed:
                c = _state["c"] = psycopg2.connect(ing.DB_URL)
            return c

        threading.Thread(target=ing.alert_delivery.loop, args=(_delivery_conn,), name="alert-delivery-v2", daemon=True).start()

    india_feat = ing.load_india_boundary()
    ing._load_registry_cache()
    ing.refresh_rules_cache(force=True)

    if args.once:
        processed = consumer.drain_inbox(india_feat)
        print(f"[diode_consumer] Drained {processed} batch(es)", flush=True)
        return 0

    print(f"[diode_consumer] Watching {spool.inbox} (offline={_is_offline_mode()})", flush=True)
    tick = -1
    last_reg_refresh = time.time()
    while True:
        tick += 1
        try:
            ing.refresh_rules_cache()
            if time.time() - last_reg_refresh >= 120:
                ing._refresh_registry_verified()
                last_reg_refresh = time.time()
            consumer.drain_inbox(india_feat)
            consumer.tick_maintenance(tick)
        except KeyboardInterrupt:
            print("[diode_consumer] Stopped by interrupt", flush=True)
            return 0
        except Exception as exc:
            print(f"[diode_consumer] loop error: {exc}", flush=True)
        time.sleep(args.poll_sec)


if __name__ == "__main__":
    raise SystemExit(main())
