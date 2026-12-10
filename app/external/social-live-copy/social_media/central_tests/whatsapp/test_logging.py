import os, sys, logging
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from _b_helpers import *
from datetime import datetime
import traceback
from central_logging.run_scope import central_run, report_run

logger = logging.getLogger("whatsapp_scraper"); logger.setLevel(logging.DEBUG)
state = {"channels": ["a", "b", "c"], "fail": set(), "boom": False, "recorded": None}


class Drv:
    def refresh(self): pass


def load_channels():
    if state["boom"]:
        raise RuntimeError("DB down boom")
    return state["channels"]


def open_channel(n):
    if n in state["fail"]:
        raise ValueError(f"cannot open {n}")


existing_data = []
def scrape_channel(n): existing_data.append(n)
ns = dict(central_run=central_run, report_run=report_run, logger=logger, datetime=datetime, traceback=traceback,
          PIPELINE_NAME="whatsapp_channel_monitor", load_channels=load_channels, existing_data=existing_data,
          open_channel=open_channel, scrape_channel=scrape_channel, driver=Drv(),
          driver_is_alive=lambda: True, restart_driver=lambda: True,
          record_pipeline_run=lambda s: state.__setitem__("recorded", s))
ns["_keep_decorators"] = True
extract_funcs(f"{SM}/whatsapp/whatsapp_scraper.py", ["run_crawler"], ns)
run_crawler = ns["run_crawler"]


def latest_run_id(since):
    c = db(); cur = c.cursor()
    cur.execute("select run_id::text from scraper_runs where platform='whatsapp' and started_at>=%s order by started_at desc limit 1", (since,))
    r = cur.fetchone(); c.close(); return r[0]

from datetime import timezone
ids = []
# 1) success
t0 = datetime.now(timezone.utc); run_crawler(); rid = latest_run_id(t0); ids.append(rid)
r = run_row(rid)
check(r[1] == "SUCCESS" and r[2:7] == (3, 3, 3, 3, 0), f"whatsapp success row {r}")
# 2) one channel fails -> PARTIAL, ERROR line (logger.error from the scraper reaches the central log)
state["fail"] = {"b"}; del existing_data[:]
t0 = datetime.now(timezone.utc); run_crawler(); rid = latest_run_id(t0); ids.append(rid)
r = run_row(rid)
check(r[1] == "PARTIAL" and r[7] == 1 and r[3] == 3, f"whatsapp partial row {r}")
check(any(e[1] == "ERROR" and "Channel Error: b" in e[2] for e in entries(rid)), "whatsapp: scraper logger.error reaches platform_log_entries")
check(any(e[1] == "WARNING" or e[1] == "INFO" for e in entries(rid)), "whatsapp: INFO lines mirrored")
# 3) all fail -> FAILED
state["fail"] = {"a", "b", "c"}
t0 = datetime.now(timezone.utc); run_crawler(); rid = latest_run_id(t0); ids.append(rid)
check(run_row(rid)[1] == "FAILED", "whatsapp: all channels failed -> FAILED")
# 4) crash: exception propagates unchanged, run FAILED
state["boom"] = True
t0 = datetime.now(timezone.utc)
try:
    run_crawler(); raised = None
except RuntimeError as e:
    raised = e
rid = latest_run_id(t0); ids.append(rid)
check(raised is not None and str(raised) == "DB down boom", "whatsapp: exception propagates unchanged")
check(run_row(rid)[1] == "FAILED", "whatsapp: crash marks run FAILED")
lines = month_file_lines("whatsapp", "whatsapp")
check(len(lines) > 0 and any("Channel Error: b" in str(l.get("message")) for l in lines), f"whatsapp: monthly file under temp root ({len(lines)} lines)")
check(all(e[0] == "whatsapp" for i in ids for e in entries(i)), "whatsapp: platform column = whatsapp")
cleanup(ids)
finish()
