"""Unified media backend API entry point.

Composes the social FastAPI app, the deployed News Media Endpoint, the folded-in
prototypes (summarizer, S2 grid, social media monitoring), feedback, ADS-B, and
the separate unified News/Social chat child into one ASGI entry point.

Architecture
~~~~~~~~~~~~

A **lifespan-only** FastAPI app handles ``scope["type"] == "lifespan"``.
Every HTTP and WebSocket scope is forwarded **unchanged** (same dict object)
to the original child app whose ownership boundary the path falls into.

  * No parent HTTP FastAPI router — only the lifespan helper.
  * No ``app.mount()`` — scopes pass directly.
  * No re-registration, duplication, or middleware wrapping of child routes.
  * No mutation of the original child apps.

Child apps are loaded at import time from the deployed ``/app/backend``
tree (see Dockerfile).  No hardcoded paths outside the image are used.

Ownership (deterministic — first match wins):

  Social
    /api/query                  POST
    /health                     GET
    /docs/oauth2-redirect       GET
    /api/social/sessions/<rest> GET/DELETE (social's own session store -
                                 distinct prefix from News's /api/sessions
                                 below; same path shape, different backend,
                                 2026-07-31)
    unknown paths                (default owner)

  News (exact-or-slash-boundary prefix)
    /api/chat             POST
    /api/news/<rest>      GET (e.g. /api/news/recent)
    /api/country/<rest>   POST (e.g. /api/country/coordinates)
    /api/sessions/<rest>  GET/DELETE
    /api/auth/<rest>      POST/GET (login, me, change-password)
    /api/users/<rest>     GET/POST/PATCH/DELETE (admin-only user management)

  Summarizer (summarizer_backend/) - Report Generator + Daily Digest
    /api/summarizer/<rest>  GET/POST/PUT/DELETE

  Social Summarizer (social_summarizer_backend/) - ported "Social Media Insights" app:
  Report Generator + Daily Digest + Alert Sessions over scraped social media posts
  (shaktidb_social) instead of GDELT news. Reached from the News Summarizer's own page
  (/summarizer) via a News Media / Social Media switch in the frontend.
    /api/social-summarizer/<rest>  GET/POST/PUT/DELETE

  S2 grid (s2grid_backend/) - GDELT S2-cell severity map
    /api/s2/<rest>          GET/POST

  Feedback (feedback_backend/)
    /api/feedback           POST (any account) / GET (admin only)

  Unified chat (unified_chat/)
    /api/unified-chat/<rest> all methods; separate owner-scoped history store

  Social media monitoring (socialmon_backend/) - PREFIX-STRIPPED, see below
    /api/socialmon/<rest>   all methods

  News monitoring (newsmon_backend/) - PREFIX-STRIPPED, see below
    /api/newsmon/<rest>     all methods (reads: any signed-in user; writes: admin)

  ADS-B flight tracking (adsb_backend/) - PREFIX-STRIPPED, see below
    /api/adsb/<rest>        all methods

Prefix stripping (socialmon 2026-08-11, adsb 2026-08-31): these two children
have their paths rewritten rather than forwarded unchanged. Each declares bare
/api/auth and /api/users prefixes of its own, which collide head-on with the
platform auth surface above. Mounting them under /api/socialmon and /api/adsb
and stripping that prefix from scope["path"] keeps everything intact without
editing the children's routes: /api/socialmon/api/platforms/reddit/overview
arrives at that child as /api/platforms/reddit/overview. Note the doubled /api
- the children's own routes already carry one, and re-writing 137 (socialmon)
or 76 (adsb) of them to drop it would be a bigger, more error-prone change
than living with the shape. For adsb it would also mean rewriting every call
site in the ported frontend and permanently diverging from the upstream
project the code is still tracked against.

Authentication (2026-08-11): accounts live in the ``app_users`` table in the
news database and are shared by both children - see ``backend/auth/``. The
HTTP surface (/api/auth, /api/users) is owned by News, but the bearer-token
dependency guards routes on *both* apps: Social's /api/query and
/api/social/sessions/<rest>, and News's /api/chat and /api/sessions/<rest>,
all require any valid token; /api/users additionally requires role=admin.
/health, /docs, /openapi.json and /redoc stay unauthenticated - the compose
healthcheck depends on /health, and the docs paths are synthesised here.

  Merged docs (neither child, synthesised here)
    /docs                 GET  Swagger UI over the merged schema
    /openapi.json         GET  every child's paths/components merged
    /redoc                GET  ReDoc over the merged schema

Docs policy: /docs, /openapi.json, /redoc show EVERY child's routes in one
page (2026-07-31 for social + news, extended through later child integrations).
Built by merging each child's own `.openapi()` output; on a component-schema
name collision with a different definition, the later copy is renamed with the
child's prefix (`News<Name>`, `Summarizer<Name>`, ...) and its $ref pointers
rewritten accordingly (identical same-name schemas — e.g. FastAPI's standard
ValidationError/HTTPValidationError — are deduped, not renamed).
Computed once, lazily, on first request to any of the three paths.

Run
---
    uvicorn unified_api:app --host 0.0.0.0 --port 8300

Offline inspection
------------------
    python -c "from unified_api import app; print(type(app))"
"""

