"""WhatsApp channels (PIB Fact Check, Factly, Newschecker, India Today Fact Check): scrape as far
back as WhatsApp still serves (target: 3 years). Selenium + own copy of the logged-in Chrome profile
(same approach as vendor/whatsapp/whatsapp_scraper.py, but harvests incrementally while scrolling
and parses real timestamps from data-pre-plain-text). No DB. Writes raw/whatsapp_<site>.jsonl.

usage: run_whatsapp.py [site ...]      (default: all whatsapp sources)
"""
import hashlib, re, sys, time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common, wa_common as w
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from langdetect import detect

LOGF = (HERE / "logs" / "whatsapp.log").open("a", encoding="utf-8")
def log(*a):
    m = f"{datetime.now():%H:%M:%S} " + " ".join(str(x) for x in a)
    print(m, flush=True); LOGF.write(m + "\n"); LOGF.flush()

CUTOFF = common.start_date_utc().replace(tzinfo=timezone.utc)
PRE_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([ap]\.?m\.?)?,\s*(\d{1,2})/(\d{1,2})/(\d{4})\]", re.I)

HARVEST_JS = """
return Array.from(document.querySelectorAll('div.focusable-list-item')).map(m => {
  const c = m.querySelector('[data-pre-plain-text]');
  const pre = c ? c.getAttribute('data-pre-plain-text') : null;
  let text = '';
  const st = m.querySelector('span.selectable-text.copyable-text') || m.querySelector('span.selectable-text');
  if (st) text = st.innerText;
  const img = m.querySelector('img[alt]');
  const alt = img ? (img.getAttribute('alt') || '') : '';
  const hrefs = Array.from(m.querySelectorAll('a[href^="http"]')).map(a => a.href);
  const kinds = Array.from(m.querySelectorAll('[data-testid]')).map(e => e.getAttribute('data-testid'))
      .filter(k => /image|video|audio|document|sticker|gif|poll/.test(k));
  return {pre: pre, text: text, alt: alt, hrefs: hrefs, kinds: kinds};
});
"""
SCROLLER_JS = """
const els = document.querySelectorAll('div[data-scrolltracepolicy="wa.web.conversation.messages"]');
return els.length ? els[0] : null;
"""


def parse_pre(pre):
    m = PRE_RE.search(pre or "")
    if not m:
        return None
    hh, mm, ss, ap, dd, mo, yy = m.groups()
    h = int(hh)
    if ap:
        ap = ap.replace(".", "").lower()
        h = h % 12 + (12 if ap == "pm" else 0)
    try:
        return datetime(int(yy), int(mo), int(dd), h, int(mm), int(ss or 0)).astimezone(timezone.utc)  # naive = host-local
    except ValueError:
        return None


def open_channel(d, name):
    d.find_elements(By.XPATH, w.XP["channels_tab"][0])[0].click(); time.sleep(2)
    box = next(e for xp in w.XP["search_boxes"] for e in d.find_elements(By.XPATH, xp)[:1])
    try:
        box.click()
    except Exception:   # overlapped by the open chat pane: JS click (same fallback as the vendored scraper)
        d.execute_script("arguments[0].click();", box)
    box.send_keys(Keys.CONTROL + "a"); box.send_keys(Keys.DELETE); box.send_keys(name)
    hits = []
    for _ in range(10):   # poll up to ~20s for the result list to render
        time.sleep(2)
        hits = d.find_elements(By.XPATH, f"//div[@role='listitem'][.//span[@title={_q(name)}]]")
        if hits:
            break
    if not hits:
        raise RuntimeError(f"channel '{name}' not found in search")
    log(f"[{name}] {len(hits)} exact-title result(s); opening the first")
    hits[0].click(); time.sleep(6)
    hdr = d.find_elements(By.XPATH, "//header//span[@title]")
    log(f"[{name}] header: {[h.get_attribute('title') for h in hdr][:3]}")


def _q(s):
    return "'" + s.replace("'", "\\'") + "'"


def _key(name, dt, text):
    return hashlib.md5(f"{name}|{dt.isoformat()}|{text[:300]}".encode()).hexdigest()


