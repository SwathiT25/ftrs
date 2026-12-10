"""LOCAL TESTING ONLY. Stands in for the platform backend so the Fotress frontend can be used without starting the whole unified app
(whose startup runs every child's lifespan: schema creation in other databases, alert tickers, mail schedulers, ADS-B ingestors).

* /api/auth/*   : accepts ANY login and returns a fake admin account. No database, no real token.
* /api/evg/*    : the real EVG read-only routes (evg_backend), unauthenticated (EVG_DEV_NOAUTH=1 is forced here).

    cd /home/sherya/Sharan/Fotress_SNSF_extracted/Fotress_SNSF/backend
    PYTHONPATH=. .venv/bin/uvicorn dev_server:app --app-dir /home/sherya/Sharan/Complete_pipeline_test/dev --port 8300
"""
import os
import sys

os.environ["EVG_DEV_NOAUTH"] = "1"
sys.path.insert(0, "/home/sherya/Sharan/Fotress_SNSF_extracted/Fotress_SNSF/backend")

import logging

from fastapi import FastAPI

from evg_backend.main import router as evg_router

logging.getLogger("uvicorn.error").warning("DEV STUB: any login is accepted and /api/evg is unauthenticated. Never expose this port.")

USER = {"id": 0, "username": "dev", "email": "dev@localhost", "full_name": "Local test (stub)", "phone": "", "role": "admin", "is_active": True,
        "allowed_modules": []}

app = FastAPI(title="EVG local dev stub", docs_url=None, redoc_url=None)


@app.post("/api/auth/login")
async def login(_body: dict | None = None):
    return {"access_token": "dev-stub-token", "token_type": "bearer", "expires_in": 28800, "user": USER, "log_id": 0}


@app.get("/api/auth/me")
async def me():
    return USER


@app.post("/api/auth/logout")
async def logout(_body: dict | None = None):
    return {"ok": True}


@app.post("/api/auth/sessions/activity")
@app.post("/api/auth/sessions/chat-activity")
async def activity(_body: dict | None = None):
    return {"ok": True}


app.include_router(evg_router)
