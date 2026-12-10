"""OpenSearch client (opensearch-py), HTTP basic auth, self-signed TLS allowed via TMC_OS_VERIFY_TLS=false."""

from urllib.parse import urlparse

from config.settings import opensearch_settings


def make_client(cfg=None):
    from opensearchpy import OpenSearch
    cfg = cfg or opensearch_settings()
    u = urlparse(cfg["url"])
    if not cfg["verify_tls"]:
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    return OpenSearch(
        hosts=[{"host": u.hostname, "port": u.port or (443 if u.scheme == "https" else 9200)}],
        http_auth=(cfg["user"], cfg["password"]) if cfg["user"] else None,
        use_ssl=u.scheme == "https",
        verify_certs=cfg["verify_tls"],
        ssl_show_warn=False,
        timeout=cfg["timeout_s"],
    )
