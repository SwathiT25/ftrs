"""Social translation on the app side (v2, G-68): the social team's own translation scripts, vendored unchanged from
the server (vendor/social_translation, see its SOURCE.md), run against the APP copy of the social database:
  1. language_detector.py   tags `language` on rows that have none
  2. run.py                 writes translated_<col> for rows not in TARGET_LANG
Landing publishes the social tables WITHOUT these columns (collectors deploy/compose/landing/enrichment_columns.sql),
so replication never overwrites what this writes.

Why a wrapper: the vendored detector falls back to the PRODUCTION social database when DB_* is missing, takes
--host/--port/--dbname/--user/--password flags, and downloads its fastText model from the internet at first use.
Here targets come only from the environment and must be in APPSIDE_ALLOWED_HOSTS, the flags are refused, and the
model is baked into the image (checksum pinned); without it the run stops instead of downloading.

  APPSIDE_ALLOWED_HOSTS=app-pg,translate DB_HOST=app-pg DB_PORT=5432 DB_NAME=app_social DB_USER=appside_translate \
  DB_PASSWORD=... TRANSLATE_SERVICE_URL=http://translate:8048  python -m enrich.social_translate [--tables a,b] [--limit N]
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

VENDOR = Path(__file__).resolve().parent.parent / "vendor" / "social_translation"
MODEL = Path(os.environ.get("FASTTEXT_MODEL", "/opt/appside/models/lid.176.bin"))
MODEL_SHA256 = "7e69ec5451bc261cc7844e49e4792a85d7f09c06789ec800fc4a44aec362764e"   # = the server's copy
REQUIRED_ENV = ("APPSIDE_ALLOWED_HOSTS", "DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "TRANSLATE_SERVICE_URL")
FORBIDDEN_FLAGS = ("--host", "--port", "--dbname", "--user", "--password")


class Refused(SystemExit):
    pass


def check(env: dict, argv: list[str]) -> None:
    missing = [k for k in REQUIRED_ENV if not env.get(k, "").strip()]
    if missing:
        raise Refused(f"refused: set {', '.join(missing)} (the vendored defaults point at production)")
    bad_flags = [a for a in argv if a.split("=", 1)[0] in FORBIDDEN_FLAGS]
    if bad_flags:
        raise Refused(f"refused: targets come from the environment only, not {', '.join(bad_flags)}")
    allowed = {h.strip().lower() for h in env["APPSIDE_ALLOWED_HOSTS"].split(",") if h.strip()}
    hosts = [env["DB_HOST"].strip().lower(), (urlsplit(env["TRANSLATE_SERVICE_URL"]).hostname or "").lower()]
    bad = [h for h in hosts if h not in allowed]
    if bad:
        raise Refused(f"refused: {', '.join(bad)} not in APPSIDE_ALLOWED_HOSTS")


def check_model(path: Path = MODEL) -> None:
    if not path.is_file():
        raise Refused(f"refused: fastText model missing at {path} (it is baked at build; never downloaded at run time)")
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != MODEL_SHA256:
        raise Refused(f"refused: {path} checksum differs from the pinned model")


def eligible_tables(env: dict) -> list[str]:
    """Tables that already carry the enrichment columns. The vendored detector ALTERs any table that lacks `detected_language`, which the
    processing role (not the owner) may not do, and one such table aborts the whole run: skip them here instead (the owner adds the columns)."""
    import psycopg2
    c = psycopg2.connect(host=env["DB_HOST"], port=env["DB_PORT"], dbname=env["DB_NAME"], user=env["DB_USER"], password=env["DB_PASSWORD"],
                         application_name=env.get("TRANSLATE_APP_NAME", "processing-translate-social"))
    try:
        cur = c.cursor()
        cur.execute("""select table_name from information_schema.columns where table_schema='public'
                       group by table_name having bool_or(column_name='detected_language') and bool_or(column_name like 'translated\\_%%')
                       order by 1""")
        return [r[0] for r in cur.fetchall()]
    finally:
        c.close()


def workdir(base: str | None = None) -> Path:
    """The scripts write their log next to themselves and progress into the cwd: run a copy in a writable folder."""
    d = Path(tempfile.mkdtemp(prefix="social_translation-", dir=base))
    for f in VENDOR.glob("*.py"):
        shutil.copy2(f, d / f.name)
    (d / "lid.176.bin").symlink_to(MODEL)
    return d


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    env = dict(os.environ)
    check(env, argv)
    ap = argparse.ArgumentParser(prog="enrich.social_translate")
    ap.add_argument("--tables", default="all"); ap.add_argument("--limit", type=int)
    ap.add_argument("--skip-detect", action="store_true"); ap.add_argument("--skip-translate", action="store_true")
    a = ap.parse_args(argv)
    check_model()
    elig = eligible_tables(env)
    if a.tables == "all":
        a.tables = ",".join(elig) or "all"
    else:     # a named table without the enrichment columns (or that does not exist) is skipped, not fatal
        want = [t.strip() for t in a.tables.split(",") if t.strip()]
        for t in want:
            if t not in elig:
                print(f"[skip] {t}: no detected_language/translated_* columns (owner must add them)", file=sys.stderr)
        a.tables = ",".join(t for t in want if t in elig)
        if not a.tables:
            print("[skip] no requested table is eligible", file=sys.stderr)
            return 0
    d = workdir(os.environ.get("APPSIDE_WORK", "/tmp"))
    env.pop("PYTHONPATH", None)            # their bare `import config` / `import db` must resolve to the copy in d
    py = os.environ.get("TRANSLATE_PYTHON", sys.executable)   # image: the venv with the server's exact versions
    rc = 0
    if not a.skip_detect:
        cmd = [py, "language_detector.py", "--table", a.tables] + (["--limit", str(a.limit)] if a.limit else [])
        rc = subprocess.call(cmd, cwd=d, env=env)
        if rc:
            print(f"language detection failed (exit {rc}); translation not started", file=sys.stderr)
            return rc
    if not a.skip_translate:
        if a.tables != "all":
            env["TARGET_TABLES"] = a.tables
        rc = subprocess.call([py, "run.py"], cwd=d, env=env)
    return rc


if __name__ == "__main__":
    sys.exit(main())
