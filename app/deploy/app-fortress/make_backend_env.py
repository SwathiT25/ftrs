#!/usr/bin/env python3
"""Build deploy/app-fortress/backend.env (gitignored, 0600): the Fortress backend's settings for the TEST environment. Written from scratch, never copied
from the live deployment's backend/.env, so no production address or credential can be inherited. Everything points at the Chaisvr landing DB
(role app_service), the processing zone's OpenSearch (alias app-os) and the shared model endpoints (read-only use).
Prints names only. Re-running keeps the generated admin password and JWT secret (they live in deploy/app-fortress/.state.json)."""
from __future__ import annotations
import json, os, pathlib, secrets, sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
HERE = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "collectors/deploy/secrets-landing"
E = os.environ.get


def kv(p):
    out = {}
    for line in pathlib.Path(p).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("="); out[k.strip()] = v.strip().strip("\"'")
    return out


def main() -> int:
    app, idx = kv(SRC / "app-service.env"), kv(SRC / "indexer.env")
    host, port = E("APP_DB_HOST", "links"), E("APP_DB_PORT", "5432")   # containers reach the LAN only through the `links` forwarder (fc-shadow)
    u, pw = app["APP_SERVICE_USER"], app["APP_SERVICE_PASSWORD"]
    st = HERE / ".state.json"
    state = json.loads(st.read_text()) if st.is_file() else {}
    state.setdefault("admin_user", "fortress_test_admin"); state.setdefault("admin_password", secrets.token_urlsafe(14))
    state.setdefault("jwt", secrets.token_urlsafe(48)); st.write_text(json.dumps(state)); st.chmod(0o600)
    dsn = lambda db: f"postgresql://{u}:{pw}@{host}:{port}/{db}"
    gem = pathlib.Path(E("EVG_GEMMA_ENV", str(pathlib.Path.home() / "Sharan/Complete_pipeline_test/evg_worker/gemma.env")))
    llm_key = (kv(gem).get("GEMMA_API_KEYS", "").split(",")[0] if gem.is_file() else "")
    llm, emb, rr = E("APP_LLM", "links:30004"), E("APP_EMBED", "links:11450"), E("APP_RERANK", "links:11451")
    d = {
        # --- databases (test DB only) ---
        "NEWS_PG_HOST": host, "NEWS_PG_PORT": port, "NEWS_PG_USER": u, "NEWS_PG_PASSWORD": pw, "NEWS_PG_DBNAME": "landing_news",
        "PG_HOST": host, "PG_PORT": port, "PG_USER": u, "PG_PASSWORD": pw, "PG_DBNAME": "landing_social",
        "S2_PG_DSN": dsn("landing_news"), "S2_NEWS_DSN": dsn("landing_news"), "S2_SOURCE": "v41", "S2_ALERTS_V41": "true",
        "S2_TAXONOMY_JSON": "data/gdelt_event_codes.json",
        "ADSB_DATABASE_URL": dsn("landing_flight"), "ADSB_REGISTRY_SYNC_IN_API": "false", "FORTRESS_PG_HOST": "",
        "EVG_SCHEMA": "evg_implementation_testing", "EVG_PROGRESS_FILE": "/evgstate/progress.json",
        "NEWS_DERIVED_SCHEMA": "news_engine",
        # --- accounts ---
        "AUTH_BOOTSTRAP_ADMIN_USERNAME": state["admin_user"], "AUTH_BOOTSTRAP_ADMIN_PASSWORD": state["admin_password"],
        "AUTH_JWT_SECRET": state["jwt"], "JWT_SECRET_KEY": state["jwt"], "AUTH_TOKEN_TTL_SECONDS": "28800",
        # --- models and search (shared, read-only) ---
        "LLM_BASE_URL": f"http://{llm}", "LLM_BASE": f"http://{llm}/v1", "RAG_LLM_ENDPOINT": f"http://{llm}", "LLM_MODEL": "gemma-4-26b-a4b-it",
        "LLM_PROVIDER": "vllm", "LLM_API_KEY": llm_key, "RAG_LLM_API_KEY": llm_key,
        "GEMMA_ENDPOINTS": f"http://{llm}/v1", "GEMMA_MODEL": "gemma-4-26b-a4b-it", "GEMMA_API_KEYS": llm_key,
        "EMBEDDING_URL": f"http://{emb}/v1/embeddings", "EMBEDDING_MODEL": "bge-m3", "EMBEDDING_DIM": "1024",
        "RERANK_URL": f"http://{rr}/v1/rerank", "RAG_RERANKER_MODEL": "bge-reranker", "RAG_RERANKER_STYLE": "jina",
        "RAG_OPENSEARCH_URL": E("APP_OS_URL", "https://app-os:9200"), "RAG_OPENSEARCH_USER": "admin", "RAG_OPENSEARCH_PASSWORD": idx["OPENSEARCH_PASSWORD"],
        "RAG_OPENSEARCH_VERIFY_TLS": "false", "RAG_OPENSEARCH_INDEX": "full-articles", "RAG_INDEX_GRAIN": "article",
        # the other OpenSearch readers do not fall back to RAG_*, and app-os has a self-signed certificate
        "SUMMARIZER_OPENSEARCH_URL": E("APP_OS_URL", "https://app-os:9200"), "SUMMARIZER_OPENSEARCH_INDEX": "full-articles", "SUMMARIZER_OPENSEARCH_USER": "admin",
        "SUMMARIZER_OPENSEARCH_PASSWORD": idx["OPENSEARCH_PASSWORD"], "SUMMARIZER_OPENSEARCH_VERIFY_TLS": "false",
        "SOCIAL_OPENSEARCH_URL": E("APP_OS_URL", "https://app-os:9200"), "SOCIAL_OPENSEARCH_INDEX": "social-posts", "SOCIAL_OPENSEARCH_USER": "admin",
        "SOCIAL_OPENSEARCH_PASSWORD": idx["OPENSEARCH_PASSWORD"], "SOCIAL_OPENSEARCH_VERIFY_TLS": "false",
        "NEWS_OS_URL": E("APP_OS_URL", "https://app-os:9200"), "NEWS_OS_USER": "admin", "NEWS_OS_PASSWORD": idx["OPENSEARCH_PASSWORD"], "NEWS_OS_VERIFY_CERTS": "false",
        "OPENSEARCH_URL": E("APP_OS_URL", "https://app-os:9200"), "OPENSEARCH_USER": "admin", "OPENSEARCH_PASSWORD": idx["OPENSEARCH_PASSWORD"],
        "OPENSEARCH_VERIFY_TLS": "false", "OPENSEARCH_VERIFY_CERTS": "false",
        "TRANSLATE_INDICTRANS_SERVICE_URL": E("APP_INDICTRANS", "http://10.10.180.68:8200"), "TRANSLATE_CACHE_ENABLED": "false",
        # --- features ---
        "UNIFIED_CHAT_ENABLED": "true", "UNIFIED_CHAT_HYBRID_ENABLED": "true", "UNIFIED_CHAT_WORKERS": "1",
        "WEBSITE_SCRAPER_API": E("APP_WEBSITE_SCRAPER_API", ""),   # KeywordScout is not reachable through `links`; news monitoring reads its Sources from the DB
        # --- nothing leaves the test instance ---
        "PHOENIX_ENABLED": "false", "RAG_TRACE": "false",
        # Compact planner: the legacy planner emits ~2.6k tokens (~60-110 s on Gemma) against a hard-coded 60 s read timeout; v3 plans are much shorter.
        "RAG_PLANNER_V3_ENABLED": "true", "SUMMARIZER_SCHEDULERS_ENABLED": "false", "SOCIAL_SUMMARIZER_SCHEDULERS_ENABLED": "false",
        "SMTP_HOST": E("APP_SMTP_HOST", "fc-mail-sink"), "SMTP_PORT": "1025", "ALERT_SMTP_PORT": "1025", "SMTP_USER": "fortress-test@example.invalid",
        "FEEDBACK_NOTIFY_EMAIL": "", "TWILIO_ACCOUNT_SID": "", "TWILIO_AUTH_TOKEN": "", "TWILIO_PHONE": "",
        "TZ": "Asia/Kolkata", "YUKTA_ROOT": "/opt/yukta-forked-1",
    }
    out = HERE / "backend.env"
    out.write_text("".join(f"{k}={v}\n" for k, v in d.items())); out.chmod(0o600)
    print(f"{out.relative_to(ROOT)}: {len(d)} keys: {', '.join(d)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
