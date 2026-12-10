"""Baidu Image acjson client.

Endpoint: https://image.baidu.com/search/acjson   (tn=resultjson_com, ipn=rj)
Chinese keywords are sent UTF-8 (ie=utf-8 / oe=utf-8, requests percent-encodes).
objURL / fromURL come back obfuscated and are decoded here.
"""
import hashlib
import json
import random
import re
import time
from datetime import datetime
from urllib.parse import quote

import requests

ACJSON_URL = "https://image.baidu.com/search/acjson"
HOME_URL = "https://image.baidu.com/"

_STR_TABLE = {"_z2C$q": ":", "_z&e3B": ".", "AzdH3F": "/"}
_CHAR_TABLE = {
    "w": "a", "k": "b", "v": "c", "1": "d", "j": "e", "u": "f", "2": "g", "i": "h",
    "t": "i", "3": "j", "h": "k", "s": "l", "4": "m", "g": "n", "5": "o", "r": "p",
    "q": "q", "6": "r", "f": "s", "p": "t", "7": "u", "e": "v", "o": "w", "8": "1",
    "d": "2", "n": "3", "9": "4", "c": "5", "m": "0", "0": "6", "b": "7", "l": "8",
    "a": "9",
}
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


class BlockedError(Exception):
    """Baidu returned a captcha / anti-spider / non-JSON response (or the network failed).

    `network` is True when no usable HTTP response came back at all (timeout, DNS, VPN down).
    """

    def __init__(self, message="", network=False):
        super().__init__(message)
        self.network = network


def decode_baidu_url(url):
    """Decode Baidu's obfuscated objURL/fromURL. Plain http(s) URLs pass through."""
    if not url:
        return ""
    if url.startswith("http"):
        return url
    for k, v in _STR_TABLE.items():
        url = url.replace(k, v)
    return "".join(_CHAR_TABLE.get(c, c) for c in url)


def parse_acjson(text):
    """acjson sometimes has invalid escapes (\\' etc.) - parse tolerantly."""
    text = text.replace("\\'", "'")
    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        cleaned = re.sub(r'\\(?!["\\/bfnrtu])', "", text)
        return json.loads(cleaned, strict=False)


def _strip_tags(s):
    return re.sub(r"<[^>]+>", "", s or "").strip()


def _to_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _parse_time(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt)
        except ValueError:
            continue
    return None


def build_record(item, keyword_original, keyword_zh, category, run_id, collected_time):
    """Turn one acjson item into a flat record; None if it has no usable URL."""
    rep = (item.get("replaceUrl") or [{}])[0] or {}
    image_url = decode_baidu_url(item.get("objURL")) or rep.get("ObjURL", "")
    thumb = item.get("thumbURL", "")
    if not (image_url or thumb):
        return None
    page_url = decode_baidu_url(item.get("fromURL")) or rep.get("FromURL", "")
    title = _strip_tags(item.get("fromPageTitleEnc") or item.get("fromPageTitle"))
    key_url = image_url or thumb
    return {
        "run_id": run_id,
        "image_hash": hashlib.sha1(key_url.encode("utf-8")).hexdigest(),
        "image_url": image_url,
        "thumb_url": thumb,
        "middle_url": item.get("middleURL", ""),
        "hover_url": item.get("hoverURL", ""),
        "source_page_url": page_url,
        "source_page_title": title,
        "source_site": item.get("fromURLHost") or item.get("os") or "",
        "image_type": item.get("type", ""),
        "width": _to_int(item.get("width")),
        "height": _to_int(item.get("height")),
        "keyword_original": keyword_original,
        "keyword_chinese": keyword_zh,
        "category": category,
        "posted_time": _parse_time(item.get("bdImgnewsDate")),
        "local_path": None,
        "collected_time": collected_time,
        "raw_data": item,
    }


