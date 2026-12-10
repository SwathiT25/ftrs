import math
import json
import asyncio
from datetime import datetime
try:
    from . import pol_engine
    from .nationality import classify_aircraft_nationality, is_india_entry
    from .india_geo import is_inside_india
    from . import mil_rules
except ImportError:
    import pol_engine
    from nationality import classify_aircraft_nationality, is_india_entry
    from india_geo import is_inside_india
    import mil_rules

# Squawk codes for emergencies — RULE-002 (7600 Lost Comms) excluded per operational spec
EMERGENCY_SQUAWKS = {'7700', '7500'}  # 7600 dropped
SQUAWK_LABELS = {
    '7700': 'General Emergency',
    '7500': 'Hijacking/Unlawful Interference'
}
# Border proximity threshold in degrees (~50 km)
BORDER_PROXIMITY_DEG = 0.45
# India's land border segments (simplified lat/lon waypoints — key sensitive sectors across all side borders)
INDIA_BORDER_SEGMENTS = [
    # Pakistan border (W)
    [(37.0,75.0),(36.0,74.5),(35.0,74.8),(34.0,74.0),(33.0,73.5),(32.0,74.0),
     (31.0,73.8),(30.0,73.5),(29.0,72.0),(28.0,70.5),(27.0,68.5),(26.0,67.0),
     (24.0,67.5),(23.5,68.0),(23.0,68.5)],
    # China border (N/NE)
    [(35.5,77.0),(35.0,78.0),(34.5,79.0),(34.0,80.0),(33.5,81.0),(33.0,82.0),
     (32.0,83.0),(31.5,84.0),(30.5,85.0),(30.0,86.0),(29.5,87.0),(28.5,88.0),
     (27.5,89.0),(27.0,90.0),(27.5,91.5),(27.8,92.5),(28.0,94.0),(28.5,95.0),
     (29.0,96.0),(28.5,97.0),(28.0,98.0)],
    # Nepal border (N)
    [(30.0,80.0),(29.2,80.3),(28.8,80.7),(28.2,81.5),(27.8,83.0),(27.5,84.2),(27.1,85.3),(26.7,86.6),(26.5,88.1)],
    # Bhutan border (NE)
    [(26.8,88.9),(26.7,89.9),(27.3,90.5),(27.4,91.8),(27.0,92.1)],
    # Myanmar border (E)
    [(28.0,98.0),(27.0,97.5),(26.0,97.0),(25.0,97.5),(24.0,97.0),(23.0,96.5),(22.0,96.0)],
    # Bangladesh border (E)
    [(26.5,88.0),(26.0,88.5),(25.5,89.0),(25.0,89.5),(24.5,88.5),(23.5,91.0),(22.5,92.0)]
]

def is_indian_aircraft(record: dict) -> bool:
    """Only positive registration/verified-registry evidence classifies India."""
    return classify_aircraft_nationality(record) == 'India'


def should_exclude_flight_from_rules(record: dict, rule_code: str = None, previous_record: dict | None = None) -> bool:
    """
    Customer policy for India:
    1. Positively identified Indian registrations are excluded from rules & alerts.
    2. ANY flight operating on Indian geography/airspace (top of India) is EXCLUDED from all rules & alerts.
    3. ANY flight originating from or landing in India (origin/destination in India or Indian airport) is EXCLUDED from all rules & alerts.
    4. The approved foreign border-breach exception is limited to an explicitly selected, existing boundary rule after verified polygon-transition evidence; legacy zone flags are insufficient.
    5. The pre-existing PAR-001 / RULE-019 exception remains limited to verified foreign military OUTSIDE India.
    """
    if not record or not isinstance(record, dict):
        return True

    # 1. Exclude Indian aircraft (VT registration, IAF/Indian callsign, India country, hex 80..83)
    if is_indian_aircraft(record):
        return True

    # These existing boundary rules may bypass general India/route exclusion
    # only for a verified outside-to-inside geometry transition of MILITARY aircraft.
    if rule_code in ('RULE-005', 'MIL-001') and _is_military_flight(record) and is_india_entry(previous_record, record):
        return False

    # 2. Exclude if origin or destination is in India or Indian airport
    orig = str(record.get('origin') or record.get('origin_airport_icao') or record.get('origin_country_code') or '').strip().lower()
    dest = str(record.get('destination') or record.get('destination_airport_icao') or record.get('destination_country_code') or '').strip().lower()
    if orig in ('india', 'in', 'ind') or dest in ('india', 'in', 'ind'):
        return True
    if any(orig.startswith(prefix) for prefix in ('va', 'vi', 'vo', 've')) and len(orig) == 4:
        return True
    if any(dest.startswith(prefix) for prefix in ('va', 'vi', 'vo', 've')) and len(dest) == 4:
        return True

    in_airspace = bool(record.get('in_india_airspace') or record.get('in_inner_zone'))

    # Check rule exception: ONLY Parallel Movement Along Border (PAR-001 / RULE-019) is allowed for verified foreign military OUTSIDE India
    is_parallel_rule = (rule_code in ('PAR-001', 'RULE-019') or str(record.get('anomaly_type') or '').lower() in ('parallel_border_flight', 'border_reconnaissance'))
    if is_parallel_rule:
        reg_c = str(record.get('reg_country') or record.get('country') or 'Unknown').strip().lower()
        if reg_c not in ('india', 'in', 'unknown', '----', 'n/a', 'none', 'null') and not record.get('is_country_predicted', True) and not in_airspace:
            return False  # Allow parallel movement rule along border outside India!

    # 3. For all other rules or any flight inside Indian airspace/geography: EXCLUDE!
    # "Inside" is India's official outline (india_geo), not the old 8-35.5N/68.5-97.5E rectangle,
    # which also excluded Pakistan, Nepal, Bhutan, Bangladesh, western Myanmar, Tibet and the seas.
    # With a position the outline decides; the in_inner_zone/in_india_airspace flags (which the
    # ingestor also sets for foreign military merely near the border) are a fallback without one.
    lat = record.get('lat') if record.get('lat') is not None else record.get('detected_lat')
    lon = record.get('lon') if record.get('lon') is not None else record.get('detected_lon')
    if lat is not None and lon is not None:
        try:
            float(lat), float(lon)
            return is_inside_india(lat, lon)
        except (ValueError, TypeError):
            pass

    return bool(in_airspace)


def parse_altitude(alt_baro, alt_geom, altitude=None) -> int:
    """Safely parse altitude to integer."""
    try:
        if alt_geom is not None:
            return int(alt_geom)
        if alt_baro is not None and str(alt_baro).lower() not in ('ground', 'none', 'unknown'):
            clean = ''.join(c for c in str(alt_baro) if c.isdigit() or c == '-')
            if clean:
                return int(clean)
        if altitude is not None and str(altitude).lower() not in ('ground', 'none', 'unknown'):
            clean = ''.join(c for c in str(altitude) if c.isdigit() or c == '-')
            if clean:
                return int(clean)
    except Exception:
        pass
    return 0

# ALL 26 VIP FLEET AIRCRAFT REGISTRATIONS & HEX CODES
VIP_HEX_SET = {
    '7a385c', '7b0b31', '79c7d0', '7bb038', '7bb037', '7bb0e1', '7a385d', 
    '78042a', '7a385e', '780445', '780448', '7a385f', '7a3860', '780485', 
    '78048d', '7803ce', '780074', '780075', '7800c9', '7800ca', '762bf4', '766021'
}

VIP_REG_SET = {
    'B-4092', 'B-4008', 'B-4009', 'B-4018', 'B-4019', 'B-4020', 'B-4021', 
    'B-4052', 'B-4053', 'B-4023', 'B-4026', 'B-4005', 'B-4006', 'B-4007', 
    'B-4010', 'B-4011', 'B-4060', 'B-4061', 'B-4062', 'B-4063', 'B-4064',
    'J-756', 'J-758', 'J-755', 'BFH267', 'PAF754'
}

def is_il76_series(record: dict) -> bool:
    """Check if flight is an Ilyushin IL-76 strategic transport series flight."""
    if not record or not isinstance(record, dict):
        return False
    model_str = (
        str(record.get('aircraft_model') or '') + ' ' + 
        str(record.get('model') or '') + ' ' +
        str(record.get('aircraft_type') or '') + ' ' +
        str(record.get('aircraft') or '')
    ).lower()
    return any(t in model_str for t in ['il76', 'il-76', 'ilyushin 76', 'ilyushin-76', 'il76t', 'il76td', 'il76md'])

def is_vip_fleet_aircraft(record: dict) -> bool:
    """Check if flight is one of the 26 VIP Fleet aircraft."""
    if not record or not isinstance(record, dict):
        return False
    if record.get('is_vip'):
        return True
    hex_code = str(record.get('hex') or record.get('hex_code') or '').lower().strip()
    reg_code = str(record.get('registration') or record.get('reg') or record.get('callsign') or '').upper().strip()
    if hex_code in VIP_HEX_SET or reg_code in VIP_REG_SET:
        return True
    return any(vr in reg_code for vr in VIP_REG_SET)


