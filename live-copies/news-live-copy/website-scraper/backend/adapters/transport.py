# """
# backend/adapters/transport.py

# HTTP transport for adapters, with Chrome-TLS-fingerprint impersonation via
# curl_cffi. Plain `requests` (used everywhere else in this codebase) presents
# a TLS handshake that doesn't match its own browser-spoofed headers, which is
# exactly what Cloudflare's and some WAFs' bot detection keys on -- confirmed
# live during planning: irrawaddy.com and mizzima.com return 403 with
# identical browser headers/User-Agent as a real Chrome request, but the
# `cf-ray`/`server-timing: chlray` response headers show the block happens
# before the request body is even read, i.e. at the TLS layer. curl_cffi
# reproduces a real Chrome TLS handshake (JA3) and gets through where
# `requests` cannot, with no headless browser needed.

# Falls back to plain `requests` when curl_cffi isn't installed so the
# adapters package degrades gracefully rather than hard-failing.
# """
# import json as _json
# import time as _time
# from typing import Any, Dict, Optional, Tuple
# from urllib.parse import urlencode as _urlencode

# import requests as _requests

# try:
#     from curl_cffi import requests as _cffi_requests
#     CURL_CFFI_AVAILABLE = True
# except ImportError:
#     _cffi_requests = None
#     CURL_CFFI_AVAILABLE = False

# DEFAULT_TIMEOUT = 20
# _IMPERSONATE = "chrome124"
# # Fallback profile tried once after _IMPERSONATE is exhausted -- some WAFs
# # fingerprint and specifically block Chrome's TLS signature while allowing
# # Safari's. Confirmed live on ukhrultimes.com: chrome99/110/116/119/120/123/
# # 124/131/136 and even safari17_2_ios all 403, but safari184 got a clean 200
# # with real, same-day post content on the very first try.
# _IMPERSONATE_FALLBACK = "safari184"

# _DEFAULT_HEADERS = {
#     "Accept": "application/json, text/plain, */*",
#     "Accept-Language": "en-US,en;q=0.9",
# }
# _HTML_HEADERS = {
#     "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
#     "Accept-Language": "en-US,en;q=0.9",
# }


# class TransportError(Exception):
#     """Raised on a non-2xx response or network failure. Carries status_code
#     when available so callers (e.g. WordPress pagination) can special-case
#     a 400 "page past the end" response without treating it as a hard error."""

#     def __init__(self, message: str, status_code: Optional[int] = None):
#         super().__init__(message)
#         self.status_code = status_code


# _RETRYABLE_STATUS = {403, 429, 500, 502, 503, 504}
# _MAX_RETRIES = 2


# def _do_get(url: str, params: Optional[Dict[str, Any]], headers: Dict[str, str], timeout: int):
#     # Adapters paginate fast (no per-request delay by design -- "no cap"
#     # keyword runs can be hundreds of pages), which trips rate limiting on
#     # some sites (observed on eastmojo.com during planning). A transient
#     # 429/5xx here previously bubbled all the way up and made dispatch.py
#     # abandon the whole domain back to the generic pipeline after a single
#     # hiccup -- retry with backoff first instead. 403 is included too:
#     # live-caught on ukhrultimes.com/nagalandpost.com/nenow.in, a page-1 403
#     # replayed via plain curl seconds later returned 200 three times in a
#     # row -- confirmed transient rate-limit/WAF blip, not a structural block.
#     last_exc = None
#     resp = None
#     proxies = None
#     try:
#         from backend.warp_routing import is_warp_routed, WARP_PROXIES
#         if is_warp_routed(url):
#             proxies = WARP_PROXIES
#     except Exception:
#         pass
#     for attempt in range(_MAX_RETRIES + 1):
#         try:
#             if CURL_CFFI_AVAILABLE:
#                 resp = _cffi_requests.get(url, params=params, headers=headers, timeout=timeout, impersonate=_IMPERSONATE, proxies=proxies)
#             else:
#                 resp = _requests.get(url, params=params, headers=headers, timeout=timeout, proxies=proxies)
#         except Exception as exc:
#             last_exc = exc
#             resp = None
#             if attempt < _MAX_RETRIES:
#                 _time.sleep(0.5 * (2 ** attempt))
#                 continue
#             break
#         if resp.status_code in _RETRYABLE_STATUS:
#             if attempt < _MAX_RETRIES:
#                 _time.sleep(0.5 * (2 ** attempt))
#                 continue
#             # Retries exhausted on the last attempt -- fall through to the
#             # fallback-profile block below instead of returning here. A
#             # bare `return resp` on this branch previously made the whole
#             # fallback block unreachable whenever the primary profile's
#             # last attempt was still a 403: the loop's condition
#             # (`attempt < _MAX_RETRIES`) is false on that final attempt, so
#             # execution fell to this `return` instead of ever reaching the
#             # code after the loop. Confirmed live on niice.org.np: safari184
#             # alone returns a clean 200 for its /events/ pages (chrome124
#             # 403s every time), but get_html() still raised HTTP 403 because
#             # of this bug.
#             break
#         return resp

