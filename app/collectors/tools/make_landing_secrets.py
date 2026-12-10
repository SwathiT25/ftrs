"""Make the landing-run secrets (v2, DB_SEPARATION_PLAN S2/S3) from the shadow ones.

The shadow secrets already hold no production target (make_shadow_secrets.py + the kit's guard). This copies them with:
  * shadow-pg -> landing-pg, shadow_<db> -> landing_<db>, *.shadow.env -> *.landing.env (kit.config.to_landing)
  * every DB password (PGPASSWORD / DB_PASSWORD / password in a URL) -> a fresh random password per lane role, because
    landing-pg uses scram (shadow-pg is trust-only scratch)
and writes passwords.all (master, mounted nowhere), landing-pg.env (lane roles + puller, what the landing init sets) and app-pull.env (what the app side
needs to pull: host, port, puller password). Then every output file is checked with the kit's guard (landing hosts).
Values are never printed. Re-running keeps existing passwords (landing-pg.env is read first).

usage: python tools/make_landing_secrets.py deploy/secrets-shadow deploy/secrets-landing
"""
from __future__ import annotations
import re, secrets, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kit"))
from fortress_collect.config import to_landing          # noqa: E402
from fortress_collect import shadow_guard as g          # noqa: E402

ROLE_FOR_DB = {"landing_news": "collector_news", "landing_social": "collector_social", "landing_flight": "collector_adsb"}
PW_KEY = re.compile(r"(^PGPASSWORD$|(^|_)(PASSWORD|PASS)$)")
URL_CRED = re.compile(r"(postgres(?:ql)?://)([^:/@\s]+)(?::[^@/\s]*)?@(landing-pg)")


def read_kv(p: Path) -> dict[str, str]:
    out = {}
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip()
    return out


def main(src: Path, dst: Path) -> int:
    dst.mkdir(parents=True, exist_ok=True)
    pw_file = dst / "passwords.all"            # master copy, mounted nowhere
    pws = read_kv(pw_file)
    for role in [*ROLE_FOR_DB.values(), "collector_imagery", "appside_imagery", "app_puller", "app_controller", "landing_admin", "app_admin"]:
        pws.setdefault(f"LANE_PW_{role}", secrets.token_urlsafe(24))
    pws.setdefault("IMAGERY_RELAY_TOKEN", secrets.token_urlsafe(32))      # SICD -> relay (crawler zone)
    pws.setdefault("IMAGERY_OWNER_TOKEN", secrets.token_urlsafe(32))      # forwarder -> owner (app zone; local fake owner)
    pw_file.write_text("".join(f"{k}={v}\n" for k, v in sorted(pws.items())), encoding="utf-8", newline="\n")
    # landing-pg (crawler zone) gets only what it must set: the lane roles and the puller, never the app side's admin
    # allow-list: never an app-side secret (app_admin, appside_imagery, the owner token) in the crawler zone
    landing_keys = {f"LANE_PW_{r}" for r in [*ROLE_FOR_DB.values(), "collector_imagery", "app_puller", "app_controller", "landing_admin"]}
    (dst / "landing-pg.env").write_text("".join(f"{k}={v}\n" for k, v in sorted(pws.items()) if k in landing_keys),
                                        encoding="utf-8", newline="\n")
    for who in ("landing_admin", "app_admin"):   # the two DB containers' own superuser (POSTGRES_PASSWORD_FILE)
        (dst / f"{who.replace('_', '-')}.pw").write_text(pws[f"LANE_PW_{who}"], encoding="utf-8", newline="")
    (dst / "app-pull.env").write_text(f"LANDING_HOST=landing-pg\nLANDING_PORT=5432\nPULL_USER=app_puller\n"
                                      f"PULL_PASSWORD={pws['LANE_PW_app_puller']}\n", encoding="utf-8", newline="\n")
    # imagery (v2): the relay's landing account + token; SICD gets only the base URL and the token; the app-side
    # forwarder gets the app copy, the control writer and the owner (lanes/imagery/landing_relay, appside imagery_forward)
    def w(name: str, lines: list[str]) -> None:
        (dst / name).write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="\n")
    w("imagery-relay.env", ["PGHOST=landing-pg", "PGPORT=5432", "PGDATABASE=landing_imagery", "PGUSER=collector_imagery",
                            f"PGPASSWORD={pws['LANE_PW_collector_imagery']}", f"INGEST_DELIVERY_TOKEN={pws['IMAGERY_RELAY_TOKEN']}"])
    w("imagery-delivery.env", ["INGEST_DELIVERY_BASE_URL=http://imagery-relay:8790", f"INGEST_DELIVERY_TOKEN={pws['IMAGERY_RELAY_TOKEN']}"])
    w("imagery-owner.env", [f"OWNER_TOKEN={pws['IMAGERY_OWNER_TOKEN']}"])
    w("appside-imagery.env", ["APPSIDE_ALLOWED_HOSTS=app-pg,landing-pg,imagery-web", "PGHOST=app-pg", "PGPORT=5432",
                              "PGDATABASE=app_imagery", "PGUSER=appside_imagery", f"PGPASSWORD={pws['LANE_PW_appside_imagery']}",
                              "CONTROL_HOST=landing-pg", "CONTROL_PORT=5432", "CONTROL_DB=landing_imagery", "CONTROL_USER=app_controller",
                              f"CONTROL_PASSWORD={pws['LANE_PW_app_controller']}", "OWNER_BASE_URL=http://imagery-web:8000",
                              f"OWNER_TOKEN={pws['IMAGERY_OWNER_TOKEN']}"])
    written = []
    for f in sorted(src.iterdir()):
        if not f.is_file() or f.name == "README.md":
            continue
        text = to_landing(f.read_text(encoding="utf-8"))
        db = next((d for d in ROLE_FOR_DB if d in text), None)
        if db:
            pw = pws[f"LANE_PW_{ROLE_FOR_DB[db]}"]
            lines = []
            for line in text.splitlines():
                k, sep, v = line.partition("=")
                if sep and PW_KEY.search(k.strip()) and not k.strip().startswith(("OPENSEARCH", "SMTP", "MAIL")):
                    line = f"{k}={pw}"
                elif sep:
                    line = k + sep + URL_CRED.sub(lambda m: f"{m.group(1)}{m.group(2)}:{pw}@{m.group(3)}", v)
                lines.append(line)
            # libpq and asyncpg fall back to PGPASSWORD when a DSN has none: this covers every other DSN name the code
            # reads (e.g. SATP's audit trail DB_DSN, set password-less by the shadow overrides the landing mode reuses)
            if not any(l.startswith("PGPASSWORD=") for l in lines):
                lines.append(f"PGPASSWORD={pw}")
            text = "\n".join(lines) + "\n"
        out = dst / to_landing(f.name)
        out.write_text(text, encoding="utf-8", newline="\n")
        written.append(out)
    # the kit's guard, landing hosts: nothing may point at production or at the shadow scratch DB
    bad = []
    for p in written:
        try:
            g.check(p.name, g._parse_env_file(p), dst, allowed=g.DEFAULT_LANDING_HOSTS)
        except g.ShadowLeak as e:
            bad.append(str(e))
    if bad:
        print("\n".join(bad)); return 1
    print(f"wrote {len(written)} landing secret files + landing-pg.env + app-pull.env to {dst} (values not shown)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__); sys.exit(2)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
