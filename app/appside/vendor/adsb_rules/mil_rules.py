"""MIL-001 / MIL-002 / MIL-003 -- military boundary rules, geographic and provenance-gated.

Monitored countries (M): Pakistan, China, Nepal, Bhutan, Bangladesh, Myanmar, Sri Lanka, Iran,
Turkey, Afghanistan (per-rule override: the rule's `monitored_countries`).

An aircraft is judged only when all three facts are trusted (see nationality.trusted_*):
  * it is Military  -- category from the data source, or a stage-1 registry match / operator
  * its registration country C is known -- from the data source, a stage-1 registry match or an
    operator (an operator-verified 'Unknown' means "not known": never alerts)
  * its airspace A comes from lat/lon against real polygons + 12 nm territorial sea
    (mil_airspace.airspace_of); None (international waters) never alerts.

  MIL-001 (critical): A in M and A != C        -- any foreign military enters / lands in M
  MIL-002 (critical): C in M and A not in M    -- an M-country military enters / lands in any
                      and A is a named country    non-M country, India included
  MIL-003 (high)    : C in M, A == C, airborne, moved >= min_displacement_km from where this
                      sortie began, and the sortie never left C

One alert per (rule, airspace) per sortie. A later landing in the same airspace updates that alert
(`landing_updates`) instead of raising a second one. Airspace changes need `confirm_points`
consecutive points (a landing is decisive at once) so border skimming does not flap.

`evaluate` is pure: state in, (alerts, landing_updates, new_state) out. The ingestor persists the
state in flight_tracking_adsb.mil_track_state; the backfill keeps it in memory.
"""
from datetime import datetime, timedelta, timezone

try:
    from .mil_airspace import airspace_of, haversine_km
    from .nationality import trusted_country, trusted_military, is_india_hex_or_reg
except ImportError:
    from mil_airspace import airspace_of, haversine_km
    from nationality import trusted_country, trusted_military, is_india_hex_or_reg

DEFAULT_MONITORED = (
    "pakistan", "china", "nepal", "bhutan", "bangladesh",
    "myanmar", "sri lanka", "iran", "turkey", "afghanistan",
)
DEFAULTS = {
    "min_displacement_km": 50.0,   # MIL-003
    "confirm_points": 2,           # consecutive points before an airspace change is believed
    "sortie_gap_minutes": 60,      # silence longer than this starts a new sortie
    "realert_minutes": 30,         # re-entry into an airspace already alerted this sortie
    "cooldown_minutes": 720,       # same aircraft + rule + airspace: no new alert (new sortie or not) inside this window
    "max_altitude_ft": 2000.0,     # MIL-004
    "min_ground_speed": 80.0,      # MIL-004
}
RULE_NAMES = {
    "MIL-001": ("military_cross_border", "critical"),
    "MIL-002": ("military_cross_border", "critical"),
    "MIL-003": ("domestic_mil_movement", "high"),
    "MIL-004": ("military_iff_toggle_low_altitude", "critical"),
}


def _norm(name) -> str:
    return (name or "").strip().lower()


def _aware(ts) -> datetime:
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    if isinstance(ts, str) and ts:
        try:
            d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def is_grounded(rec: dict) -> bool:
    alt = rec.get("alt_baro")
    if isinstance(alt, str) and alt.strip().lower() in ("ground", "gnd"):
        return True
    if rec.get("on_ground") is True or rec.get("onground") is True or rec.get("ground") is True:
        return True
    gs = rec.get("ground_speed", rec.get("gs"))
    try:
        gs = float(gs) if gs is not None else None
    except (TypeError, ValueError):
        gs = None
    try:
        altn = float(rec.get("alt_geom") if rec.get("alt_geom") is not None else alt)
    except (TypeError, ValueError):
        altn = None
    return gs is not None and gs <= 60 and altn is not None and altn <= 300


def _param(cfg, code, key):
    rule = cfg(code) or {}
    th = rule.get("thresholds") or {}
    return th.get(key, DEFAULTS[key])


def monitored_set(cfg, code) -> frozenset:
    rule = cfg(code) or {}
    default_countries = ("pakistan",) if code == "MIL-004" else DEFAULT_MONITORED
    lst = rule.get("monitored_countries") or default_countries
    return frozenset(_norm(c) for c in lst)


def _enabled(cfg, code) -> bool:
    rule = cfg(code)
    return True if rule is None else bool(rule.get("enabled", True))


def _severity(cfg, code) -> str:
    rule = cfg(code) or {}
    sev = str(rule.get("severity_level") or "").strip().lower()
    return sev if sev in ("low", "medium", "high", "critical") else RULE_NAMES[code][1]


