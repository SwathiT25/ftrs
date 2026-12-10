"""Standalone Matrix Client-Server API reader for Element rooms (no live UI scraping).

Reads enabled rooms from `config/rooms.json` via Matrix HTTP endpoints
(`/_matrix/client/v3/rooms/{room_id}/messages`) and outputs records matching
the `element/kashmirfight` schema (`all_data.json` / `kashmirfight.db`).

Token resolution & auto-recovery order:
  1. `MATRIX_ACCESS_TOKEN` env var or cached token in `element_profile/.matrix_token_cache.json`
     (verified with `/account/whoami`).
  2. `MATRIX_USERNAME` + `MATRIX_PASSWORD` via `POST /_matrix/client/v3/login` if configured.
  3. Read-only capture from a temporary copy of `element_profile/` (blocks token refresh
     endpoints so the Playwright profile stays untouched).

Usage:
    python src/matrix_api_reader.py --limit 10
    python src/matrix_api_reader.py --limit 10 --json-out /tmp/element_api_test.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import requests

log = logging.getLogger("matrix_api_reader")

ROOT = Path(__file__).resolve().parent.parent
CONFIG_ROOMS = ROOT / "config" / "rooms.json"
PROFILE_DIR = ROOT / "element_profile"
TOKEN_CACHE = PROFILE_DIR / ".matrix_token_cache.json"
DEFAULT_HS_URL = os.getenv("MATRIX_HS_URL", "https://matrix-client.matrix.org").rstrip("/")

URL_RE = re.compile(r"https?://[^\s<>'\"`]+")


def mxc_to_http(mxc_url: Optional[str], hs_url: str) -> Optional[str]:
    """Convert `mxc://server/media_id` -> Matrix authenticated/v1 media download URL."""
    if not mxc_url or not str(mxc_url).startswith("mxc://"):
        return None
    parts = str(mxc_url)[len("mxc://"):].split("/", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    server, media_id = parts
    return f"{hs_url.rstrip('/')}/_matrix/client/v1/media/download/{quote(server)}/{quote(media_id)}"


def _whoami(hs_url: str, token: str, timeout: int = 10) -> Optional[dict]:
    try:
        r = requests.get(
            f"{hs_url.rstrip('/')}/_matrix/client/v3/account/whoami",
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
        )
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def _save_token_cache(hs_url: str, token: str, user_id: Optional[str] = None, device_id: Optional[str] = None) -> None:
    TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "hs_url": hs_url,
        "access_token": token,
        "user_id": user_id,
        "device_id": device_id,
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    TOKEN_CACHE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        os.chmod(TOKEN_CACHE, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def cache_token_from_url(request_url: str, token: str) -> None:
    """Persist a live Matrix Bearer token captured from Element Web's own requests."""
    if not token or "/_matrix/" not in (request_url or ""):
        return
    hs_url = request_url.split("/_matrix/", 1)[0].rstrip("/") or DEFAULT_HS_URL
    info = _whoami(hs_url, token, timeout=5)
    if info:
        _save_token_cache(hs_url, token, info.get("user_id"), info.get("device_id"))


def _login_with_password(hs_url: str, username: str, password: str) -> Optional[dict]:
    try:
        r = requests.post(
            f"{hs_url.rstrip('/')}/_matrix/client/v3/login",
            json={
                "type": "m.login.password",
                "identifier": {"type": "m.id.user", "user": username},
                "password": password,
            },
            timeout=15,
        )
        if r.status_code == 200 and r.json().get("access_token"):
            return r.json()
        log.warning("Matrix password login failed: HTTP %s %s", r.status_code, r.text[:200])
    except Exception as exc:
        log.warning("Matrix password login error: %s", exc)
    return None


