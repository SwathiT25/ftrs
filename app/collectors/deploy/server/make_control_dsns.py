"""Set the app's control-channel connections in backend/.env: app_controller on each lane's landing DB through the links
relay. Prints no secret. Usage: python3 make_control_dsns.py <landing-pg.env> <backend/.env> [host:port]
  TS_CONTROL_DSN      -> landing_news    (News Monitoring -> KeywordScout)
  CONTROL_SOCIAL_DSN  -> landing_social  (Social Monitoring -> crawler targets)
  ADSB_CONTROL_DSN    -> landing_flight  (ADS-B aircraft photos)"""
import sys
from urllib.parse import quote

lp, be = sys.argv[1], sys.argv[2]
hostport = sys.argv[3] if len(sys.argv) > 3 else "links:5432"
kv = dict(l.rstrip("\r\n").split("=", 1) for l in open(lp) if "=" in l and not l.startswith("#"))
pw = quote(kv["LANE_PW_app_controller"], safe="")
want = {"TS_CONTROL_DSN": "landing_news", "CONTROL_SOCIAL_DSN": "landing_social", "ADSB_CONTROL_DSN": "landing_flight"}
lines = [l for l in open(be).read().splitlines() if l.split("=", 1)[0] not in want]
lines += [f"{k}=postgresql://app_controller:{pw}@{hostport}/{db}" for k, db in want.items()]
open(be, "w").write("\n".join(lines) + "\n")
for k, db in want.items():
    print(f"{k} -> {hostport}/{db} as app_controller")
