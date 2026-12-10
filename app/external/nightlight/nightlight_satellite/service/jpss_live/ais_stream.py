"""Live vessel positions from AISStream (wss://stream.aisstream.io).

The key is read from the AISSTREAM_API_KEY environment variable or the project .env
file; it is never returned by any endpoint. Positions are collected for a few seconds
per refresh and merged into an in-memory table (latest report per MMSI), so repeated
refreshes build up a fuller picture. AISStream is terrestrial AIS, so coverage is
strongest near coasts and thin in open ocean.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
URL = "wss://stream.aisstream.io/v0/stream"
# [[lat_min, lon_min], [lat_max, lon_max]] - Indian Ocean plus busy approaches (Gulf of Aden to Malacca)
BBOX = [[-5.0, 45.0], [30.0, 105.0]]
IDLE_STOP_S = 10 * 60       # stop listening if nobody has asked for data for 10 minutes
KEEP_S = 60 * 60            # drop vessels not heard from for an hour

_vessels: dict[int, dict[str, Any]] = {}
_last_run = 0.0
_last_request = 0.0
_thread: threading.Thread | None = None
_last_error: str | None = None
_lock = threading.Lock()
HISTORY_DIR = PROJECT_ROOT / "outputs/maritime/ais_history"
HISTORY_EVERY_S = 300       # log each vessel at most once per 5 minutes
_logged: dict[int, float] = {}


def _log_history(mmsi: int, now: float, v: dict[str, Any]) -> None:
    """Append a position to outputs/maritime/ais_history/YYYY-MM-DD.jsonl (UTC date)."""
    if v.get("lat") is None or now - _logged.get(mmsi, 0) < HISTORY_EVERY_S:
        return
    _logged[mmsi] = now
    try:
        HISTORY_DIR.mkdir(parents=True, exist_ok=True)
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        with (HISTORY_DIR / f"{day}.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": int(now), "mmsi": mmsi, "lat": v["lat"], "lon": v["lon"], "sog": v.get("sog")}) + "\n")
    except OSError:
        pass

# AIS ship-type code -> broad class
def _ship_class(code: int | None) -> str:
    if code is None:
        return "unknown"
    if code == 30:
        return "fishing"
    if 60 <= code <= 69:
        return "passenger"
    if 70 <= code <= 79:
        return "cargo"
    if 80 <= code <= 89:
        return "tanker"
    if code in (31, 32, 52):
        return "tug"
    return "other"


def _api_key() -> str | None:
    key = os.environ.get("AISSTREAM_API_KEY")
    if key:
        return key.strip()
    env = PROJECT_ROOT / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("AISSTREAM_API_KEY="):
                return line.split("=", 1)[1].strip().strip("\"'")
    return None


async def _listen(key: str) -> None:
    """Hold one AISStream connection open, merging reports, until nobody is watching."""
    import websockets
    global _last_run
    async with websockets.connect(URL, open_timeout=10, max_size=2**20) as ws:
        await ws.send(json.dumps({
            "APIKey": key,
            "BoundingBoxes": [BBOX],
            "FilterMessageTypes": ["PositionReport", "ShipStaticData"],
        }))
        while time.time() - _last_request < IDLE_STOP_S:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=30)
            except asyncio.TimeoutError:
                continue
            msg = json.loads(raw)
            if "error" in msg:
                raise RuntimeError(str(msg["error"]))
            meta = msg.get("MetaData") or {}
            mmsi = meta.get("MMSI")
            if not mmsi:
                continue
            body = msg.get("Message") or {}
            now = _last_run = time.time()
            with _lock:
                v = _vessels.setdefault(int(mmsi), {"mmsi": int(mmsi)})
                name = (meta.get("ShipName") or "").strip()
                if name:
                    v["name"] = name
                v["seen"] = now
                if "PositionReport" in body:
                    p = body["PositionReport"]
                    v.update(lat=p.get("Latitude", meta.get("latitude")), lon=p.get("Longitude", meta.get("longitude")),
                             sog=p.get("Sog"), cog=p.get("Cog"), heading=p.get("TrueHeading"), nav_status=p.get("NavigationalStatus"))
                    _log_history(int(mmsi), now, v)
                elif "ShipStaticData" in body:
                    s = body["ShipStaticData"]
                    v["ship_type"] = s.get("Type")
                    v["destination"] = (s.get("Destination") or "").strip()
                    dim = s.get("Dimension") or {}
                    v["length_m"] = (dim.get("A") or 0) + (dim.get("B") or 0) or None


def _run_forever(key: str) -> None:
    """Thread body: reconnect with back-off while somebody is still watching."""
    global _last_error
    delay = 5
    while time.time() - _last_request < IDLE_STOP_S:
        try:
            asyncio.run(_listen(key))
            _last_error = None
        except Exception as exc:  # network, auth, protocol
            _last_error = f"{type(exc).__name__}: {exc}"[:200]
            time.sleep(delay)
            delay = min(delay * 2, 120)


def refresh(force: bool = False) -> dict[str, Any]:
    """Make sure the background listener is running, then return the current table."""
    global _thread, _last_request
    key = _api_key()
    if not key:
        return {"status": "error", "message": "AISSTREAM_API_KEY is not configured"}
    _last_request = time.time()
    if _thread is None or not _thread.is_alive():
        _thread = threading.Thread(target=_run_forever, args=(key,), name="ais-stream", daemon=True)
        _thread.start()
    return snapshot()


def snapshot() -> dict[str, Any]:
    now = time.time()
    with _lock:
        for mmsi in [m for m, v in _vessels.items() if now - v.get("seen", 0) > KEEP_S]:
            del _vessels[mmsi]
        rows = []
        for v in _vessels.values():
            if v.get("lat") is None or v.get("lon") is None:
                continue
            rows.append({
                "mmsi": v["mmsi"], "name": v.get("name") or "UNKNOWN",
                "lat": round(float(v["lat"]), 4), "lon": round(float(v["lon"]), 4),
                "sog": v.get("sog"), "cog": v.get("cog"), "heading": v.get("heading"),
                "class": _ship_class(v.get("ship_type")), "ship_type": v.get("ship_type"),
                "destination": v.get("destination") or "", "length_m": v.get("length_m"),
                "age_s": int(now - v["seen"]),
            })
    rows.sort(key=lambda r: r["age_s"])
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["class"]] = counts.get(r["class"], 0) + 1
    return {
        "status": "success" if _last_error is None else "error",
        "message": _last_error, "source": "AISStream (terrestrial AIS)",
        "bbox": BBOX, "total": len(rows), "counts": counts, "vessels": rows,
        "updated_s_ago": int(now - _last_run) if _last_run else None,
        "listening": bool(_thread and _thread.is_alive()),
    }