import contextlib
import copy
import json
import logging
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

logger = logging.getLogger("unified_api")

# ============================================================================
# Ensure the parent directory of our backend packages is on sys.path.
# ============================================================================

# When running via ``uvicorn unified_api:app``, the working directory is
# /app (the Dockerfile WORKDIR).  The backend tree is /app/backend.
_backend_dir = Path(__file__).resolve().parent
if str(_backend_dir) not in sys.path:
    sys.path.insert(0, str(_backend_dir))

from dotenv import load_dotenv  # noqa: E402
load_dotenv(_backend_dir / ".env", override=True)

# Fill legacy env names from their primaries (env_aliases.py) before any child
# backend reads its own spelling of the same setting.
import env_aliases  # noqa: E402
env_aliases.apply()

# ============================================================================
# Load the News backend — deployed at /app/backend/news_backend/.
# ============================================================================

from news_backend.main import app as _news_app  # noqa: E402

# ============================================================================
# Load the social app — deployed at /app/backend/social_media_service/.
#
# Ported 2026-09-28 off the legacy /app/backend/app/ tree (client-side FAISS,
# no session ownership, wide-open CORS) onto a layered
# api/application/domain/infrastructure/pipeline module backed by the shared
# OpenSearch cluster. Loaded like every other child below — the old
# importlib.util dance existed only because app/api.py sat inside a package
# that also had to run standalone; social_media_service/api.py has no such
# constraint, so a normal import is enough. The legacy app/ tree is left in
# place, untouched, as a rollback path until this cutover is confirmed good.
# ============================================================================

from social_media_service.api import app as _social_app  # noqa: E402

# ============================================================================
# Load the folded-in backends. Each is a plain package under /app/backend,
# so a normal import is enough — only the social app needs the importlib
# dance above, because api.py is a module inside a package that also has to
# be runnable on its own.
#
# Every one of these imports must stay side-effect-free with respect to
# configuration: unified_api is imported by the offline test suite with no
# .env at all, so a child that validates credentials at import time would
# break the whole process. The three folded-in backends were adjusted for
# this — see socialmon_backend/database.py and s2grid_backend/config.py.
# ============================================================================

from adsb_backend.main_v3 import app as _adsb_app  # noqa: E402
from feedback_backend.main import app as _feedback_app  # noqa: E402
from validation_backend.main import app as _validation_app  # noqa: E402
from report_alerts_backend.main import app as _report_alerts_app  # noqa: E402
from s2grid_backend.main import app as _s2_app  # noqa: E402
from evg_backend.main import app as _evg_app  # noqa: E402  (EVG: incremental event intelligence, read-only over its own schema)
from socialmon_backend.main import app as _socialmon_app  # noqa: E402
from newsmon_backend.main import app as _newsmon_app  # noqa: E402  (News Monitoring: pipeline health for SATP / GDELT / Trusted Source)
from summarizer_backend.main import app as _summarizer_app  # noqa: E402
from social_summarizer_backend.main import app as _social_summarizer_app  # noqa: E402
from unified_chat.router import app as _unified_chat_app  # noqa: E402
from translator_backend.main import app as _translator_app  # noqa: E402

# ============================================================================
# Lifespan — merged startup/shutdown of both children, entered once.
# ============================================================================