class BaiduImageClient:
    def __init__(self, logger, run_logger, max_retries=3, delay=(2.0, 4.5), proxy=None):
        self.logger = logger
        self.run_logger = run_logger
        self.max_retries = max_retries
        self.delay = delay
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA,
            "Accept": "text/plain, */*; q=0.01",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "X-Requested-With": "XMLHttpRequest",
        })
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})
        self._warmed = False

    def preflight(self):
        """Quick reachability check. Returns None if OK, else the exception."""
        try:
            self.session.get(HOME_URL, timeout=(8, 12))
            self._warmed = True
            return None
        except requests.RequestException as e:
            return e

    def _warm_up(self):
        if self._warmed:
            return
        try:
            self.session.get(HOME_URL, timeout=(8, 15))   # collects BAIDUID cookies
        except requests.RequestException as e:
            self.logger.warning("Warm-up request failed: %s", e)
        self._warmed = True

    def _sleep(self):
        time.sleep(random.uniform(*self.delay))

    def fetch_page(self, word, pn=0, rn=30):
        """Return list of raw items for one acjson page. Raises BlockedError."""
        self._warm_up()
        params = {
            "tn": "resultjson_com", "logid": str(random.randint(10**18, 10**19 - 1)),
            "ipn": "rj", "ct": "201326592", "is": "", "fp": "result", "fr": "",
            "word": word, "queryWord": word, "cl": "2", "lm": "-1",
            "ie": "utf-8", "oe": "utf-8", "adpicid": "", "st": "-1", "z": "",
            "ic": "0", "hd": "", "latest": "", "copyright": "", "s": "", "se": "",
            "tab": "", "width": "", "height": "", "face": "0", "istype": "2",
            "qc": "", "nc": "1", "expermode": "", "nojc": "", "isAsync": "",
            "pn": str(pn), "rn": str(rn), "gsm": format(pn, "x"),
            str(int(time.time() * 1000)): "",
        }
        # Header values must be ASCII -> percent-encode the Chinese word
        headers = {"Referer": f"https://image.baidu.com/search/index?tn=baiduimage&word={quote(word)}"}
        last_err = None
        for attempt in range(1, self.max_retries + 1):
            self.run_logger.increment_api_requests()
            try:
                resp = self.session.get(ACJSON_URL, params=params, headers=headers, timeout=(10, 20))
                resp.encoding = "utf-8"
                self.logger.info("GET acjson word=%s pn=%s -> %s", word, pn, resp.status_code)
                if resp.status_code in (403, 412, 429) or resp.status_code >= 500:
                    raise BlockedError(f"HTTP {resp.status_code}")
                body = resp.text
                if body.lstrip().startswith("<") or "wappass" in body:
                    raise BlockedError("captcha / HTML response")
                data = parse_acjson(body)
                if data.get("antiFlag"):
                    raise BlockedError("antiFlag: " + str(data.get("message", "")))
                return [i for i in (data.get("data") or []) if i]
            except (BlockedError, requests.RequestException, ValueError) as e:
                last_err = e
                self.logger.warning("Attempt %s/%s failed for %r: %s",
                                    attempt, self.max_retries, word, e)
                self.run_logger.warning(f"acjson retry: {type(e).__name__}")
                time.sleep(min(60, 5 * attempt * attempt) + random.random() * 2)
        raise BlockedError(str(last_err), network=isinstance(last_err, requests.RequestException))

    def sleep_between_requests(self):
        self._sleep()

    def download(self, url, dest_dir, name):
        """Best-effort image download. Returns local path or None."""
        try:
            r = self.session.get(url, timeout=25, stream=True,
                                 headers={"Referer": "https://image.baidu.com/"})
            if r.status_code != 200 or "image" not in r.headers.get("Content-Type", ""):
                return None
            ext = r.headers["Content-Type"].split("/")[-1].split(";")[0].replace("jpeg", "jpg")
            dest_dir.mkdir(parents=True, exist_ok=True)
            path = dest_dir / f"{name}.{ext}"
            size = 0
            with open(path, "wb") as f:
                for chunk in r.iter_content(65536):
                    size += len(chunk)
                    if size > 15 * 1024 * 1024:
                        f.close(); path.unlink(missing_ok=True); return None
                    f.write(chunk)
            return str(path)
        except Exception:
            return None