"""Draw-geofence features against a RUNNING stack (user areas, effective dates/times, import incl. KMZ, owner/admin rules, Excel report, AREA export).
Creates and deletes its own areas; nothing else is touched. Run from backend/ (needs backend/.env for the platform accounts):

    GF_BASE=http://localhost:3003/api/adsb/api GF_USER=35 GF_ADMIN=43 python -m scripts.adsb_geofence_api_scenario

GF_USER / GF_OTHER are ordinary accounts (ids in app_users), GF_ADMIN an admin."""
import base64, datetime as dt, io, json, os, sys, urllib.error, urllib.request, zipfile
from dotenv import load_dotenv
load_dotenv('.env')
from auth.security import create_access_token
from adsb_backend import alert_config as ac

BASE = os.environ.get("GF_BASE", "http://localhost:3003/api/adsb/api")
USER, ADMIN = int(os.environ.get("GF_USER", "35")), int(os.environ.get("GF_ADMIN", "43"))
OTHER = int(os.environ.get("GF_OTHER", "0")) or None
plat = ac.platform_users(force=True)
TOK = {i: create_access_token(user_id=i, username=plat[i]["username"], role=plat[i]["role"])[0] for i in [USER, ADMIN] + ([OTHER] if OTHER else [])}
results, created = [], []


def call(uid, method, path, body=None, raw=False):
    req = urllib.request.Request(BASE + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + TOK[uid], "Content-Type": "application/json"})
    try:
        r = urllib.request.urlopen(req, timeout=150)
        d = r.read()
        return r.status, (d if raw else json.loads(d))
    except urllib.error.HTTPError as e:
        d = e.read()
        try:
            return e.code, json.loads(d)
        except ValueError:
            return e.code, d


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   -> {detail}"))