@contextlib.asynccontextmanager
async def _merged_lifespan(_app: Any) -> Any:
    """Enter every child lifespan context once.

    FastAPI's lifespan ``__call__`` owns the receive/send protocol
    (startup message → startup.complete → shutdown → shutdown.complete).
    We only need to nest the child router contexts so that each child's
    startup/shutdown handlers fire exactly once in the correct order.

    ``AsyncExitStack`` rather than nested ``async with`` blocks: there are eight
    children now, and the stack unwinds them in reverse order on shutdown for
    free. Social and news stay first so their startup ordering is unchanged.

    A child whose startup raises takes the process down with it, which is
    correct — but note that the four backends entered here are all written to
    log-and-continue on a missing database rather than raise, so an
    unconfigured S2 or monitoring database degrades those pages instead of
    stopping the platform from booting.
    """
    children = (
        ("social", _social_app),
        ("news", _news_app),
        ("summarizer", _summarizer_app),
        ("social-summarizer", _social_summarizer_app),
        ("s2grid", _s2_app),
        ("socialmon", _socialmon_app),
        ("newsmon", _newsmon_app),
        ("feedback", _feedback_app),
        ("validation", _validation_app),
        ("report-alerts", _report_alerts_app),
        ("adsb", _adsb_app),
        ("unified-chat", _unified_chat_app),
        ("translator", _translator_app),
    )
    async with contextlib.AsyncExitStack() as stack:
        for name, child in children:
            await stack.enter_async_context(child.router.lifespan_context(child))
            logger.debug("child lifespan entered: %s", name)
        logger.info(
            "unified app started (%s)", ", ".join(name for name, _ in children)
        )
        yield
        logger.info("unified app shutting down")


# ============================================================================
# Path-dispatch helpers (no mutation of children).
# ============================================================================

# Social exact-match paths. /docs, /openapi.json, /redoc are handled
# separately below (merged schema), not forwarded to either child.
_SOCIAL_EXACT = frozenset(
    (
        "/health",
        "/api/query",
        "/docs/oauth2-redirect",
    )
)

# Paths served by the merged-docs synthesiser, not by either child app.
_MERGED_DOCS_PATHS = frozenset(("/docs", "/openapi.json", "/redoc"))

# Social prefixes (checked before the News prefixes below — no actual overlap
# today, but /api/social/... is deliberately distinct from News's own
# /api/sessions/... so the two never collide on the same path shape).
_SOCIAL_PREFIXES = (
    "/api/social/sessions",
)

# News prefixes ordered so more-specific ones can be checked first.
_NEWS_PREFIXES = (
    "/api/chat",
    "/api/news",
    "/api/country",
    "/api/sessions",
    # Login/RBAC. Both apps share one user store and one token format, but the
    # HTTP surface for it lives on News. Omitting either of these would send
    # the request to Social via the default branch below and 404 it.
    "/api/auth",
    "/api/users",
    "/api/user",
    "/api/admin",
)

_UNIFIED_CHAT_PREFIXES = ("/api/unified-chat",)

# Folded-in backends, each owning one prefix. Checked after the social and news
# prefixes above so nothing here can shadow an established route; there is no
# actual overlap, because each of these prefixes was chosen specifically to
# avoid one (see summarizer_backend/routers/summarizer.py on why the summarizer
# is not on /api/news, and s2grid_backend/main.py on why S2 is not on /api/news
# or /api/events).
_SUMMARIZER_PREFIXES = ("/api/summarizer",)
# Social Summarizer (social_summarizer_backend/) -- ported "Social Media Insights" app, the
# same Report Generator / Daily Digest / Alert Sessions shape as the summarizer above but over
# scraped social media posts (shaktidb_social) instead of GDELT news. A brand new top-level
# prefix, not nested under /api/summarizer -- that prefix is already routed wholesale to the
# News summarizer above.
_SOCIAL_SUMMARIZER_PREFIXES = ("/api/social-summarizer",)
_S2_PREFIXES = ("/api/s2",)
_EVG_PREFIXES = ("/api/evg",)
_FEEDBACK_PREFIXES = ("/api/feedback",)
_VALIDATION_PREFIXES = ("/api/validation",)
_REPORT_ALERTS_PREFIXES = ("/api/report-alerts",)
_TRANSLATOR_PREFIXES = ("/api/translator",)

