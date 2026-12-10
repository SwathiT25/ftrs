"""Social embedding + FAISS update on the app side (v2, G-68): the social pipeline's own stage 5 scripts, which exist
ONLY on the social server (untracked `social_media/app/`), vendored unchanged into vendor/social_embed (see SOURCE.md),
run against the APP copy of the social database:
  1. app.ingestion.embed_ingest        embeds rows whose `embedding` is NULL (writes that column only)
  2. app.ingestion.update_faiss_index  adds the new vectors to the FAISS index (files under data/faiss_index)
Landing publishes the posts WITHOUT `embedding` (collectors landing/enrichment_columns.sql), so replication never
blanks what this writes.

Targets come only from the environment and must be in APPSIDE_ALLOWED_HOSTS. The scripts run from a writable copy whose
data/ points at APPSIDE_STATE (the index survives restarts), with their own venv (the server's exact versions).
  APPSIDE_ALLOWED_HOSTS=app-pg,embed PG_HOST=app-pg PG_PORT=5432 PG_DBNAME=app_social PG_USER=appside_embed PG_PASSWORD=... \
  EMBEDDING_URL=http://embed:8080/v1/embeddings  python -m enrich.social_embed [--skip-embed] [--skip-index]
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

VENDOR = Path(__file__).resolve().parent.parent / "vendor" / "social_embed"
REQUIRED_ENV = ("APPSIDE_ALLOWED_HOSTS", "PG_HOST", "PG_DBNAME", "PG_USER", "EMBEDDING_URL")


class Refused(SystemExit):
    pass


def check(env: dict) -> None:
    missing = [k for k in REQUIRED_ENV if not env.get(k, "").strip()]
    if missing:
        raise Refused(f"refused: set {', '.join(missing)}")
    allowed = {h.strip().lower() for h in env["APPSIDE_ALLOWED_HOSTS"].split(",") if h.strip()}
    hosts = [env["PG_HOST"].strip().lower(), (urlsplit(env["EMBEDDING_URL"]).hostname or "").lower()]
    for k in ("RERANK_URL", "LLM_BASE_URL", "FAST_LLM_BASE_URL", "PHOENIX_ENDPOINT"):
        if env.get(k, "").strip():
            hosts.append((urlsplit(env[k]).hostname or "").lower())
    bad = [h for h in hosts if h not in allowed]
    if bad:
        raise Refused(f"refused: {', '.join(bad)} not in APPSIDE_ALLOWED_HOSTS")


def workdir(state: str, base: str | None = None) -> Path:
    d = Path(tempfile.mkdtemp(prefix="social_embed-", dir=base))
    shutil.copytree(VENDOR / "app", d / "app")
    shutil.copy2(Path(__file__).resolve().parent / "_embed_runner.py", d / "_embed_runner.py")
    Path(state).mkdir(parents=True, exist_ok=True)
    (d / "data").symlink_to(Path(state), target_is_directory=True)   # app/config.py: index_dir = BASE_DIR/data/faiss_index
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="enrich.social_embed")
    ap.add_argument("--skip-embed", action="store_true"); ap.add_argument("--skip-index", action="store_true")
    a = ap.parse_args(argv)
    env = dict(os.environ)
    check(env)
    d = workdir(env.get("APPSIDE_STATE", "/state/social"), env.get("APPSIDE_WORK", "/tmp"))
    env.pop("PYTHONPATH", None)
    py = env.get("EMBED_PYTHON", sys.executable)
    steps = [] if a.skip_embed else ["app.ingestion.embed_ingest"]
    steps += [] if a.skip_index else ["app.ingestion.update_faiss_index"]
    for mod in steps:
        rc = subprocess.call([py, "_embed_runner.py", mod], cwd=d, env=env)   # their script, minus absent tables
        if rc:
            print(f"{mod} failed (exit {rc})", file=sys.stderr)
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
