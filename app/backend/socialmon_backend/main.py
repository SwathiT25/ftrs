import asyncio
import threading
import logging
import os

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from socialmon_backend.routers.system import router as system_router
from socialmon_backend.routers.target_metadata import router as target_metadata_router
from socialmon_backend.routers.youtube import router as youtube_router
from socialmon_backend.routers.post_viewer import router as post_viewer_router
from socialmon_backend.routers.entity_tracking import router as entity_tracking_router
from socialmon_backend.routers.social_signal import router as social_signal_router
from socialmon_backend.routers.keywords import router as keyword_router
from socialmon_backend.routers.channels import router as channels_router
from socialmon_backend.routers.logs import router as logs_router
from socialmon_backend.routers.statistics import router as statistics_router
from socialmon_backend.utils import overview_cache

from socialmon_backend.routers.linkedin import router as linkedin_router
from socialmon_backend.routers import linkedin_logs
from socialmon_backend.routers import linkedin_statistics

# Instagram routers
from socialmon_backend.routers.instagram import router as instagram_router
from socialmon_backend.routers import instagram_logs
from socialmon_backend.routers import instagram_statistics

# Facebook routers
from socialmon_backend.routers.facebook import router as facebook_router
from socialmon_backend.routers import facebook_logs
from socialmon_backend.routers import facebook_statistics

from socialmon_backend.routers.snapchat import router as snapchat_router
from socialmon_backend.routers.whatsapp import router as whatsapp_router

# Twitter routers
from socialmon_backend.routers.twitter import router as twitter_router
from socialmon_backend.routers import twitter_logs
from socialmon_backend.routers import twitter_statistics

# Telegram router
from socialmon_backend.routers.telegram import router as telegram_router

# Translation router
from socialmon_backend.routers.translation import router as translation_router

# Reddit routers
from socialmon_backend.routers.reddit import router as reddit_router
from socialmon_backend.routers import reddit_logs
from socialmon_backend.routers import reddit_statistics

# Pinterest routers
from socialmon_backend.routers.pinterest import router as pinterest_router
from socialmon_backend.routers import pinterest_logs
from socialmon_backend.routers import pinterest_statistics

# Baidu Tieba routers
from socialmon_backend.routers import baidu_tieba, baidu_tieba_logs, baidu_tieba_statistics

# Baidu Video routers
from socialmon_backend.routers import baidu_video, baidu_video_logs, baidu_video_statistics

# Baidu Image routers
from socialmon_backend.routers import baidu_image, baidu_image_logs, baidu_image_statistics

# Mastodon routers
from socialmon_backend.routers.mastodon import router as mastodon_router
from socialmon_backend.routers import mastodon_logs, mastodon_statistics

# TikTok routers
from socialmon_backend.routers.tiktok import router as tiktok_router
from socialmon_backend.routers import tiktok_logs, tiktok_statistics

# Truth Social routers
from socialmon_backend.routers.truthsocial import router as truthsocial_router
from socialmon_backend.routers import truthsocial_logs, truthsocial_statistics

# Discord routers
from socialmon_backend.routers.discord import router as discord_router
from socialmon_backend.routers import discord_logs, discord_statistics

# ChirpWire routers
from socialmon_backend.routers.chirpwire import router as chirpwire_router
from socialmon_backend.routers import chirpwire_logs, chirpwire_statistics

# Weibo routers
from socialmon_backend.routers.weibo import router as weibo_router
from socialmon_backend.routers import weibo_logs, weibo_statistics

# Truecaller routers
from socialmon_backend.routers import truecaller, truecaller_logs, truecaller_statistics

# WeChat routers
from socialmon_backend.routers.wechat import router as wechat_router
from socialmon_backend.routers import wechat_logs, wechat_statistics

from socialmon_backend.routers.central_pipeline_logs import router as central_pipeline_logs_router

from socialmon_backend.routers.auth import router as auth_router
from socialmon_backend.routers.users import router as users_router
from socialmon_backend.routers.notifications import router as notifications_router
from socialmon_backend.routers.alert_emails import router as alert_emails_router
from socialmon_backend.broker import router as social_monitor_broker_router