# The two children that get their paths rewritten instead of forwarded
# verbatim. See the module docstring: their routers carry bare /api/auth and
# /api/users prefixes that would collide with the platform's own.
_SOCIALMON_PREFIX = "/api/socialmon"
# News Monitoring: its routes are /api/... too (e.g. /api/dashboard), so it is stripped like socialmon: /api/newsmon/api/dashboard.
_NEWSMON_PREFIX = "/api/newsmon"
_SOCIAL_MONITOR_BROKER_PREFIX = "/api/social-monitor"

# ADS-B collides even harder than socialmon: /api/auth, /api/chat, /api/chats,
# /api/user, /api/admin, /api/statistics and /api/health are all owned by News
# or Social already. Stripping keeps its 76 routes byte-identical to the
# upstream project they are still tracked against.
_ADSB_PREFIX = "/api/adsb"


def _starts_with_boundary(path: str, prefix: str) -> bool:
    """Return True when *path* equals *prefix* exactly or starts with
    ``prefix + '/'`` — prevents /api/news matching /api/newspaper."""
    if path == prefix:
        return True
    return path.startswith(prefix + "/")


def _pick_child(path: str) -> Any:
    """Return the child app that owns *path*.

    Rules (first match):
      1. Exact social path  →  social
      2. Social prefix (boundary)  →  social
      3. Unified-chat prefix (boundary)  →  unified chat
      4. News prefix (boundary)  →  news
      5. Summarizer / S2 / feedback / validation / translator prefix (boundary)  →  that child
      6. Everything else  →  social (deterministic default)

    socialmon and adsb are not resolved here — they are dispatched separately
    in ``_unified_asgi`` because they need their prefixes stripped from the
    path.
    """
    if path in _SOCIAL_EXACT:
        return _social_app
    for prefix in _UNIFIED_CHAT_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _unified_chat_app
    for prefix in _SOCIAL_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _social_app
    for prefix in _NEWS_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _news_app
    for prefix in _SUMMARIZER_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _summarizer_app
    for prefix in _SOCIAL_SUMMARIZER_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _social_summarizer_app
    for prefix in _S2_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _s2_app
    for prefix in _EVG_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _evg_app
    for prefix in _FEEDBACK_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _feedback_app
    for prefix in _VALIDATION_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _validation_app
    for prefix in _REPORT_ALERTS_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _report_alerts_app
    for prefix in _TRANSLATOR_PREFIXES:
        if _starts_with_boundary(path, prefix):
            return _translator_app
    return _social_app  # deterministic unknown


# ============================================================================
# Merged OpenAPI schema — every child, computed once and cached.
# ============================================================================


def _merge_one(merged: dict, incoming: dict, label: str) -> dict:
    """Fold one child's OpenAPI dict into the accumulator.

    Paths are unioned (no collisions expected — ownership is disjoint by
    construction, see ``_pick_child``). Component schemas are unioned too;
    a same-named schema with an identical definition in both (e.g. FastAPI's
    standard ``ValidationError``/``HTTPValidationError``) is deduped. A
    same-named schema with a *different* definition is kept under both
    names by renaming the incoming copy to ``<Label><Name>`` and rewriting
    every ``$ref`` pointer to it throughout the incoming schema (paths +
    components) before merging, so cross-references stay internally
    consistent.
    """
    merged.setdefault("paths", {})
    merged.setdefault("components", {}).setdefault("schemas", {})
    base_schemas = merged["components"]["schemas"]

    child = copy.deepcopy(incoming)
    child_schemas = child.get("components", {}).get("schemas", {})

    rename_map = {
        name: f"{label}{name}"
        for name, schema_def in child_schemas.items()
        if name in base_schemas and base_schemas[name] != schema_def
    }

    if rename_map:
        child_text = json.dumps(child)
        for old_name, new_name in rename_map.items():
            child_text = child_text.replace(
                f'"#/components/schemas/{old_name}"',
                f'"#/components/schemas/{new_name}"',
            )
        child = json.loads(child_text)
        child_schemas = child.get("components", {}).get("schemas", {})
        for old_name, new_name in rename_map.items():
            if old_name in child_schemas:
                child_schemas[new_name] = child_schemas.pop(old_name)

    base_schemas.update(child_schemas)
    merged["paths"].update(child.get("paths", {}))

    for section, value in child.get("components", {}).items():
        if section == "schemas":
            continue
        merged["components"].setdefault(section, {}).update(value)

    return merged


