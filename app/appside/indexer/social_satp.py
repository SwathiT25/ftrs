"""App-side social + SATP indexer (Q-X20): the `opensearch-sync` feed, configured from the environment.

The team's script (vendor/sync_social_satp_opensearch.py, unchanged) reads its settings from two fixed files on the
social server (/home/pazil/Social Media/social_media/.env and a .env beside the GDELT pipeline), loads the SATP document
builder from /home/pazil/..., takes the SATP DSN from another running process when SATP_DB_DSN is unset, and defaults
OpenSearch to production. None of that exists in a container. This wrapper answers Q-X20 on our side, without changing
their code:
  - it writes the two settings files the script expects from environment variables, into /tmp (tmpfs, mode 600), and
    points the script's module paths at them, at the vendored SATP builder and at a checkpoint under /state;
  - it requires SATP_DB_DSN, so the /proc scan of other processes never runs;
  - every target (social DB, SATP DB, OpenSearch, embedding service) must be in APPSIDE_ALLOWED_HOSTS.
In v2 it runs on the app side against the app copy (social and SATP tables arrive there by replication), which also ends
exception E4 (indexing work running in the crawler zone).

Scope controls (both optional, set by the deployment): SOCIAL_TABLES=a,b,c indexes only those social tables (the app's
`social_media_service` PLATFORMS knows 10; a hit from any other table makes an unfiltered Social search raise), and
INDEX_ONLY=social|satp runs just that half, so a time-capped run can be split between them.

usage: APPSIDE_ALLOWED_HOSTS=... SOCIAL_PGHOST= SOCIAL_PGPORT= SOCIAL_PGDATABASE= SOCIAL_PGUSER= SOCIAL_PGPASSWORD= \
       SATP_DB_DSN=postgresql://...?options=-csearch_path%3Draw,public OPENSEARCH_URL= OPENSEARCH_PASSWORD= \
       EMBEDDING_URL= python -m indexer.social_satp [--dry-run]
"""
from __future__ import annotations
import os, sys
from pathlib import Path
from urllib.parse import urlsplit

from vendor import sync_social_satp_opensearch as sync

REQUIRED_ENV = ("APPSIDE_ALLOWED_HOSTS", "SOCIAL_PGHOST", "SOCIAL_PGPORT", "SOCIAL_PGDATABASE", "SOCIAL_PGUSER",
                "SOCIAL_PGPASSWORD", "SATP_DB_DSN", "OPENSEARCH_URL", "OPENSEARCH_PASSWORD", "EMBEDDING_URL")
VENDOR = Path(__file__).resolve().parent.parent / "vendor"


class TargetRefused(SystemExit):
    pass


def check_targets(env: dict) -> list[str]:
    missing = [k for k in REQUIRED_ENV if not env.get(k, "").strip()]
    if missing:
        raise TargetRefused(f"refused: set {', '.join(missing)} (the script's own defaults point at production)")
    allowed = {h.strip().lower() for h in env["APPSIDE_ALLOWED_HOSTS"].split(",") if h.strip()}
    hosts = [env["SOCIAL_PGHOST"].strip().lower(),
             (urlsplit(env["SATP_DB_DSN"]).hostname or "").lower(),
             (urlsplit(env["OPENSEARCH_URL"]).hostname or "").lower(),
             (urlsplit(env["EMBEDDING_URL"]).hostname or "").lower()]
    bad = [h for h in hosts if h not in allowed]
    if bad:
        raise TargetRefused(f"refused: {', '.join(bad)} not in APPSIDE_ALLOWED_HOSTS")
    return hosts


def _write_env(path: Path, values: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        for k, v in values.items():
            f.write(f"{k}={v}\n")   # dotenv_values reads unquoted values verbatim up to the newline


def configure(env: dict, workdir: Path = Path("/tmp"), state: Path = Path("/state")) -> None:
    check_targets(env)
    pipeline_env, social_env = workdir / "opensearch-sync.pipeline.env", workdir / "opensearch-sync.social.env"
    _write_env(pipeline_env, {"OPENSEARCH_URL": env["OPENSEARCH_URL"], "OPENSEARCH_USER": env.get("OPENSEARCH_USER", "admin"),
                              "OPENSEARCH_PASSWORD": env["OPENSEARCH_PASSWORD"]})
    _write_env(social_env, {"PG_HOST": env["SOCIAL_PGHOST"], "PG_PORT": env["SOCIAL_PGPORT"],
                            "PG_DBNAME": env["SOCIAL_PGDATABASE"], "PG_USER": env["SOCIAL_PGUSER"],
                            "PG_PASSWORD": env["SOCIAL_PGPASSWORD"], "EMBEDDING_URL": env["EMBEDDING_URL"],
                            "EMBEDDING_MODEL": env.get("EMBEDDING_MODEL", "bge-m3")})
    sync.PIPELINE_ENV_PATH, sync.SOCIAL_ENV_PATH = pipeline_env, social_env
    sync.SATP_SYNC_PATH = VENDOR / "satp_index_sync.py"
    sync.CHECKPOINT_PATH = state / "social_satp_index_checkpoint.json"


def apply_scope(env: dict) -> None:
    """SOCIAL_TABLES narrows the social tables; INDEX_ONLY=social|satp skips the other half. Unknown values are refused."""
    wanted = [t.strip() for t in env.get("SOCIAL_TABLES", "").split(",") if t.strip()]
    if wanted:
        unknown = sorted(set(wanted) - set(sync.SOCIAL))
        if unknown:
            raise TargetRefused(f"refused: SOCIAL_TABLES names unknown tables: {', '.join(unknown)}")
        sync.SOCIAL = {t: c for t, c in sync.SOCIAL.items() if t in wanted}
    only = env.get("INDEX_ONLY", "").strip().lower()
    if only == "social":
        sync.process_satp = lambda *a, **k: {}
    elif only == "satp":
        sync.process_social = lambda *a, **k: {}
    elif only:
        raise TargetRefused(f"refused: INDEX_ONLY must be social or satp, not {only!r}")


def main(argv: list[str] | None = None) -> int:
    configure(dict(os.environ))
    apply_scope(dict(os.environ))
    sys.argv = [sys.argv[0]] + list(sys.argv[1:] if argv is None else argv)
    sync.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