#     # Every attempt with the primary (Chrome) TLS fingerprint failed -- try
#     # the fallback profile once before giving up. Only worth it on a 403
#     # (a WAF fingerprint block); other failures (timeout, DNS, 5xx) aren't
#     # fixed by a different TLS signature.
#     if CURL_CFFI_AVAILABLE and (resp is None or resp.status_code == 403):
#         try:
#             fallback_resp = _cffi_requests.get(url, params=params, headers=headers, timeout=timeout, impersonate=_IMPERSONATE_FALLBACK, proxies=proxies)
#             if fallback_resp.status_code not in _RETRYABLE_STATUS:
#                 return fallback_resp
#             resp = fallback_resp
#         except Exception as exc:
#             last_exc = exc

#     # Both TLS profiles failed (or curl_cffi isn't installed) and it's still
#     # a 403 -- if this domain is registered as botasaurus-routed (config/
#     # botasaurus_routed_domains.json: mizzima.com, bdnews24.com, confirmed
#     # genuine interactive Cloudflare Turnstile), try the headful-Xvfb
#     # browser fallback as an absolute last resort. This mirrors crawler.py's
#     # identical fallback in the GENERIC pipeline -- previously it only
#     # existed there, so a domain with a *registered adapter* (both of these
#     # have one: wordpress/quintype) never got a chance to use it at all,
#     # since try_adapter_crawl() intercepts the seed before the generic
#     # pipeline ever sees it. Best-effort for JSON endpoints (a browser
#     # renders JSON as text/HTML, not a clean API response) -- get_json()
#     # already falls back to json.loads(resp.text) on a non-JSON body, and
#     # raises TransportError like before if that also fails, so this is a
#     # pure addition with no regression risk on failure.
#     if resp is not None and resp.status_code == 403:
#         try:
#             from backend.botasaurus_routing import is_botasaurus_routed
#             if is_botasaurus_routed(url):
#                 from backend import botasaurus_client
#                 # params must be folded into the URL -- botasaurus_client.fetch()
#                 # only takes a bare URL (it drives a real browser navigation,
#                 # there's no separate params argument like requests/curl_cffi
#                 # have). Dropping them silently sent every adapter to the
#                 # endpoint's bare/page-1 form, which is why the very first
#                 # live test of this fallback (2026-08-28, mizzima.com's
#                 # /wp-json/wp/v2/posts and bdnews24.com's /api/v1/advanced-
#                 # search) came back as real, un-challenged pages -- proving
#                 # Turnstile bypass worked -- but a "Page not found"/generic
#                 # homepage title instead of the actual JSON payload.
#                 full_url = url
#                 if params:
#                     sep = "&" if "?" in url else "?"
#                     full_url = f"{url}{sep}{_urlencode(params, doseq=True)}"
#                 result = botasaurus_client.fetch(full_url, busy_timeout=45.0)  # wait for the single browser slot instead of skipping (default 2s made concurrent sites fail)
#                 if result.get("html") and not result.get("challenged") and not result.get("error"):
#                     print(f"[AdapterTransport] 403 persisted, real content via botasaurus_service: {full_url}")
#                     return _BotasaurusResponse(full_url, result["html"])
#                 print(f"[AdapterTransport] botasaurus_service returned no usable content for {full_url} "
#                       f"(challenged={result.get('challenged')}, error={result.get('error')})")
#         except Exception as exc:
#             last_exc = exc
#             print(f"[AdapterTransport] botasaurus_service fallback failed for {url}: {type(exc).__name__}: {exc}")