def calculate_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate initial bearing from (lat1, lon1) to (lat2, lon2) in degrees (0-360)."""
    try:
        dlon = math.radians(lon2 - lon1)
        l1 = math.radians(lat1)
        l2 = math.radians(lat2)
        x = math.sin(dlon) * math.cos(l2)
        y = math.cos(l1) * math.sin(l2) - math.sin(l1) * math.cos(l2) * math.cos(dlon)
        initial_bearing = math.degrees(math.atan2(x, y))
        return (initial_bearing + 360) % 360
    except Exception:
        return 0.0


def eval_priority_airbase_rule(cur: dict, rule: dict | None = None, notify: bool = True) -> list:
    """
    Evaluates rule AIR-001 (Priority Airbase / GEOTAG Landing, Takeoff, Proximity & Heading Towards Alert).
    Evaluates for ANY aircraft (military, UAV, commercial, general aviation, unknown).
    Indian aircraft are strictly excluded.
    """
    anomalies = []
    if not cur or should_exclude_flight_from_rules(cur):
        return anomalies

    # `rule` is passed for a user's own version of the rule (rule_overrides.effective_rule); otherwise the admin's.
    if rule is None:
        rule = get_rule_by_code('AIR-001')
    if not rule:
        rule = next((r for r in SEED_RULES if r['rule_code'] == 'AIR-001'), None)

    if not rule or not rule.get('enabled', True):
        return anomalies

    lat = cur.get('lat')
    lon = cur.get('lon')
    if lat is None or lon is None:
        return anomalies

    try:
        lat = float(lat)
        lon = float(lon)
    except (ValueError, TypeError):
        return anomalies

    thresholds = rule.get('thresholds') or {}
    if isinstance(thresholds, str):
        try:
            thresholds = json.loads(thresholds)
        except Exception:
            thresholds = {}
    max_proximity_km = float(thresholds.get('max_proximity_km', 50.0))
    heli_max_alt = int(thresholds.get('heli_max_alt_ft', 1000))
    heli_max_spd = float(thresholds.get('heli_max_speed_kts', 80))
    other_max_alt = int(thresholds.get('other_max_alt_ft', 2500))
    other_max_spd = float(thresholds.get('other_max_speed_kts', 180))
    # "Heading towards" only counts when the aircraft is actually approaching. Without a distance limit any
    # aircraft anywhere in the world pointing within 45 deg of one of ~76 airbases alerted (867 km away in the test).
    approach_max_km = float(thresholds.get('approach_max_km', 100.0))

    configured_airports = rule.get('monitored_airports') or []
    configured_set = {a.upper().strip() for a in configured_airports if a}

    targets = []
    if configured_set:
        for ident in configured_set:
            if ident in _AIRBASE_COORDS_CACHE:
                targets.append(_AIRBASE_COORDS_CACHE[ident])
    else:
        targets = [ab for ab in _AIRBASE_COORDS_CACHE.values() if ab.get('is_priority')]
    if not targets:
        return anomalies

    alt = parse_altitude(cur.get('alt_baro'), cur.get('alt_geom'), cur.get('altitude'))
    if alt is None:
        alt = 0
    
    spd = cur.get('gs') or cur.get('speed') or cur.get('ground_speed') or 0
    try:
        spd = float(spd)
    except (ValueError, TypeError):
        spd = 0.0

    hdg = cur.get('heading') or cur.get('track') or 0
    try:
        hdg = float(hdg)
    except (ValueError, TypeError):
        hdg = 0.0

    vrate = cur.get('vertical_rate') or 0
    try:
        vrate = float(vrate)
    except (ValueError, TypeError):
        vrate = 0.0

    ac_type_str = (
        str(cur.get('aircraft_model') or cur.get('aircraft_type') or cur.get('type') or cur.get('category') or '')
    ).lower()

    is_helicopter = (
        'helicopter' in ac_type_str or 'heli' in ac_type_str or
        'rotorcraft' in ac_type_str or ac_type_str in ('h', 'h1', 'h2', 'h3')
    )

    if is_helicopter:
        is_landing_takeoff = (alt <= heli_max_alt and spd <= heli_max_spd)
    else:
        is_landing_takeoff = (alt <= other_max_alt and spd <= other_max_spd)

    callsign_disp = cur.get('callsign') or cur.get('registration') or (cur.get('hex') or 'Unknown').upper()
    hex_code = (cur.get('hex') or 'unknown').lower()
    country_lbl = _country_label(cur)

    ts = cur.get('timestamp')
    if isinstance(ts, datetime):
        time_str = ts.strftime('%d %b %Y, %H:%M')
        iso_time = ts.isoformat()
    else:
        time_str = str(ts)[:16] if ts else '?'
        iso_time = str(ts) if ts else ''

    R = 6371.0  # Earth radius in km
    matches = []
    for ab in targets:
        ab_lat = ab['lat']
        ab_lon = ab['lon']
        dlat = math.radians(lat - ab_lat)
        dlon = math.radians(lon - ab_lon)
        a = (math.sin(dlat / 2) ** 2
             + math.cos(math.radians(ab_lat))
             * math.cos(math.radians(lat))
             * math.sin(dlon / 2) ** 2)
        dist_km = R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

        brg = calculate_bearing(lat, lon, ab_lat, ab_lon)
        diff_angle = abs((hdg - brg + 180) % 360 - 180)
        is_heading_towards = dist_km <= approach_max_km and (diff_angle <= 45.0 or (vrate < -150 and dist_km <= 50.0))

        if dist_km <= max_proximity_km or is_heading_towards:
            matches.append((dist_km, is_heading_towards, ab))

    if matches:
        matches.sort(key=lambda m: m[0])                  # the nearest airbase describes the alert; all of them are recorded
        dist_km, is_heading_towards, ab = matches[0]
        ab_lat, ab_lon = ab['lat'], ab['lon']
        if is_landing_takeoff:
            event_type = "Landing/Takeoff Near Airbase"
        elif is_heading_towards and dist_km > 15.0:
            event_type = "Heading Towards / Approaching Airbase"
        elif dist_km <= 15.0:
            event_type = "Immediate Airbase Proximity"
        else:
            event_type = "Near Airbase Operation"

        desc = (
            f"[AIR-001] Priority Airbase Security Alert ({event_type}): {country_lbl} aircraft {callsign_disp} "
            f"[{ac_type_str.upper() or 'Aircraft'}] operating near Priority Airbase {ab['name']} ({ab['ident']}) "
            f"- Alt: {alt} ft, Speed: {int(spd)} kts, Dist: {dist_km:.1f} km."
        )
        anom = {
            'anomaly_type': 'priority_airbase_alert',
            'severity_level': resolve_severity('priority_airbase_alert', rule_code='AIR-001', default='critical'),
            'severity': resolve_severity('priority_airbase_alert', rule_code='AIR-001', default='critical'),
            'description': desc,
            'desc': desc,
            'detected_at': iso_time,
            'time': time_str,
            'rule_code': 'AIR-001',
            'airbase_ident': ab['ident'],
            'airbase_idents': [str(m[2]['ident']).upper() for m in matches],
            'airbase_name': ab['name'],
            'airbase_lat': ab_lat,
            'airbase_lon': ab_lon
        }
        anomalies.append(anom)
        if notify:                                       # a user's own version never goes through the shared notifier
            send_alert_notifications('priority_airbase_alert', desc, hex_code, cur, rule_code='AIR-001')

    return anomalies


def eval_geofence_rule(cur: dict) -> list:
    """
    Evaluates rule GEO-001 (Custom Circular Geofence / GEOTAG Landing, Takeoff, Proximity & Heading Towards Alert).
    Evaluates for ANY aircraft (especially those with missing callsigns/registration).
    Indian aircraft are strictly excluded.
    """
    anomalies = []
    if not cur or should_exclude_flight_from_rules(cur):
        return anomalies

    rule = get_rule_by_code('GEO-001')
    if not rule:
        rule = next((r for r in SEED_RULES if r['rule_code'] == 'GEO-001'), None)

    if not rule or not rule.get('enabled', True):
        return anomalies

    lat = cur.get('lat')
    lon = cur.get('lon')
    if lat is None or lon is None:
        return anomalies

    try:
        lat = float(lat)
        lon = float(lon)
    except (ValueError, TypeError):
        return anomalies

    thresholds = rule.get('thresholds') or {}
    if isinstance(thresholds, str):
        try:
            thresholds = json.loads(thresholds)
        except Exception:
            thresholds = {}

    heli_max_alt = int(thresholds.get('heli_max_alt_ft', 1000))
    heli_max_spd = float(thresholds.get('heli_max_speed_kts', 80))
    other_max_alt = int(thresholds.get('other_max_alt_ft', 2500))
    other_max_spd = float(thresholds.get('other_max_speed_kts', 180))

    configured_geofences = rule.get('monitored_geofences') or []
    if isinstance(configured_geofences, str):
        try:
            configured_geofences = json.loads(configured_geofences)
        except Exception:
            configured_geofences = []

    if not configured_geofences:
        return anomalies

    alt = parse_altitude(cur.get('alt_baro'), cur.get('alt_geom'), cur.get('altitude'))
    if alt is None:
        alt = 0

    spd = cur.get('gs') or cur.get('speed') or cur.get('ground_speed') or 0
    try:
        spd = float(spd)
    except (ValueError, TypeError):
        spd = 0.0

    hdg = cur.get('heading') or cur.get('track') or 0
    try:
        hdg = float(hdg)
    except (ValueError, TypeError):
        hdg = 0.0

    vrate = cur.get('vertical_rate') or 0
    try:
        vrate = float(vrate)
    except (ValueError, TypeError):
        vrate = 0.0

    ac_type_str = (
        str(cur.get('aircraft_model') or cur.get('aircraft_type') or cur.get('type') or cur.get('category') or '')
    ).lower()

    is_helicopter = (
        'helicopter' in ac_type_str or 'heli' in ac_type_str or
        'rotorcraft' in ac_type_str or ac_type_str in ('h', 'h1', 'h2', 'h3')
    )

    if is_helicopter:
        is_landing_takeoff = (alt <= heli_max_alt and spd <= heli_max_spd)
    else:
        is_landing_takeoff = (alt <= other_max_alt and spd <= other_max_spd)

    # Missing callsign fallback handling
    callsign_disp = cur.get('callsign') or cur.get('registration') or f"UNIDENTIFIED-{str(cur.get('hex') or 'HEX').upper()}"
    hex_code = (cur.get('hex') or 'unknown').lower()
    country_lbl = _country_label(cur)

    ts = cur.get('timestamp')
    if isinstance(ts, datetime):
        time_str = ts.strftime('%d %b %Y, %H:%M')
        iso_time = ts.isoformat()
    else:
        time_str = str(ts)[:16] if ts else '?'
        iso_time = str(ts) if ts else ''

    R = 6371.0  # Earth radius in km
    for gf in configured_geofences:
        gf_lat = gf.get('lat')
        gf_lon = gf.get('lon')
        radius_km = float(gf.get('radius_km', 15.0))
        if gf_lat is None or gf_lon is None:
            continue

        try:
            gf_lat = float(gf_lat)
            gf_lon = float(gf_lon)
        except (ValueError, TypeError):
            continue

        dlat = math.radians(lat - gf_lat)
        dlon = math.radians(lon - gf_lon)
        a = (math.sin(dlat / 2) ** 2
             + math.cos(math.radians(gf_lat))
             * math.cos(math.radians(lat))
             * math.sin(dlon / 2) ** 2)
        dist_km = R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

        brg = calculate_bearing(lat, lon, gf_lat, gf_lon)
        diff_angle = abs((hdg - brg + 180) % 360 - 180)
        is_heading_towards = (diff_angle <= 45.0 or (vrate < -150 and dist_km <= radius_km + 25.0))

        if dist_km <= radius_km or (is_heading_towards and dist_km <= radius_km + 25.0):
            if is_landing_takeoff:
                event_type = "Landing/Takeoff Near GEOTAG Zone"
            elif is_heading_towards and dist_km > radius_km:
                event_type = "Heading Towards / Approaching GEOTAG Zone"
            elif dist_km <= radius_km:
                event_type = "Geofence / GEOTAG Zone Incursion"
            else:
                event_type = "GEOTAG Zone Proximity"

            gf_name = gf.get('name') or f"Geofence Zone ({gf_lat:.3f}, {gf_lon:.3f})"
            desc = (
                f"[GEO-001] Geofence Security Alert ({event_type}): {country_lbl} aircraft {callsign_disp} "
                f"[{ac_type_str.upper() or 'AIRCRAFT'}] operating inside/near Geofence Zone '{gf_name}' "
                f"(Radius: {radius_km:.1f}km) - Alt: {alt} ft, Speed: {int(spd)} kts, Dist to Center: {dist_km:.1f} km."
            )
            anom = {
                'anomaly_type': 'geofence_incursion_alert',
                'severity_level': resolve_severity('geofence_incursion_alert', rule_code='GEO-001', default='critical'),
                'severity': resolve_severity('geofence_incursion_alert', rule_code='GEO-001', default='critical'),
                'description': desc,
                'desc': desc,
                'detected_at': iso_time,
                'time': time_str,
                'rule_code': 'GEO-001',
                'geofence_id': gf.get('id', 'gf_custom'),
                'geofence_name': gf_name,
                'geofence_lat': gf_lat,
                'geofence_lon': gf_lon,
                'geofence_radius_km': radius_km
            }
            anomalies.append(anom)
            send_alert_notifications('geofence_incursion_alert', desc, hex_code, cur, rule_code='GEO-001')
            break

    return anomalies


def _emergency_squawk_anomaly(prev: dict, cur: dict) -> dict | None:
    """Emergency squawk (RULE-001) on a fresh transition. Exempt from the India exclusion
    policy: the caller runs it for every non-Indian aircraft, wherever it is."""
    squawk = cur.get('squawk')
    if squawk not in EMERGENCY_SQUAWKS or squawk == prev.get('squawk'):
        return None
    if not rule_enabled('emergency_squawk', 'RULE-001'):
        return None
    ts = cur.get('timestamp')
    time_str = ts.strftime('%d %b %Y, %H:%M') if isinstance(ts, datetime) else (str(ts)[:16] if ts else '?')
    iso_time = ts.isoformat() if isinstance(ts, datetime) else str(ts or '')
    desc = f'Squawk {squawk} ({SQUAWK_LABELS[squawk]}) activated.'
    return {
        'anomaly_type': 'emergency_squawk',
        'severity_level': resolve_severity('emergency_squawk', 'RULE-001', default='critical'),
        'severity': resolve_severity('emergency_squawk', 'RULE-001', default='high'),
        'description': desc,
        'desc': desc,
        'detected_at': iso_time,
        'time': time_str
    }


def eval_emergency_squawk_rule(cur: dict) -> list:
    """
    Evaluates in-flight aircraft emergency squawks (7500, 7600, 7700 or emergency flag).
    Promulgates detailed abnormalities reported directly by the aircraft.
    """
    anomalies = []
    # Exempt from the India location/route exclusion: only Indian aircraft are skipped.
    if not cur or is_indian_aircraft(cur) or not rule_enabled('emergency_squawk', 'RULE-001'):
        return anomalies

    squawk_str = str(cur.get("squawk") or "").strip()
    is_emergency_flag = bool(cur.get("emergency"))

    if squawk_str not in ("7500", "7600", "7700") and not is_emergency_flag:
        return anomalies

    callsign_disp = cur.get('callsign') or cur.get('registration') or (cur.get('hex') or 'Unknown').upper()
    hex_code = (cur.get('hex') or 'unknown').lower()
    country_lbl = _country_label(cur)
    ac_type_str = str(cur.get('aircraft_model') or cur.get('aircraft_type') or 'Aircraft').upper()

    sq_map = {
        "7500": ("emergency_squawk_7500", "critical", f"[SQUAWK 7500] HIJACK / UNLAWFUL INTERFERENCE REPORTED: {country_lbl} aircraft {callsign_disp} [{ac_type_str}] broadcast emergency code 7500."),
        "7600": ("emergency_squawk_7600", "critical", f"[SQUAWK 7600] RADIO COMMUNICATION FAILURE REPORTED: {country_lbl} aircraft {callsign_disp} [{ac_type_str}] broadcast emergency code 7600."),
        "7700": ("emergency_squawk_7700", "critical", f"[SQUAWK 7700] GENERAL DISTRESS / IN-FLIGHT EMERGENCY REPORTED: {country_lbl} aircraft {callsign_disp} [{ac_type_str}] broadcast general emergency code 7700."),
    }
    sq_type, sq_sev, sq_desc = sq_map.get(squawk_str, ("emergency_squawk", "critical", f"[EMERGENCY FLAG] AIRCRAFT ABNORMALITY REPORTED: {country_lbl} aircraft {callsign_disp} [{ac_type_str}] flagged active in-flight emergency (Squawk: {squawk_str or 'N/A'})."))

    ts = cur.get('timestamp')
    if isinstance(ts, datetime):
        time_str = ts.strftime('%d %b %Y, %H:%M')
        iso_time = ts.isoformat()
    else:
        time_str = str(ts)[:16] if ts else '?'
        iso_time = str(ts) if ts else ''

    sq_sev = resolve_severity('emergency_squawk', 'RULE-001', default=sq_sev)
    anom = {
        'anomaly_type': sq_type,
        'severity_level': sq_sev,
        'severity': sq_sev,
        'description': sq_desc,
        'desc': sq_desc,
        'detected_at': iso_time,
        'time': time_str,
        'rule_code': 'SQUAWK-EMERGENCY',
        'squawk': squawk_str
    }
    anomalies.append(anom)
    send_alert_notifications(sq_type, sq_desc, hex_code, cur, rule_code='SQUAWK-EMERGENCY')
    return anomalies


def detect_path_anomalies(rows, pol_profile=None) -> list:
    """Analyze flight path observations (ordered chronologically) to detect anomalies.
    
    Expects rows to be dictionaries or asyncpg records ordered from OLDEST to NEWEST.
    """
    anomalies = []
    if not rows or len(rows) < 2:
        return anomalies

    # Border breach is separate from ordinary rule evaluation. Only this
    # existing rule and verified geometry transition may cross India exclusion.
    def append_border_event(previous, current):
        if is_indian_aircraft(current) or not _is_military_flight(current) or not is_india_entry(previous, current):
            return
        rule = get_rule_by_code('RULE-005')
        if not rule or not rule.get('enabled', True):
            return
        country = classify_aircraft_nationality(current)
        ts = current.get('timestamp')
        time_str = ts.strftime('%d %b %Y, %H:%M') if isinstance(ts, datetime) else (str(ts)[:16] if ts else '?')
        iso_time = ts.isoformat() if isinstance(ts, datetime) else str(ts or '')
        desc = f'Foreign military aircraft ({country}) unauthorized boundary crossing detected.'
        severity = rule.get('severity_level') or 'medium'
        anomalies.append({
            'anomaly_type': 'boundary_violation', 'severity_level': severity,
            'severity': severity, 'description': desc, 'desc': desc,
            'detected_at': iso_time, 'time': time_str, 'rule_code': 'RULE-005',
        })
        send_alert_notifications('boundary_violation', desc, current.get('hex', 'Unknown'), current,
                                 rule_code='RULE-005', previous_record=previous)

    for i in range(1, len(rows)):
        prev, cur = rows[i - 1], rows[i]
        append_border_event(prev, cur)

    if should_exclude_flight_from_rules(rows[-1]) or should_exclude_flight_from_rules(rows[0]):
        # Emergency squawks are exempt from the exclusion (non-Indian aircraft only).
        for i in range(1, len(rows)):
            if not is_indian_aircraft(rows[i]):
                emergency = _emergency_squawk_anomaly(rows[i - 1], rows[i])
                if emergency:
                    anomalies.append(emergency)
        if pol_profile:
            cur = rows[-1]
            previous = rows[-2] if len(rows) > 1 else None
            for dev in pol_engine.detect_pol_deviations(cur, pol_profile, previous_record=previous):
                # RULE-005 was already evaluated across every adjacent pair
                # above; do not duplicate it through the PoL presentation path.
                if dev.get('rule_code') == 'RULE-005':
                    continue
                ts = cur.get('timestamp')
                time_str = ts.strftime('%d %b %Y, %H:%M') if isinstance(ts, datetime) else (str(ts)[:16] if ts else '?')
                iso_time = ts.isoformat() if isinstance(ts, datetime) else str(ts or '')
                configured_rule = get_rule_by_code(dev.get('rule_code')) if dev.get('rule_code') else None
                severity = resolve_severity(dev['type'], dev.get('rule_code'), default=(configured_rule or {}).get('severity_level', 'medium'))
                anomalies.append({
                    'anomaly_type': dev['type'], 'severity_level': severity,
                    'severity': severity, 'description': dev['desc'], 'desc': dev['desc'],
                    'detected_at': iso_time, 'time': time_str, 'rule_code': dev.get('rule_code'),
                })
        return anomalies

    for i in range(1, len(rows)):
        cur = rows[i]
        prev = rows[i - 1]
        if not is_indian_aircraft(cur):
            emergency = _emergency_squawk_anomaly(prev, cur)
            if emergency:
                anomalies.append(emergency)
        if should_exclude_flight_from_rules(cur):
            continue
        hex_code = (cur.get('hex') or 'Unknown').lower()
        cat = (cur.get('aircraft_category') or cur.get('category') or '').strip()
        call_upper = (cur.get('callsign') or '').upper()
        # Used by the border-patrol, repeat-incursion and strategic-transit rules below; their
        # definitions had been lost, which went unnoticed while rows carried no positions.
        is_indian = is_indian_aircraft(cur)
        in_zone = bool(cur.get('in_inner_zone') or cur.get('in_india_airspace'))
        
        # Datetime formatting helper
        ts = cur.get('timestamp')
        if isinstance(ts, datetime):
            time_str = ts.strftime('%d %b %Y, %H:%M')
            iso_time = ts.isoformat()
        else:
            time_str = str(ts)[:16] if ts else '?'
            iso_time = str(ts)

        # ── 0. IL-76 STRATEGIC AIRLIFT SERIES DETECTION ────────────────────────
        if is_il76_series(cur) and i == 1:
            desc_il76 = f"High-interest strategic airlift series flight detected: Aircraft is in series of IL76 flights ({cur.get('registration') or cur.get('callsign') or 'Unknown'} - {cur.get('aircraft_model') or 'IL76'} [{cur.get('reg_country') or 'Foreign'}])."
            anomalies.append({
                'anomaly_type': 'il76_fleet_detected',
                'severity_level': resolve_severity('il76_fleet_detected', default='critical'),
                'severity': resolve_severity('il76_fleet_detected', default='critical'),
                'description': desc_il76,
                'desc': desc_il76,
                'detected_at': iso_time,
                'time': time_str,
                'rule_code': 'RULE-IL76-001'
            })
            send_alert_notifications('il76_fleet_detected', desc_il76, cur.get('hex', 'Unknown'), cur)

        # ── 0.1 ALL 26 VIP FLEET AIRCRAFT DETECTION ──────────────────────────
        if is_vip_fleet_aircraft(cur) and i == 1:
            desc_vip = f"👑 High-priority VIP Fleet aircraft detected: {cur.get('registration') or cur.get('callsign') or 'VIP'} ({cur.get('aircraft_model') or 'VIP Aircraft'} [{cur.get('reg_country') or 'China/Pakistan'}])."
            anomalies.append({
                'anomaly_type': 'vip_aircraft_detected',
                'severity_level': resolve_severity('vip_aircraft_detected', default='critical'),
                'severity': resolve_severity('vip_aircraft_detected', default='critical'),
                'description': desc_vip,
                'desc': desc_vip,
                'detected_at': iso_time,
                'time': time_str,
                'rule_code': 'RULE-VIP-001'
            })
            send_alert_notifications('vip_aircraft_detected', desc_vip, cur.get('hex', 'Unknown'), cur)

        # ── 1. EMERGENCY SQUAWK RULE ── evaluated above, ahead of the India exclusion.

        # Boundary events are emitted above only from verified geometry; the
        # ingestor's legacy zone/current-airspace hints are not provenance.

        # ── 3. TELEMETRY-GAP PROTECTED ALTITUDE CHANGES ───────────────────────
        alt_cur = parse_altitude(cur.get('alt_baro'), cur.get('alt_geom'))
        alt_prev = parse_altitude(prev.get('alt_baro'), prev.get('alt_geom'))
        
        # Calculate time gap in minutes
        gap_mins = 0
        if cur.get('timestamp') and prev.get('timestamp'):
            try:
                dt_cur = cur['timestamp'] if isinstance(cur['timestamp'], datetime) else datetime.fromisoformat(str(cur['timestamp']))
                dt_prev = prev['timestamp'] if isinstance(prev['timestamp'], datetime) else datetime.fromisoformat(str(prev['timestamp']))
                gap_mins = (dt_cur - dt_prev).total_seconds() / 60.0
            except Exception:
                pass

        # Check for signal drops (telemetry gap) — disabled per user directive
            
        # Suppress altitude alert if a signal loss just happened right before
        # (This prevents telemetry gaps from throwing false alarms)
        if gap_mins <= 5 and gap_mins > 0:
            alt_diff = abs(alt_cur - alt_prev)
            is_valid_alt = alt_cur < 65000 and alt_prev < 65000 and alt_cur > 0 and alt_prev > 0
            is_zero_drop = (alt_cur == 0 and (cur.get('ground_speed') or 0) > 80)
            
            if alt_diff > 5000 and is_valid_alt and not is_zero_drop:
                anomalies.append({
                    'anomaly_type': 'extreme_altitude_change',
                    'severity_level': resolve_severity('extreme_altitude_change', default='high'),
                    'severity': resolve_severity('extreme_altitude_change', default='high'),
                    'description': f'Extreme altitude change: {alt_prev:,} → {alt_cur:,} ft.',
                    'desc': f'Extreme altitude change: {alt_prev:,} → {alt_cur:,} ft.',
                    'detected_at': iso_time,
                    'time': time_str
                })
            elif alt_diff > 3000 and is_valid_alt and not is_zero_drop:
                anomalies.append({
                    'anomaly_type': 'rapid_altitude_change',
                    'severity_level': resolve_severity('rapid_altitude_change', default='medium'),
                    'severity': resolve_severity('rapid_altitude_change', default='medium'),
                    'description': f'Rapid altitude change: {alt_prev:,} → {alt_cur:,} ft.',
                    'desc': f'Rapid altitude change: {alt_prev:,} → {alt_cur:,} ft.',
                    'detected_at': iso_time,
                    'time': time_str
                })

        # ── 4. LIVERY SPOOFING / OPERATOR MISMATCH (RULE-006 → CRITICAL) ────────
        painted = cur.get('painted_as')
        operating = cur.get('operating_as')
        if painted and operating and painted != operating:
            anomalies.append({
                'anomaly_type': 'operator_mismatch',
                'severity_level': resolve_severity('operator_mismatch', default='critical'),
                'severity': resolve_severity('operator_mismatch', default='critical'),
                'description': f'Livery spoofing detected: Painted as {painted} but operating as {operating}.',
                'desc': f'Livery spoofing detected: Painted as {painted} but operating as {operating}.',
                'detected_at': iso_time,
                'time': time_str
            })

        # ── 5. ALTIMETER SPOOFING (Geometric vs Barometric) ──────────────────
        try:
            baro = float(cur.get('alt_baro') or 0) if str(cur.get('alt_baro') or '').isdigit() else 0
            geom = float(cur.get('alt_geom') or 0)
            if baro > 1000 and geom > 1000 and abs(baro - geom) > 4000:
                anomalies.append({
                    'anomaly_type': 'altimeter_spoofing',
                    'severity_level': resolve_severity('altimeter_spoofing', default='high'),
                    'severity': resolve_severity('altimeter_spoofing', default='high'),
                    'description': f'Altimeter mismatch (Baro {round(baro)} ft / Geom {round(geom)} ft).',
                    'desc': f'Altimeter mismatch (Baro {round(baro)} ft / Geom {round(geom)} ft).',
                    'detected_at': iso_time,
                    'time': time_str
                })
        except Exception:
            pass

        # ── 6. CIRCLING AT LOW ALTITUDE/SPEED > 1 HOUR ──────────────────────────
        # Check sliding window of flight history up to 65 minutes before cur
        window = []
        for r in rows[:i+1]:
            try:
                dt_r = r.get('timestamp') if isinstance(r.get('timestamp'), datetime) else datetime.fromisoformat(str(r.get('timestamp')))
                dt_cur = cur.get('timestamp') if isinstance(cur.get('timestamp'), datetime) else datetime.fromisoformat(str(cur.get('timestamp')))
                age_mins = (dt_cur - dt_r).total_seconds() / 60.0
                if 0 <= age_mins <= 65:
                    window.append(r)
            except Exception:
                pass
                
        if len(window) >= 5:
            try:
                w_old = window[0].get('timestamp') if isinstance(window[0].get('timestamp'), datetime) else datetime.fromisoformat(str(window[0].get('timestamp')))
                w_new = window[-1].get('timestamp') if isinstance(window[-1].get('timestamp'), datetime) else datetime.fromisoformat(str(window[-1].get('timestamp')))
                w_duration = (w_new - w_old).total_seconds() / 60.0
            except Exception:
                w_duration = 0
                
            if w_duration >= 55:  # ~1 hour
                altitudes = [parse_altitude(r.get('alt_baro'), r.get('alt_geom')) for r in window]
                speeds = [float(r.get('ground_speed') or 0) for r in window]
                avg_alt = sum(altitudes) / len(altitudes)
                avg_spd = sum(speeds) / len(speeds)
                
                if 0 < avg_alt < 8000 and 0 < avg_spd < 180:
                    # Check heading variance using circular deviation
                    headings = [float(r.get('heading') or 0) for r in window if r.get('heading') is not None]
                    if len(headings) >= 5:
                        sins = [math.sin(math.radians(h)) for h in headings]
                        coss = [math.cos(math.radians(h)) for h in headings]
                        avg_sin = sum(sins) / len(sins)
                        avg_cos = sum(coss) / len(coss)
                        R = math.sqrt(avg_sin**2 + avg_cos**2)
                        if R < 0.8:  # Headings are widely distributed -> circular path
                            desc = f'Low-altitude circling >1hr detected (< {round(avg_alt)} ft, {round(avg_spd)} kts).'
                            anomalies.append({
                                'anomaly_type': 'circling_pattern',
                                'severity_level': resolve_severity('circling_pattern', default='critical'),
                                'severity': resolve_severity('circling_pattern', default='critical'),
                                'description': desc,
                                'desc': desc,
                                'detected_at': iso_time,
                                'time': time_str
                            })
                            send_alert_notifications('circling_pattern', desc, cur.get('hex', 'Unknown'))

        # ── 7. LOSS OF GNSS SIGNAL ─────────────────────────────────────────────
        alt_baro_val = cur.get('alt_baro')
        alt_geom_val = cur.get('alt_geom')
        prev_alt_geom_val = prev.get('alt_geom')
        
        if alt_baro_val and alt_baro_val != 'ground' and alt_geom_val is None and prev_alt_geom_val is not None:
            desc = 'Loss of GNSS signal detected (Geometric/GNSS altitude dropped out while Baro is active).'
            anomalies.append({
                'anomaly_type': 'gnss_loss',
                'severity_level': resolve_severity('gnss_loss', default='medium'),
                'severity': resolve_severity('gnss_loss', default='medium'),
                'description': desc,
                'desc': desc,
                'detected_at': iso_time,
                'time': time_str
            })
            send_alert_notifications('gnss_loss', desc, cur.get('hex', 'Unknown'))

        # ── 8. FOREIGN MILITARY / PRIVATE (VIP) MOVEMENT ────────────────────────
        reg_c = cur.get('reg_country') or ''
        callsign = cur.get('callsign') or ''
        category = cur.get('aircraft_category') or ''
        registration = cur.get('registration') or ''
        call_upper = callsign.upper()
        reg_upper = registration.upper()
        
        # Determine if foreign (not India)
        is_foreign = False
        country_label = "Foreign"
        if reg_c:
            reg_c_lower = reg_c.lower()
            if 'india' not in reg_c_lower:
                is_foreign = True
                if 'pakistan' in reg_c_lower:
                    country_label = "Pakistan"
                elif 'china' in reg_c_lower:
                    country_label = "China"
                else:
                    country_label = reg_c
        else:
            if call_upper.startswith('AP') or reg_upper.startswith('AP-'):
                is_foreign = True
                country_label = "Pakistan"
            elif call_upper.startswith('B') or reg_upper.startswith('B-'):
                is_foreign = True
                country_label = "China"
                
        if is_foreign:
            is_mil = (
                category == 'Military' or 
                'military' in category.lower() or
                any(m in callsign.upper() for m in ['RRR','DUKE','REACH','FORCE','MIL','PAF','PLAAF'])
            )
            is_private = (
                category == 'Private' or
                'private' in category.lower() or
                'owner' in category.lower() or
                'business' in category.lower() or
                'corp' in category.lower() or
                any(v in callsign.upper() for v in ['VIP','VVIP','PRV','PVT'])
            )
            
            if is_mil or is_private:
                type_label = "Military" if is_mil else "Private/VIP"
                desc = f'{country_label} {type_label} movement detected: Callsign {callsign or "Unknown"} (Reg: {registration or "Unknown"}).'
                anomalies.append({
                    'anomaly_type': 'unauthorized_entry',
                    'severity_level': resolve_severity('unauthorized_entry', default='critical'),
                    'severity': resolve_severity('unauthorized_entry', default='critical'),
                    'description': desc,
                    'desc': desc,
                    'detected_at': iso_time,
                    'time': time_str
                })
                send_alert_notifications('unauthorized_entry', desc, cur.get('hex', 'Unknown'))

        # ── 9. BORDER RECONNAISSANCE PATTERN (NEW RULE) ──────────────────────────
        # Detects non-Indian aircraft flying parallel to India's border (≤50km)
        # without crossing — classic reconnaissance/surveillance behavior
        lat_cur = cur.get('lat')
        lon_cur = cur.get('lon')
        lat_prev = prev.get('lat')
        lon_prev = prev.get('lon')

        if lat_cur is not None and lon_cur is not None and lat_prev is not None and lon_prev is not None:
            # Skip Indian flights
            _hex_br = (cur.get('hex') or '').lower()
            _reg_br = (cur.get('registration') or '').upper()
            _cntry_br = (cur.get('reg_country') or '').lower()
            try:
                _hv = int(_hex_br, 16)
                _is_ind_br = (0x800000 <= _hv <= 0x83FFFF) or (0x400000 <= _hv <= 0x43FFFF)
            except (ValueError, TypeError):
                _is_ind_br = False
            _is_indian_br = _is_ind_br or _reg_br.startswith('VT') or _cntry_br in ('india','in','ind')

            if not _is_indian_br:
                def _pt_seg_dist_deg(px, py, ax, ay, bx, by):
                    """Min distance (deg) from point P to segment AB."""
                    dx, dy = bx - ax, by - ay
                    if dx == 0 and dy == 0:
                        return math.sqrt((px-ax)**2 + (py-ay)**2)
                    t = max(0, min(1, ((px-ax)*dx + (py-ay)*dy) / (dx*dx + dy*dy)))
                    return math.sqrt((px - (ax+t*dx))**2 + (py - (ay+t*dy))**2)

                def _is_near_border(lat, lon, threshold=BORDER_PROXIMITY_DEG):
                    """Check if position is within threshold degrees of any India border segment."""
                    for segment in INDIA_BORDER_SEGMENTS:
                        for k in range(len(segment)-1):
                            a_lat, a_lon = segment[k]
                            b_lat, b_lon = segment[k+1]
                            d = _pt_seg_dist_deg(lon, lat, a_lon, a_lat, b_lon, b_lat)
                            if d <= threshold:
                                return True
                    return False

                near_cur = _is_near_border(float(lat_cur), float(lon_cur))
                near_prev = _is_near_border(float(lat_prev), float(lon_prev))

                if near_cur and near_prev and not in_zone:
                    # Both positions near border but not inside Indian airspace = border patrol
                    # Check that movement is roughly parallel (not approaching)
                    # Movement vector roughly parallel to border if it stays near border across 2+ points
                    call_br = cur.get('callsign') or cur.get('registration') or 'Unknown'
                    country_br = cur.get('reg_country') or 'Unknown'
                    desc_br = (f'Border reconnaissance pattern: {country_br} aircraft {call_br} '
                               f'flying along India border without crossing. '
                               f'Position: {lat_cur:.3f}°N, {lon_cur:.3f}°E.')
                    anomalies.append({
                        'anomaly_type': 'border_recon',
                        'severity_level': resolve_severity('border_recon', default='critical'),
                        'severity': resolve_severity('border_recon', default='critical'),
                        'description': desc_br,
                        'desc': desc_br,
                        'detected_at': iso_time,
                        'time': time_str
                    })
                    send_alert_notifications('border_recon', desc_br, cur.get('hex', 'Unknown'), flight_data=cur)

            # ── 10. UNCORRELATED TARGET DETECTION (RULE-015 → CRITICAL) ─────────────
            # Disabled per user directive: unknown hexes without ICAO registry match do not trigger critical/high alerts
            pass

            # ── 11. SUSPECTED MILITARY IFF DEACTIVATION (RULE-016 → CRITICAL) ───────
            if gap_mins > 15 and alt_prev > 20000 and not is_indian_aircraft(cur):
                # Check if foreign military
                is_mil = (cat == 'military' or 'military' in cat.lower() or any(m in call_upper for m in ['RRR','DUKE','REACH','FORCE','MIL','PAF','PLAAF']))
                if is_mil:
                    # Check if previously near border
                    def _pt_seg_dist_deg(px, py, ax, ay, bx, by):
                        dx, dy = bx - ax, by - ay
                        if dx == 0 and dy == 0:
                            return math.sqrt((px-ax)**2 + (py-ay)**2)
                        t = max(0, min(1, ((px-ax)*dx + (py-ay)*dy) / (dx*dx + dy*dy)))
                        return math.sqrt((px - (ax+t*dx))**2 + (py - (ay+t*dy))**2)

                    def _is_near_border(lat, lon, threshold=BORDER_PROXIMITY_DEG):
                        for segment in INDIA_BORDER_SEGMENTS:
                            for k in range(len(segment)-1):
                                a_lat, a_lon = segment[k]
                                b_lat, b_lon = segment[k+1]
                                d = _pt_seg_dist_deg(lon, lat, a_lon, a_lat, b_lon, b_lat)
                                if d <= threshold:
                                    return True
                        return False

                    prev_lat = prev.get('lat')
                    prev_lon = prev.get('lon')
                    if prev_lat is not None and prev_lon is not None and _is_near_border(float(prev_lat), float(prev_lon)):
                        desc_iff = f"Military IFF deactivation: Foreign military {call_upper or hex_code.upper()} signal dropped at {alt_prev:,} ft near border."
                        anomalies.append({
                            'anomaly_type': 'iff_deactivation',
                            'severity_level': resolve_severity('iff_deactivation', default='critical'),
                            'severity': resolve_severity('iff_deactivation', default='critical'),
                            'description': desc_iff,
                            'desc': desc_iff,
                            'detected_at': iso_time,
                            'time': time_str
                        })
                        send_alert_notifications('iff_deactivation', desc_iff, hex_code, flight_data=cur)

            # ── 12. REPEAT CROSS-BORDER INCURSION (RULE-017 → CRITICAL) ─────────────
            # `entered_airspace` was never defined (latent since the initial import; this rule was
            # unreachable while the endpoint selected no positions): use the verified India entry.
            if is_india_entry(prev, cur) and not is_indian:
                # Count incursions in current track path
                incursions = 0
                for j in range(1, i + 1):
                    if rows[j].get('in_inner_zone') and not rows[j-1].get('in_inner_zone'):
                        incursions += 1
                if incursions >= 2:
                    desc_rep = f"Repeat cross-border incursion: Foreign aircraft {call_upper or hex_code.upper()} entered Indian airspace twice in rolling track."
                    anomalies.append({
                        'anomaly_type': 'repeat_incursion',
                        'severity_level': resolve_severity('repeat_incursion', default='critical'),
                        'severity': resolve_severity('repeat_incursion', default='critical'),
                        'description': desc_rep,
                        'desc': desc_rep,
                        'detected_at': iso_time,
                        'time': time_str
                    })
                    send_alert_notifications('repeat_incursion', desc_rep, hex_code, flight_data=cur)

            # ── 13. STRATEGIC MILITARY TRANSIT (RULE-018 → CRITICAL) ────────────────
            model_upper = (cur.get('aircraft_model') or '').upper()
            bomber_keywords = ['B-52', 'TU-95', 'B52', 'TU95', 'H-6', 'H6']
            transport_keywords = ['C-17', 'C17', 'IL-76', 'IL76', 'AN-124', 'AN124']
            refueller_keywords = ['KC-135', 'KC135', 'IL-78', 'IL78', 'MRTT', 'A330']
            is_strategic = any(k in model_upper or k in call_upper for k in bomber_keywords + transport_keywords + refueller_keywords)
            if in_zone and not is_indian and is_strategic:
                prev_model = (prev.get('aircraft_model') or '').upper()
                prev_call = (prev.get('callsign') or '').upper()
                if not (prev.get('in_inner_zone') and any(k in prev_model or k in prev_call for k in bomber_keywords + transport_keywords + refueller_keywords)):
                    desc_st = f"Bomber/Transport/Refueller transit: Strategic military aircraft ({model_upper or 'Unknown'}) detected transiting Indian airspace."
                    anomalies.append({
                        'anomaly_type': 'bomber_transit',
                        'severity_level': resolve_severity('bomber_transit', default='critical'),
                        'severity': resolve_severity('bomber_transit', default='critical'),
                        'description': desc_st,
                        'desc': desc_st,
                        'detected_at': iso_time,
                        'time': time_str
                    })
                    send_alert_notifications('bomber_transit', desc_st, hex_code, flight_data=cur)

            # ── 14. PROXY CORRIDOR MOVEMENT (RULE-020 → CRITICAL) ───────────────────
            orig_air = (cur.get('origin_airport_icao') or '').upper()
            dest_air = (cur.get('destination_airport_icao') or '').upper()
            is_proxy = orig_air.startswith('OP') and (dest_air.startswith('LT') or dest_air.startswith('UB') or dest_air.startswith('UT') or dest_air.startswith('OE'))
            if is_proxy:
                prev_orig = (prev.get('origin_airport_icao') or '').upper()
                prev_dest = (prev.get('destination_airport_icao') or '').upper()
                if not (prev_orig.startswith('OP') and (prev_dest.startswith('LT') or prev_dest.startswith('UB') or prev_dest.startswith('UT') or prev_dest.startswith('OE'))):
                    desc_prx = f"Proxy corridor movement: Aircraft routing from Pakistan ({orig_air}) toward Strategic Proxy hubs ({dest_air})."
                    anomalies.append({
                        'anomaly_type': 'proxy_corridor',
                        'severity_level': resolve_severity('proxy_corridor', default='critical'),
                        'severity': resolve_severity('proxy_corridor', default='critical'),
                        'description': desc_prx,
                        'desc': desc_prx,
                        'detected_at': iso_time,
                        'time': time_str
                    })
                    send_alert_notifications('proxy_corridor', desc_prx, hex_code, flight_data=cur)

    if pol_profile and len(rows) > 0:
        cur = rows[-1]
        previous = rows[-2] if len(rows) > 1 else None
        deviations = pol_engine.detect_pol_deviations(cur, pol_profile, previous_record=previous)
        for dev in deviations:
            # The transition event was already emitted from the adjacent-pair
            # scan above using the same configured RULE-005 policy.
            if dev.get('rule_code') == 'RULE-005':
                continue
            ts = cur.get('timestamp')
            if isinstance(ts, datetime):
                time_str = ts.strftime('%d %b %Y, %H:%M')
                iso_time = ts.isoformat()
            else:
                time_str = str(ts)[:16] if ts else '?'
                iso_time = str(ts)
            
            anomalies.append({
                'anomaly_type': dev['type'],
                'severity_level': resolve_severity(dev['type'], dev.get('rule_code'), default='critical' if dev['type'] == 'spatial_deviation' else 'medium'),  # RULE-010 → CRITICAL
                'severity': resolve_severity(dev['type'], dev.get('rule_code'), default='critical' if dev['type'] == 'spatial_deviation' else 'medium'),
                'description': dev['desc'],
                'desc': dev['desc'],
                'detected_at': iso_time,
                'time': time_str
            })
            if dev.get('rule_code') == 'RULE-005':
                send_alert_notifications('boundary_violation', dev['desc'], cur.get('hex', 'Unknown'), cur, rule_code='RULE-005')

        # ── 6. PRIORITY AIRBASE SECURITY ALERT (AIR-001) ──
        airbase_anoms = eval_priority_airbase_rule(cur)
        if airbase_anoms:
            anomalies.extend(airbase_anoms)

        # ── 7. CUSTOM CIRCULAR GEOFENCE ALERT (GEO-001) ──
        geofence_anoms = eval_geofence_rule(cur)
        if geofence_anoms:
            anomalies.extend(geofence_anoms)

        # ── 8. EMERGENCY SQUAWK: handled above by _emergency_squawk_anomaly on squawk transitions
        #    (exempt from the exclusion); eval_emergency_squawk_rule fired on every point and duplicated it.

    return anomalies

# ─── Military Cross-Border Boundary Violation Rules ───────────────────────────
#
# The three rules live in mil_rules.py (geographic airspace + provenance-gated country/category).
# MIL-001 foreign military enters/lands in a monitored country            -> CRITICAL
# MIL-002 monitored-country military enters/lands in a non-monitored one  -> CRITICAL
# MIL-003 monitored-country military moves within its own country         -> HIGH
#
# Monitored: Pakistan, China, Nepal, Bhutan, Bangladesh, Myanmar, Sri Lanka, Iran, Turkey, Afghanistan

MONITORED_COUNTRIES = {
    'pakistan', 'china', 'nepal', 'bhutan',
    'bangladesh', 'myanmar', 'sri lanka', 'iran', 'afghanistan', 'turkey'
}

# Military callsign prefix tokens used across services
_MIL_CALLSIGN_TOKENS = frozenset([
    'RRR', 'DUKE', 'REACH', 'FORCE', 'MIL', 'PAF', 'PLAAF', 'PLAF',
    'IAF', 'TUAF', 'TURAF', 'RTAF', 'RTA', 'IRIAF', 'SLAF', 'BAF', 'MAF', 'MYNAF',
    'NAF', 'RAAF', 'RAF', 'USAF', 'USN', 'ARMY', 'RMAF', 'RSAF', 'SDR',
])

def _is_military_flight(record: dict) -> bool:
    """Return True if the record belongs to a military aircraft."""
    cat = (record.get('aircraft_category') or record.get('category') or '').strip()
    if cat == 'Military' or 'military' in cat.lower():
        return True
    if record.get('is_foreign_military') or record.get('is_military'):
        return True
    callsign = (record.get('callsign') or '').upper()
    if any(tok in callsign for tok in _MIL_CALLSIGN_TOKENS):
        return True
    ac_type = (record.get('aircraft_type') or '').lower()
    if 'military' in ac_type:
        return True
    return False


def _normalize_country(country_raw: str) -> str:
    """Lower-case + strip (and remove predicted suffix) for comparison against MONITORED_COUNTRIES."""
    if not country_raw:
        return ''
    cleaned = re.sub(r'\(predicted\)', '', country_raw, flags=re.I)
    cleaned = re.sub(r'\[predicted\]', '', cleaned, flags=re.I)
    return cleaned.strip().lower()


def _country_label(record: dict) -> str:
    """Return evidenced or inferred nationality."""
    return _infer_reg_country(record)


def _infer_reg_country(record: dict) -> str:
    """Infer registration country from record or registration prefix."""
    raw = classify_aircraft_nationality(record)
    cleaned = _normalize_country(raw)
    if cleaned and cleaned not in ('unknown', 'foreign', ''):
        return raw

    direct = (record.get('reg_country') or '').strip()
    direct_norm = _normalize_country(direct)
    if direct_norm and direct_norm not in ('unknown', 'foreign', ''):
        return direct

    reg = (record.get('registration') or record.get('callsign') or '').upper().strip()
    if reg.startswith('9N'): return 'Nepal'
    if reg.startswith('B-') or (len(reg) > 1 and reg[0] == 'B' and reg[1:].isdigit()): return 'China'
    if reg.startswith('AP'): return 'Pakistan'
    if reg.startswith('S2'): return 'Bangladesh'
    if reg.startswith('XY') or reg.startswith('XZ'): return 'Myanmar'
    if reg.startswith('4R'): return 'Sri Lanka'
    if reg.startswith('8Q'): return 'Maldives'
    if reg.startswith('YA'): return 'Afghanistan'
    if reg.startswith('VT'): return 'India'

    return direct or raw or 'Unknown'


def detect_military_boundary_violations(cur: dict, state: dict | None = None) -> list:
    """MIL-001/002/003 for one record (see mil_rules.py). Stateless convenience wrapper.

    The live ingestor persists per-aircraft sortie state and calls mil_rules.evaluate directly; this
    returns just the alerts a record would raise given `state` (default: first sighting). It sends
    no notifications.
    """
    alerts, _landings, _state = mil_rules.evaluate(cur, state, get_rule_by_code)
    return alerts


def eval_all_rules_for_record(cur: dict, prev: dict | None = None) -> list:
    """
    Evaluates all rule engines (military boundary, airbase, geofence, emergency squawks) for a given flight record.
    Returns a list of anomaly dicts.
    """
    anomalies = []
    if not cur or is_indian_aircraft(cur):
        return anomalies

    # 1. MIL-001/002/003 are evaluated by the ingestor per aircraft with persisted sortie state
    #    (mil_rules.evaluate); evaluating them here statelessly would duplicate those alerts.

    # 2. Priority Airbase rule (AIR-001)
    try:
        air_anoms = eval_priority_airbase_rule(cur)
        if air_anoms:
            anomalies.extend(air_anoms)
    except Exception:
        pass

    # 3. Geofence rule (GEO-001)
    try:
        geo_anoms = eval_geofence_rule(cur)
        if geo_anoms:
            anomalies.extend(geo_anoms)
    except Exception:
        pass

    # 4. Emergency Squawk rule (7500, 7600, 7700)
    try:
        sq_anoms = eval_emergency_squawk_rule(cur)
        if sq_anoms:
            anomalies.extend(sq_anoms)
    except Exception:
        pass

    return anomalies


try:
    import notifications
except Exception:
    notifications = None

# ─── Dynamic Rules Database Sync & In-Memory Cache ──────────────────────────────
_RULES_CACHE = {}
# This asyncio lock serializes cache publication and rule/geofence edits only
# within this worker process. The SQL row lock protects database writes across
# workers; this lock does not synchronize per-worker in-memory caches.
RULE_CONFIG_EDIT_LOCK = asyncio.Lock()

# ─── Default Seed Rules Definitions ──────────────────────────────────────────────
SEED_RULES = [
    {
        'rule_code': 'MIL-001', 'name': 'Foreign Military Entry / Landing in Monitored Country', 'category': 'Military Boundary',
        'anomaly_type': 'military_cross_border', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {'confirm_points': 2, 'sortie_gap_minutes': 60, 'realert_minutes': 30},
        'monitored_countries': ['pakistan', 'china', 'nepal', 'bhutan', 'bangladesh', 'myanmar', 'sri lanka', 'iran', 'turkey', 'afghanistan'],
        'description': 'Military aircraft of any other country enters or lands in the airspace (land + 12 nm) of a monitored country. Needs data-source/registry-confirmed military category and country.'
    },
    {
        'rule_code': 'MIL-002', 'name': 'Monitored Country Military Entry / Landing Abroad', 'category': 'Military Boundary',
        'anomaly_type': 'military_cross_border', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {}, 'monitored_countries': ['pakistan', 'china', 'nepal', 'bhutan', 'bangladesh', 'myanmar', 'sri lanka', 'iran', 'turkey', 'afghanistan'],
        'description': 'Military aircraft belonging to a monitored country enters or lands in any non-monitored country (India included).'
    },
    {
        'rule_code': 'MIL-003', 'name': 'Monitored Country Domestic Military Movement', 'category': 'Military Boundary',
        'anomaly_type': 'domestic_mil_movement', 'severity_level': 'high', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {'min_displacement_km': 50}, 'monitored_countries': ['pakistan', 'china', 'nepal', 'bhutan', 'bangladesh', 'myanmar', 'sri lanka', 'iran', 'turkey', 'afghanistan'],
        'description': 'Military aircraft of a monitored country moves from one location to another (>= 50 km) within its own airspace.'
    },
    {
        'rule_code': 'MIL-004', 'name': 'Military Low-Altitude IFF/Squawk Toggle', 'category': 'Military Boundary',
        'anomaly_type': 'military_iff_toggle_low_altitude', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {'max_altitude_ft': 2000, 'min_ground_speed': 80},
        'monitored_countries': ['pakistan'],
        'description': 'Military aircraft switched IFF / Squawk ON or OFF at or below 2,000 ft AMSL within Pakistan airspace.'
    },
    {
        'rule_code': 'RULE-001', 'name': 'Emergency Transponder Squawk', 'category': 'Tactical Threat',
        'anomaly_type': 'emergency_squawk', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {'squawks': ['7700', '7500']}, 'monitored_countries': [],
        'description': 'Squawk 7700 (General Emergency) or 7500 (Hijack) activated.'
    },
    {
        'rule_code': 'RULE-005', 'name': 'Foreign Military Airspace Boundary Violation', 'category': 'Military Boundary',
        'anomaly_type': 'boundary_violation', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {}, 'monitored_countries': [],
        'description': 'Foreign military flight entering restricted airspace boundary zone.'
    },
    {
        'rule_code': 'RULE-006', 'name': 'Livery / Operator Mismatch', 'category': 'Tactical Threat',
        'anomaly_type': 'operator_mismatch', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {}, 'monitored_countries': [],
        'description': 'Livery spoofing detected: Painted operator differs from active operating operator.'
    },
    {
        'rule_code': 'RULE-007', 'name': 'Altimeter Spoofing / Mismatch', 'category': 'Telemetry Integrity',
        'anomaly_type': 'altimeter_spoofing', 'severity_level': 'high', 'enabled': True, 'send_email': False, 'send_notification': True,
        'thresholds': {'min_alt_baro_ft': 1000, 'min_alt_geom_ft': 1000, 'max_mismatch_ft': 4000}, 'monitored_countries': [],
        'description': 'Barometric vs Geometric altitude discrepancy greater than threshold.'
    },
    {
        'rule_code': 'RULE-009', 'name': 'Low-Altitude Circling Reconnaissance', 'category': 'Tactical Threat',
        'anomaly_type': 'circling_pattern', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {'duration_mins': 55, 'max_altitude_ft': 8000, 'max_speed_kts': 180, 'circular_variance_R': 0.8}, 'monitored_countries': [],
        'description': 'Low-altitude circling or loitering reconnaissance detected over duration threshold.'
    },
    {
        'rule_code': 'RULE-010', 'name': 'Pattern-of-Life Spatial Deviation', 'category': 'PoL Deviation',
        'anomaly_type': 'spatial_deviation', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {'corridor_offset_deg': 0.15}, 'monitored_countries': [],
        'description': 'Flight route diverging from historical PoL corridor baseline.'
    },
    {
        'rule_code': 'RULE-011', 'name': 'Pattern-of-Life Temporal Deviation', 'category': 'PoL Deviation',
        'anomaly_type': 'temporal_deviation', 'severity_level': 'medium', 'enabled': True, 'send_email': False, 'send_notification': True,
        'thresholds': {'hour_offset_hrs': 3}, 'monitored_countries': [],
        'description': 'Operating on non-standard weekday or atypical hour.'
    },
    {
        'rule_code': 'RULE-012', 'name': 'Pattern-of-Life Kinematic Deviation', 'category': 'PoL Deviation',
        'anomaly_type': 'kinematic_deviation', 'severity_level': 'medium', 'enabled': True, 'send_email': False, 'send_notification': True,
        'thresholds': {'min_cruise_speed_kts': 120, 'std_dev_multiplier': 2}, 'monitored_countries': [],
        'description': 'Cruising at atypical flight level outside baseline envelope.'
    },
    {
        'rule_code': 'RULE-013', 'name': 'GNSS Satellite Signal Loss', 'category': 'Telemetry Integrity',
        'anomaly_type': 'gnss_loss', 'severity_level': 'medium', 'enabled': True, 'send_email': False, 'send_notification': True,
        'thresholds': {}, 'monitored_countries': [],
        'description': 'Geometric GNSS altitude dropped out while Barometric altitude active.'
    },
    {
        'rule_code': 'RULE-014', 'name': 'ADS-B Telemetry Signal Loss', 'category': 'Telemetry Integrity',
        'anomaly_type': 'signal_loss', 'severity_level': 'low', 'enabled': True, 'send_email': False, 'send_notification': True,
        'thresholds': {'gap_minutes': 15}, 'monitored_countries': [],
        'description': 'ADS-B signal lost / telemetry gap exceeding threshold.'
    },
    {
        'rule_code': 'RULE-015', 'name': 'Uncorrelated Target Detection', 'category': 'Tactical Threat',
        'anomaly_type': 'uncorrelated_target', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {}, 'monitored_countries': [],
        'description': 'Hex code has no matching metadata entry in ICAO registry.'
    },
    {
        'rule_code': 'RULE-016', 'name': 'Suspected Military IFF Deactivation', 'category': 'Tactical Threat',
        'anomaly_type': 'iff_deactivation', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {'min_alt_ft': 20000, 'border_proximity_km': 50, 'gap_minutes': 15}, 'monitored_countries': [],
        'description': 'Foreign military aircraft signal dropped near border at high altitude.'
    },
    {
        'rule_code': 'RULE-017', 'name': 'Repeat Cross-Border Incursion', 'category': 'Tactical Threat',
        'anomaly_type': 'repeat_incursion', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {'min_incursions': 2}, 'monitored_countries': [],
        'description': 'Foreign aircraft entered restricted airspace multiple times in rolling track.'
    },
    {
        'rule_code': 'RULE-018', 'name': 'Strategic Military Transit', 'category': 'Tactical Threat',
        'anomaly_type': 'bomber_transit', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {}, 'monitored_countries': [],
        'description': 'Strategic military bomber, transport, or refueller transit detected.'
    },
    {
        'rule_code': 'RULE-019', 'name': 'Border Reconnaissance Pattern', 'category': 'Tactical Threat',
        'anomaly_type': 'border_recon', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {'border_proximity_km': 50}, 'monitored_countries': [],
        'description': 'Foreign aircraft flying parallel to border without crossing.'
    },
    {
        'rule_code': 'RULE-020', 'name': 'Strategic Proxy Corridor Movement', 'category': 'Tactical Threat',
        'anomaly_type': 'proxy_corridor', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {}, 'monitored_countries': [],
        'description': 'Aircraft routing from Pakistan toward Strategic Proxy hubs.'
    },
    {
        'rule_code': 'RULE-021', 'name': 'Rapid / Extreme Altitude Change', 'category': 'Telemetry Integrity',
        'anomaly_type': 'rapid_altitude_change', 'severity_level': 'medium', 'enabled': True, 'send_email': False, 'send_notification': True,
        'thresholds': {'rapid_delta_ft': 3000, 'extreme_delta_ft': 5000, 'within_minutes': 5}, 'monitored_countries': [],
        'description': 'Rapid altitude change exceeding threshold within 5 minutes.'
    },
    {
        'rule_code': 'AIR-001', 'name': 'Priority Airbase Landing, Takeoff & Proximity Alert', 'category': 'Airbase Security',
        'anomaly_type': 'priority_airbase_alert', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {
            'max_proximity_km': 50.0,
            'heli_max_alt_ft': 1000,
            'heli_max_speed_kts': 80,
            'other_max_alt_ft': 2000,
            'other_max_speed_kts': 160
        },
        'monitored_countries': [],
        'monitored_airports': [
            'BD-0002', 'BD-0008', 'BD-0041', 'CN-0030', 'CN-0045', 'CN-0125', 'CN-0135', 'CN-0366', 'CN-AFB-019', 'CN-AFB-020',
            'CN-AFB-027', 'CN-AFB-033', 'OEJF', 'OPJA', 'OPLA', 'OPLH_PAF', 'OPMI', 'OPMR', 'OPMS', 'OPMT', 'OPMW_PAF', 'OPPS',
            'OPQT', 'OPRN', 'OPRQ', 'OPSD', 'OPSF', 'OPSK', 'OPSR', 'PK-0009', 'PK-0070', 'PK-AFB-011', 'THW', 'VCBI', 'VCCA',
            'VCCC', 'VCCH', 'VCCJ', 'VCCK', 'VCCN', 'VCCV', 'VCCW', 'VGJR', 'VGTJ', 'VNDT', 'VNKT', 'VNRT', 'VNSI', 'VNSK',
            'VQBT', 'VQGP', 'VQPR', 'VQTY', 'VRDA', 'VRMG', 'VRMH', 'VY02', 'VYHB', 'VYHL', 'VYME', 'VYMK', 'VYML', 'VYNS',
            'VYNT', 'VYPN', 'VYTO', 'VYYY', 'ZLJQ', 'ZUAL', 'ZUBD', 'ZUDZ', 'ZULS', 'ZUNZ', 'ZURK', 'ZWSH', 'ZWTN'
        ],
        'description': 'Alerts when any aircraft (military, UAV, commercial, general aviation, or unknown) lands, takes off, or operates near configured priority airbases.'
    },
    {
        'rule_code': 'GEO-001', 'name': 'Custom Circular Geofence Landing, Takeoff & Proximity Alert', 'category': 'Geofence Security',
        'anomaly_type': 'geofence_incursion_alert', 'severity_level': 'critical', 'enabled': True, 'send_email': True, 'send_notification': True,
        'thresholds': {
            'heli_max_alt_ft': 1000,
            'heli_max_speed_kts': 80,
            'other_max_alt_ft': 2000,
            'other_max_speed_kts': 160
        },
        'monitored_countries': [],
        'monitored_airports': [],
        'monitored_geofences': [
            {
                'id': 'gf_default_01',
                'name': 'Northern Border Tactical Perimeter Alpha',
                'lat': 34.0150,
                'lon': 71.5249,
                'radius_km': 25.0
            }
        ],
        'description': 'Triggers critical alerts when any aircraft (especially with missing callsigns/registration) enters, operates, lands, or takes off inside user-defined circular geofenced zones.'
    }
]

# Cache of priority airbase coordinates: { ident: {'ident': ..., 'name': ..., 'lat': ..., 'lon': ..., 'country': ..., 'is_priority': ...} }
_AIRBASE_COORDS_CACHE = {}

# Comprehensive Airport-to-Country Mapping Cache (loaded from flight_tracking_adsb.airport_country)
_AIRPORT_TO_COUNTRY_CACHE = {
    'OPIS': 'Pakistan', 'OPRN': 'Pakistan', 'OPKC': 'Pakistan', 'OPLA': 'Pakistan',
    'OPMT': 'Pakistan', 'OPSR': 'Pakistan', 'OPNH': 'Pakistan', 'OPQS': 'Pakistan',
    'OPPS': 'Pakistan', 'OPGD': 'Pakistan', 'OPSN': 'Pakistan', 'OPCL': 'Pakistan',
    'ZBAD': 'China', 'ZBAA': 'China', 'ZSHC': 'China', 'ZSSS': 'China', 'ZSPD': 'China',
    'ZUCK': 'China', 'ZUUU': 'China', 'ZGSZ': 'China', 'ZGGG': 'China', 'ZLXY': 'China',
    'VIDP': 'India', 'VABB': 'India', 'VOBL': 'India', 'VOMM': 'India', 'VECC': 'India',
    'OAKB': 'Afghanistan', 'OAKN': 'Afghanistan', 'OAHR': 'Afghanistan',
    'OIIE': 'Iran', 'OIII': 'Iran', 'OISS': 'Iran', 'OIKB': 'Iran',
    'OMDB': 'United Arab Emirates', 'OMAA': 'United Arab Emirates', 'OMDW': 'United Arab Emirates',
    'OEMA': 'Saudi Arabia', 'OERK': 'Saudi Arabia', 'OEJN': 'Saudi Arabia',
    'LTFM': 'Turkey', 'LTBA': 'Turkey', 'LTFJ': 'Turkey',
    'VGHS': 'Bangladesh', 'VNCG': 'Nepal', 'VNKT': 'Nepal', 'VQPR': 'Bhutan',
    'VCBI': 'Sri Lanka', 'VYYY': 'Myanmar', 'UUEE': 'Russia', 'UUDD': 'Russia'
}

ISO_TO_COUNTRY_NAME = {
    'PK': 'Pakistan', 'CN': 'China', 'IR': 'Iran', 'AF': 'Afghanistan',
    'IN': 'India', 'RU': 'Russia', 'AE': 'United Arab Emirates', 'SA': 'Saudi Arabia',
    'TR': 'Turkey', 'BD': 'Bangladesh', 'MM': 'Myanmar', 'LK': 'Sri Lanka',
    'NP': 'Nepal', 'BT': 'Bhutan', 'US': 'United States', 'GB': 'United Kingdom',
    'FR': 'France', 'DE': 'Germany', 'JP': 'Japan', 'KP': 'North Korea',
    'KR': 'South Korea', 'TH': 'Thailand', 'VN': 'Vietnam', 'MY': 'Malaysia',
    'SG': 'Singapore', 'ID': 'Indonesia'
}

COUNTRY_NAME_TO_ISO = {
    'PAKISTAN': 'PK', 'CHINA': 'CN', 'IRAN': 'IR', 'AFGHANISTAN': 'AF',
    'INDIA': 'IN', 'RUSSIA': 'RU', 'RUSSIAN FEDERATION': 'RU',
    'UNITED ARAB EMIRATES': 'AE', 'UAE': 'AE', 'SAUDI ARABIA': 'SA',
    'TURKEY': 'TR', 'TURKIYE': 'TR', 'BANGLADESH': 'BD', 'MYANMAR': 'MM', 'BURMA': 'MM',
    'SRI LANKA': 'LK', 'NEPAL': 'NP', 'BHUTAN': 'BT',
    'UNITED STATES': 'US', 'USA': 'US', 'UNITED KINGDOM': 'GB', 'UK': 'GB',
    'FRANCE': 'FR', 'GERMANY': 'DE', 'JAPAN': 'JP',
    'NORTH KOREA': 'KP', 'SOUTH KOREA': 'KR', 'THAILAND': 'TH',
    'VIETNAM': 'VN', 'MALAYSIA': 'MY', 'SINGAPORE': 'SG', 'INDONESIA': 'ID'
}

def _normalize_country_name(name: str) -> str:
    """Normalize country names or codes to upper standard uppercase name."""
    if not name:
        return ""
    n = str(name).strip().upper()
    if n in ISO_TO_COUNTRY_NAME:
        return ISO_TO_COUNTRY_NAME[n].upper()
    iso = COUNTRY_NAME_TO_ISO.get(n)
    if iso and iso in ISO_TO_COUNTRY_NAME:
        return ISO_TO_COUNTRY_NAME[iso].upper()
    return n

def get_country_from_icao_prefix(ident: str) -> str:
    """Infer country name from 4-letter ICAO airport code prefix."""
    if not ident:
        return ""
    u = ident.strip().upper()
    if u.startswith('OP'):
        return 'Pakistan'
    if u.startswith(('ZB', 'ZS', 'ZL', 'ZU', 'ZY', 'ZG', 'ZH')):
        return 'China'
    if u.startswith(('VA', 'VE', 'VI', 'VO')):
        return 'India'
    if u.startswith(('OI', 'OIII')):
        return 'Iran'
    if u.startswith('OA'):
        return 'Afghanistan'
    if u.startswith('OM'):
        return 'United Arab Emirates'
    if u.startswith('OE'):
        return 'Saudi Arabia'
    if u.startswith('LT'):
        return 'Turkey'
    if u.startswith(('VG',)):
        return 'Bangladesh'
    if u.startswith(('VN',)):
        return 'Nepal'
    if u.startswith(('VQ',)):
        return 'Bhutan'
    if u.startswith(('VC',)):
        return 'Sri Lanka'
    if u.startswith(('VY', 'V8')):
        return 'Myanmar'
    if u.startswith(('VT',)):
        return 'Thailand'
    if u.startswith(('VV',)):
        return 'Vietnam'
    if u.startswith('U'):
        return 'Russia'
    return ""

# Spatial Hash Grid for Ultra-Fast Nearest Airport and Country Resolution
_AIRPORT_SPATIAL_GRID = {}

def _rebuild_airport_spatial_grid():
    """Build 1-degree spatial hash grid from _AIRBASE_COORDS_CACHE."""
    global _AIRPORT_SPATIAL_GRID
    grid = {}
    for ap in _AIRBASE_COORDS_CACHE.values():
        lat = ap.get('lat')
        lon = ap.get('lon')
        if lat is not None and lon is not None:
            cell = (int(lat), int(lon))
            if cell not in grid:
                grid[cell] = []
            grid[cell].append(ap)
    _AIRPORT_SPATIAL_GRID = grid

def find_nearest_airport_from_coords(lat, lon, max_radius_deg=5.0) -> dict | None:
    """Find the closest airport from coordinates using spatial grid."""
    if lat is None or lon is None:
        return None
    try:
        lat = float(lat)
        lon = float(lon)
    except (ValueError, TypeError):
        return None

    if not _AIRPORT_SPATIAL_GRID and _AIRBASE_COORDS_CACHE:
        _rebuild_airport_spatial_grid()

    c_lat, c_lon = int(lat), int(lon)
    rad_cells = int(max_radius_deg) + 1
    best_dist_sq = max_radius_deg * max_radius_deg
    best_ap = None

    for dlat in range(-rad_cells, rad_cells + 1):
        for dlon in range(-rad_cells, rad_cells + 1):
            cell = (c_lat + dlat, c_lon + dlon)
            for ap in _AIRPORT_SPATIAL_GRID.get(cell, []):
                dist_sq = (ap['lat'] - lat)**2 + (ap['lon'] - lon)**2
                eff_dist_sq = dist_sq * (0.85 if ap.get('is_priority') else 1.0)
                if eff_dist_sq < best_dist_sq:
                    best_dist_sq = eff_dist_sq
                    best_ap = ap

    return best_ap

def get_country_from_coords(lat, lon, max_radius_deg=5.0) -> str:
    """Resolve country name from coordinates by finding nearest airport."""
    ap = find_nearest_airport_from_coords(lat, lon, max_radius_deg)
    if ap:
        c = get_country_for_airport(ap['ident'])
        if c:
            return c
        iso = (ap.get('country') or '').upper()
        return ISO_TO_COUNTRY_NAME.get(iso, iso)
    return ""

def get_country_for_airport(ident: str) -> str:
    """Resolve country name for an airport code using cache and fallback prefix matching."""
    if not ident:
        return ""
    up = ident.strip().upper()
    if up in _AIRPORT_TO_COUNTRY_CACHE:
        return _AIRPORT_TO_COUNTRY_CACHE[up]
    if up in _AIRBASE_COORDS_CACHE and _AIRBASE_COORDS_CACHE[up].get('country'):
        iso = _AIRBASE_COORDS_CACHE[up]['country'].upper()
        return ISO_TO_COUNTRY_NAME.get(iso, iso)
    return get_country_from_icao_prefix(up)

async def update_airbase_cache_from_db(conn=None):
    """Load/refresh master airport locations for rule evaluations."""
    global _AIRBASE_COORDS_CACHE, _AIRPORT_TO_COUNTRY_CACHE
    if conn:
        try:
            rows = await conn.fetch("""
                SELECT ident, name, latitude_deg, longitude_deg, iso_country, COALESCE(is_priority, FALSE) as is_priority
                FROM flight_tracking_adsb.master_airport_locations
            """)
            _AIRBASE_COORDS_CACHE = {
                r['ident'].upper(): {
                    'ident': r['ident'],
                    'name': r['name'],
                    'lat': float(r['latitude_deg']),
                    'lon': float(r['longitude_deg']),
                    'country': r['iso_country'],
                    'is_priority': r['is_priority']
                } for r in rows if r['latitude_deg'] is not None and r['longitude_deg'] is not None
            }
            _rebuild_airport_spatial_grid()
        except Exception as e:
            print(f"[AIRBASE CACHE WARN] {e}", flush=True)

        try:
            ac_rows = await conn.fetch("SELECT ident, country FROM flight_tracking_adsb.airport_country WHERE ident IS NOT NULL AND country IS NOT NULL")
            if ac_rows:
                _AIRPORT_TO_COUNTRY_CACHE.update({r['ident'].upper(): r['country'] for r in ac_rows})
        except Exception as e:
            print(f"[AIRPORT COUNTRY CACHE WARN] {e}", flush=True)

def update_airbase_cache_sync(cursor) -> bool:
    """psycopg2 twin of update_airbase_cache_from_db for the synchronous ingestor."""
    global _AIRBASE_COORDS_CACHE, _AIRPORT_TO_COUNTRY_CACHE
    try:
        cursor.execute("""
            SELECT ident, name, latitude_deg, longitude_deg, iso_country, COALESCE(is_priority, FALSE) AS is_priority
            FROM flight_tracking_adsb.master_airport_locations
            WHERE latitude_deg IS NOT NULL AND longitude_deg IS NOT NULL
        """)
        cols = [d[0] for d in cursor.description]
        rows = [r if isinstance(r, dict) else dict(zip(cols, r)) for r in cursor.fetchall()]
        cache = {
            str(r['ident']).upper(): {
                'ident': r['ident'], 'name': r['name'], 'lat': float(r['latitude_deg']), 'lon': float(r['longitude_deg']),
                'country': r['iso_country'], 'is_priority': bool(r['is_priority']),
            } for r in rows if r.get('ident') and r.get('latitude_deg') is not None and r.get('longitude_deg') is not None
        }
        if cache:
            _AIRBASE_COORDS_CACHE = cache
            _rebuild_airport_spatial_grid()

        try:
            cursor.execute("SELECT ident, country FROM flight_tracking_adsb.airport_country WHERE ident IS NOT NULL AND country IS NOT NULL")
            ac_rows = cursor.fetchall()
            if ac_rows:
                _AIRPORT_TO_COUNTRY_CACHE.update({r[0].upper(): r[1] for r in ac_rows if r[0] and r[1]})
        except Exception:
            pass

        return True
    except Exception as e:
        print(f"[AIRBASE CACHE WARN (sync)] {e}", flush=True)
        return False


async def load_rules_from_db(conn):
    """Fetch all configured rules from rules_config ShaktiDB table into in-memory cache."""
    global _RULES_CACHE, MONITORED_COUNTRIES
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS flight_tracking_adsb.rules_config (
                rule_code VARCHAR(32) PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                category VARCHAR(64) NOT NULL,
                anomaly_type VARCHAR(64) NOT NULL,
                severity_level VARCHAR(32) NOT NULL,
                enabled BOOLEAN DEFAULT TRUE,
                send_email BOOLEAN DEFAULT TRUE,
                send_notification BOOLEAN DEFAULT TRUE,
                thresholds JSONB DEFAULT '{}'::jsonb,
                monitored_countries JSONB DEFAULT '[]'::jsonb,
                monitored_airports JSONB DEFAULT '[]'::jsonb,
                monitored_geofences JSONB DEFAULT '[]'::jsonb,
                description TEXT,
                last_updated_at TIMESTAMPTZ DEFAULT NOW()
            );
        """)
        await conn.execute("""
            ALTER TABLE flight_tracking_adsb.rules_config 
            ADD COLUMN IF NOT EXISTS monitored_airports JSONB DEFAULT '[]'::jsonb;
        """)
        await conn.execute("""
            ALTER TABLE flight_tracking_adsb.rules_config 
            ADD COLUMN IF NOT EXISTS monitored_geofences JSONB DEFAULT '[]'::jsonb;
        """)
        await update_airbase_cache_from_db(conn)

        rows = await conn.fetch("SELECT rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, thresholds, monitored_countries, monitored_airports, monitored_geofences, description FROM flight_tracking_adsb.rules_config")
        if not rows:
            await reset_all_rules_in_db(conn)
            rows = await conn.fetch("SELECT rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, thresholds, monitored_countries, monitored_airports, monitored_geofences, description FROM flight_tracking_adsb.rules_config")
        else:
            existing_codes = {r['rule_code'] for r in rows}
            missing_seeds = [s for s in SEED_RULES if s['rule_code'] not in existing_codes]
            if missing_seeds:
                for seed_rule in missing_seeds:
                    await conn.execute("""
                        INSERT INTO flight_tracking_adsb.rules_config (
                            rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, thresholds, monitored_countries, monitored_airports, monitored_geofences, description, last_updated_at
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10::jsonb, $11::jsonb, $12::jsonb, $13, NOW())
                        ON CONFLICT (rule_code) DO NOTHING;
                    """, seed_rule['rule_code'], seed_rule['name'], seed_rule['category'], seed_rule['anomaly_type'], seed_rule['severity_level'], seed_rule['enabled'], seed_rule['send_email'], seed_rule['send_notification'], json.dumps(seed_rule['thresholds']), json.dumps(seed_rule['monitored_countries']), json.dumps(seed_rule.get('monitored_airports', [])), json.dumps(seed_rule.get('monitored_geofences', [])), seed_rule['description'])
                    print(f"[RULES AUTO-SYNC] Inserted missing seed rule {seed_rule['rule_code']}", flush=True)
                rows = await conn.fetch("SELECT rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, thresholds, monitored_countries, monitored_airports, monitored_geofences, description FROM flight_tracking_adsb.rules_config")

        cache = {}
        monitored_set = set()
        for r in rows:
            rc = r['rule_code']
            ma = json.loads(r['monitored_airports']) if isinstance(r['monitored_airports'], str) else (r['monitored_airports'] or [])
            if rc == 'AIR-001':
                priority_idents = [k for k, v in _AIRBASE_COORDS_CACHE.items() if v.get('is_priority')]
                if priority_idents:
                    combined_ma = list(set([a.upper().strip() for a in ma] + priority_idents))
                    if len(combined_ma) > len(ma):
                        ma = combined_ma
                        try:
                            await conn.execute("UPDATE flight_tracking_adsb.rules_config SET monitored_airports = $1::jsonb WHERE rule_code = 'AIR-001'", json.dumps(ma))
                        except Exception as update_err:
                            print(f"[AIR-001 PRIORITY AUTO-FILL WARN] {update_err}", flush=True)
            item = _rule_row_to_item(r, monitored_airports=ma)
            cache[rc] = item
            monitored_set.update(item['monitored_countries'])
        if cache:
            _RULES_CACHE = cache
        else:
            _RULES_CACHE = {r['rule_code']: r for r in SEED_RULES}
        if monitored_set:
            MONITORED_COUNTRIES = monitored_set
        return True
    except Exception as e:
        print(f"[RULES DB LOAD WARN] {e}", flush=True)
        _RULES_CACHE = {r['rule_code']: r for r in SEED_RULES}
        return False

