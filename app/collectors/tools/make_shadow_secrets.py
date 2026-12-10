"""Make the shadow-run secrets directory from the real one, so no shadow feed can reach production.

Every KEY=VALUE file in SRC is copied to DST with:
  * DB targets (hosts, DSNs, URLs)   -> shadow-pg, with the lane's shadow database; sibling PORT/NAME/USER/PASSWORD
                                         of the same prefix rewritten (shadow-pg uses trust auth: dummy password "shadow")
  * OpenSearch URLs                  -> http://shadow-os:9200 (sibling user/password blanked)
  * mail hosts (SMTP_/MAIL_HOST)     -> shadow-mail:1025 (Mailpit accepts any login)
  * Twilio / SMS API credentials     -> empty
  * LOG_ARCHIVE_ENABLED              -> 0 (no log upload to remote hosts)
Everything else (scraper/provider API keys) is copied unchanged. gdelt.env is also written as gdelt.shadow.env.
Afterwards every output file is checked with the kit's shadow guard; any leak fails the tool.
Values are never printed.

usage: python tools/make_shadow_secrets.py deploy/secrets deploy/secrets-shadow
"""
from __future__ import annotations
import re, sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kit"))
from fortress_collect import shadow_guard as g   # noqa: E402
from fortress_collect import secrets as sec      # noqa: E402

LF = "\n"
ROLE_FOR_DB = {"shadow_news": "collector_news", "shadow_social": "collector_social", "shadow_flight": "collector_adsb"}
# the shadow run connects as the lane roles of fortress-deploy/db/lane_roles.sql (non-owner), so it also proves them
DB_FOR_FILE = [("social", "shadow_social"), ("adsb", "shadow_flight"), ("flight", "shadow_flight")]   # else news
SIBLINGS = {"PORT": None, "NAME": "db", "DB": "db", "DATABASE": "db", "DBNAME": "db", "USER": "user",
            "USERNAME": "user", "PASSWORD": "pw", "PASS": "pw"}


def shadow_db(fname: str) -> str:
    return next((db for key, db in DB_FOR_FILE if key in fname.lower()), "shadow_news")


def parse(text: str) -> list[tuple[str, str | None, str]]:
    """(key, value, raw_line); key None for comments/blank lines (kept as is)."""
    out = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#") or "=" not in s:
            out.append((None, None, raw)); continue
        k, _, v = s.partition("=")
        out.append((k.strip().removeprefix("export ").strip(), sec.unquote(v), raw))
    return out


def prefix_of(key: str) -> str:
    for suf in ("HOST", "DSN", "DATABASE_URL", "DB_URL", "URL"):
        if key.endswith(suf):
            return key[: -len(suf)]
    return key


def rewrite(fname: str, items: list[tuple[str | None, str | None, str]]) -> list[str]:
    db = shadow_db(fname)
    vals = {k: v for k, v, _ in items if k}
    new: dict[str, str] = {}
    db_prefixes, os_prefixes, mail_prefixes = set(), set(), set()
    for k, v in vals.items():
        if g.NOTIFY_HOST_KEY.search(k):
            new[k] = "shadow-mail"; mail_prefixes.add(prefix_of(k))
        elif "OPENSEARCH" in k and g.TARGET_KEY.search(k):
            new[k] = "http://shadow-os:9200"; os_prefixes.add(prefix_of(k))
        elif g.TARGET_KEY.search(k):
            if "://" in v:
                u = urlsplit(v); scheme = u.scheme or "postgresql"
                # keep libpq options (e.g. SATP's options=-csearch_path=raw,public: without it SATP writes into public)
                keep = "&".join(x for x in u.query.split("&") if x.split("=", 1)[0] in ("options", "sslmode", "application_name"))
                base = f"{scheme}://{ROLE_FOR_DB[db]}@shadow-pg:5432/{db}" if scheme.startswith("postgres") else f"{scheme}://shadow-pg:5432/{db}"
                new[k] = base + (f"?{keep}" if keep else "")
            elif re.search(r"(^|\s)host\s*=", v):
                opt = re.search(r"options\s*=\s*('[^']*'|\S+)", v)
                new[k] = f"host=shadow-pg port=5432 dbname={db} user={ROLE_FOR_DB[db]}" + (f" options={opt.group(1)}" if opt else "")
            else:
                new[k] = "shadow-pg"
            db_prefixes.add(prefix_of(k))
        elif g.NOTIFY_CRED_KEY.search(k):
            new[k] = ""
        elif k == "LOG_ARCHIVE_ENABLED":
            new[k] = "0"
    for k in vals:
        if k in new:
            continue
        for pfx_set, port, kind in ((db_prefixes, "5432", "db"), (mail_prefixes, "1025", "mail"), (os_prefixes, None, "os")):
            for pfx in pfx_set:
                if not pfx and kind == "db" and not k.startswith(("PG", "DB_")):
                    continue
                cand = (pfx + "PG") if pfx == "" and k.startswith("PG") else pfx
                if k.startswith(cand) and k[len(cand):].lstrip("_") in SIBLINGS:
                    role = SIBLINGS[k[len(cand):].lstrip("_")]
                    if role is None:
                        new[k] = port or vals[k]
                    elif kind == "db":
                        new[k] = {"db": db, "user": ROLE_FOR_DB[db], "pw": "shadow"}[role]   # dummy: trust auth; some code treats empty as unset
                    elif kind == "mail":
                        new[k] = "shadow" if role in ("user", "pw") else vals[k]
                    else:
                        new[k] = "" if role in ("user", "pw") else vals[k]
    lines = []
    for k, v, raw in items:
        lines.append(raw if k is None else f"{k}={new.get(k, v)}")
    return lines


def main(src: Path, dst: Path) -> int:
    dst.mkdir(parents=True, exist_ok=True)
    written = []
    for p in sorted(src.iterdir()):
        if not p.is_file() or p.name.lower().startswith("readme"):
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        if "=" not in text:                      # non env files (e.g. fc-api-token) are copied unchanged
            (dst / p.name).write_text(text, encoding="utf-8", newline=LF); written.append(p.name); continue
        out = "\n".join(rewrite(p.name, parse(text))) + "\n"
        (dst / p.name).write_text(out, encoding="utf-8", newline=LF); written.append(p.name)
        if p.name == "gdelt.env":   # LF always: bash sources this file, and a CRLF value is "1\r" (not an integer)
            (dst / "gdelt.shadow.env").write_text(out, encoding="utf-8", newline=LF); written.append("gdelt.shadow.env")
    leaks = []
    for name in written:
        p = dst / name
        if "=" not in p.read_text(encoding="utf-8", errors="replace"):
            continue
        try:
            g.check(f"file:{name}", {"F": str(p)}, dst)
        except g.ShadowLeak as e:
            leaks.append(str(e).split(": ", 2)[-1])
    print(f"shadow secrets: {len(written)} files -> {dst}")
    for l in leaks:
        print("LEAK:", l)
    return 1 if leaks else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