def _merge_openapi_schemas(*labelled_schemas: tuple[str, dict]) -> dict:
    """Combine every child's OpenAPI dict into one.

    The first entry seeds the accumulator (social, historically), and each
    later one folds in with its label used as the collision-rename prefix.
    """
    if not labelled_schemas:
        raise ValueError("at least one schema is required")

    (_first_label, first_schema), *rest = labelled_schemas
    merged = copy.deepcopy(first_schema)
    merged["info"] = {
        **merged.get("info", {}),
        "title": "fortress unified API (social, news, summarizer, s2 grid, socialmon, feedback)",
    }
    merged.setdefault("paths", {})
    merged.setdefault("components", {}).setdefault("schemas", {})

    for label, schema in rest:
        merged = _merge_one(merged, schema, label)
    return merged


_merged_openapi_schema: dict | None = None


def _socialmon_schema() -> dict:
    """socialmon's schema with every path re-prefixed to the outside view.

    This child is reached through a prefix strip, so its own ``.openapi()``
    documents ``/api/platforms/...`` while callers must actually request
    ``/api/socialmon/api/platforms/...``. Publishing the child's raw paths
    would document routes that 404 — and would collide with the platform's
    real ``/api/auth`` and ``/api/users`` entries in the merged page.
    """
    schema = copy.deepcopy(_socialmon_app.openapi())  # type: ignore[union-attr]
    schema["paths"] = {
        f"{_SOCIALMON_PREFIX}{path}": item
        for path, item in schema.get("paths", {}).items()
    }
    return schema


def _newsmon_schema() -> dict:
    """newsmon's schema with every path re-prefixed to the outside view (same reasoning as ``_socialmon_schema``)."""
    schema = copy.deepcopy(_newsmon_app.openapi())  # type: ignore[union-attr]
    schema["paths"] = {
        f"{_NEWSMON_PREFIX}{path}": item
        for path, item in schema.get("paths", {}).items()
    }
    return schema


def _adsb_schema() -> dict:
    """adsb's schema with every path re-prefixed to the outside view.

    Same reasoning as ``_socialmon_schema`` above, and the collision it avoids
    is larger: this child's raw paths include ``/api/auth/login``,
    ``/api/chat`` and ``/api/statistics``, every one of which the platform also
    publishes for a different backend.
    """
    schema = copy.deepcopy(_adsb_app.openapi())  # type: ignore[union-attr]
    schema["paths"] = {
        f"{_ADSB_PREFIX}{path}": item
        for path, item in schema.get("paths", {}).items()
    }
    return schema


def _get_merged_openapi_schema() -> dict:
    global _merged_openapi_schema
    if _merged_openapi_schema is None:
        _merged_openapi_schema = _merge_openapi_schemas(
            ("Social", _social_app.openapi()),  # type: ignore[union-attr]
            ("News", _news_app.openapi()),  # type: ignore[union-attr]
            ("Summarizer", _summarizer_app.openapi()),  # type: ignore[union-attr]
            ("SocialSummarizer", _social_summarizer_app.openapi()),  # type: ignore[union-attr]
            ("S2", _s2_app.openapi()),  # type: ignore[union-attr]
            ("Evg", _evg_app.openapi()),  # type: ignore[union-attr]
            ("Socialmon", _socialmon_schema()),
            ("Newsmon", _newsmon_schema()),
            ("Feedback", _feedback_app.openapi()),  # type: ignore[union-attr]
            ("Validation", _validation_app.openapi()),  # type: ignore[union-attr]
            ("ReportAlerts", _report_alerts_app.openapi()),  # type: ignore[union-attr]
            ("Adsb", _adsb_schema()),
            ("UnifiedChat", _unified_chat_app.openapi()),  # type: ignore[union-attr]
            ("Translator", _translator_app.openapi()),  # type: ignore[union-attr]
        )
    return _merged_openapi_schema