async def reset_single_rule_in_db(conn, rule_code: str) -> dict:
    """Reset a specific rule to its seed default parameters."""
    clean_code = rule_code.strip().upper()
    seed_item = next((r for r in SEED_RULES if r['rule_code'].upper() == clean_code), None)
    if not seed_item:
        raise ValueError(f"No seed default defined for rule {rule_code}")

    await conn.execute("""
        UPDATE flight_tracking_adsb.rules_config
        SET name = $1, category = $2, anomaly_type = $3, severity_level = $4,
            enabled = $5, send_email = $6, send_notification = $7,
            thresholds = $8::jsonb, monitored_countries = $9::jsonb, monitored_airports = $10::jsonb, monitored_geofences = $11::jsonb, description = $12, last_updated_at = NOW()
        WHERE rule_code = $13
    """, seed_item['name'], seed_item['category'], seed_item['anomaly_type'], seed_item['severity_level'],
       seed_item['enabled'], seed_item['send_email'], seed_item['send_notification'],
       json.dumps(seed_item['thresholds']), json.dumps(seed_item['monitored_countries']),
       json.dumps(seed_item.get('monitored_airports', [])), json.dumps(seed_item.get('monitored_geofences', [])), seed_item['description'], rule_code)

    await load_rules_from_db(conn)
    return _RULES_CACHE.get(rule_code, {})