def _harvest(d, name, found):
    items = d.execute_script(HARVEST_JS)
    for i in items:
        dt = parse_pre(i["pre"])
        if not dt:
            continue
        text = (i["text"] or i["alt"] or "").strip().strip("\u202a\u202c")
        k = _key(name, dt, text)
        if k not in found:
            found[k] = dict(dt=dt, text=text, hrefs=i["hrefs"], kinds=i["kinds"])
    return len(items)


def scrape_channel(d, name):
    """The list is virtualised (only messages near the viewport exist in the DOM), so walk upward
    from the bottom in ~viewport steps, harvesting at every step. At the top WhatsApp lazily loads
    older history (scrollHeight grows); restore position and keep walking until nothing more loads."""
    open_channel(d, name)
    get_sc = lambda: d.execute_script(SCROLLER_JS)
    sc = get_sc()
    if sc is None:
        raise RuntimeError("message scroller not found")
    found, steps, top_idle = {}, 0, 0
    STEP = 650
    while True:
        steps += 1
        dom = _harvest(d, name, found)
        oldest = min((v["dt"] for v in found.values()), default=None)
        if steps % 25 == 1:
            log(f"[{name}] step {steps}: {len(found)} msgs, oldest {oldest:%Y-%m-%d}" if oldest else f"[{name}] step {steps}: 0 msgs")
        if oldest and oldest < CUTOFF:
            log(f"[{name}] reached 3-year cutoff ({len(found)} msgs)"); break
        sc = get_sc() or sc
        top, h = d.execute_script("return [arguments[0].scrollTop, arguments[0].scrollHeight]", sc)
        if top > 5:
            d.execute_script("arguments[0].scrollTop = Math.max(0, arguments[0].scrollTop - arguments[1]);", sc, STEP)
            time.sleep(0.9)
            continue
        # at the top: wait for older history to load
        grew = False
        for _ in range(8):
            time.sleep(1.5)
            _harvest(d, name, found)
            h2 = d.execute_script("return arguments[0].scrollHeight", get_sc() or sc)
            if h2 > h + 20:
                grew = True
                break
        if grew:
            top_idle = 0
            sc = get_sc() or sc
            # keep our place: jump to where the previous top now sits, then continue upward
            d.execute_script("arguments[0].scrollTop = Math.max(0, arguments[1]);", sc, h2 - h)
            time.sleep(1.0)
            continue
        top_idle += 1
        if top_idle >= 3:
            log(f"[{name}] nothing older loads -> oldest available {oldest:%Y-%m-%d}, {len(found)} msgs" if oldest else f"[{name}] nothing loaded")
            break
        d.execute_script("arguments[0].scrollTop = 200;", sc); time.sleep(1.5)
        d.execute_script("arguments[0].scrollTop = 0;", sc)
    return found


def main(only):
    d = w.start_driver()
    try:
        if not w.wait_logged_in(d):
            sys.exit("WhatsApp Web logged out (QR shown) - session copy not usable")
        time.sleep(8)
        for pf, site, name in common.SOURCES:
            if pf != "whatsapp" or (only and site not in only):
                continue
            log(f"=== {name} ({site})")
            try:
                found = scrape_channel(d, name)
            except Exception as e:
                log(f"[{name}] ERROR {type(e).__name__}: {e}"); continue
            recs = []
            for v in sorted(found.values(), key=lambda v: v["dt"]):
                if v["dt"] < CUTOFF:
                    continue
                text = v["text"]
                try:
                    lang = detect(text) if len(text) > 3 else ""
                except Exception:
                    lang = ""
                ids = hashlib.md5(f"{name}|{v['dt'].isoformat()}|{text[:300]}".encode()).hexdigest()[:16]
                links = [h for h in dict.fromkeys(v["hrefs"]) if "web.whatsapp.com" not in h]
                recs.append(common.build_record(
                    platform="whatsapp", site=site, native_id=ids, url="", text=text,
                    published=v["dt"].isoformat(timespec="seconds"), lang=lang, author=name,
                    external_links=links, extra={"media": sorted(set(v["kinds"]))}))
            p = common.write_raw(f"whatsapp_{site}", recs)
            log(f"[{name}] saved {len(recs)} messages -> {p.name}")
    finally:
        d.quit()

main(set(sys.argv[1:]))
