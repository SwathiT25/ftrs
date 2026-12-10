"""Loaded at interpreter start (sitecustomize). Makes CloakBrowser's launch() use the egress gateway when the caller
gives no proxy, so the team's server.py needs no change. Proxy = FC_BROWSER_PROXY, else HTTPS_PROXY/https_proxy.
No proxy configured -> no change (the crawler network has no other route out, so a miss fails closed)."""
import os


def _install():
    proxy = os.environ.get("FC_BROWSER_PROXY") or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not proxy:
        return
    try:
        import cloakbrowser
    except Exception:          # not the CloakBrowser image (pip, tests): nothing to do
        return
    original = cloakbrowser.launch

    def launch(*args, **kwargs):
        kwargs.setdefault("proxy", proxy)
        if kwargs["proxy"] is None:
            kwargs["proxy"] = proxy
        return original(*args, **kwargs)

    launch.__wrapped__ = original
    cloakbrowser.launch = launch


_install()