from socialmon_backend.db_init import init_db
from socialmon_backend.dependencies import require_module_access
from socialmon_backend.services.pipeline_alert_service import check_and_send_pipeline_failure_alerts

logger = logging.getLogger(__name__)

ALERT_POLL_INTERVAL_SECONDS = int(os.getenv("ALERT_POLL_INTERVAL_SECONDS", "300"))

# Element / Rocket.Chat auth switches. Default ON: their routes create, edit, delete and toggle the monitored rooms and
# channels, and with the switch off anyone could do that without signing in. The embedded frontend sends the platform's
# bearer token on these calls (vendor/social-monitoring-frontend/src/services/element.ts and rocketChat.ts use the
# authenticated client in services/api.ts), so signed-in users are unaffected. Set ELEMENT_REQUIRE_AUTH=false /
# ROCKETCHAT_REQUIRE_AUTH=false only to debug without a token.
def _auth_switch(name: str) -> bool:
    return os.getenv(name, "true").strip().lower() != "false"


ELEMENT_REQUIRE_AUTH = _auth_switch("ELEMENT_REQUIRE_AUTH")
ELEMENT_DEPS = [Depends(require_module_access)] if ELEMENT_REQUIRE_AUTH else []

ROCKETCHAT_REQUIRE_AUTH = _auth_switch("ROCKETCHAT_REQUIRE_AUTH")
ROCKETCHAT_DEPS = [Depends(require_module_access)] if ROCKETCHAT_REQUIRE_AUTH else []


def _load_element(module_name: str):
    """Import an Element router. Any failure prints the full traceback in the
    uvicorn console instead of crashing the whole app at startup."""
    try:
        import importlib
        return importlib.import_module(module_name)
    except Exception:
        import traceback
        logger.error("ELEMENT ROUTER FAILED TO LOAD: %s", module_name)
        traceback.print_exc()
        return None


element = _load_element("socialmon_backend.routers.element")
element_logs = _load_element("socialmon_backend.routers.element_logs")
element_statistics = _load_element("socialmon_backend.routers.element_statistics")


def _load_rocketchat(module_name: str):
    """Import a Rocket.Chat router. Any failure prints the full traceback in
    the uvicorn console instead of crashing the whole app at startup."""
    try:
        import importlib
        return importlib.import_module(module_name)
    except Exception:
        import traceback
        logger.error("ROCKET.CHAT ROUTER FAILED TO LOAD: %s", module_name)
        traceback.print_exc()
        return None


rocketchat = _load_rocketchat("socialmon_backend.routers.rocketchat")
rocketchat_logs = _load_rocketchat("socialmon_backend.routers.rocketchat_logs")
rocketchat_statistics = _load_rocketchat("socialmon_backend.routers.rocketchat_statistics")


app = FastAPI(
    title="Social Media Monitoring API",
    version="1.0.0"
)


async def _pipeline_alert_poll_loop():
    """
    Runs for the lifetime of the app, independently of whether anyone has
    the dashboard open, so a pipeline failure gets emailed even if no one
    is watching the notification bell at the time.
    """

    while True:

        try:

            await asyncio.to_thread(check_and_send_pipeline_failure_alerts)

        except Exception:

            logger.exception("Pipeline failure alert poll failed")

        await asyncio.sleep(ALERT_POLL_INTERVAL_SECONDS)


@app.on_event("startup")
async def on_startup():
    """Create tables and start the pipeline-failure alert poller.

    Two changes from the standalone version, both because this app no longer owns
    the process. It runs as a child of ``unified_api``, whose lifespan nests every
    backend's startup:

      * ``init_db()`` failures are logged rather than raised. An unconfigured or
        unreachable monitoring database must not stop the social RAG and news
        backends from serving; ``/api/socialmon/*`` requests will fail on their
        own with a clear error.
      * The handler is ``async``. Starlette runs sync startup handlers in a
        threadpool, where ``asyncio.create_task`` has no running loop to attach
        to -- so the poller silently never started.
    """
    try:
        init_db()
    except Exception:
        logger.exception(
            "socialmon init_db() failed; /api/socialmon endpoints will error until "
            "DB_* in backend/.env points at a reachable database"
        )
        return

    asyncio.create_task(_pipeline_alert_poll_loop())
    # Fill every overview and default Statistics view in the background so the first visit is fast too.
    threading.Thread(target=overview_cache.warm_all, name="socialmon-overview-warm", daemon=True).start()