b64 = lambda b: base64.b64encode(b).decode()
today = dt.datetime.now(dt.timezone.utc).date()
fut = (today + dt.timedelta(days=5)).strftime("%d/%m/%Y")
past = (today - dt.timedelta(days=5)).strftime("%d/%m/%Y")
ST = {"events": ["enter"], "categories": ["any"], "notify_email": False}
try:
    # ── create, schedule rules ────────────────────────────────────────────────────────────────────────────────────────
    s, d = call(USER, "POST", "/user-areas", {"name": "GF past", "shape": "circle", "lat": 28.6, "lon": 77.2, "radius_km": 20, "settings": ST,
                                              "schedule": {"dates": [past], "start": "10:00", "end": "13:00", "tz": "IST"}})
    check("dates already over are refused", s == 400 and "past" in str(d), (s, d))
    s, d = call(USER, "POST", "/user-areas", {"name": "GF half", "shape": "circle", "lat": 28.6, "lon": 77.2, "radius_km": 20, "schedule": {"dates": [fut], "start": "10:00"}})
    check("a start time without an end is refused", s == 400 and "both" in str(d), (s, d))
    s, d = call(USER, "POST", "/user-areas", {"name": "GF circle", "shape": "circle", "lat": 28.6, "lon": 77.2, "radius_km": 20, "settings": ST,
                                              "schedule": {"dates": [fut], "start": "10:00", "end": "13:00", "tz": "IST"}})
    a = d.get("area", {})
    check("circle with a window is created, upcoming, text readable", s == 200 and a.get("schedule_status") == "upcoming" and a.get("schedule_text") == f"{fut}, 10:00–13:00 IST", (s, d))
    cid = a["id"]; created.append(cid)
    s, d = call(USER, "PATCH", f"/user-areas/{cid}", {"schedule": None})
    check("schedule can be cleared (always active)", s == 200 and d["area"]["schedule_status"] == "always" and d["area"]["schedule"] is None, (s, d))
    s, d = call(USER, "PATCH", f"/user-areas/{cid}", {"schedule": {"dates": f"{fut} to {fut}", "tz": "UTC"}})
    check("whole dates in UTC, dates given as text", s == 200 and d["area"]["schedule_text"] == f"{fut}, whole days (UTC)", (s, d))
    s, d = call(USER, "POST", "/user-areas", {"name": "GF bow", "shape": "polygon", "coordinates": [[0, 0], [2, 2], [2, 0], [0, 2]]})
    check("an outline that crosses itself is refused", s == 400 and "crosses itself" in str(d), (s, d))
    s, d = call(USER, "POST", "/user-areas", {"name": "GF poly", "shape": "polygon", "coordinates": [[86.1, 41.8], [86.35, 41.8], [86.35, 41.6], [86.1, 41.6]], "settings": ST})
    check("polygon is created", s == 200 and d["area"]["shape"] == "polygon", (s, d))
    pid = d["area"]["id"]; created.append(pid)

    # ── import (CSV with schedules, KMZ, bad files) ───────────────────────────────────────────────────────────────────
    csv = (f"name,type,center_lat,center_lon,radius_km,polygon,effective_dates,start_time,end_time,timezone\nGF own,circle,10,20,5,,{fut},0900,1000,IST\nGF plain,circle,10,20,5,,,,,\n").encode()
    s, d = call(USER, "POST", "/user-areas/import/preview", {"filename": "a.csv", "content_b64": b64(csv), "tz": "UTC"})
    check("preview reads the schedule of a row and leaves the other empty", s == 200 and d["areas"][0]["schedule_text"] == f"{fut}, 09:00–10:00 IST" and d["areas"][1]["schedule_text"] is None, (s, d))
    s, d = call(USER, "POST", "/user-areas/import", {"filename": "a.csv", "content_b64": b64(csv), "settings": ST, "schedule": {"dates": [fut], "tz": "IST"}})
    texts = [x["schedule_text"] for x in d.get("areas", [])]
    created += [x["id"] for x in d.get("areas", [])]
    check("import: the file's own schedule wins, the default fills the rest", s == 200 and texts == [f"{fut}, 09:00–10:00 IST", f"{fut}, whole days (IST)"], (s, d))
    kml = f'<kml><Placemark><name>K</name><TimeSpan><begin>{today.isoformat()}</begin><end>{(today + dt.timedelta(days=6)).isoformat()}</end></TimeSpan><Polygon><outerBoundaryIs><LinearRing><coordinates>70,10 71,10 71,11 70,11 70,10</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></kml>'.encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("doc.kml", kml)
        z.writestr("img/x.png", b"x" * 50)
    s, d = call(USER, "POST", "/user-areas/import/preview", {"filename": "a.kmz", "content_b64": b64(buf.getvalue()), "tz": "UTC"})
    check("KMZ is read and its TimeSpan becomes the dates", s == 200 and len(d["areas"]) == 1 and len(d["areas"][0]["schedule"]["dates"]) == 7, (s, d))
    s, d = call(USER, "POST", "/user-areas/import/preview", {"filename": "a.kml", "content_b64": b64(b'<!DOCTYPE x [<!ENTITY a "b">]><kml/>')})
    check("KML with a DOCTYPE is refused", s == 400 and "DOCTYPE" in str(d), (s, d))
    s, d = call(USER, "POST", "/user-areas/import/preview", {"filename": "a.shp", "content_b64": b64(b"abc")})
    check("an unknown file type is refused", s == 400, (s, d))
    for fmt in ("csv", "xlsx", "geojson", "kml", "kmz"):
        s, data = call(USER, "GET", f"/user-areas/template?format={fmt}", raw=True)
        s2, d2 = call(USER, "POST", "/user-areas/import/preview", {"filename": f"t.{fmt}", "content_b64": b64(data)}) if s == 200 else (s, data)
        check(f"template {fmt} downloads and imports cleanly", s == 200 and s2 == 200 and not d2["errors"] and any(x["schedule"] for x in d2["areas"]), (s, s2, d2 if s2 != 200 else d2["errors"]))

    # ── who may do what ───────────────────────────────────────────────────────────────────────────────────────────────
    s, d = call(ADMIN, "GET", "/user-areas")
    check("an admin's normal list holds only their own areas", s == 200 and all(x["id"] not in created for x in d["areas"]), (s, d))
    s, d = call(ADMIN, "GET", "/user-areas?all=true")
    check("an admin can review everyone's areas", s == 200 and {cid, pid} <= {x["id"] for x in d["areas"]}, (s, d))
    check("an admin cannot change another user's area", call(ADMIN, "PATCH", f"/user-areas/{cid}", {"name": "x"})[0] == 404 and call(ADMIN, "DELETE", f"/user-areas/{cid}")[0] == 404)
    if OTHER:
        s, d = call(OTHER, "GET", "/user-areas")
        check("another user does not see them", s == 200 and not ({cid, pid} & {x["id"] for x in d["areas"]}), (s, d))
        check("another user cannot change or export them", call(OTHER, "PATCH", f"/user-areas/{cid}", {"name": "x"})[0] == 404 and call(OTHER, "GET", f"/user-areas/{cid}/report", raw=True)[0] == 404)

    # ── Excel report ──────────────────────────────────────────────────────────────────────────────────────────────────
    from openpyxl import load_workbook
    s, d = call(USER, "POST", "/user-areas", {"name": "GF report", "shape": "circle", "lat": -20.5, "lon": 117.7, "radius_km": 300, "settings": ST,
                                              "schedule": {"dates": [today.isoformat()], "start": "00:00", "end": "23:59", "tz": "UTC"}})
    rid = d["area"]["id"]; created.append(rid)
    s, data = call(USER, "GET", f"/user-areas/{rid}/report", raw=True)
    sheets = load_workbook(io.BytesIO(data), read_only=True).sheetnames if s == 200 else None
    check("report: Excel with Summary, Active periods, Aircraft, Observations, Anomalies", sheets == ["Summary", "Active periods", "Aircraft", "Observations", "Anomalies"], (s, sheets))
    check("report: an admin can read it", call(ADMIN, "GET", f"/user-areas/{rid}/report", raw=True)[0] == 200)
    s, data = call(USER, "GET", f"/user-areas/{cid}/report", raw=True)       # upcoming: nothing yet, but a valid file with a note
    wb = load_workbook(io.BytesIO(data), read_only=True) if s == 200 else None
    summary = dict(r[:2] for r in wb["Summary"].iter_rows(values_only=True)) if wb else {}
    check("report of a geofence that has not started: empty file with a note", wb is not None and "not been effective yet" in str(summary.get("Note")), (s, summary))

    # ── AREA tool export ──────────────────────────────────────────────────────────────────────────────────────────────
    flights = [{"hex": "800333", "callsign": "TEST1", "lat": 25.0, "lon": 85.0, "alt_baro": 18000, "timestamp": dt.datetime.now(dt.timezone.utc).isoformat()}]
    s, data = call(USER, "POST", "/area-export", {"name": "Polygon", "points": [[26.86, 82.57], [25.56, 88.11], [21.17, 86.62]], "area_km2": 1000, "perimeter_km": 100, "flights": flights}, raw=True)
    names = sorted(zipfile.ZipFile(io.BytesIO(data)).namelist()) if s == 200 else None
    check("AREA export: ZIP with polygon, Excel, aircraft GeoJSON, README (no CSV)", names == ["Polygon_aircraft.geojson", "Polygon_aircraft.xlsx", "Polygon_polygon.geojson", "README.txt"], (s, names))
finally:
    for i in created:
        call(USER, "DELETE", f"/user-areas/{i}")
    print("cleaned up", len(created), "areas")
print("RESULT:", "PASS" if all(results) else "FAIL", f"({sum(results)}/{len(results)})")
sys.exit(0 if all(results) else 1)
