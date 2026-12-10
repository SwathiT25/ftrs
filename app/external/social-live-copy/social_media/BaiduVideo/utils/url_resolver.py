"""
utils/url_resolver.py
=====================
OPTIONAL (config BAIDU_VIDEO.RESOLVE_REDIRECT_URLS, default false).

The actor returns ``http://www.baidu.com/link?url=<token>`` redirect links,
not the real video URL, so the same video can arrive under different tokens
(review §1 "Stable ID").  This follows the first redirect hop WITHOUT
downloading the page and returns the ``Location`` target.

It costs one HTTP request per new URL and Baidu may rate-limit/challenge it,
so it is off by default; failures simply return None and the redirect URL is
kept as the dedupe key.  Enable it only after trying a few URLs by hand.
"""

import urllib.error
import urllib.request

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # don't follow; we want the Location header itself


def is_baidu_redirect(url):
    return isinstance(url, str) and "baidu.com/link?url=" in url


def resolve_redirect(url, timeout=8):
    """Return the redirect target of a baidu.com/link URL, or None."""
    if not is_baidu_redirect(url):
        return None
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": _UA}, method="GET")
    try:
        opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            loc = e.headers.get("Location")
            if loc and not is_baidu_redirect(loc):
                return loc
        return None
    except Exception:
        return None
    return None
