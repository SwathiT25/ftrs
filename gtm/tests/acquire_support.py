"""Helpers for the acquisition tests: fake GDELT files, a fake HTTP session, a throwaway raw schema."""

import contextlib
import hashlib
import io
import secrets
import zipfile

import psycopg

from gtm.acquire.schema import SCHEMAS

BASE_URL = "http://data.gdeltproject.org/gdeltv2/"


def zip_name(ts, ftype):
    return f"{ts}.{ftype}." + ("csv" if ftype == "gkg" else "CSV") + ".zip"


def make_row(ftype, key, **over):
    """one valid tab-separated row; `key` becomes the primary key / mention identifier"""
    names = [c.lower() for c in SCHEMAS[ftype]]
    vals = {n: "x" for n in names}
    if ftype == "export":
        vals.update(globaleventid=str(key), dateadded="20261106120000", actiongeo_type="3", eventrootcode="14")
    elif ftype == "mentions":
        vals.update(globaleventid=str(key), mentionidentifier=f"http://a/{key}", mentiontimedate="20261106120000")
    else:
        vals.update(gkgrecordid=f"{key}-0", v2documentidentifier=f"http://a/{key}", v2_1date="20261106120000")
    vals.update({k.lower(): v for k, v in over.items()})
    return "\t".join(vals[n] for n in names)


def make_zip(ftype, keys, bad_rows=()):
    lines = [make_row(ftype, k) for k in keys] + list(bad_rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"member.{ftype}.csv", "\n".join(lines) + "\n")
    return buf.getvalue()


def entry(ts, ftype, body):
    """(ts, ftype, size, md5, url, zip_name) for a body, as masterlist.parse_line would return"""
    z = zip_name(ts, ftype)
    return ts, ftype, len(body), hashlib.md5(body).hexdigest(), BASE_URL + z, z


def masterlist_line(e):
    return f"{e[2]} {e[3]} {e[4]}"


class Resp:
    def __init__(self, body=b"", status=200, headers=None):
        self.content, self.status_code, self.headers = body, status, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def iter_content(self, n):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]


class FakeSession:
    """url -> body (or a callable). Unknown URLs are 404."""

    def __init__(self, routes=None):
        self.routes, self.calls = routes or {}, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        r = self.routes.get(url)
        if r is None:
            return Resp(status=404)
        r = r(kw) if callable(r) else r
        return r if isinstance(r, Resp) else Resp(r)


@contextlib.contextmanager
def raw_stage(dsn):
    """throwaway committed schema for raw tables; name always starts with tmc_stage_raw and is dropped on exit"""
    name = f"tmc_stage_raw{secrets.token_hex(4)}"
    assert name.startswith("tmc_stage_") and name not in ("raw", "tmc")
    try:
        yield name
    finally:
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")