def _fmt(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")


def evaluate(cur: dict, state: dict | None, cfg=lambda code: None):
    """Evaluate one military record.

    Returns (alerts, landing_updates, new_state). new_state is None when the record is not
    judgeable (nothing to persist).
    """
    if not cur:
        return [], [], None
    try:
        lat, lon = float(cur.get("lat")), float(cur.get("lon"))
    except (TypeError, ValueError):
        return [], [], None
    if is_india_hex_or_reg(cur) or not trusted_military(cur):
        return [], [], None
    country = trusted_country(cur)
    if not country or _norm(country) == "india":
        return [], [], None

    c_norm = _norm(country)
    now = _aware(cur.get("timestamp"))
    area = airspace_of(lat, lon)          # None = international waters / invalid
    grounded = is_grounded(cur)
    st = dict(state or {})
    st["alerted"] = {k: dict(v) for k, v in (st.get("alerted") or {}).items()}
    st["last_alert"] = dict(st.get("last_alert") or {})     # survives sorties: a resident helicopter must not re-alert per take-off

    confirm_n = int(_param(cfg, "MIL-001", "confirm_points"))
    gap = timedelta(minutes=float(_param(cfg, "MIL-001", "sortie_gap_minutes")))
    realert = timedelta(minutes=float(_param(cfg, "MIL-001", "realert_minutes")))
    cooldown = timedelta(minutes=float(_param(cfg, "MIL-001", "cooldown_minutes")))

    # ── sortie bookkeeping ────────────────────────────────────────────────────────────────
    last_ts = _aware(st["last_ts"]) if st.get("last_ts") else None
    new_sortie = (
        not st
        or last_ts is None
        or now - last_ts > gap
        or (st.get("grounded") and not grounded)         # took off again
    )
    if new_sortie:
        st.update(
            sortie_start=now.isoformat(), sortie_lat=lat, sortie_lon=lon,
            left_home=False, alerted={}, pending=None, pending_n=0, prev_airspace=None,
        )
        st["airspace"] = area or ""
    else:
        confirmed = st.get("airspace") or ""
        seen = area or ""
        if seen == confirmed:
            st["pending"], st["pending_n"] = None, 0
        else:
            n = (st.get("pending_n") or 0) + 1 if st.get("pending") == seen else 1
            st["pending"], st["pending_n"] = seen, n
            if n >= confirm_n or grounded:               # a landing settles it at once
                st["airspace"], st["pending"], st["pending_n"] = seen, None, 0
        if st["airspace"] != confirmed:
            st["prev_airspace"] = confirmed
    cur_area = st.get("airspace") or ""
    cur_norm = _norm(cur_area)
    if cur_norm and cur_norm != c_norm:
        st["left_home"] = True
    raw_sq = str(cur.get("squawk") or "").strip()
    cur_sq = "" if raw_sq in ("0000", "None", "null", "") else raw_sq
    prev_sq = st.get("last_squawk")
    st["last_ts"], st["last_lat"], st["last_lon"], st["grounded"] = now.isoformat(), lat, lon, grounded
    st["last_squawk"] = cur_sq

    alerts, landings = [], []
    callsign = cur.get("callsign") or cur.get("registration") or (cur.get("hex") or "unknown").upper()
    from_txt = st.get("prev_airspace") or "outside monitored coverage"

    def _fire(code, key, desc, extra):
        a = st["alerted"].get(key)
        if a:
            last_present = _aware(a.get("present_at") or a["at"])
            a["present_at"] = now.isoformat()
            if grounded and not a.get("landed"):
                a["landed"] = True
                landings.append({"rule_code": code, "event_key": key, "row_id": a.get("row_id"),
                                 "airspace": cur_area, "landed_at": now.isoformat(), "lat": lat, "lon": lon})
                return
            if now - last_present < realert:       # still there (or only briefly away): same alert
                return
        prior = st["last_alert"].get(key)
        if prior and now - _aware(prior) < cooldown:
            return
        anomaly_type, _ = RULE_NAMES[code]
        sev = _severity(cfg, code)
        st["last_alert"][key] = now.isoformat()
        st["alerted"][key] = {"at": now.isoformat(), "landed": bool(grounded), "row_id": None}
        alerts.append({
            "anomaly_type": anomaly_type, "severity_level": sev, "severity": sev,
            "description": desc, "desc": desc, "detected_at": now.isoformat(), "time": _fmt(now),
            "rule_code": code, "event_key": key, "airspace": cur_area, "reg_country": country,
            "landed": bool(grounded),
            "rule_parameters": {"rule_code": code, "airspace": cur_area, "reg_country": country,
                                "category_source": cur.get("category_source"),
                                "country_source": cur.get("country_source"), **extra},
        })

    verb = "landed in" if grounded else "entered"
    if cur_area:
        m1 = monitored_set(cfg, "MIL-001")
        m2 = monitored_set(cfg, "MIL-002")
        m3 = monitored_set(cfg, "MIL-003")

        # MIL-001: foreign military in a monitored country
        if _enabled(cfg, "MIL-001") and cur_norm in m1 and cur_norm != c_norm:
            _fire("MIL-001", f"MIL-001:{cur_norm}",
                  f"[MIL-001] Foreign military aircraft {callsign} ({country}) {verb} {cur_area} airspace "
                  f"(from {from_txt}).", {"from_airspace": from_txt})

        # MIL-002: monitored-country military in a non-monitored country (India included)
        if (_enabled(cfg, "MIL-002") and c_norm in m2 and cur_norm not in m2 and cur_norm != c_norm):
            _fire("MIL-002", f"MIL-002:{cur_norm}",
                  f"[MIL-002] {country} military aircraft {callsign} {verb} {cur_area} airspace "
                  f"(from {from_txt}).", {"from_airspace": from_txt})

        # MIL-003: monitored-country military moving between locations inside its own country
        if _enabled(cfg, "MIL-003") and c_norm in m3 and cur_norm == c_norm and (area or "") == cur_area and not grounded and not st.get("left_home"):
            disp = haversine_km(st["sortie_lat"], st["sortie_lon"], lat, lon)
            if disp >= float(_param(cfg, "MIL-003", "min_displacement_km")):
                _fire("MIL-003", "MIL-003:sortie",
                      f"[MIL-003] {country} military aircraft {callsign} is moving within {cur_area} airspace "
                      f"(displacement {round(disp)} km since {_fmt(_aware(st['sortie_start']))}).",
                      {"displacement_km": round(disp, 1)})

        # MIL-004: military aircraft switched on/off IFF/Squawk at <= max_altitude_ft AMSL
        m4 = monitored_set(cfg, "MIL-004")
        if _enabled(cfg, "MIL-004") and cur_norm in m4 and not grounded:
            max_alt = float(_param(cfg, "MIL-004", "max_altitude_ft"))
            min_gs = float(_param(cfg, "MIL-004", "min_ground_speed"))
            alt_val = None
            for k in ("alt_geom", "alt_baro"):
                v = cur.get(k)
                if v is not None:
                    try:
                        if str(v).strip().lower() not in ("ground", "gnd", ""):
                            alt_val = float(v)
                            break
                    except (ValueError, TypeError):
                        pass

            gs_val = 0.0
            try:
                gs_val = float(cur.get("ground_speed") or 0.0)
            except (ValueError, TypeError):
                gs_val = 0.0

            if alt_val is not None and alt_val <= max_alt and gs_val >= min_gs:
                if prev_sq is not None:
                    if prev_sq == "" and cur_sq != "":
                        _fire("MIL-004", f"MIL-004:{cur_norm}:squawk_on",
                              f"[MIL-004] {country} military aircraft {callsign} ACTIVATED IFF/Squawk ({cur_sq}) "
                              f"at {round(alt_val)} ft AMSL in {cur_area} airspace (Speed: {round(gs_val)} kts).",
                              {"event": "squawk_on", "squawk": cur_sq, "prev_squawk": prev_sq,
                               "altitude_ft": round(alt_val), "ground_speed": round(gs_val), "airspace": cur_area})
                    elif prev_sq != "" and cur_sq == "":
                        _fire("MIL-004", f"MIL-004:{cur_norm}:squawk_off",
                              f"[MIL-004] {country} military aircraft {callsign} turned OFF IFF/Squawk (previously {prev_sq}) "
                              f"at {round(alt_val)} ft AMSL in {cur_area} airspace (Speed: {round(gs_val)} kts).",
                              {"event": "squawk_off", "squawk": cur_sq, "prev_squawk": prev_sq,
                               "altitude_ft": round(alt_val), "ground_speed": round(gs_val), "airspace": cur_area})

    # a landing in an airspace that already has an alert this sortie updates that alert
    if grounded and cur_area and not alerts:
        for code in ("MIL-001", "MIL-002"):
            key = f"{code}:{cur_norm}"
            a = st["alerted"].get(key)
            if a and not a.get("landed"):
                a["landed"] = True
                landings.append({"rule_code": code, "event_key": key, "row_id": a.get("row_id"),
                                 "airspace": cur_area, "landed_at": now.isoformat(), "lat": lat, "lon": lon})
    return alerts, landings, st