async def reset_all_rules_in_db(conn):
    """Reset all rules in the database to system seed defaults."""
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS flight_tracking_adsb.rules_config (
            rule_code VARCHAR(32) PRIMARY KEY,
            name VARCHAR(128) NOT NULL,
            category VARCHAR(64) NOT NULL,
            anomaly_type VARCHAR(64) NOT NULL,
            severity_level VARCHAR(32) NOT NULL,
            enabled BOOLEAN DEFAULT TRUE,
            send_email BOOLEAN DEFAULT TRUE,
            send_notification BOOLEAN DEFAULT TRUE,
            thresholds JSONB DEFAULT '{}'::jsonb,
            monitored_countries JSONB DEFAULT '[]'::jsonb,
            monitored_airports JSONB DEFAULT '[]'::jsonb,
            monitored_geofences JSONB DEFAULT '[]'::jsonb,
            description TEXT,
            last_updated_at TIMESTAMPTZ DEFAULT NOW()
        );
    """)
    await conn.execute("""
        ALTER TABLE flight_tracking_adsb.rules_config 
        ADD COLUMN IF NOT EXISTS monitored_airports JSONB DEFAULT '[]'::jsonb;
    """)
    await conn.execute("""
        ALTER TABLE flight_tracking_adsb.rules_config 
        ADD COLUMN IF NOT EXISTS monitored_geofences JSONB DEFAULT '[]'::jsonb;
    """)
    for r in SEED_RULES:
        await conn.execute("""
            INSERT INTO flight_tracking_adsb.rules_config (
                rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, thresholds, monitored_countries, monitored_airports, monitored_geofences, description, last_updated_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10::jsonb, $11::jsonb, $12::jsonb, $13, NOW())
            ON CONFLICT (rule_code) DO UPDATE SET
                name = EXCLUDED.name,
                category = EXCLUDED.category,
                anomaly_type = EXCLUDED.anomaly_type,
                severity_level = EXCLUDED.severity_level,
                enabled = EXCLUDED.enabled,
                send_email = EXCLUDED.send_email,
                send_notification = EXCLUDED.send_notification,
                thresholds = EXCLUDED.thresholds,
                monitored_countries = EXCLUDED.monitored_countries,
                monitored_airports = EXCLUDED.monitored_airports,
                monitored_geofences = EXCLUDED.monitored_geofences,
                description = EXCLUDED.description,
                last_updated_at = NOW();
        """, r['rule_code'], r['name'], r['category'], r['anomaly_type'], r['severity_level'], r['enabled'], r['send_email'], r['send_notification'], json.dumps(r['thresholds']), json.dumps(r['monitored_countries']), json.dumps(r.get('monitored_airports', [])), json.dumps(r.get('monitored_geofences', [])), r['description'])
    
    await load_rules_from_db(conn)

_RULE_SELECT_COLUMNS = "rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, thresholds, monitored_countries, monitored_airports, monitored_geofences, description"
_VALID_SEVERITIES = ('critical', 'high', 'medium', 'low')


def _json_field(value, default):
    """rules_config JSONB columns arrive as str (asyncpg) or already-decoded (psycopg2)."""
    if isinstance(value, str):
        return json.loads(value)
    return value or default


def _rule_row_to_item(r, monitored_airports=None) -> dict:
    """Shared rules_config row -> cache item, used by both the asyncpg and psycopg2 loaders."""
    mc = _json_field(r['monitored_countries'], [])
    ma = monitored_airports if monitored_airports is not None else _json_field(r['monitored_airports'], [])
    return {
        'rule_code': r['rule_code'],
        'name': r['name'],
        'category': r['category'],
        'anomaly_type': r['anomaly_type'],
        'severity_level': r['severity_level'],
        'enabled': r['enabled'],
        'send_email': r['send_email'],
        'send_notification': r['send_notification'],
        'thresholds': _json_field(r['thresholds'], {}),
        'monitored_countries': [c.lower().strip() for c in mc],
        'monitored_airports': [a.upper().strip() for a in ma],
        'monitored_geofences': _json_field(r['monitored_geofences'], []),
        'description': r['description']
    }


def _apply_rule_rows(rows) -> bool:
    """Build the cache from rules_config rows; an empty result leaves the cache as is."""
    global _RULES_CACHE, MONITORED_COUNTRIES
    cache = {}
    monitored_set = set()
    for r in rows:
        item = _rule_row_to_item(r)
        cache[item['rule_code']] = item
        monitored_set.update(item['monitored_countries'])
    if not cache:
        return False
    _RULES_CACHE = cache
    if monitored_set:
        MONITORED_COUNTRIES = monitored_set
    return True


def load_rules_from_db_sync(cursor) -> bool:
    """psycopg2 twin of load_rules_from_db for the synchronous ingestor.

    Read-only: never creates or seeds the table. A missing table/columns is logged and the
    cache is left untouched.
    """
    try:
        cursor.execute(f"SELECT {_RULE_SELECT_COLUMNS} FROM flight_tracking_adsb.rules_config")
        cols = [d[0] for d in cursor.description]
        rows = [r if isinstance(r, dict) else dict(zip(cols, r)) for r in cursor.fetchall()]
        return _apply_rule_rows(rows)
    except Exception as e:
        print(f"[RULES DB LOAD WARN (sync)] {e}", flush=True)
        return False


def _find_rule(anomaly_type, rule_code=None) -> dict | None:
    """rule_code wins only when its configured anomaly_type matches; else look up by anomaly_type."""
    if rule_code:
        r = _RULES_CACHE.get(rule_code)
        if r and (not anomaly_type or r.get('anomaly_type') == anomaly_type):
            return r
    if anomaly_type:
        return get_rule_by_anomaly_type(anomaly_type)
    return None


_SEVERITY_RANK = {'low': 0, 'medium': 1, 'high': 2, 'critical': 3}


def cap_severity(severity: str, ceiling: str) -> str:
    """The lower of `severity` and `ceiling` (unknown values pass through as `ceiling`)."""
    s, c = _SEVERITY_RANK.get(severity, 3), _SEVERITY_RANK.get(ceiling, 3)
    return severity if s <= c else ceiling


def resolve_severity(anomaly_type, rule_code=None, default='medium') -> str:
    """Severity configured in rules_config (Rule Builder), else `default`."""
    r = _find_rule(anomaly_type, rule_code)
    sev = str((r or {}).get('severity_level') or '').strip().lower()
    return sev if sev in _VALID_SEVERITIES else default


def rule_enabled(anomaly_type, rule_code=None) -> bool:
    """False only when a config row exists and is disabled (missing config keeps behaviour)."""
    r = _find_rule(anomaly_type, rule_code)
    if r is None:
        return True
    return bool(r.get('enabled', True))


def get_rule_by_code(rule_code: str) -> dict | None:
    # custom (user-built) rules live in their own cache; without this fallback their send_email /
    # send_notification / enabled flags were ignored by send_alert_notifications
    return _RULES_CACHE.get(rule_code) or _CUSTOM_RULES_CACHE.get(rule_code)

def get_rule_by_anomaly_type(anomaly_type: str) -> dict | None:
    for r in _RULES_CACHE.values():
        if r.get('anomaly_type') == anomaly_type:
            return r
    return None

def get_all_rules_cache() -> list[dict]:
    return list(_RULES_CACHE.values())


def cache_monitored_geofences(geofences: list[dict]) -> bool:
    """Refresh only GEO-001's in-memory list after an atomic database edit."""
    rule = _RULES_CACHE.get('GEO-001')
    if rule is None:
        return False
    rule['monitored_geofences'] = list(geofences)
    return True

