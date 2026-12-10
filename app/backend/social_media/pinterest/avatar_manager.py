import json
import os
from datetime import datetime, timedelta

from alert_manager import handle_alert_event
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

AVATAR_FILE = BASE_DIR / "avatars.json"
EVENT_LOG = BASE_DIR / "logs" / "avatar_events.log"
DEFAULT_COOLDOWN_MINUTES = 30
STALE_IN_USE_MINUTES = 15


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def ensure_dirs():
    os.makedirs("logs", exist_ok=True)
    os.makedirs("logs/screenshots", exist_ok=True)
    os.makedirs("profiles", exist_ok=True)


def load_avatars():
    ensure_dirs()

    if not os.path.exists(AVATAR_FILE):
        return {"avatars": []}

    with open(AVATAR_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_avatars(data):
    ensure_dirs()

    with open(AVATAR_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def log_avatar_event(event_type, avatar_id=None, platform="pinterest", reason=None, screenshot_path=None):
    ensure_dirs()

    event = {
        "time": now_iso(),
        "platform": platform,
        "avatar_id": avatar_id,
        "event_type": event_type,
        "reason": reason,
        "screenshot_path": screenshot_path,
    }

    with open(EVENT_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")

    print(f"[AVATAR_EVENT] {event}", flush=True)

    try:
        handle_alert_event(event)
    except Exception as e:
        print(f"[ALERT] Alert handling failed: {e}", flush=True)


def cooldown_expired(avatar):
    cooldown_until = avatar.get("cooldown_until")

    if not cooldown_until:
        return True

    try:
        return datetime.now() >= datetime.fromisoformat(cooldown_until)
    except Exception:
        return True


def in_use_is_stale(avatar):
    last_selected_at = avatar.get("last_selected_at")

    if not last_selected_at:
        return True

    try:
        selected_time = datetime.fromisoformat(last_selected_at)
        return datetime.now() - selected_time > timedelta(minutes=STALE_IN_USE_MINUTES)
    except Exception:
        return True


def refresh_cooldowns(data):
    changed = False

    for avatar in data.get("avatars", []):
        if avatar.get("status") == "cooling_down" and cooldown_expired(avatar):
            avatar["status"] = "active"
            avatar["cooldown_until"] = None
            avatar["failure_reason"] = None
            changed = True
            log_avatar_event("cooldown_expired", avatar.get("avatar_id"), avatar.get("platform"))

    if changed:
        save_avatars(data)


def get_available_avatar(platform="pinterest"):
    data = load_avatars()
    refresh_cooldowns(data)
    data = load_avatars()

    changed = False

    for avatar in data.get("avatars", []):
        if avatar.get("platform") != platform:
            continue

        if avatar.get("status") == "in_use" and in_use_is_stale(avatar):
            avatar["status"] = "active"
            avatar["failure_reason"] = None
            avatar["cooldown_until"] = None
            avatar["last_selected_at"] = None
            changed = True
            log_avatar_event(
                "stale_in_use_released",
                avatar.get("avatar_id"),
                platform,
                reason="Avatar was stuck in_use from an older/interrupted run",
            )

    if changed:
        save_avatars(data)

    for avatar in data.get("avatars", []):
        if avatar.get("platform") != platform:
            continue

        if avatar.get("status") == "active":
            avatar["status"] = "in_use"
            avatar["last_selected_at"] = now_iso()
            avatar["failure_reason"] = None
            save_avatars(data)

            os.makedirs(avatar["profile_path"], exist_ok=True)
            log_avatar_event("avatar_selected", avatar.get("avatar_id"), platform)
            return avatar

    log_avatar_event("no_active_avatar", platform=platform, reason="No active Pinterest avatar available")
    return None


def release_avatar(avatar_id):
    data = load_avatars()

    for avatar in data.get("avatars", []):
        if avatar.get("avatar_id") == avatar_id and avatar.get("status") == "in_use":
            avatar["status"] = "active"
            avatar["failure_reason"] = None
            avatar["cooldown_until"] = None
            avatar["last_selected_at"] = None
            save_avatars(data)
            log_avatar_event("avatar_released", avatar_id, avatar.get("platform"))
            return


def release_all_in_use_avatars(platform="pinterest"):
    data = load_avatars()

    changed = False

    for avatar in data.get("avatars", []):
        if avatar.get("platform") != platform:
            continue

        if avatar.get("status") == "in_use":
            avatar["status"] = "active"
            avatar["failure_reason"] = None
            avatar["cooldown_until"] = None
            avatar["last_selected_at"] = None

            changed = True

            log_avatar_event(
                "stale_in_use_released",
                avatar.get("avatar_id"),
                platform,
                reason="Automatic recovery after scheduler timeout",
            )

    if changed:
        save_avatars(data)



def mark_success(avatar_id, event_type="success"):
    data = load_avatars()

    for avatar in data.get("avatars", []):
        if avatar.get("avatar_id") == avatar_id:
            avatar["status"] = "active"
            avatar["cooldown_until"] = None
            avatar["failure_reason"] = None
            avatar["last_selected_at"] = None
            avatar["last_success_at"] = now_iso()
            save_avatars(data)
            log_avatar_event(event_type, avatar_id, avatar.get("platform"))
            return


def mark_failure(avatar_id, failure_type, reason=None, cooldown_minutes=DEFAULT_COOLDOWN_MINUTES, screenshot_path=None):
    data = load_avatars()

    for avatar in data.get("avatars", []):
        if avatar.get("avatar_id") == avatar_id:
            avatar["last_failed_at"] = now_iso()
            avatar["failure_reason"] = reason or failure_type
            avatar["last_selected_at"] = None

            if failure_type in ["timeout", "network_error", "job_failed"]:
                avatar["status"] = "cooling_down"
                avatar["cooldown_until"] = (
                    datetime.now() + timedelta(minutes=cooldown_minutes)
                ).isoformat(timespec="seconds")

            elif failure_type == "blocked_or_challenge":
                avatar["status"] = "blocked_or_challenge"
                avatar["cooldown_until"] = None

            elif failure_type == "needs_login":
                avatar["status"] = "needs_login"
                avatar["cooldown_until"] = None

            elif failure_type == "login_overlay_no_data":
                avatar["status"] = "active"
                avatar["cooldown_until"] = None
                avatar["failure_reason"] = None

            else:
                avatar["status"] = "cooling_down"
                avatar["cooldown_until"] = (
                    datetime.now() + timedelta(minutes=cooldown_minutes)
                ).isoformat(timespec="seconds")

            save_avatars(data)
            log_avatar_event(failure_type, avatar_id, avatar.get("platform"), reason, screenshot_path)
            return


def mark_needs_login(avatar_id, reason=None, screenshot_path=None):
    mark_failure(
        avatar_id,
        "needs_login",
        reason or "True Pinterest login/account session required",
        screenshot_path=screenshot_path,
    )


def mark_blocked_or_challenge(avatar_id, reason=None, screenshot_path=None):
    mark_failure(
        avatar_id,
        "blocked_or_challenge",
        reason or "Pinterest block/challenge/CAPTCHA detected",
        screenshot_path=screenshot_path,
    )