#     if resp is not None:
#         return resp
#     if last_exc:
#         raise last_exc
#     raise TransportError("No response and no exception captured")


# class _BotasaurusResponse:
#     """Wraps a botasaurus_service HTML result in just enough of a
#     requests.Response shape for get_html()/get_json() to consume it like any
#     other transport result."""

#     def __init__(self, url: str, text: str):
#         self.status_code = 200
#         self.text = text
#         self.headers: Dict[str, str] = {}
#         self.url = url

#     def json(self):
#         try:
#             return _json.loads(self.text)
#         except Exception:
#             import re
#             import html as _html_mod
#             m = re.search(r"<pre[^>]*>(.*?)</pre>", self.text, re.S)
#             if m:
#                 return _json.loads(_html_mod.unescape(m.group(1)))
#             raise


# def get_json(
#     url: str,
#     params: Optional[Dict[str, Any]] = None,
#     timeout: int = DEFAULT_TIMEOUT,
#     headers: Optional[Dict[str, str]] = None,
# ) -> Tuple[Any, Dict[str, str]]:
#     """GETs a URL expecting a JSON body. Returns (parsed_body, response_headers).
#     Raises TransportError on non-2xx or a body that isn't valid JSON."""
#     hdrs = {**_DEFAULT_HEADERS, **(headers or {})}
#     try:
#         resp = _do_get(url, params, hdrs, timeout)
#     except Exception as exc:
#         raise TransportError(f"{type(exc).__name__}: {exc}") from exc

#     if resp.status_code >= 400:
#         raise TransportError(f"HTTP {resp.status_code} for {resp.url if hasattr(resp, 'url') else url}", status_code=resp.status_code)

#     try:
#         body = resp.json()
#     except Exception:
#         try:
#             body = _json.loads(resp.text)
#         except Exception as exc:
#             raise TransportError(f"Non-JSON response from {url}: {exc}") from exc

#     resp_headers = {k.lower(): v for k, v in dict(resp.headers).items()}
#     return body, resp_headers


# def get_html(
#     url: str,
#     params: Optional[Dict[str, Any]] = None,
#     timeout: int = DEFAULT_TIMEOUT,
#     headers: Optional[Dict[str, str]] = None,
# ) -> str:
#     """GETs a URL expecting an HTML body. Returns response text.
#     Raises TransportError on non-2xx."""
#     hdrs = {**_HTML_HEADERS, **(headers or {})}
#     try:
#         resp = _do_get(url, params, hdrs, timeout)
#     except Exception as exc:
#         raise TransportError(f"{type(exc).__name__}: {exc}") from exc

#     if resp.status_code >= 400:
#         raise TransportError(f"HTTP {resp.status_code} for {url}", status_code=resp.status_code)

#     return resp.text
"""
backend/adapters/transport.py

HTTP transport for adapters, with Chrome-TLS-fingerprint impersonation via
curl_cffi. Plain `requests` (used everywhere else in this codebase) presents
a TLS handshake that doesn't match its own browser-spoofed headers, which is
exactly what Cloudflare's and some WAFs' bot detection keys on -- confirmed
live during planning: irrawaddy.com and mizzima.com return 403 with
identical browser headers/User-Agent as a real Chrome request, but the
`cf-ray`/`server-timing: chlray` response headers show the block happens
before the request body is even read, i.e. at the TLS layer. curl_cffi
reproduces a real Chrome TLS handshake (JA3) and gets through where
`requests` cannot, with no headless browser needed.

Falls back to plain `requests` when curl_cffi isn't installed so the
adapters package degrades gracefully rather than hard-failing.
"""
import json as _json
import time as _time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode as _urlencode

import requests as _requests

try:
    from curl_cffi import requests as _cffi_requests
    CURL_CFFI_AVAILABLE = True
except ImportError:
    _cffi_requests = None
    CURL_CFFI_AVAILABLE = False

from backend.services.execution_config import (
    compute_exponential_backoff,
    get_connect_timeout_seconds,
    get_http_max_retries,
    get_read_timeout_seconds,
)