@app.exception_handler(Exception)
async def handle_unexpected_exception(request, exc) -> JSONResponse:
    """Return the platform's {error, detail} envelope instead of a bare
    "Internal Server Error" string.

    Standalone this app had no handler, so an unconfigured or unreachable
    monitoring database reached the browser as an opaque 500 with no body. The
    Social Monitoring page renders each platform's error text directly on its
    card, so the message being actionable is the difference between "something
    broke" and "set DB_* in backend/.env".
    """
    logger.exception("unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"error": "internal_server_error", "detail": str(exc) or exc.__class__.__name__},
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://localhost:5174",
        "http://10.10.180.68:5174"
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# -------------------------
# Existing Platform Routes
# -------------------------

app.include_router(system_router)
app.include_router(target_metadata_router, dependencies=[Depends(require_module_access)])
app.include_router(post_viewer_router, prefix="/api/post-viewer", dependencies=[Depends(require_module_access)])
app.include_router(post_viewer_router, prefix="/post-viewer", dependencies=[Depends(require_module_access)])
app.include_router(entity_tracking_router, prefix="/api/entity-tracking", dependencies=[Depends(require_module_access)])
app.include_router(entity_tracking_router, prefix="/entity-tracking", dependencies=[Depends(require_module_access)])
app.include_router(entity_tracking_router, prefix="/api/entities", dependencies=[Depends(require_module_access)])
app.include_router(social_signal_router, prefix="/api/social-analytics", dependencies=[Depends(require_module_access)])
app.include_router(social_signal_router, prefix="/social-analytics", dependencies=[Depends(require_module_access)])
app.include_router(social_signal_router, prefix="/api/signal", dependencies=[Depends(require_module_access)])

app.include_router(youtube_router)

app.include_router(keyword_router)

app.include_router(channels_router)

app.include_router(statistics_router, prefix="/api", dependencies=[Depends(require_module_access)])
app.include_router(statistics_router, dependencies=[Depends(require_module_access)])


app.include_router(
    logs_router,
    prefix="/api",
    tags=["Logs"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    linkedin_router,
    prefix="/api",
    tags=["LinkedIn"],
)


app.include_router(
    linkedin_logs.router,
    prefix="/api/platforms/linkedin",
    tags=["LinkedIn Logs"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    linkedin_statistics.router,
    prefix="/api",
    tags=["LinkedIn Statistics"],
    dependencies=[Depends(require_module_access)],
)
app.include_router(
    linkedin_statistics.router,
    tags=["LinkedIn Statistics"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    snapchat_router,
    prefix="/api",
    tags=["Snapchat"],
)


app.include_router(
    whatsapp_router,
    prefix="/api",
    tags=["WhatsApp"],
    dependencies=[Depends(require_module_access)],
)


# -------------------------
# Instagram Routes
# -------------------------

app.include_router(
    instagram_router,
    prefix="/api",
    tags=["Instagram"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    instagram_logs.router,
    prefix="/api/platforms/instagram",
    tags=["Instagram Logs"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    instagram_statistics.router,
    prefix="/api",
    tags=["Instagram Statistics"],
    dependencies=[Depends(require_module_access)],
)


# -------------------------
# Facebook Routes
# -------------------------

app.include_router(
    facebook_router,
    prefix="/api",
    tags=["Facebook"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    facebook_logs.router,
    prefix="/api/platforms/facebook",
    tags=["Facebook Logs"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    facebook_statistics.router,
    prefix="/api",
    tags=["Facebook Statistics"],
    dependencies=[Depends(require_module_access)],
)


# -------------------------
# Twitter Routes
# -------------------------

app.include_router(
    twitter_router,
    prefix="/api",
    tags=["Twitter"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    twitter_logs.router,
    prefix="/api/platforms/twitter",
    tags=["Twitter Logs"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    twitter_statistics.router,
    prefix="/api",
    tags=["Twitter Statistics"],
    dependencies=[Depends(require_module_access)],
)


# -------------------------
# Telegram Routes
# -------------------------

app.include_router(
    telegram_router,
    prefix="/api",
    tags=["Telegram"],
    dependencies=[Depends(require_module_access)],
)


# -------------------------
# Translation Routes
# -------------------------

app.include_router(
    # translation.router already declares its full path ("/api/translation"),
    # same as youtube_router — no extra prefix here, that would double it up.
    translation_router,
    dependencies=[Depends(require_module_access)],
)


# -------------------------
# Reddit Routes
# -------------------------

app.include_router(
    reddit_router,
    prefix="/api",
    tags=["Reddit"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    reddit_logs.router,
    prefix="/api/platforms/reddit",
    tags=["Reddit Logs"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    reddit_statistics.router,
    prefix="/api",
    tags=["Reddit Statistics"],
    dependencies=[Depends(require_module_access)],
)
app.include_router(
    reddit_statistics.router,
    tags=["Reddit Statistics"],
    dependencies=[Depends(require_module_access)],
)


# -------------------------
# Pinterest Routes
# -------------------------

app.include_router(
    pinterest_router,
    prefix="/api",
    tags=["Pinterest"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    pinterest_logs.router,
    prefix="/api/platforms/pinterest",
    tags=["Pinterest Logs"],
    dependencies=[Depends(require_module_access)],
)


app.include_router(
    # pinterest_statistics.router already declares its full path
    # ("/platforms/pinterest/statistics"); the frontend calls it under
    # "/api", so only "/api" belongs here — see the note above.
    pinterest_statistics.router,
    prefix="/api",
    tags=["Pinterest Statistics"],
    dependencies=[Depends(require_module_access)],
)


# -------------------------
# Baidu Tieba Routes
# -------------------------

app.include_router(
    baidu_tieba.router,
    prefix="/api",
    tags=["Baidu Tieba"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    baidu_tieba_logs.router,
    prefix="/api",
    tags=["Baidu Tieba Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    baidu_tieba_statistics.router,
    prefix="/api",
    tags=["Baidu Tieba Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# Baidu Video Routes
# -------------------------

app.include_router(
    baidu_video.router,
    prefix="/api",
    tags=["Baidu Video"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    baidu_video_logs.router,
    prefix="/api",
    tags=["Baidu Video Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    baidu_video_statistics.router,
    prefix="/api",
    tags=["Baidu Video Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# Baidu Image Routes
# -------------------------

app.include_router(
    baidu_image.router,
    prefix="/api",
    tags=["Baidu Image"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    baidu_image_logs.router,
    prefix="/api",
    tags=["Baidu Image Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    baidu_image_statistics.router,
    prefix="/api",
    tags=["Baidu Image Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# Mastodon Routes
# -------------------------

app.include_router(
    mastodon_router,
    prefix="/api",
    tags=["Mastodon"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    mastodon_logs.router,
    prefix="/api/platforms/mastodon",
    tags=["Mastodon Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    mastodon_statistics.router,
    prefix="/api",
    tags=["Mastodon Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# TikTok Routes
# -------------------------

app.include_router(
    tiktok_router,
    prefix="/api",
    tags=["TikTok"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    tiktok_logs.router,
    prefix="/api/platforms/tiktok",
    tags=["TikTok Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    tiktok_statistics.router,
    prefix="/api",
    tags=["TikTok Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# Truth Social Routes
# -------------------------

app.include_router(
    truthsocial_router,
    prefix="/api",
    tags=["Truth Social"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    truthsocial_logs.router,
    prefix="/api/platforms/truthsocial",
    tags=["Truth Social Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    truthsocial_statistics.router,
    prefix="/api",
    tags=["Truth Social Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# Discord Routes
# -------------------------
# discord_router, discord_logs.router and discord_statistics.router declare
# their own "/platforms/discord..." prefix, so only "/api" goes here.

app.include_router(
    discord_router,
    prefix="/api",
    tags=["Discord"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    discord_logs.router,
    prefix="/api",
    tags=["Discord Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    discord_statistics.router,
    prefix="/api",
    tags=["Discord Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# Element (Matrix) Routes
# -------------------------
# element.router and element_logs.router declare "/platforms/element" and
# element_statistics.router declares "/platforms/element/statistics"
# internally, so only "/api" goes here. Auth: see ELEMENT_REQUIRE_AUTH (top).

if element is not None:
    app.include_router(
        element.router,
        prefix="/api",
        tags=["Element"],
        dependencies=ELEMENT_DEPS,
    )

if element_logs is not None:
    app.include_router(
        element_logs.router,
        prefix="/api",
        tags=["Element Logs"],
        dependencies=ELEMENT_DEPS,
    )

if element_statistics is not None:
    app.include_router(
        element_statistics.router,
        prefix="/api",
        tags=["Element Statistics"],
        dependencies=ELEMENT_DEPS,
    )

# -------------------------
# Rocket.Chat Routes
# -------------------------
# rocketchat.router and rocketchat_logs.router declare "/platforms/rocket-chat"
# and rocketchat_statistics.router declares "/platforms/rocket-chat/statistics"
# internally, so only "/api" goes here. Auth: see ROCKETCHAT_REQUIRE_AUTH (top).

if rocketchat is not None:
    app.include_router(
        rocketchat.router,
        prefix="/api",
        tags=["Rocket.Chat"],
        dependencies=ROCKETCHAT_DEPS,
    )

if rocketchat_logs is not None:
    app.include_router(
        rocketchat_logs.router,
        prefix="/api",
        tags=["Rocket.Chat Logs"],
        dependencies=ROCKETCHAT_DEPS,
    )

if rocketchat_statistics is not None:
    app.include_router(
        rocketchat_statistics.router,
        prefix="/api",
        tags=["Rocket.Chat Statistics"],
        dependencies=ROCKETCHAT_DEPS,
    )

# -------------------------
# ChirpWire Routes
# -------------------------
# chirpwire_router and chirpwire_statistics.router declare their own prefix;
# chirpwire_logs.router has none, so it needs the full path.

app.include_router(
    chirpwire_router,
    prefix="/api",
    tags=["ChirpWire"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    chirpwire_logs.router,
    prefix="/api/platforms/chirpwire",
    tags=["ChirpWire Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    chirpwire_statistics.router,
    prefix="/api",
    tags=["ChirpWire Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# Weibo Routes
# -------------------------
# Same layout as ChirpWire: weibo_logs.router has no internal prefix.

app.include_router(
    weibo_router,
    prefix="/api",
    tags=["Weibo"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    weibo_logs.router,
    prefix="/api/platforms/weibo",
    tags=["Weibo Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    weibo_statistics.router,
    prefix="/api",
    tags=["Weibo Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# Truecaller Routes
# -------------------------
app.include_router(
    truecaller.router,
    prefix="/api",
    tags=["Truecaller"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    truecaller_logs.router,
    prefix="/api",
    tags=["Truecaller Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    truecaller_statistics.router,
    prefix="/api",
    tags=["Truecaller Statistics"],
    dependencies=[Depends(require_module_access)],
)

# -------------------------
# WeChat Routes
# -------------------------
app.include_router(
    wechat_router,
    prefix="/api",
    tags=["WeChat"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    wechat_logs.router,
    prefix="/api/platforms/wechat",
    tags=["WeChat Logs"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(
    wechat_statistics.router,
    prefix="/api",
    tags=["WeChat Statistics"],
    dependencies=[Depends(require_module_access)],
)

app.include_router(central_pipeline_logs_router)

app.include_router(auth_router)

app.include_router(users_router)

app.include_router(notifications_router)

app.include_router(alert_emails_router)
app.include_router(social_monitor_broker_router)


# -------------------------
# Root / Health
# -------------------------

@app.get("/")
def root():
    return {
        "message": "Social Media Monitoring API is running"
    }


@app.get("/health")
def health():
    return {
        "status": "healthy"
    }