async def update_rule_config_in_db(conn, rule_code: str, updates: dict) -> dict:
    """Update rule settings in database and refresh cache."""
    async with RULE_CONFIG_EDIT_LOCK:
        return await _update_rule_config_locked(conn, rule_code, updates)


async def _update_rule_config_locked(conn, rule_code: str, updates: dict) -> dict:
    clean_code = rule_code.strip().upper()
    if clean_code == 'GEO-001' and 'monitored_geofences' in updates:
        raise ValueError('Geofences must be changed with the atomic geofence operations')

    allowed_columns = {
        'severity_level', 'enabled', 'send_email', 'send_notification',
        'thresholds', 'monitored_countries', 'monitored_airports', 'monitored_geofences',
    }
    columns = [column for column in updates if column in allowed_columns]
    async with conn.transaction():
        row = await conn.fetchrow(
            "SELECT rule_code FROM flight_tracking_adsb.rules_config WHERE rule_code = $1 FOR UPDATE",
            clean_code,
        )
        if not row:
            raise ValueError(f"Rule code {clean_code} not found")
        if columns:
            assignments = []
            params = []
            json_columns = {'thresholds', 'monitored_countries', 'monitored_airports', 'monitored_geofences'}
            for column in columns:
                value = updates[column]
                if column in json_columns:
                    value = json.dumps(value)
                params.append(value)
                cast = '::jsonb' if column in json_columns else ''
                assignments.append(f"{column} = ${len(params)}{cast}")
            assignments.append('last_updated_at = NOW()')
            params.append(clean_code)
            await conn.execute(
                "UPDATE flight_tracking_adsb.rules_config SET " + ', '.join(assignments) +
                f" WHERE rule_code = ${len(params)}",
                *params,
            )
    
    try:
        cache_refreshed = bool(await load_rules_from_db(conn))
    except Exception:
        cache_refreshed = False
    result = dict(_RULES_CACHE.get(clean_code, {}))
    result['cache_refreshed'] = cache_refreshed
    result['cache_refresh_action'] = None if cache_refreshed else 'Reload rules configuration before evaluating rules.'
    return result
    
