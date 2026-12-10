"""Gunicorn config for the Docker backend container (see ../../Dockerfile and
docker/entrypoint.sh). Not used by the plain `geoint-server` console script or a
local `uvicorn --reload` run -- those stay on bare uvicorn (see app/main.py's
`run()`), which is what you want for reload-on-edit development.

Single uvicorn worker: this is a process-management/logging upgrade, not a
concurrency change -- the sidecar has no code today that was audited for
multi-worker safety (module-level caches, background threads in app/ml.py's
child-server management, etc.), so `workers` stays at 1.
"""

import os

LOG_DIR = os.environ.get("LOG_DIR", "/app/logs/backend")
CHATBOT_LOG_DIR = os.environ.get("CHATBOT_LOG_DIR", "").strip()
# One flat folder per service: backend/{error,security,chatbot,change-detection}.log. LOG_FILE names this process's main log (the
# change-detection server runs in the same container and sets LOG_FILE=change-detection.log), CHATBOT_LOG_FILE names the chatbot's.
LOG_FILE = os.environ.get("LOG_FILE", "error.log").strip() or "error.log"
CHATBOT_LOG_FILE = os.environ.get("CHATBOT_LOG_FILE", "chatbot.log").strip() or "chatbot.log"
CHATBOT_LOG_LEVEL = os.environ.get("CHATBOT_LOG_LEVEL", "warning").upper()

bind = f"0.0.0.0:{os.environ.get('PORT', '8765')}"
worker_class = "uvicorn.workers.UvicornWorker"
workers = 1
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "600"))
graceful_timeout = 30
keepalive = 5
# The backend is container-private and has no operator-facing Gunicorn control
# channel. Disable the default Unix socket: a CIFS-mapped runtime user may not
# write the auto-selected `/.gunicorn` path.
control_socket_disable = True

# Request access logging is intentionally disabled. Nginx and Gunicorn would
# otherwise write one line for every browser asset/API poll/button click, which
# creates noisy, low-value files. Application milestones and failures continue
# through the normal error log below.
accesslog = None
errorlog = os.path.join(LOG_DIR, LOG_FILE)
chatbot_errorlog = (
    os.path.join(CHATBOT_LOG_DIR, CHATBOT_LOG_FILE) if CHATBOT_LOG_DIR else None
)
loglevel = os.environ.get("LOG_LEVEL", "warning").lower()
# Send the app's own stdout/stderr (print()s in conversion.py/raster.py/
# whitebox.py, and any logging module without its own handler) into errorlog
# too, so nothing prints only to a terminal nobody's watching.
capture_output = True

proc_name = "geoint-satellite-service"

# GIAS's gunicorn/nginx log files grow unbounded on disk (its bind-mounted
# frontend access.log was already ~112MB) -- Docker's json-file driver only caps
# *stdout*, never these files. Route gunicorn's own loggers through
# RotatingFileHandler instead of its default plain FileHandler so error.log
# self-rotates with no extra cron/logrotate process needed backend-side
# The frontend persists its own Nginx access/error logs under data/logs/frontend.
#
# gunicorn merges this on top of its own defaults with a *shallow* dict.update
# (gunicorn/glogging.py: `config = CONFIG_DEFAULTS.copy(); config.update(cfg.logconfig_dict)`),
# so any top-level key given here (e.g. "handlers") replaces gunicorn's default
# wholesale rather than merging into it. gunicorn's default "root" section
# points at a "console" handler; if this dict's "handlers" doesn't redefine
# "console" too, `logging.config.dictConfig` fails configuring root with
# "Unable to configure root logger" and the arbiter halts on boot (this is not
# hypothetical -- it took the container down in a restart loop the first time
# this file omitted "console"/"root"). So every key gunicorn's own defaults
# would otherwise supply is redefined explicitly below, self-contained.
logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "security": {"format": "%(asctime)s %(message)s", "datefmt": "%Y-%m-%dT%H:%M:%S%z"},
        "generic": {
            "format": "%(asctime)s [%(process)d] %(levelname)s %(message)s",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        },
    },
    "handlers": {
        # error_file is the only handler root/gunicorn.error use (see below) --
        # deliberately NOT also a StreamHandler to stderr. capture_output=True
        # above already os.dup2()s the real fd 1/2 onto errorlog at the OS
        # level (gunicorn/glogging.py Logger.setup()), so anything written to
        # sys.stderr -- including a StreamHandler -- lands in this same file a
        # second time. Wiring both up was tried first and produced every line
        # duplicated in error.log; console/error_console are kept defined
        # (unused by default) only so a future need to see live output via
        # `docker logs` has a handler ready to attach.
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "generic",
            "stream": "ext://sys.stdout",
        },
        "error_console": {
            "class": "logging.StreamHandler",
            "formatter": "generic",
            "stream": "ext://sys.stderr",
        },
        "error_file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": errorlog,
            "maxBytes": 10_000_000,
            "backupCount": 1,                    # error.log + error.log.1 at most (20 MB)
            "formatter": "generic",
            "filters": ["dedupe"],
        },
        # Login/security events only (sign-ins, failures, lock-outs, password and role changes, access denials, admin
        # actions). Everything else — page views, clicks, API calls — is deliberately NOT logged.
        "security_file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": os.path.join(LOG_DIR, "security.log"),
            "delay": True,                       # create the file only when the first event is written
            "maxBytes": 10_000_000,
            "backupCount": 10,
            "formatter": "security",
        },
    },
    "filters": {"dedupe": {"()": "geoint.platform.log_filters.RepeatFilter"}},
    # The app's own `logging.getLogger(__name__)` calls (vector.py, raster.py,
    # etc. -- see app/main.py's basicConfig) have no handler of their own and
    # propagate here by default, so root needs the file handler too, not just
    # gunicorn's own error/access loggers below.
    "root": {"level": loglevel.upper(), "handlers": ["error_file"]},
    "loggers": {
        "gunicorn.error": {
            "handlers": ["error_file"],
            "level": loglevel.upper(),
            "propagate": False,
        },
        "geoint.security": {"handlers": ["security_file"], "level": "INFO", "propagate": False},
        "uvicorn": {"handlers": ["error_file"], "level": loglevel.upper(), "propagate": False},
        "uvicorn.error": {"handlers": ["error_file"], "level": loglevel.upper(), "propagate": False},
        "uvicorn.access": {"handlers": [], "level": "CRITICAL", "propagate": False},
        "gunicorn.access": {"handlers": [], "level": "CRITICAL", "propagate": False},
    },
}


# Chatbot/RAG diagnostics get their own actionable file. The default WARNING
# level intentionally excludes successful query milestones and Yukta's verbose
# INFO trace; operators can opt into INFO with CHATBOT_LOG_LEVEL when debugging.
# `propagate=False` is important: a failed LLM request must appear once in the
# chatbot log, not once again in the general backend log.
if chatbot_errorlog:
    logconfig_dict["handlers"]["chatbot_file"] = {
        "class": "logging.handlers.RotatingFileHandler",
        "filename": chatbot_errorlog,
        "delay": True,                           # the file appears only when the chatbot first logs something
        "maxBytes": 10_000_000,
        "backupCount": 1,
        "formatter": "generic",
    }
    for logger_name in (
        "yukta",
        "analytics_rag",
        "geoint.modules.assistant",
        "geoint.chatbot",
    ):
        logconfig_dict["loggers"][logger_name] = {
            "handlers": ["chatbot_file"],
            "level": CHATBOT_LOG_LEVEL,
            "propagate": False,
        }


def on_starting(server):
    server.log.info(
        "GeoInt backend starting -- workers=%d timeout=%ds", workers, timeout
    )
