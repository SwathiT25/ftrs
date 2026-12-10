#!/usr/bin/env python3
"""Build processing/secrets/*.env (gitignored, 0600) from collectors/deploy/secrets-landing/ and a few non-secret settings.
Names only are printed. Re-run any time; it rewrites the files.

  processing.env   target = the Chaisvr landing DB (role preproc) + app-os + model endpoints (used by every processing job)
  satp_bridge.env  role app_service, only for jobs/satp_run_bridge.sh (writes raw.pipeline_runs, see processing/enrich/satp_run_bridge.py)
  evg.env          EVG worker: role proc_evg + hosted-models key + Gemma endpoints (read from files on this machine, never printed)
"""
from __future__ import annotations
import os, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "collectors/deploy/secrets-landing"
OUT = ROOT / "processing/secrets"
E = os.environ.get


def kv(p: pathlib.Path) -> dict:
    out = {}
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("="); out[k.strip()] = v.strip().strip("\"'")
    return out


def write(name: str, d: dict) -> None:
    OUT.mkdir(exist_ok=True)
    p = OUT / name
    if p.is_file():   # keep keys this script does not generate (e.g. SENTIMENT_/LID_/NER_SERVICE_URL, NER_API_KEY, GEMMA_* given by the team)
        kept = {k: v for k, v in kv(p).items() if k not in d}
        d = {**d, **kept}
        if kept:
            print(f"{p.relative_to(ROOT)}: kept {', '.join(kept)}")
    p.write_text("".join(f"{k}={v}\n" for k, v in d.items()))
    p.chmod(0o600)
    print(f"{p.relative_to(ROOT)}: {', '.join(d)}")


def make_bridge() -> None:
    """satp_bridge.env: the role the DBA already granted INSERT on raw.pipeline_runs (app_service); used only by jobs/satp_run_bridge.sh."""
    app, db_host, db_port = kv(SRC / "app-service.env"), E("PROC_DB_HOST", "192.168.200.15"), E("PROC_DB_PORT", "15432")
    write("satp_bridge.env", {"BRIDGE_PGHOST": db_host, "BRIDGE_PGPORT": db_port, "BRIDGE_DB": "landing_news",
                              "BRIDGE_PGUSER": app["APP_SERVICE_USER"], "BRIDGE_PGPASSWORD": app["APP_SERVICE_PASSWORD"]})


def make_factcheck() -> None:
    """factcheck.env for the Evidence Desk engine (apps/factcheck/upstream) run beside the app on this host: OUR landing DBs as the dedicated
    read-only role app_factcheck (collectors/deploy/secrets-landing/factcheck.env was written for the Chaisvr app zone, host `links`; here the
    containers reach the DB directly). Refuses anything that is not the Chaisvr test DB, so a production backend.env value can never get in."""
    src = kv(SRC / "factcheck.env")
    db_host, db_port = E("PROC_DB_HOST", "192.168.200.15"), E("PROC_DB_PORT", "15432")
    out = dict(src)
    for k in list(out):
        if k.endswith("_HOST"):
            out[k] = db_host
        elif k.endswith("_PORT"):
            out[k] = db_port
    bad = [k for k, v in out.items() if k.endswith(("_HOST", "_NAME", "_DB")) and (v in ("10.10.180.241", "10.10.116.215", "localhost", "127.0.0.1") or v.startswith("shaktidb") or v == "factchecker_db")]
    if bad:
        raise SystemExit(f"REFUSED: {bad} point at a production host/database")
    write("factcheck.env", out)


def main() -> int:
    make_bridge()
    make_factcheck()
    pre, idx = kv(SRC / "preproc.env"), kv(SRC / "preproc-indexer.env")
    db_host, db_port = E("PROC_DB_HOST", "192.168.200.15"), E("PROC_DB_PORT", "15432")
    write("processing.env", {
        "APPSIDE_ALLOWED_HOSTS": f"{db_host},127.0.0.1,192.168.200.22,10.10.180.68,localhost",
        "PROC_ALLOWED_DB_HOSTS": db_host,
        "PGHOST": db_host, "PGPORT": db_port, "PGDATABASE": "landing_news", "PGUSER": pre["PREPROC_USER"], "PGPASSWORD": pre["PREPROC_PASSWORD"],
        "DB_HOST": db_host, "DB_PORT": db_port, "DB_NAME": "landing_news", "DB_USER": pre["PREPROC_USER"], "DB_PASSWORD": pre["PREPROC_PASSWORD"],
        "OPENSEARCH_URL": E("PROC_OS_URL", "https://127.0.0.1:19200"), "OPENSEARCH_USER": "admin", "OPENSEARCH_PASSWORD": idx["OPENSEARCH_PASSWORD"],
        "OPENSEARCH_INDEX": "full-articles",
        "EMBEDDING_URL": E("PROC_EMBEDDING_URL", "http://192.168.200.22:11450/v1/embeddings"), "EMBEDDING_MODEL": "bge-m3",
        "TRANSLATE_SERVICE_URL": E("PROC_TRANSLATE_URL", "http://127.0.0.1:18048"),
        "PROC_SINCE_HOURS": E("PROC_SINCE_HOURS", "24"),
    })
    # evg.env: DB role proc_evg (password from the operator-provided processing/evg/evg.env), model server key, Gemma settings
    evg = {"NEWS_PG_HOST": db_host, "NEWS_PG_PORT": db_port, "NEWS_PG_DBNAME": "landing_news"}
    given = ROOT / "processing/evg/evg.env"
    if given.is_file():
        g = kv(given)
        evg["NEWS_PG_USER"], evg["NEWS_PG_PASSWORD"] = g.get("NEWS_PG_USER", "proc_evg"), g.get("NEWS_PG_PASSWORD", "")
    else:
        print("evg.env: processing/evg/evg.env (NEWS_PG_PASSWORD for proc_evg) not found", file=sys.stderr)
    gem = pathlib.Path(E("EVG_GEMMA_ENV", str(pathlib.Path.home() / "Sharan/Complete_pipeline_test/evg_worker/gemma.env")))
    if gem.is_file():
        evg.update({k: v for k, v in kv(gem).items() if k.startswith("GEMMA_") or k.startswith("EVG_PARALLEL")})
    key_file = pathlib.Path(E("MODEL_SERVER_ENV", str(pathlib.Path.home() / "Sharan/Topic_Modelling_Event_Grouping/serving/server.env")))
    k = None
    if key_file.is_file():
        d = kv(key_file)
        k = d.get("MODEL_SERVER_KEY") or d.get("SERVER_KEY") or d.get("API_KEY")
        if not k:
            print(f"evg.env: no key variable in {key_file} (names: {', '.join(d)})", file=sys.stderr)
    else:
        print(f"evg.env: {key_file} not found", file=sys.stderr)
    if k:
        evg.update({"MODEL_BACKEND": "remote", "MODEL_SERVER_URL": E("MODEL_SERVER_URL", "http://10.10.180.68:8400"), "MODEL_SERVER_KEY": k})
    write("evg.env", evg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
