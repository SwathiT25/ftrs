import re, json, urllib.parse, urllib.request, html, sys
from concurrent.futures import ThreadPoolExecutor
B = "https://aim-india.aai.aero/eaip/eaip-v2-10-2026/eAIP/"
files = [l.strip() for l in open("enr3.txt") if l.strip() and l.strip() != "IN-ENR 3.0-en-GB.html"]
COORD = re.compile(r"(\d{2})(\d{2})(\d{2}(?:\.\d+)?)\s*([NS])\s*(\d{3})(\d{2})(\d{2}(?:\.\d+)?)\s*([EW])")
def dd(d, m, s, h):
    v = int(d) + int(m) / 60 + float(s) / 3600
    return -v if h in "SW" else v
def get(f):
    for i in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(B + urllib.parse.quote(f), headers={"User-Agent": "Mozilla/5.0"}), timeout=60) as r:
                return f, r.read().decode("utf-8", "replace")
        except Exception as e:
            err = str(e)
    return f, None
def parse(f, raw):
    t = re.sub(r"<[^>]*>", "\n", raw)
    t = html.unescape(t).replace("\xa0", " ")
    lines = [l.strip() for l in t.split("\n") if l.strip()]
    text = "\n".join(lines)
    desig = re.findall(r"^([A-Z]{1,2}\d{1,3}[A-Z]?) \(([^)]*)\)", text, re.M)
    pts = []
    for m in COORD.finditer(text):
        pts.append((round(dd(m[1], m[2], m[3], m[4]), 5), round(dd(m[5], m[6], m[7], m[8]), 5)))
        # waypoint name = nearest preceding line that looks like a name
    widths = re.findall(r"^(\d{1,2}) NM$", text, re.M)
    return {"file": f, "designators": desig, "points": pts, "widths_nm": widths}
out = []
with ThreadPoolExecutor(8) as ex:
    for n, (f, raw) in enumerate(ex.map(get, files), 1):
        if raw is None:
            out.append({"file": f, "error": True}); continue
        out.append(parse(f, raw))
        if n % 50 == 0: print(n, len(files), flush=True)
json.dump(out, open("in_routes_raw.json", "w"))
print("DONE", len(out), sum(1 for o in out if o.get("error")), flush=True)
