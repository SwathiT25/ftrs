"""Environment-driven configuration for the S2 grid backend.

Replaces the two helpers the standalone app imported from the sibling ``Gdelt``
project, which is not part of this repository:

  * ``resolve_dsn()``  -> :func:`s2_dsn` / :func:`s2_news_dsn`
  * ``_read_env_file()`` -> :func:`smtp_config`

Same conventions as ``backend/app/config.py``: values come from ``backend/.env``,
nothing is defaulted to a production endpoint, and validation happens at the point
of use rather than at import so the module (and therefore ``unified_api``) always
imports without a configured database.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

logger = logging.getLogger("backend.s2grid.config")


class ConfigError(RuntimeError):
    """Raised when a required configuration value is missing or malformed."""


def _require(value, key: str) -> str:
    if value is None or not str(value).strip():
        raise ConfigError(
            f"{key} is not set. Add it to backend/.env - it is intentionally not "
            f"defaulted, so a missing .env can never silently connect to production."
        )
    return str(value).strip()


DEFAULT_DAY_TZ = "Asia/Kolkata"
_TZ_NAME = re.compile(r"^[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+)*$")


_bad_day_tz_logged: set[str] = set()


def s2_day_tz() -> str:
    """The IANA zone S2 cuts its calendar days in: ``S2_DAY_TZ``, default Asia/Kolkata (IST).

    It is set as the TimeZone of the read connections (service.q, service_v41.q_v41), so the one place every day
    boundary already comes from moves together: date_min/date_max, the ``date=`` / ``span=`` anchors, the
    ``::date`` filters, the graph window and the tier alerts' "today". The alert WRITE connections stay on UTC
    (they only store timestamptz). The value goes into a libpq ``options`` string, so it must be a plain zone name.

    NEVER raises. A mistyped value (``IST``, ``UTC+5:30``, ``Asia/Kolkatta``) used to raise ConfigError here, from the
    first line of the S2 startup and from every S2 query, and a child app whose startup raises stops the whole
    platform from booting. It now logs one error per bad value and uses Asia/Kolkata.
    """
    raw = (os.environ.get("S2_DAY_TZ") or "").strip() or DEFAULT_DAY_TZ
    try:
        if not _TZ_NAME.match(raw):
            raise ValueError(raw)
        ZoneInfo(raw)
    except Exception:  # noqa: BLE001 -- ZoneInfoNotFoundError, ValueError
        if raw not in _bad_day_tz_logged:
            _bad_day_tz_logged.add(raw)
            logger.error("S2_DAY_TZ %r is not a valid IANA time zone name (e.g. Asia/Kolkata); using %s",
                         raw, DEFAULT_DAY_TZ)
        return DEFAULT_DAY_TZ
    return raw


def _with_connect_timeout(dsn: str, seconds: int = 5) -> str:
    if "connect_timeout=" in dsn:
        return dsn
    if "://" in dsn:
        sep = "&" if "?" in dsn else "?"
        return f"{dsn}{sep}connect_timeout={seconds}"
    return f"{dsn} connect_timeout={seconds}"


def s2_dsn() -> str:
    """libpq connection string for the GDELT database (``filtered.*``,
    ``filtered_ecv2_prod_metrics.*``, and this app's own ``alerts`` schema).

    Example: ``host=10.0.0.1 port=5432 dbname=gdelt user=... password=...``
    """
    return _with_connect_timeout(_require(os.environ.get("S2_PG_DSN"), "S2_PG_DSN"))


def s2_news_dsn() -> str:
    """DSN for ``shaktidb_news`` -- a fallback article-URL source, and also where
    ``app_users`` (User Management's accounts) lives, which ``_sync_alert_users``
    reads to populate the S2 Grid alert "Alert user" dropdown.

    Defaults to :func:`s2_dsn` with the database name swapped, which is what the
    standalone app did (same server, same credentials, different database) --
    set S2_NEWS_DSN explicitly when it lives somewhere else.
    """
    explicit = os.environ.get("S2_NEWS_DSN")
    if explicit and explicit.strip():
        return explicit.strip()
    dsn = s2_dsn()
    if "dbname=" in dsn:
        return re.sub(r"dbname=\S*", "dbname=shaktidb_news", dsn)
    return f"{dsn} dbname=shaktidb_news"


def taxonomy_json_path() -> Path | None:
    """Path to the classifier's root/event-code label JSON, or None when unset.

    The standalone app hardcoded ``Gdelt/GDELT_Event_code_Filter/New_json_test_2.json``.
    That project is not vendored here, so the path is configuration and its absence
    is expected: ``service.load_taxonomy()`` then leaves ROOT_NAMES/CODE_NAMES empty
    and the queries fall back to ``ref.cameo_event_code`` for labels.
    """
    raw = os.environ.get("S2_TAXONOMY_JSON")
    if not raw or not raw.strip():
        return None
    path = Path(raw.strip())
    # A relative path is resolved against backend/, not the process's cwd: the
    # same .env is read by uvicorn started from backend/, by pytest started from
    # the repo root, and by the container at /app, and only this anchor gives
    # all three the same file.
    return path if path.is_absolute() else BASE_DIR / path


def smtp_config() -> dict | None:
    """ALERT_SMTP_* settings, or None when no host is configured.

    None is a supported state, not an error: alert email is best-effort on top of
    the bell notification, which always lands regardless.
    """
    host = os.environ.get("ALERT_SMTP_HOST")
    if not host or not host.strip():
        return None
    try:
        port = int(os.environ.get("ALERT_SMTP_PORT", "587"))
    except ValueError as exc:
        raise ConfigError(
            f"ALERT_SMTP_PORT must be an integer, got {os.environ.get('ALERT_SMTP_PORT')!r}"
        ) from exc
    user = os.environ.get("ALERT_SMTP_USER", "")
    return {
        "host": host.strip(),
        "port": port,
        "user": user,
        "password": os.environ.get("ALERT_SMTP_PASSWORD", ""),
        "from": os.environ.get("ALERT_SMTP_FROM") or user,
    }


def tier_strict_enabled() -> bool:
    """Whether cell_tier() uses the stricter RED rule (critical_count >= 2, or 1 with a
    casualty reading) instead of the default (critical_count >= 1). See
    SEVERITY_TIERING_SPEC.md TOPIC 1.3 -- a config toggle, not a replacement, so an
    operational false-positive problem with the sensitive default can be dialed back
    without a code change."""
    return os.environ.get("S2_TIER_STRICT", "false").strip().lower() in {"true", "1", "yes"}


# LEGACY THEMATIC S2 ALERTS ARE HARD-OFF (2026-10-18). The old rules in ``alerts.rules`` (country / thematic root +
# event code, and the colour-change rules on the thematic map) must never fire again: only the taxonomy v4.1 alerts
# do. This is a constant in the code on purpose, not an environment variable: a server whose .env is missing or says
# S2_ALERTS_ENABLED=true must not be able to switch the old poller back on. To re-enable them, change it here.
LEGACY_THEMATIC_ALERTS_ENABLED = False


def legacy_alerts_enabled() -> bool:
    """Whether the old thematic alert poller may run, and whether legacy rules may be created or fired by hand.
    Always False while LEGACY_THEMATIC_ALERTS_ENABLED is; the environment cannot change it."""
    return LEGACY_THEMATIC_ALERTS_ENABLED


def alerts_enabled() -> bool:
    """Whether to ensure the legacy ``alerts`` schema and start the series-cache warmer at startup.

    A background thread that queries Postgres on a timer. With no S2 database reachable it would log an error
    every 5 minutes forever, so it stays off unless S2_PG_DSN is configured. S2_ALERTS_ENABLED=false switches it
    off even when it is. This no longer decides whether OLD ALERTS FIRE: the legacy poller is off regardless
    (see legacy_alerts_enabled).
    """
    if not os.environ.get("S2_PG_DSN", "").strip():
        return False
    return os.environ.get("S2_ALERTS_ENABLED", "true").strip().lower() not in {"false", "0", "no"}


_retired_source_logged = False


def s2_source() -> str:
    """Which data source the S2 read endpoints use. Always ``v41`` (taxonomy v4.1 on shaktidb_news.tmc, service_v41.py).

    The old ``thematic`` source (the legacy ``filtered`` / ``mention_cache`` schemas of the ``gdelt`` database) is
    retired and those schemas are being dropped, so it can no longer be selected: an unset ``S2_SOURCE`` means v41,
    and a stale ``S2_SOURCE=thematic`` (or any other value) is served as v41 with one warning in the log. It does not
    raise: this module is imported by ``unified_api`` and must never stop the other modules from starting."""
    global _retired_source_logged
    v = os.environ.get("S2_SOURCE", "").strip().lower()
    if v not in {"", "v41"} and not _retired_source_logged:
        _retired_source_logged = True
        logger.warning("S2_SOURCE=%r is retired (the thematic source needs the dropped filtered/mention_cache "
                       "schemas): serving v41. Set S2_SOURCE=v41 or remove it.", v)
    return "v41"


# --- taxonomy v4.1 alerts (service_v41 "alerts" section) ---------------------------------
# Everything here defaults to OFF / conservative: the legacy thematic alerts stay the only live alerts until the owner
# approves activation.

_TRUE = {"true", "1", "yes"}


_bad_schema_logged = False


def alerts_v41_enabled() -> bool:
    """Whether the v4.1 alert poller starts and its /api/alerts41/* routes are served. Default false.

    Also false when S2_ALERTS_V41_SCHEMA is not an allowed name: the routes (and meta.alerts_v41, which makes the
    page offer the rule builder) would otherwise be switched on while every call raised ConfigError and answered 500.
    """
    global _bad_schema_logged
    if not os.environ.get("S2_PG_DSN", "").strip():
        return False
    if os.environ.get("S2_ALERTS_V41", "false").strip().lower() not in _TRUE:
        return False
    try:
        alerts_v41_schema()
    except ConfigError as exc:
        if not _bad_schema_logged:
            _bad_schema_logged = True
            logger.error("s2 v41 alerts are OFF: %s", exc)
        return False
    return True


def alerts_v41_email_enabled() -> bool:
    """Whether a v4.1 digest is also e-mailed (the bell row is written regardless). Default false."""
    return os.environ.get("S2_ALERTS_V41_EMAIL", "false").strip().lower() in _TRUE


def alerts_v41_schema() -> str:
    """Schema that holds ALL v4.1 alert state, in the same database as the legacy ``alerts`` schema but never
    shared with it. Overridable so a loopback test can use a throwaway schema; the name is validated because it is
    interpolated into SQL."""
    name = os.environ.get("S2_ALERTS_V41_SCHEMA", "alerts_v41").strip() or "alerts_v41"
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", name) or name in {"alerts", "public", "tmc", "raw", "filtered"}:
        raise ConfigError(f"S2_ALERTS_V41_SCHEMA {name!r} is not an allowed schema name")
    return name


def _float_env(name: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(os.environ.get(name, default))
    except ValueError:
        return default
    return v if lo <= v <= hi else default


def alerts_v41_overlap_hours() -> float:
    """How far behind a rule's watermark a tick still looks, so a build swap that lands late cannot hide events."""
    return _float_env("S2_ALERTS_V41_OVERLAP_HOURS", 6.0, 0.0, 72.0)


def alerts_v41_max_event_age_hours() -> float:
    """Events older than this (by dateadded_ts) never alert, so a backfill or relabel of old articles stays silent."""
    return _float_env("S2_ALERTS_V41_MAX_EVENT_AGE_HOURS", 48.0, 1.0, 336.0)