# ============================================================================
# Lifespan-only FastAPI app.
# ============================================================================

_lifespan_app = FastAPI(  # lifespan-only — no HTTP routes
    lifespan=_merged_lifespan,  # type: ignore[arg-type]
)

# ============================================================================
# Plain ASGI callable exported as *app*.
# ============================================================================


def _strip_prefix(scope: Scope, path: str, prefix: str) -> Scope:
    """A copy of *scope* with *prefix* removed from the path.

    Used for the two children whose scopes are not forwarded byte-for-byte,
    socialmon and adsb. A shallow copy is taken rather than mutating in place
    so the original dict — which the server owns and may reuse — is left
    alone, matching this module's "no mutation of children, no mutation of
    scopes" rule everywhere else.

    ``raw_path`` is rewritten alongside ``path`` because Starlette prefers it
    when present; leaving it stale would route the child by the un-stripped
    path. ``root_path`` records the removed prefix, which is what makes the
    child generate correct absolute URLs for redirects.
    """
    stripped = path[len(prefix):] or "/"
    child_scope = dict(scope)
    child_scope["path"] = stripped
    child_scope["root_path"] = scope.get("root_path", "") + prefix
    if scope.get("raw_path") is not None:
        child_scope["raw_path"] = stripped.encode("utf-8")
    return child_scope


_ADSB_BARE_PREFIXES = (
    "/api/airports",
    "/api/flights",
    "/api/border",
    "/api/border-events",
    "/api/anomalies",
    "/api/vip",
    "/api/pol",
    "/api/predictions",
    "/api/alert-settings",
    "/api/alert-recipients",
    "/api/alert-history",
    "/api/notifications",
    "/api/rules",
    "/api/geofences",
    "/api/watchlist",
    "/api/statistics",
    "/api/aircraft",
    "/api/docs",
)

async def _unified_asgi(scope: Scope, receive: Receive, send: Send) -> None:
    """Lifespan → lifespan-only app; HTTP/WebSocket → direct child dispatch
    (docs paths synthesised here, not forwarded to any child)."""
    if scope["type"] == "lifespan":
        await _lifespan_app(scope, receive, send)
        return
    path = scope.get("path", "/")
    if path in _MERGED_DOCS_PATHS:
        if path == "/openapi.json":
            response = JSONResponse(_get_merged_openapi_schema())
        elif path == "/docs":
            response = get_swagger_ui_html(
                openapi_url="/openapi.json",
                title="fortress unified — Swagger UI",
            )
        else:  # /redoc
            response = get_redoc_html(
                openapi_url="/openapi.json",
                title="fortress unified — ReDoc",
            )
        await response(scope, receive, send)
        return
    if _starts_with_boundary(path, _SOCIALMON_PREFIX):
        await _socialmon_app(_strip_prefix(scope, path, _SOCIALMON_PREFIX), receive, send)
        return
    if _starts_with_boundary(path, _NEWSMON_PREFIX):
        await _newsmon_app(_strip_prefix(scope, path, _NEWSMON_PREFIX), receive, send)
        return
    if _starts_with_boundary(path, _SOCIAL_MONITOR_BROKER_PREFIX) or _starts_with_boundary(path, "/api/entity-tracking") or _starts_with_boundary(path, "/api/post-viewer") or _starts_with_boundary(path, "/entity-tracking") or _starts_with_boundary(path, "/post-viewer") or _starts_with_boundary(path, "/api/social-analytics") or _starts_with_boundary(path, "/social-analytics") or _starts_with_boundary(path, "/api/signal"):
        await _socialmon_app(scope, receive, send)
        return
    if _starts_with_boundary(path, _ADSB_PREFIX):
        # Strip the same prefix that was matched: stripping only "/adsb" from "/api/adsb/..."
        # left "adsb/api/..." and every ADS-B route returned 404 behind this nginx.
        await _adsb_app(_strip_prefix(scope, path, _ADSB_PREFIX), receive, send)
        return
    for prefix in _ADSB_BARE_PREFIXES:
        if _starts_with_boundary(path, prefix):
            await _adsb_app(scope, receive, send)
            return
    child = _pick_child(path)
    await child(scope, receive, send)


# Public entry point — uvicorn-compatible.
app = _unified_asgi  # noqa: A005