DEFAULT_TIMEOUT = (get_connect_timeout_seconds(), get_read_timeout_seconds())
_IMPERSONATE = "chrome124"
# Fallback profile tried once after _IMPERSONATE is exhausted -- some WAFs
# fingerprint and specifically block Chrome's TLS signature while allowing
# Safari's. Confirmed live on ukhrultimes.com: chrome99/110/116/119/120/123/
# 124/131/136 and even safari17_2_ios all 403, but safari184 got a clean 200
# with real, same-day post content on the very first try.
_IMPERSONATE_FALLBACK = "safari184"

_DEFAULT_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}
_HTML_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


class TransportError(Exception):
    """Raised on a non-2xx response or network failure. Carries status_code
    when available so callers (e.g. WordPress pagination) can special-case
    a 400 "page past the end" response without treating it as a hard error."""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


_RETRYABLE_STATUS = {403, 429, 500, 502, 503, 504}
_MAX_RETRIES = get_http_max_retries()


def _resolve_timeout(timeout):
    if timeout is None or timeout == DEFAULT_TIMEOUT:
        return (get_connect_timeout_seconds(), get_read_timeout_seconds())
    return timeout


def _do_get(url: str, params: Optional[Dict[str, Any]], headers: Dict[str, str], timeout):
    timeout = _resolve_timeout(timeout)
    max_retries = get_http_max_retries()
    # Adapters paginate fast (no per-request delay by design -- "no cap"
    # keyword runs can be hundreds of pages), which trips rate limiting on
    # some sites (observed on eastmojo.com during planning). A transient
    # 429/5xx here previously bubbled all the way up and made dispatch.py
    # abandon the whole domain back to the generic pipeline after a single
    # hiccup -- retry with backoff first instead. 403 is included too:
    # live-caught on ukhrultimes.com/nagalandpost.com/nenow.in, a page-1 403
    # replayed via plain curl seconds later returned 200 three times in a
    # row -- confirmed transient rate-limit/WAF blip, not a structural block.
    last_exc = None
    resp = None
    proxies = None
    try:
        from backend.warp_routing import is_warp_routed, WARP_PROXIES
        if is_warp_routed(url):
            proxies = WARP_PROXIES
    except Exception:
        pass
    if proxies is None:
        try:
            from backend.vpn_proxy_routing import get_vpn_proxies
            proxies = get_vpn_proxies(url)
        except Exception:
            pass
    from backend.site_policy import get_ssl_mode
    ssl_mode = get_ssl_mode(url)
    target_url = url
    if ssl_mode == "http_fallback" and target_url.startswith("https://"):
        target_url = "http://" + target_url[len("https://"):]
    verify_ssl = (ssl_mode != "relaxed")
    forced_http_ver = 1 if ssl_mode == "http1" else None

    for attempt in range(max_retries + 1):
        try:
            if CURL_CFFI_AVAILABLE:
                cffi_kw: Dict[str, Any] = {
                    "params": params, "headers": headers, "timeout": timeout,
                    "impersonate": _IMPERSONATE, "proxies": proxies, "verify": verify_ssl,
                }
                if forced_http_ver is not None:
                    cffi_kw["http_version"] = forced_http_ver
                resp = _cffi_requests.get(target_url, **cffi_kw)
            else:
                resp = _requests.get(target_url, params=params, headers=headers, timeout=timeout, proxies=proxies, verify=verify_ssl)
        except Exception as exc:
            last_exc = exc
            resp = None
            err_l = str(exc).lower()
            if "curl: (92)" in err_l or "http/2 stream" in err_l or "stream 1 was not closed" in err_l:
                try:
                    if CURL_CFFI_AVAILABLE:
                        resp = _cffi_requests.get(
                            url, params=params, headers=headers, timeout=timeout,
                            impersonate=_IMPERSONATE, proxies=proxies, http_version=1,
                        )
                        if resp is not None and resp.status_code not in _RETRYABLE_STATUS:
                            return resp
                except Exception as exc_h1:
                    last_exc = exc_h1
            if (
                "curl: (60)" in err_l
                or "certificate verify failed" in err_l
                or "ssl certificate problem" in err_l
                or "self signed certificate" in err_l
                or "self-signed certificate" in err_l
            ):
                try:
                    if CURL_CFFI_AVAILABLE:
                        resp = _cffi_requests.get(url, params=params, headers=headers, timeout=timeout, impersonate=_IMPERSONATE, proxies=proxies, verify=False)
                    else:
                        resp = _requests.get(url, params=params, headers=headers, timeout=timeout, proxies=proxies, verify=False)
                    if resp is not None and resp.status_code not in _RETRYABLE_STATUS:
                        return resp
                except Exception:
                    pass
            if attempt < max_retries:
                _time.sleep(compute_exponential_backoff(attempt + 1, base_seconds=0.5, max_seconds=8.0))
                continue
            break
        if resp.status_code in _RETRYABLE_STATUS:
            if attempt < max_retries:
                wait_sec = compute_exponential_backoff(attempt + 1, base_seconds=0.5, max_seconds=8.0)
                if resp.status_code == 429:
                    ra = resp.headers.get("Retry-After")
                    if ra and str(ra).strip().isdigit():
                        wait_sec = min(15.0, max(2.0, float(ra)))
                _time.sleep(wait_sec)
                continue
            break
        return resp

    # Try Safari TLS fallback whenever Chrome TLS failed or was rejected (403/429/503/network reset)
    if CURL_CFFI_AVAILABLE and (resp is None or resp.status_code in (403, 429, 503)):
        for _hver in ((1,) if ssl_mode == "http1" else (None, 1)):
            try:
                kw = {"params": params, "headers": headers, "timeout": timeout, "impersonate": _IMPERSONATE_FALLBACK, "proxies": proxies, "verify": verify_ssl}
                if _hver is not None:
                    kw["http_version"] = _hver
                fallback_resp = _cffi_requests.get(target_url, **kw)
                if fallback_resp.status_code not in _RETRYABLE_STATUS:
                    return fallback_resp
                resp = fallback_resp
                break
            except Exception as exc:
                last_exc = exc
                err_l2 = str(exc).lower()
                if _hver is None and ("curl: (92)" in err_l2 or "http/2" in err_l2 or "stream" in err_l2 or "curl: (56)" in err_l2 or "reset" in err_l2):
                    continue
                if "curl: (92)" not in err_l2 and "http/2" not in err_l2:
                    break

    # Both TLS profiles failed (or curl_cffi isn't installed) and it's still
    # a 403 -- if this domain is registered as botasaurus-routed (config/
    # botasaurus_routed_domains.json: mizzima.com, bdnews24.com, confirmed
    # genuine interactive Cloudflare Turnstile), try the headful-Xvfb
    # browser fallback as an absolute last resort. This mirrors crawler.py's
    # identical fallback in the GENERIC pipeline -- previously it only
    # existed there, so a domain with a *registered adapter* (both of these
    # have one: wordpress/quintype) never got a chance to use it at all,
    # since try_adapter_crawl() intercepts the seed before the generic
    # pipeline ever sees it. Best-effort for JSON endpoints (a browser
    # renders JSON as text/HTML, not a clean API response) -- get_json()
    # already falls back to json.loads(resp.text) on a non-JSON body, and
    # raises TransportError like before if that also fails, so this is a
    # pure addition with no regression risk on failure.
    if (resp is not None and resp.status_code in (403, 429)) or (resp is None and last_exc and ("403" in str(last_exc) or "429" in str(last_exc))):
        try:
            from backend.botasaurus_routing import is_botasaurus_routed
            if is_botasaurus_routed(url):
                from backend import botasaurus_client
                # params must be folded into the URL -- botasaurus_client.fetch()
                # only takes a bare URL (it drives a real browser navigation,
                # there's no separate params argument like requests/curl_cffi
                # have). Dropping them silently sent every adapter to the
                # endpoint's bare/page-1 form, which is why the very first
                # live test of this fallback (2026-08-28, mizzima.com's
                # /wp-json/wp/v2/posts and bdnews24.com's /api/v1/advanced-
                # search) came back as real, un-challenged pages -- proving
                # Turnstile bypass worked -- but a "Page not found"/generic
                # homepage title instead of the actual JSON payload.
                full_url = url
                if params:
                    sep = "&" if "?" in url else "?"
                    full_url = f"{url}{sep}{_urlencode(params, doseq=True)}"
                result = botasaurus_client.fetch(full_url, busy_timeout=45.0)  # wait for the single browser slot instead of skipping (default 2s made concurrent sites fail)
                if result.get("html") and not result.get("challenged") and not result.get("error"):
                    print(f"[AdapterTransport] 403 persisted, real content via botasaurus_service: {full_url}")
                    return _BotasaurusResponse(full_url, result["html"])
                print(f"[AdapterTransport] botasaurus_service returned no usable content for {full_url} "
                      f"(challenged={result.get('challenged')}, error={result.get('error')})")
        except Exception as exc:
            last_exc = exc
            print(f"[AdapterTransport] botasaurus_service fallback failed for {url}: {type(exc).__name__}: {exc}")

    if resp is not None:
        return resp
    if last_exc:
        raise last_exc
    raise TransportError("No response and no exception captured")