# ─── Custom User-Defined Rules Engine ──────────────────────────────────────────
_CUSTOM_RULES_CACHE = {}


def audience_params(rule: dict) -> dict:
    """rule_parameters fragment for alerts raised by a custom rule: private rules are visible to (and e-mailed to) their owner only."""
    if (rule or {}).get('audience') == 'private' and (rule.get('owner_email') or '').strip():
        return {'audience': 'private', 'owner': rule['owner_email'].strip().lower()}
    return {}


async def load_custom_rules_from_db(conn):
    """Load user-defined custom rules from ShaktiDB custom_user_rules table into cache."""
    global _CUSTOM_RULES_CACHE
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS flight_tracking_adsb.custom_user_rules (
                rule_code VARCHAR(32) PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                category VARCHAR(64) NOT NULL DEFAULT 'Custom Rule',
                anomaly_type VARCHAR(64) NOT NULL DEFAULT 'custom_user_anomaly',
                severity_level VARCHAR(32) NOT NULL DEFAULT 'high',
                enabled BOOLEAN DEFAULT TRUE,
                send_email BOOLEAN DEFAULT TRUE,
                send_notification BOOLEAN DEFAULT TRUE,
                description TEXT,
                logic_operator VARCHAR(8) DEFAULT 'AND',
                conditions JSONB NOT NULL DEFAULT '[]'::jsonb,
                created_by VARCHAR(128) DEFAULT 'admin',
                created_at TIMESTAMPTZ DEFAULT NOW(),
                last_updated_at TIMESTAMPTZ DEFAULT NOW()
            );
        """)
        rows = await conn.fetch("SELECT * FROM flight_tracking_adsb.custom_user_rules ORDER BY created_at ASC")
        cache = {}
        for r in rows:
            rc = r['rule_code']
            conds = r['conditions']
            while isinstance(conds, str):
                try:
                    conds = json.loads(conds)
                except Exception:
                    break
            if not isinstance(conds, list):
                conds = []
            item = {
                'rule_code': rc,
                'name': r['name'],
                'category': r['category'],
                'anomaly_type': r['anomaly_type'],
                'severity_level': r['severity_level'],
                'enabled': r['enabled'],
                'send_email': r['send_email'],
                'send_notification': r['send_notification'],
                'description': r['description'],
                'logic_operator': r['logic_operator'] or 'AND',
                'conditions': conds,
                'created_by': r['created_by'],
                'owner_user_id': r.get('owner_user_id'),
                'owner_email': r.get('owner_email'),
                'audience': r.get('audience') or 'shared',
                'created_at': r['created_at'].isoformat() if hasattr(r['created_at'], 'isoformat') else str(r['created_at']),
                'last_updated_at': r['last_updated_at'].isoformat() if hasattr(r['last_updated_at'], 'isoformat') else str(r['last_updated_at'])
            }
            cache[rc] = item
        _CUSTOM_RULES_CACHE = cache
    except Exception as e:
        print(f"[CUSTOM RULES DB LOAD WARN] {e}", flush=True)

def get_all_custom_rules_cache() -> list:
    return list(_CUSTOM_RULES_CACHE.values())

def get_custom_rule_by_code(rule_code: str) -> dict | None:
    return _CUSTOM_RULES_CACHE.get(rule_code)

async def create_custom_rule_in_db(conn, rule_data: dict) -> dict:
    """Create a new custom user-defined rule in ShaktiDB."""
    await load_custom_rules_from_db(conn)
    existing_codes = list(_CUSTOM_RULES_CACHE.keys())
    rule_code = (rule_data.get('rule_code') or '').strip().upper()
    if not rule_code or not rule_code.startswith('CUSTOM-'):
        idx = 1
        while f"CUSTOM-{idx:03d}" in existing_codes:
            idx += 1
        rule_code = f"CUSTOM-{idx:03d}"

    name = rule_data.get('name', 'Custom Rule')
    category = rule_data.get('category', 'Custom Rule')
    anomaly_type = rule_data.get('anomaly_type', f"custom_{rule_code.lower().replace('-', '_')}")
    severity_level = rule_data.get('severity_level', 'high')
    enabled = rule_data.get('enabled', True)
    send_email = rule_data.get('send_email', True)
    send_notification = rule_data.get('send_notification', True)
    description = rule_data.get('description', '')
    logic_operator = str(rule_data.get('logic_operator') or 'AND').upper()
    conditions = rule_data.get('conditions', [])
    created_by = rule_data.get('created_by', 'admin')
    owner_user_id = rule_data.get('owner_user_id')
    owner_email = (rule_data.get('owner_email') or '').strip().lower() or None
    audience = 'private' if rule_data.get('audience') == 'private' and owner_email else 'shared'

    await conn.execute("""
        INSERT INTO flight_tracking_adsb.custom_user_rules (
            rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, description, logic_operator, conditions, created_by, created_at, last_updated_at,
            owner_user_id, owner_email, audience
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::jsonb, $12, NOW(), NOW(), $13, $14, $15)
        ON CONFLICT (rule_code) DO UPDATE SET
            name = EXCLUDED.name,
            category = EXCLUDED.category,
            anomaly_type = EXCLUDED.anomaly_type,
            severity_level = EXCLUDED.severity_level,
            enabled = EXCLUDED.enabled,
            send_email = EXCLUDED.send_email,
            send_notification = EXCLUDED.send_notification,
            description = EXCLUDED.description,
            logic_operator = EXCLUDED.logic_operator,
            conditions = EXCLUDED.conditions,
            last_updated_at = NOW();
    """, rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, description, logic_operator, json.dumps(conditions), created_by,
        owner_user_id, owner_email, audience)

    # Mirror to rules_config table
    th_payload = json.dumps({'logic_operator': logic_operator, 'conditions': conditions})
    await conn.execute("""
        INSERT INTO flight_tracking_adsb.rules_config (
            rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, thresholds, monitored_countries, description, last_updated_at
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10::jsonb, $11, NOW())
        ON CONFLICT (rule_code) DO UPDATE SET
            name = EXCLUDED.name,
            category = EXCLUDED.category,
            anomaly_type = EXCLUDED.anomaly_type,
            severity_level = EXCLUDED.severity_level,
            enabled = EXCLUDED.enabled,
            send_email = EXCLUDED.send_email,
            send_notification = EXCLUDED.send_notification,
            thresholds = EXCLUDED.thresholds,
            description = EXCLUDED.description,
            last_updated_at = NOW();
    """, rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, th_payload, json.dumps([]), description)

    await load_custom_rules_from_db(conn)
    created_rule = _CUSTOM_RULES_CACHE.get(rule_code, {})
    try:
        await backfill_custom_rule_in_db(conn, created_rule)
    except Exception as ex_bf:
        print(f"[CUSTOM RULE BACKFILL WARN] {ex_bf}", flush=True)
    return created_rule

def sync_custom_rules_cache(cur):
    """Synchronous version for psycopg2 cursors (e.g., ingestor)."""
    global _CUSTOM_RULES_CACHE
    try:
        cur.execute("SELECT rule_code, name, category, anomaly_type, severity_level, enabled, send_email, send_notification, description, logic_operator, conditions, created_by, owner_user_id, owner_email, COALESCE(audience, 'shared') FROM flight_tracking_adsb.custom_user_rules WHERE enabled = TRUE")
        rows = cur.fetchall()
        cache = {}
        for r in rows:
            rc = r[0]
            conds = r[10]
            while isinstance(conds, str):
                try:
                    conds = json.loads(conds)
                except Exception:
                    break
            if not isinstance(conds, list):
                conds = []
            item = {
                'rule_code': rc,
                'name': r[1],
                'category': r[2],
                'anomaly_type': r[3],
                'severity_level': r[4],
                'enabled': r[5],
                'send_email': r[6],
                'send_notification': r[7],
                'description': r[8],
                'logic_operator': r[9] or 'AND',
                'conditions': conds or [],
                'created_by': r[11],
                'owner_user_id': r[12],
                'owner_email': r[13],
                'audience': r[14]
            }
            cache[rc] = item
        _CUSTOM_RULES_CACHE = cache
    except Exception as e:
        pass

async def backfill_custom_rule_in_db(conn, custom_rule: dict) -> int:
    """
    Backfill historical matches for a newly created or updated custom user rule
    across tactical_flight_history into flight_anomalies.
    Returns the count of backfilled anomalies generated.
    """
    if not custom_rule or not custom_rule.get('enabled', True):
        return 0

    rule_code = custom_rule.get('rule_code', 'CUSTOM-001')
    anomaly_type = custom_rule.get('anomaly_type') or f"custom_{rule_code.lower().replace('-', '_')}"
    severity_level = custom_rule.get('severity_level', 'high')
    name = custom_rule.get('name', 'Custom Rule')
    c_desc = custom_rule.get('description') or 'Triggered by custom rule pattern.'
    desc = f"[{rule_code}] {name}: {c_desc}"

    conditions = custom_rule.get('conditions') or []
    logic_op = str(custom_rule.get('logic_operator') or 'AND').upper().strip()

    where_clauses = []
    params = []
    
    if logic_op == 'AND' and conditions:
        for c in conditions:
            if not isinstance(c, dict): continue
            field = str(c.get('field', '')).lower().strip()
            op = str(c.get('operator', '')).lower().strip()
            val = c.get('value')
            if op in ('equals', 'eq', '==') and val:
                if field in ('callsign', 'flight'):
                    params.append(str(val).strip().upper())
                    where_clauses.append(f"UPPER(callsign) = ${len(params)}")
                elif field in ('hex', 'icao_hex', 'icao24'):
                    params.append(str(val).strip().upper())
                    where_clauses.append(f"UPPER(hex) = ${len(params)}")
                elif field in ('registration', 'reg'):
                    params.append(str(val).strip().upper())
                    where_clauses.append(f"UPPER(registration) = ${len(params)}")
                elif field in ('takeoff_airport', 'origin_airport', 'orig_airport', 'dep_airport'):
                    params.append(str(val).strip().upper())
                    where_clauses.append(f"UPPER(origin_airport_icao) = ${len(params)}")
                elif field in ('landing_airport', 'dest_airport', 'destination_airport', 'arr_airport'):
                    params.append(str(val).strip().upper())
                    where_clauses.append(f"UPPER(destination_airport_icao) = ${len(params)}")
            elif op in ('in_list', 'in') and val:
                val_list = [v.strip().upper() for v in (val if isinstance(val, list) else str(val).split(','))]
                if field in ('callsign', 'flight'):
                    params.append(val_list)
                    where_clauses.append(f"UPPER(callsign) = ANY(${len(params)})")
                elif field in ('hex', 'icao_hex', 'icao24'):
                    params.append(val_list)
                    where_clauses.append(f"UPPER(hex) = ANY(${len(params)})")
                elif field in ('takeoff_airport', 'origin_airport', 'orig_airport', 'dep_airport'):
                    params.append(val_list)
                    where_clauses.append(f"UPPER(origin_airport_icao) = ANY(${len(params)})")
                elif field in ('landing_airport', 'dest_airport', 'destination_airport', 'arr_airport'):
                    params.append(val_list)
                    where_clauses.append(f"UPPER(destination_airport_icao) = ANY(${len(params)})")
            elif op == 'starts_with' and val:
                val_prefix = f"{str(val).strip().upper()}%"
                if field in ('takeoff_airport', 'origin_airport', 'orig_airport', 'dep_airport'):
                    params.append(val_prefix)
                    where_clauses.append(f"UPPER(origin_airport_icao) LIKE ${len(params)}")
                elif field in ('landing_airport', 'dest_airport', 'destination_airport', 'arr_airport'):
                    params.append(val_prefix)
                    where_clauses.append(f"UPPER(destination_airport_icao) LIKE ${len(params)}")

    where_str = ""
    if where_clauses:
        where_str = "WHERE " + " AND ".join(where_clauses)

    limit_str = "LIMIT 50000" if not where_clauses else "LIMIT 100000"
    query = f"""
        SELECT hex, callsign, registration, aircraft_type, manufacturer, reg_country,
               lat, lon, heading, ground_speed, vertical_rate, alt_geom as altitude_ft,
               in_inner_zone as in_india_airspace, last_seen_source as source_api,
               timestamp, squawk, category,
               origin_airport_icao, destination_airport_icao
        FROM flight_tracking_adsb.tactical_flight_history
        {where_str}
        ORDER BY timestamp DESC
        {limit_str}
    """
    
    try:
        rows = await conn.fetch(query, *params)
    except Exception as e:
        print(f"[CUSTOM RULE BACKFILL QUERY ERROR] {e}", flush=True)
        return 0

    inserted_count = 0
    for r in rows:
        rec = dict(r)
        if should_exclude_flight_from_rules(rec, rule_code=rule_code):
            continue

        if eval_custom_rule(rec, custom_rule):
            hex_code = (rec.get("hex") or "").strip().upper()
            ts = rec.get("timestamp")
            if not hex_code or not ts:
                continue
            dup = await conn.fetchrow("""
                SELECT id FROM flight_tracking_adsb.flight_anomalies
                WHERE UPPER(hex) = $1 AND anomaly_type = $2
                  AND detected_at >= ($3::timestamptz - INTERVAL '5 minutes')
                  AND detected_at <= ($3::timestamptz + INTERVAL '5 minutes')
                LIMIT 1
            """, hex_code, anomaly_type, ts)
            
            if not dup:
                await conn.execute("""
                    INSERT INTO flight_tracking_adsb.flight_anomalies (
                        hex, callsign, registration, aircraft_type, manufacturer, reg_country,
                        anomaly_type, severity_level, description, detected_lat, detected_lon,
                        in_india_airspace, heading, ground_speed, vertical_rate, altitude_ft,
                        rule_triggered, rule_parameters, source_api, alert_notified, detected_at
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, TRUE, $20)
                """,
                    hex_code, rec.get("callsign"), rec.get("registration"), rec.get("aircraft_type"),
                    rec.get("manufacturer"), rec.get("reg_country"), anomaly_type, severity_level, desc,
                    rec.get("lat"), rec.get("lon"), rec.get("in_india_airspace", False),
                    rec.get("heading", 0), rec.get("ground_speed", 0), rec.get("vertical_rate", 0),
                    rec.get("altitude_ft", 0), rule_code,
                    json.dumps({"rule_code": rule_code, "hex": hex_code, "backfill": True, **audience_params(custom_rule)}),
                    rec.get("source_api", "history_backfill"), ts
                )
                inserted_count += 1

    print(f"[CUSTOM RULE BACKFILL] Rule {rule_code}: Backfilled {inserted_count} historical anomalies.", flush=True)
    return inserted_count

async def update_custom_rule_in_db(conn, rule_code: str, updates: dict) -> dict:
    """Update custom user rule in database and refresh cache."""
    row = await conn.fetchrow("SELECT * FROM flight_tracking_adsb.custom_user_rules WHERE rule_code = $1", rule_code)
    if not row:
        raise ValueError(f"Custom rule code {rule_code} not found")

    cur_dict = dict(row)
    name = updates.get('name', cur_dict['name'])
    category = updates.get('category', cur_dict['category'])
    severity_level = updates.get('severity_level', cur_dict['severity_level'])
    enabled = updates.get('enabled', cur_dict['enabled'])
    send_email = updates.get('send_email', cur_dict['send_email'])
    send_notification = updates.get('send_notification', cur_dict['send_notification'])
    description = updates.get('description', cur_dict['description'])
    logic_operator = updates.get('logic_operator', cur_dict['logic_operator'])
    conditions = updates.get('conditions', cur_dict['conditions'])

    await conn.execute("""
        UPDATE flight_tracking_adsb.custom_user_rules
        SET name = $1, category = $2, severity_level = $3, enabled = $4, send_email = $5,
            send_notification = $6, description = $7, logic_operator = $8,
            conditions = $9::jsonb, last_updated_at = NOW()
        WHERE rule_code = $10
    """, name, category, severity_level, enabled, send_email, send_notification, description, logic_operator, json.dumps(conditions), rule_code)

    th_payload = json.dumps({'logic_operator': logic_operator, 'conditions': conditions})
    await conn.execute("""
        UPDATE flight_tracking_adsb.rules_config
        SET name = $1, category = $2, severity_level = $3, enabled = $4, send_email = $5,
            send_notification = $6, description = $7, thresholds = $8::jsonb, last_updated_at = NOW()
        WHERE rule_code = $9
    """, name, category, severity_level, enabled, send_email, send_notification, description, th_payload, rule_code)

    await load_custom_rules_from_db(conn)
    updated_rule = _CUSTOM_RULES_CACHE.get(rule_code, {})
    try:
        await backfill_custom_rule_in_db(conn, updated_rule)
    except Exception as ex_bf:
        print(f"[CUSTOM RULE BACKFILL WARN] {ex_bf}", flush=True)
    return updated_rule

async def delete_custom_rule_in_db(conn, rule_code: str) -> bool:
    """Delete a user-defined custom rule from database."""
    await conn.execute("DELETE FROM flight_tracking_adsb.custom_user_rules WHERE rule_code = $1", rule_code)
    await conn.execute("DELETE FROM flight_tracking_adsb.rules_config WHERE rule_code = $1", rule_code)
    await load_custom_rules_from_db(conn)
    return True

# ─── Custom Condition Evaluator ──────────────────────────────────────────
import re

def _get_record_field_val(record: dict, field: str):
    """Extract raw field value from telemetry record."""
    f = field.lower().strip()
    if f in ('alt_baro', 'baro_altitude', 'altitude'):
        try:
            val = record.get('alt_baro') if record.get('alt_baro') is not None else record.get('baro_altitude')
            if val is None:
                val = record.get('altitude')
            return float(val) if val is not None else None
        except Exception:
            return None
    elif f in ('alt_geom', 'geom_altitude'):
        try:
            val = record.get('alt_geom') if record.get('alt_geom') is not None else record.get('geom_altitude')
            return float(val) if val is not None else None
        except Exception:
            return None
    elif f in ('gs', 'speed', 'ground_speed'):
        try:
            return float(record.get('gs') or record.get('speed') or 0)
        except Exception:
            return 0.0
    elif f in ('vertical_rate', 'baro_rate', 'climb_rate'):
        try:
            return float(record.get('vertical_rate') or record.get('baro_rate') or 0)
        except Exception:
            return 0.0
    elif f in ('hex', 'icao', 'icao24', 'icao_hex', 'hex_code'):
        h = str(record.get('hex') or record.get('icao24') or record.get('icao') or '').strip().upper()
        return h[2:] if h.startswith('0X') else h
    elif f in ('callsign', 'flight'):
        return str(record.get('flight') or record.get('callsign') or '').strip().upper()
    elif f in ('registration', 'reg', 'tail'):
        return str(record.get('registration') or record.get('reg') or '').strip().upper()
    elif f in ('aircraft_type', 'type', 't'):
        return str(record.get('aircraft_type') or record.get('type') or record.get('t') or '').strip().upper()
    elif f in ('category', 'cat_class'):
        return str(record.get('category') or record.get('cat_class') or '').strip().lower()
    elif f in ('operator', 'op'):
        return str(record.get('operator') or record.get('op') or '').strip()
    elif f in ('reg_country', 'country'):
        c = record.get('reg_country')
        if not c and record.get('registration'):
            c = get_country_from_registration(record['registration'])
        return str(c or '').strip()
    elif f in ('takeoff_country', 'origin_country', 'dep_country'):
        c = record.get('origin_country') or record.get('origin_country_name') or record.get('origin_country_code')
        if not c:
            orig_apt = str(record.get('origin_airport_icao') or record.get('orig_icao') or record.get('origin') or record.get('departure_airport') or '').strip().upper()
            if orig_apt:
                c = get_country_for_airport(orig_apt)
        if not c:
            flat = record.get('start_lat') or record.get('first_lat') or record.get('takeoff_lat') or record.get('origin_lat')
            flon = record.get('start_lon') or record.get('first_lon') or record.get('takeoff_lon') or record.get('origin_lon')
            if flat is None and flon is None and (record.get('alt_baro') is None or float(record.get('alt_baro') or 0) < 5000):
                flat, flon = record.get('lat'), record.get('lon')
            if flat is not None and flon is not None:
                c = get_country_from_coords(flat, flon)
        return str(c or '').strip()
    elif f in ('landing_country', 'dest_country', 'destination_country', 'arr_country'):
        c = record.get('destination_country') or record.get('dest_country_name') or record.get('destination_country_code')
        if not c:
            dest_apt = str(record.get('destination_airport_icao') or record.get('dest_icao') or record.get('destination') or record.get('arrival_airport') or '').strip().upper()
            if dest_apt:
                c = get_country_for_airport(dest_apt)
        if not c:
            llat = record.get('end_lat') or record.get('last_lat') or record.get('landing_lat') or record.get('dest_lat') or record.get('lat')
            llon = record.get('end_lon') or record.get('last_lon') or record.get('landing_lon') or record.get('dest_lon') or record.get('lon')
            if llat is not None and llon is not None:
                c = get_country_from_coords(llat, llon)
        return str(c or '').strip()
    elif f in ('takeoff_airport', 'origin_airport', 'orig_airport', 'dep_airport', 'origin_icao'):
        apt = record.get('origin_airport_icao') or record.get('orig_icao') or record.get('origin') or record.get('departure_airport')
        if not apt:
            flat = record.get('start_lat') or record.get('first_lat') or record.get('takeoff_lat') or record.get('origin_lat')
            flon = record.get('start_lon') or record.get('first_lon') or record.get('takeoff_lon') or record.get('origin_lon')
            if flat is None and flon is None and (record.get('alt_baro') is None or float(record.get('alt_baro') or 0) < 5000):
                flat, flon = record.get('lat'), record.get('lon')
            if flat is not None and flon is not None:
                ap = find_nearest_airport_from_coords(flat, flon)
                if ap:
                    apt = ap['ident']
        return str(apt or '').strip().upper()
    elif f in ('landing_airport', 'dest_airport', 'destination_airport', 'arr_airport', 'dest_icao'):
        apt = record.get('destination_airport_icao') or record.get('dest_icao') or record.get('destination') or record.get('arrival_airport')
        if not apt:
            llat = record.get('end_lat') or record.get('last_lat') or record.get('landing_lat') or record.get('dest_lat') or record.get('lat')
            llon = record.get('end_lon') or record.get('last_lon') or record.get('landing_lon') or record.get('dest_lon') or record.get('lon')
            if llat is not None and llon is not None:
                ap = find_nearest_airport_from_coords(llat, llon)
                if ap:
                    apt = ap['ident']
        return str(apt or '').strip().upper()
    elif f in ('squawk', 'transponder'):
        return str(record.get('squawk') or '').strip()
    elif f in ('emergency', 'status'):
        return str(record.get('emergency') or '').strip().lower()
    elif f in ('distance_to_border', 'border_dist'):
        try:
            return float(record.get('distance_to_border') or 9999.0)
        except Exception:
            return 9999.0
    elif f in ('lat', 'latitude'):
        try:
            return float(record.get('lat'))
        except Exception:
            return None
    elif f in ('lon', 'longitude'):
        try:
            return float(record.get('lon'))
        except Exception:
            return None
    return record.get(field)

def eval_single_custom_condition(record: dict, cond: dict) -> bool:
    """Evaluate a single condition object against a telemetry record."""
    if not isinstance(cond, dict):
        return False

    field = cond.get('field', '').strip()
    op = cond.get('operator', '').strip().lower()
    target = cond.get('value')
    if not field or not op:
        return False

    val = _get_record_field_val(record, field)

    if op == 'is_null':
        return val is None or val == '' or val == 0
    elif op == 'is_not_null':
        return val is not None and val != '' and val != 0

    str_val = str(val or '').strip().upper()
    str_target = str(target or '').strip().upper()

    # ── Country normalization comparison for country-specific fields ──
    f_lower = field.lower().strip()
    if f_lower in ('takeoff_country', 'landing_country', 'origin_country', 'dest_country', 'destination_country', 'reg_country', 'country'):
        val_norm = _normalize_country_name(str_val)
        target_norm = _normalize_country_name(str_target)
        if op in ('equals', 'eq', '=='):
            return val_norm == target_norm or str_val == str_target
        elif op in ('not_equals', 'neq', '!='):
            return val_norm != target_norm and str_val != str_target
        elif op in ('in_list', 'in'):
            target_list = target if isinstance(target, list) else [t.strip() for t in str(target).split(',')]
            target_norms = {_normalize_country_name(t.upper()) for t in target_list} | {t.strip().upper() for t in target_list}
            return (val_norm in target_norms) or (str_val in target_norms)
        elif op in ('not_in_list', 'not_in'):
            target_list = target if isinstance(target, list) else [t.strip() for t in str(target).split(',')]
            target_norms = {_normalize_country_name(t.upper()) for t in target_list} | {t.strip().upper() for t in target_list}
            return (val_norm not in target_norms) and (str_val not in target_norms)
        elif op == 'contains':
            return str_target in str_val or target_norm in val_norm

    # ── Airport code comparison for airport-specific fields ──
    if f_lower in ('takeoff_airport', 'landing_airport', 'origin_airport', 'dest_airport', 'origin_icao', 'dest_icao'):
        if op in ('equals', 'eq', '=='):
            return str_val == str_target
        elif op in ('not_equals', 'neq', '!='):
            return str_val != str_target
        elif op == 'starts_with':
            return str_val.startswith(str_target)
        elif op == 'ends_with':
            return str_val.endswith(str_target)
        elif op in ('in_list', 'in'):
            target_list = target if isinstance(target, list) else [t.strip().upper() for t in str(target).split(',')]
            return str_val in [t.upper() for t in target_list]
        elif op in ('not_in_list', 'not_in'):
            target_list = target if isinstance(target, list) else [t.strip().upper() for t in str(target).split(',')]
            return str_val not in [t.upper() for t in target_list]

    if op in ('equals', 'eq', '=='):
        if isinstance(val, (int, float)) and isinstance(target, (int, float, str)) and str(target).replace('.', '', 1).isdigit():
            try:
                return float(val) == float(target)
            except Exception:
                pass
        return str_val == str_target
    elif op in ('not_equals', 'neq', '!='):
        if isinstance(val, (int, float)) and isinstance(target, (int, float, str)) and str(target).replace('.', '', 1).isdigit():
            try:
                return float(val) != float(target)
            except Exception:
                pass
        return str_val != str_target
    elif op == 'starts_with':
        return str_val.startswith(str_target)
    elif op == 'ends_with':
        return str_val.endswith(str_target)
    elif op == 'contains':
        return str_target in str_val
    elif op == 'not_contains':
        return str_target not in str_val
    elif op == 'matches_regex':
        try:
            return bool(re.search(str(target), str(val), re.IGNORECASE))
        except Exception:
            return False

    num_val = None
    try:
        if val is not None:
            num_val = float(val)
    except Exception:
        pass

    num_target = None
    try:
        if target is not None and not isinstance(target, (list, dict)):
            num_target = float(target)
    except Exception:
        pass

    if op in ('>', 'gt'):
        return num_val is not None and num_target is not None and num_val > num_target
    elif op in ('<', 'lt'):
        return num_val is not None and num_target is not None and num_val < num_target
    elif op in ('>=', 'gte'):
        return num_val is not None and num_target is not None and num_val >= num_target
    elif op in ('<=', 'lte'):
        return num_val is not None and num_target is not None and num_val <= num_target
    elif op == 'between':
        if num_val is None:
            return False
        min_v = cond.get('min_val') if cond.get('min_val') is not None else (target[0] if isinstance(target, list) and len(target) == 2 else None)
        max_v = cond.get('max_val') if cond.get('max_val') is not None else (target[1] if isinstance(target, list) and len(target) == 2 else None)
        if min_v is None and isinstance(target, str) and ',' in target:
            parts = target.split(',')
            min_v, max_v = parts[0], parts[1]
        try:
            return float(min_v) <= num_val <= float(max_v)
        except Exception:
            return False
    elif op == 'outside_range':
        if num_val is None:
            return False
        min_v = cond.get('min_val') if cond.get('min_val') is not None else (target[0] if isinstance(target, list) and len(target) == 2 else None)
        max_v = cond.get('max_val') if cond.get('max_val') is not None else (target[1] if isinstance(target, list) and len(target) == 2 else None)
        if min_v is None and isinstance(target, str) and ',' in target:
            parts = target.split(',')
            min_v, max_v = parts[0], parts[1]
        try:
            return num_val < float(min_v) or num_val > float(max_v)
        except Exception:
            return False

    if op in ('in_list', 'in'):
        target_list = target if isinstance(target, list) else [t.strip().upper() for t in str(target).split(',')]
        return str_val in [str(t).upper() for t in target_list]
    elif op in ('not_in_list', 'not_in'):
        target_list = target if isinstance(target, list) else [t.strip().upper() for t in str(target).split(',')]
        return str_val not in [str(t).upper() for t in target_list]

    if op in ('within_radius_km', 'outside_radius_km'):
        t_lat = cond.get('target_lat')
        t_lon = cond.get('target_lon')
        cur_lat = record.get('lat')
        cur_lon = record.get('lon')
        if t_lat is None or t_lon is None or cur_lat is None or cur_lon is None:
            return False
        try:
            R = 6371.0
            dlat = math.radians(float(cur_lat) - float(t_lat))
            dlon = math.radians(float(cur_lon) - float(t_lon))
            a = (math.sin(dlat / 2) ** 2
                 + math.cos(math.radians(float(t_lat)))
                 * math.cos(math.radians(float(cur_lat)))
                 * math.sin(dlon / 2) ** 2)
            dist_km = R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
            radius_km = float(target or cond.get('radius_km') or 50.0)

            if op == 'within_radius_km':
                return dist_km <= radius_km
            else:
                return dist_km > radius_km
        except Exception:
            return False

    return False

def eval_custom_rule(record: dict, rule: dict) -> bool:
    """Evaluate all conditions in custom rule using logic_operator ('AND' / 'OR')."""
    if not rule or not rule.get('enabled', True):
        return False

    # Absolute exclusion: Indian aircraft and Unknown-in-India aircraft NEVER trigger custom user rules
    if should_exclude_flight_from_rules(record):
        return False

    conditions = rule.get('conditions') or []
    if not conditions:
        return False

    logic_op = str(rule.get('logic_operator') or 'AND').upper().strip()

    if logic_op == 'OR':
        return any(eval_single_custom_condition(record, c) for c in conditions)
    else:
        return all(eval_single_custom_condition(record, c) for c in conditions)

def send_alert_notifications(anomaly_type, description, hex_code, flight_data=None, rule_code=None, previous_record=None):
    """
    Dispatch multi-channel notifications (In-App, Email, SMS) respecting rule enabled, send_email, and send_notification settings.
    """
    if flight_data and (str(rule_code or '').startswith('CUSTOM') or rule_code in ('WATCHLIST-LIVE', 'EMG-7500')):
        pass   # an aircraft the user explicitly asked to be told about: no India / unknown-aircraft exclusion
    elif flight_data and rule_code in ('MIL-001', 'MIL-002', 'MIL-003', 'MIL-004'):
        # MIL-002 legitimately fires inside India (a monitored-country aircraft landing there); the
        # engine has already required a trusted non-Indian nationality, so only Indian aircraft stop here.
        if is_indian_aircraft(flight_data):
            return
    elif flight_data and should_exclude_flight_from_rules(flight_data, rule_code=rule_code, previous_record=previous_record):
        return  # Absolute exclusion: Never send notifications for Indian aircraft or Unknown aircraft in Indian airspace

    rule = get_rule_by_code(rule_code) if rule_code else get_rule_by_anomaly_type(anomaly_type)
    if rule_code in ('RULE-005', 'MIL-001', 'MIL-002', 'MIL-003', 'MIL-004') and not rule:
        return  # Do not create implicit notification behavior without configured rule policy.
    if rule:
        if not rule.get('enabled', True):
            return  # Rule disabled by user in Rule Builder UI
        send_email = rule.get('send_email', True)
        send_notif = rule.get('send_notification', True)
        if not send_notif and not send_email:
            return
    else:
        send_email = True

    if notifications:
        try:
            notifications.dispatch_critical_alert(anomaly_type, description, hex_code, flight_data, send_email=send_email)
        except Exception as e:
            print(f"[ALERT DISPATCH ERROR] {e}", flush=True)

def coord_str(row) -> str:
    lat = row.get("lat")
    lon = row.get("lon")
    if lat is None or lon is None:
        return "—"
    lat_dir = "N" if lat >= 0 else "S"
    lon_dir = "E" if lon >= 0 else "W"
    return f"{abs(lat):.2f}{lat_dir}, {abs(lon):.2f}{lon_dir}"

def detect_path_events(rows) -> list:
    """Analyze flight path observations (ordered chronologically) to detect general events.
    
    Expects rows ordered from OLDEST to NEWEST.
    Returns events sorted with NEWEST first.
    """
    events = []
    if not rows or should_exclude_flight_from_rules(rows[-1]):
        return events

    for i in range(1, len(rows)):
        cur = rows[i]
        prev = rows[i - 1]

        ts = cur.get("timestamp")
        if isinstance(ts, datetime):
            time_str = ts.strftime("%d %b %Y, %H:%M")
            iso_time = ts.isoformat()
        else:
            time_str = str(ts)[:16] if ts else "?"
            iso_time = str(ts)

        # ── 1. EMERGENCY TRANSITION ───────────────────────────────────────────
        emergency = cur.get("emergency")
        prev_emergency = prev.get("emergency")
        if emergency and emergency.lower() not in ("none", "normal", ""):
            if not prev_emergency or prev_emergency.lower() != emergency.lower():
                events.append({
                    "time": time_str,
                    "event": f"Emergency: {emergency}",
                    "location": coord_str(cur),
                    "severity": "high",
                    "timestamp": iso_time
                })

        # ── 2. SQUAWK CHANGE ──────────────────────────────────────────────────
        squawk = cur.get("squawk")
        prev_squawk = prev.get("squawk")
        if squawk and prev_squawk and squawk != prev_squawk:
            is_emerg = squawk in EMERGENCY_SQUAWKS
            events.append({
                "time": time_str,
                "event": f"Squawk changed to {squawk}",
                "location": coord_str(cur),
                "severity": "high" if is_emerg else "low",
                "timestamp": iso_time
            })

        # ── 3. INNER ZONE ENTRY / EXIT ────────────────────────────────────────
        in_zone = cur.get("in_inner_zone")
        prev_in_zone = prev.get("in_inner_zone")
        # Indian aircraft (ICAO block 0x800000-0x83FFFF, VT- reg, or country India)
        # inside Indian airspace should NEVER generate inner zone timeline events
        _hex_tz = (cur.get('hex') or '').lower()
        _reg_tz = (cur.get('registration') or '').upper()
        _cntry_tz = (cur.get('reg_country') or '').lower()
        try:
            _hex_int_tz = int(_hex_tz, 16)
            _is_indian_tz = (0x800000 <= _hex_int_tz <= 0x83FFFF) or (0x400000 <= _hex_int_tz <= 0x43FFFF)
        except (ValueError, TypeError):
            _is_indian_tz = False
        _is_indian_flight = (
            _is_indian_tz
            or _reg_tz.startswith('VT')
            or _cntry_tz in ('india', 'in', 'ind')
        )
        if not _is_indian_flight:
            if in_zone and not prev_in_zone:
                events.append({
                    "time": time_str,
                    "event": "Entered Inner Zone",
                    "location": coord_str(cur),
                    "severity": "medium",
                    "timestamp": iso_time
                })
            elif not in_zone and prev_in_zone:
                events.append({
                    "time": time_str,
                    "event": "Exited Inner Zone",
                    "location": coord_str(cur),
                    "severity": None,
                    "timestamp": iso_time
                })

        # ── 4. RAPID ALTITUDE CHANGE ──────────────────────────────────────────
        alt_cur = parse_altitude(cur.get("alt_baro"), cur.get("alt_geom"))
        alt_prev = parse_altitude(prev.get("alt_baro"), prev.get("alt_geom"))
        if abs(alt_cur - alt_prev) > 3000 and alt_cur < 65000 and alt_prev < 65000:
            events.append({
                "time": time_str,
                "event": f"Rapid altitude change ({alt_prev:,} → {alt_cur:,} ft)",
                "location": coord_str(cur),
                "severity": "medium",
                "timestamp": iso_time
            })

        # ── 5. TRACKING GAPS ──────────────────────────────────────────────────
        gap_mins = 0
        if cur.get("timestamp") and prev.get("timestamp"):
            try:
                dt_cur = cur["timestamp"] if isinstance(cur["timestamp"], datetime) else datetime.fromisoformat(str(cur["timestamp"]))
                dt_prev = prev["timestamp"] if isinstance(prev["timestamp"], datetime) else datetime.fromisoformat(str(prev["timestamp"]))
                gap_mins = (dt_cur - dt_prev).total_seconds() / 60.0
            except Exception:
                pass
        if gap_mins > 10:
            events.append({
                "time": time_str,
                "event": f"Tracking gap ({round(gap_mins)} min)",
                "location": coord_str(cur),
                "severity": "low",
                "timestamp": iso_time
            })

    if not events and rows:
        latest = rows[-1]
        ts = latest.get("timestamp")
        if isinstance(ts, datetime):
            time_str = ts.strftime("%d %b %Y, %H:%M")
            iso_time = ts.isoformat()
        else:
            time_str = str(ts)[:16] if ts else "?"
            iso_time = str(ts)
        events.append({
            "time": time_str,
            "event": "Normal Operation",
            "location": coord_str(latest),
            "severity": None,
            "timestamp": iso_time
        })

    events.sort(key=lambda x: x.get("timestamp") or "", reverse=True)
    return events

# ─── Nearest Airport / From-To Country Resolution ─────────────────────────────

def resolve_country_from_airport(icao_code: str) -> str:
    """Resolve country name using general ICAO airport code prefix (offline fallback)."""
    if not icao_code or icao_code == "----":
        return "Unknown"
    
    prefix = icao_code.upper()[:2]
    if prefix.startswith("V"):
        if prefix.startswith("VA") or prefix.startswith("VI") or prefix.startswith("VO") or prefix.startswith("VE"):
            return "India"
        if prefix.startswith("VC"):
            return "Sri Lanka"
        if prefix.startswith("VN"):
            return "Nepal"
        if prefix.startswith("VG"):
            return "Bangladesh"
        if prefix.startswith("VT"):
            return "Thailand"
    elif prefix.startswith("O"):
        if prefix.startswith("OP"):
            return "Pakistan"
        if prefix.startswith("OM"):
            return "United Arab Emirates"
        if prefix.startswith("OT"):
            return "Qatar"
        if prefix.startswith("OB"):
            return "Bahrain"
    elif prefix.startswith("WS"):
        return "Singapore"
    elif prefix.startswith("WM"):
        return "Malaysia"
    elif prefix.startswith("VH"):
        return "China"
    elif prefix.startswith("RJ"):
        return "Japan"
    elif prefix.startswith("ZB"):
        return "China"
    elif prefix.startswith("HE"):
        return "Egypt"
    elif prefix.startswith("EG"):
        return "United Kingdom"
    elif prefix.startswith("LF"):
        return "France"
    elif prefix.startswith("ED"):
        return "Germany"
    elif prefix.startswith("K"):
        return "United States"
        
    return "Unknown"

def get_country_from_registration(reg: str) -> str:
    """Resolve country name using registration number prefix matching."""
    if not reg:
        return ""
    reg = reg.upper().strip()
    
    # Common prefixes
    if reg.startswith("VT-") or reg.startswith("VT"):
        return "India"
    if reg.startswith("AP-") or reg.startswith("AP"):
        return "Pakistan"
    if reg.startswith("B-") or reg.startswith("B"):
        return "China"
    if reg.startswith("N"):
        return "United States"
    if reg.startswith("JA"):
        return "Japan"
    if reg.startswith("A6-") or reg.startswith("A6"):
        return "United Arab Emirates"
    if reg.startswith("G-") or reg.startswith("G"):
        return "United Kingdom"
    if reg.startswith("F-") or reg.startswith("F"):
        return "France"
    if reg.startswith("D-") or reg.startswith("D"):
        return "Germany"
    if reg.startswith("RA-") or reg.startswith("RA"):
        return "Russia"
    if reg.startswith("HL"):
        return "South Korea"
    if reg.startswith("HS-") or reg.startswith("HS"):
        return "Thailand"
    if reg.startswith("9V-") or reg.startswith("9V"):
        return "Singapore"
    if reg.startswith("SU-") or reg.startswith("SU"):
        return "Egypt"
    if reg.startswith("4X-") or reg.startswith("4X"):
        return "Israel"
    if reg.startswith("EP-") or reg.startswith("EP"):
        return "Iran"
    if reg.startswith("I-") or reg.startswith("I"):
        return "Italy"
    if reg.startswith("EC-") or reg.startswith("EC"):
        return "Spain"
    if reg.startswith("PH-") or reg.startswith("PH"):
        return "Netherlands"
    if reg.startswith("OO-") or reg.startswith("OO"):
        return "Belgium"
    if reg.startswith("HB-") or reg.startswith("HB"):
        return "Switzerland"
    if reg.startswith("OE-") or reg.startswith("OE"):
        return "Austria"
    if reg.startswith("LN-") or reg.startswith("LN"):
        return "Norway"
    if reg.startswith("SE-") or reg.startswith("SE"):
        return "Sweden"
    if reg.startswith("OY-") or reg.startswith("OY"):
        return "Denmark"
    if reg.startswith("OH-") or reg.startswith("OH"):
        return "Finland"
    if reg.startswith("CS-") or reg.startswith("CS"):
        return "Portugal"
    if reg.startswith("SX-") or reg.startswith("SX"):
        return "Greece"
    if reg.startswith("TC-") or reg.startswith("TC"):
        return "Turkey"
    if reg.startswith("HZ-") or reg.startswith("HZ"):
        return "Saudi Arabia"
    if reg.startswith("A7-") or reg.startswith("A7"):
        return "Qatar"
    if reg.startswith("9M-") or reg.startswith("9M"):
        return "Malaysia"
    if reg.startswith("PK-") or reg.startswith("PK"):
        return "Indonesia"
    if reg.startswith("RP-") or reg.startswith("RP"):
        return "Philippines"
    if reg.startswith("VH-") or reg.startswith("VH"):
        return "Australia"
    if reg.startswith("ZK-") or reg.startswith("ZK"):
        return "New Zealand"
    if reg.startswith("C-") or reg.startswith("C"):
        return "Canada"
    if reg.startswith("XA-") or reg.startswith("XB-") or reg.startswith("XC-") or reg.startswith("XA") or reg.startswith("XB"):
        return "Mexico"
    if reg.startswith("PP-") or reg.startswith("PT-") or reg.startswith("PR-") or reg.startswith("PU-") or reg.startswith("PP") or reg.startswith("PT"):
        return "Brazil"
    if reg.startswith("LV-") or reg.startswith("LV"):
        return "Argentina"
    if reg.startswith("ZS-") or reg.startswith("ZS"):
        return "South Africa"
    
    return ""