def _extract_token_from_profile_copy() -> tuple[Optional[str], Optional[str]]:
    """Read Matrix hs_url + Bearer token from a temp copy of element_profile without modifying it."""
    ls_src = PROFILE_DIR / "Default" / "Local Storage"
    idb_src = PROFILE_DIR / "Default" / "IndexedDB" / "https_app.element.io_0.indexeddb.leveldb"
    if not (ls_src.exists() and idb_src.exists()):
        return None, None

    from playwright.sync_api import sync_playwright

    tmp = Path(tempfile.mkdtemp(prefix="el_token_"))
    try:
        (tmp / "Default").mkdir(parents=True)
        shutil.copytree(ls_src, tmp / "Default" / "Local Storage")
        shutil.copytree(idb_src, tmp / "Default" / "IndexedDB" / "https_app.element.io_0.indexeddb.leveldb")

        captured_tokens: list[str] = []
        hs_url = DEFAULT_HS_URL
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(str(tmp), headless=True)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            def _on_req(req):
                auth = req.headers.get("authorization", "")
                if auth.lower().startswith("bearer "):
                    tok = auth.split(" ", 1)[1].strip()
                    if tok and tok not in captured_tokens:
                        captured_tokens.append(tok)

            page.on("request", _on_req)
            page.route("**/oauth2/token**", lambda r: r.abort())
            page.route("**/_matrix/client/*/refresh**", lambda r: r.abort())
            page.goto("https://app.element.io/", wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(8000)
            try:
                hs_val = page.evaluate("() => localStorage.getItem('mx_hs_url')")
                if hs_val:
                    hs_url = hs_val.rstrip("/")
            except Exception:
                pass
            ctx.close()

        for tok in captured_tokens:
            if _whoami(hs_url, tok):
                return hs_url, tok
        return hs_url, captured_tokens[0] if captured_tokens else None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def get_valid_session() -> tuple[str, str, dict]:
    """Resolve and verify a valid `(hs_url, access_token, whoami_info)` session."""
    env_tok = (os.getenv("MATRIX_ACCESS_TOKEN") or "").strip()
    if env_tok:
        info = _whoami(DEFAULT_HS_URL, env_tok)
        if info:
            return DEFAULT_HS_URL, env_tok, info

    if TOKEN_CACHE.exists():
        try:
            cached = json.loads(TOKEN_CACHE.read_text(encoding="utf-8"))
            hs = (cached.get("hs_url") or DEFAULT_HS_URL).rstrip("/")
            tok = (cached.get("access_token") or "").strip()
            if tok:
                info = _whoami(hs, tok)
                if info:
                    return hs, tok, info
                log.info("Cached Matrix token expired; refreshing session...")
        except Exception:
            pass

    user = (os.getenv("MATRIX_USERNAME") or "").strip()
    pw = (os.getenv("MATRIX_PASSWORD") or "").strip()
    if user and pw:
        res = _login_with_password(DEFAULT_HS_URL, user, pw)
        if res:
            hs = (os.getenv("MATRIX_HS_URL") or DEFAULT_HS_URL).rstrip("/")
            tok = res["access_token"]
            _save_token_cache(hs, tok, res.get("user_id"), res.get("device_id"))
            info = _whoami(hs, tok) or {"user_id": res.get("user_id")}
            return hs, tok, info

    hs, tok = _extract_token_from_profile_copy()
    if hs and tok:
        info = _whoami(hs, tok)
        if info:
            _save_token_cache(hs, tok, info.get("user_id"), info.get("device_id"))
            return hs, tok, info

    raise RuntimeError(
        "No valid Matrix access token available. Set MATRIX_ACCESS_TOKEN or "
        "MATRIX_USERNAME + MATRIX_PASSWORD, or re-authenticate element_profile/."
    )


def load_enabled_rooms(room_filter: str = "") -> list[dict[str, Any]]:
    data = json.loads(CONFIG_ROOMS.read_text(encoding="utf-8"))
    rooms = [r for r in data.get("rooms", []) if r.get("enabled", True)]
    if room_filter:
        wanted = {x.strip().lower() for x in room_filter.split(",") if x.strip()}
        rooms = [
            r for r in rooms
            if (r.get("room_name", "").lower() in wanted or r.get("matrix_room_id", "").lower() in wanted)
        ]
    return rooms


def _map_msgtype(msgtype: str) -> str:
    return {
        "m.text": "text",
        "m.notice": "text",
        "m.emote": "text",
        "m.image": "image",
        "m.video": "video",
        "m.audio": "audio",
        "m.file": "document",
    }.get(msgtype, msgtype or "text")


def normalize_matrix_event(event: dict[str, Any], room_cfg: dict[str, Any], hs_url: str) -> Optional[dict[str, Any]]:
    if event.get("type") != "m.room.message":
        return None
    content = event.get("content") or {}
    if not isinstance(content, dict) or not content:
        return None

    event_id = event.get("event_id")
    room_id = event.get("room_id") or room_cfg.get("matrix_room_id")
    room_name = room_cfg.get("room_name") or room_id
    sender = event.get("sender") or ""
    username = sender[1:].split(":", 1)[0] if sender.startswith("@") and ":" in sender else sender

    ts_ms = event.get("origin_server_ts")
    ts_iso = (
        datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "")
        if ts_ms
        else None
    )

    msgtype = content.get("msgtype") or "m.text"
    mapped_type = _map_msgtype(msgtype)
    body = content.get("body") or ""
    info = content.get("info") if isinstance(content.get("info"), dict) else {}
    mxc_url = content.get("url")
    http_media = mxc_to_http(mxc_url, hs_url)

    image_url = http_media if mapped_type == "image" else None
    video_url = http_media if mapped_type == "video" else None
    document_url = http_media if mapped_type in ("document", "audio") else None

    links = [{"url": u, "title": None} for u in dict.fromkeys(URL_RE.findall(body))]
    dedupe_key = f"room:{room_id}|id:{event_id}" if (room_id and event_id) else hashlib.sha1(
        f"{room_id}|{sender}|{ts_iso}|{body}".encode("utf-8")
    ).hexdigest()

    web_link = f"https://app.element.io/#/room/{quote(room_id or '', safe='!:')}/{quote(event_id or '', safe='$:')}"

    return {
        "username": username,
        "sender_matrix_id": sender,
        "room_name": room_name,
        "message_id": event_id,
        "message_content": body,
        "timestamp": ts_iso,
        "message_type": mapped_type,
        "image_url": image_url,
        "video_url": video_url,
        "document_url": document_url,
        "source_url": mxc_url,
        "media_filename": body if mapped_type in ("image", "video", "document", "audio") else None,
        "media_type": info.get("mimetype"),
        "local_path": None,
        "file_size": info.get("size"),
        "room_id": room_id,
        "element_web_link": web_link,
        "element_app_link": web_link,
        "poll_question": None,
        "time_text": ts_iso,
        "dedupe_key": dedupe_key,
        "links": links,
    }