class _BotasaurusResponse:
    """Wraps a botasaurus_service HTML result in just enough of a
    requests.Response shape for get_html()/get_json() to consume it like any
    other transport result."""

    def __init__(self, url: str, text: str):
        self.status_code = 200
        self.text = text
        self.headers: Dict[str, str] = {}
        self.url = url

    def json(self):
        try:
            return _json.loads(self.text)
        except Exception:
            import re
            import html as _html_mod
            m = re.search(r"<pre[^>]*>(.*?)</pre>", self.text, re.S)
            if m:
                return _json.loads(_html_mod.unescape(m.group(1)))
            raise


def get_json(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: int = DEFAULT_TIMEOUT,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[Any, Dict[str, str]]:
    """GETs a URL expecting a JSON body. Returns (parsed_body, response_headers).
    Raises TransportError on non-2xx or a body that isn't valid JSON."""
    hdrs = {**_DEFAULT_HEADERS, **(headers or {})}
    try:
        resp = _do_get(url, params, hdrs, timeout)
    except Exception as exc:
        raise TransportError(f"{type(exc).__name__}: {exc}") from exc

    if resp.status_code >= 400:
        raise TransportError(f"HTTP {resp.status_code} for {resp.url if hasattr(resp, 'url') else url}", status_code=resp.status_code)

    try:
        body = resp.json()
    except Exception:
        try:
            body = _json.loads(resp.text)
        except Exception as exc:
            # DIAGNOSTIC (added 2026-09-09): every parsing attempt failed --
            # print what we actually got back so this is visible in the run
            # log instead of silently becoming "0 posts found". Confirmed
            # live: a botasaurus_service fetch of a WordPress REST endpoint
            # can return HTTP 200 with real, un-challenged content that
            # still isn't parseable JSON (see this file's own historical
            # note above on mizzima.com/bdnews24.com's first test). This
            # print is the fastest way to see WHICH of those shapes we're
            # actually getting for a given domain, without guessing further.
            snippet = (resp.text or "")[:300].replace("\n", " ")
            print(f"[get_json] JSON parse failed for {url} -- response was "
                  f"{len(resp.text or '')} chars, first 300: {snippet!r}")
            raise TransportError(f"Non-JSON response from {url}: {exc}") from exc

    resp_headers = {k.lower(): v for k, v in dict(resp.headers).items()}
    return body, resp_headers


def get_html(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: int = DEFAULT_TIMEOUT,
    headers: Optional[Dict[str, str]] = None,
) -> str:
    """GETs a URL expecting an HTML body. Returns response text.
    Honors dynamic render_mode ('playwright') and auto-renders empty SPA shells.
    Raises TransportError on non-2xx."""
    from backend.site_policy import (
        fetch_rendered_html_playwright,
        get_render_mode,
        looks_like_spa_empty_html,
    )

    if get_render_mode(url) == "playwright" and not params:
        try:
            rendered = fetch_rendered_html_playwright(url)
            if rendered and len(rendered) > 200:
                return rendered
        except Exception as pw_exc:
            print(f"[AdapterTransport] Playwright fetch failed for {url}: {pw_exc}")

    hdrs = {**_HTML_HEADERS, **(headers or {})}
    try:
        resp = _do_get(url, params, hdrs, timeout)
    except Exception as exc:
        raise TransportError(f"{type(exc).__name__}: {exc}") from exc

    if resp.status_code >= 400:
        raise TransportError(f"HTTP {resp.status_code} for {url}", status_code=resp.status_code)

    text = resp.text
    if not params and looks_like_spa_empty_html(text):
        try:
            rendered = fetch_rendered_html_playwright(url)
            if rendered and len(rendered) > len(text or ""):
                return rendered
        except Exception as spa_exc:
            print(f"[AdapterTransport] SPA Playwright fallback failed for {url}: {spa_exc}")

    return text