def fetch_room_messages(
    hs_url: str,
    token: str,
    room_cfg: dict[str, Any],
    *,
    limit: int = 25,
    max_pages: int = 5,
    timeout: int = 20,
) -> dict[str, Any]:
    room_id = room_cfg.get("matrix_room_id")
    room_name = room_cfg.get("room_name")
    url = f"{hs_url.rstrip('/')}/_matrix/client/v3/rooms/{quote(room_id, safe='')}/messages"
    msg_filter = json.dumps({"types": ["m.room.message"]})

    messages: list[dict[str, Any]] = []
    from_tok: Optional[str] = None
    for _ in range(max_pages):
        params: dict[str, Any] = {
            "dir": "b",
            "limit": min(max(limit * 3, 50), 100),
            "filter": msg_filter,
        }
        if from_tok:
            params["from"] = from_tok

        resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, params=params, timeout=timeout)
        if resp.status_code != 200:
            return {
                "room_id": room_id,
                "room_name": room_name,
                "status": f"HTTP_{resp.status_code}",
                "messages": messages,
                "error": resp.text[:250],
            }

        payload = resp.json()
        events = payload.get("chunk", [])
        if not events:
            break

        for ev in events:
            rec = normalize_matrix_event(ev, room_cfg, hs_url)
            if rec is not None:
                messages.append(rec)
                if len(messages) >= limit:
                    break

        next_tok = payload.get("end")
        if len(messages) >= limit or not next_tok or next_tok == from_tok:
            break
        from_tok = next_tok

    return {
        "room_id": room_id,
        "room_name": room_name,
        "status": "OK",
        "messages": messages,
        "error": None,
    }


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    ap = argparse.ArgumentParser(description="Standalone Matrix Client-Server API reader for Element rooms")
    ap.add_argument("--room", default="", help="Optional comma-separated room names/IDs")
    ap.add_argument("--limit", type=int, default=10, help="Messages to fetch per room")
    ap.add_argument("--json-out", default="", help="Optional path to write standalone test JSON")
    args = ap.parse_args()

    hs_url, token, whoami = get_valid_session()
    log.info("Authenticated Matrix user=%s device=%s hs=%s", whoami.get("user_id"), whoami.get("device_id"), hs_url)

    rooms = load_enabled_rooms(args.room)
    all_messages: list[dict[str, Any]] = []
    ok_rooms = 0
    for room in rooms:
        res = fetch_room_messages(hs_url, token, room, limit=args.limit)
        log.info("Room %-20s (%s) -> status=%-8s messages=%d error=%s",
                 res["room_name"], res["room_id"], res["status"], len(res["messages"]), res["error"])
        if res["status"] == "OK":
            ok_rooms += 1
        all_messages.extend(res["messages"])

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(all_messages, indent=2, ensure_ascii=False), encoding="utf-8")
        log.info("Wrote %d messages to %s", len(all_messages), out)
    elif all_messages:
        print(json.dumps(all_messages[0], indent=2, ensure_ascii=False)[:800])

    return 0 if ok_rooms == len(rooms) else 1


if __name__ == "__main__":
    sys.exit(main())
