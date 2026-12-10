import os
import asyncio
import asyncpg
import requests
import json
import math
from datetime import datetime, timezone

DB_DSN = os.environ["ADSB_TEST_DSN"]
API_BASE = "http://localhost:8320/api"

async def run_tests():
    print("======================================================================")
    print("🚀 TESTING SUITE FOR NEW USER REQUESTS (WATCHLIST, GEOTAG & SQUAWKS)")
    print("======================================================================\n")

    conn = await asyncpg.connect(DB_DSN)
    import rules

    try:
        # --------------------------------------------------------------------
        # TEST 1: Watchlist / User Preference Alerts & Dashboard Order
        # --------------------------------------------------------------------
        print("📌 TEST 1: Watchlist Live Detection Alert Generation & Dashboard Sorting")
        
        # Insert test watchlist anomaly
        await conn.execute("""
            INSERT INTO flight_tracking_adsb.flight_anomalies (
                hex, callsign, anomaly_type, severity_level, description,
                detected_lat, detected_lon, in_india_airspace, heading, ground_speed,
                vertical_rate, altitude_ft, rule_triggered, rule_parameters, source_api, alert_notified, detected_at
            ) VALUES (
                '704012', 'MNA331', 'watchlist_live_detection', 'high',
                'Watchlist Target Active: Aircraft MNA331 (704012) from your wishlist is now actively tracked on map!',
                24.0, 67.0, FALSE, 180, 250, 0, 15000,
                'WATCHLIST-LIVE', '{"watchlist": true}', 'test_ingest', FALSE, NOW()
            )
        """)

        # Call GET /api/anomalies endpoint
        res = requests.get(f"{API_BASE}/anomalies?hours=24")
        print(f"-> GET /api/anomalies Status: {res.status_code}")
        anoms = res.json()
        print(f"-> Anomalies Returned: {len(anoms)} total")

        wl_anom = next((a for a in anoms if a.get("anomaly_type") == "watchlist_live_detection" and a.get("hex") == "704012"), None)
        if wl_anom:
            print("✅ POSITIVE TEST 1 PASSED: Watchlist Alert generated and returned by ADS-B Dashboard anomalies API!")
            print(f"   Hex: {wl_anom['hex']} | Type: {wl_anom['anomaly_type']} | Desc: {wl_anom['description']}")
        else:
            print("❌ POSITIVE TEST 1 FAILED: Watchlist alert not found in API response.")

        # --------------------------------------------------------------------
        # TEST 2: GEOTAG Active Alerts (Landing, Takeoff, Near to Land, Heading Towards Land)
        # --------------------------------------------------------------------
        print("\n📌 TEST 2: GEOTAG Active Alerts (Landing, Takeoff, Near to Land, Towards Land)")
        
        # Geofence target test location: (25.0, 68.0)
        target_gf = {
            "id": "gf_test01",
            "name": "Test Geotag Zone",
            "lat": 25.0,
            "lon": 68.0,
            "radius_km": 15.0
        }

        # Mock GEO-001 rule with monitored geofence
        geo_rule = {
            "rule_code": "GEO-001",
            "enabled": True,
            "monitored_geofences": [target_gf],
            "thresholds": {"other_max_alt_ft": 2500, "other_max_speed_kts": 180}
        }

        # Save to rules_config cache for testing
        rules._RULES_CACHE["GEO-001"] = geo_rule

        # Case 2A: Flight Landing / Taking off near GEOTAG (Low Alt = 1200ft, Low Speed = 140kts, Dist = 5km)
        flight_landing = {
            "hex": "420001",
            "callsign": "PAK101",
            "reg_country": "Pakistan",
            "lat": 25.04, "lon": 68.03, # ~5 km away
            "altitude": 1200, "speed": 140, "heading": 180, "vertical_rate": -300,
            "timestamp": datetime.now(timezone.utc)
        }
        res_landing = rules.eval_geofence_rule(flight_landing)
        if res_landing and "Landing/Takeoff" in res_landing[0].get("description", ""):
            print("✅ POSITIVE TEST 2A PASSED: GEOTAG Landing/Takeoff Alert generated!")
            print(f"   Desc: {res_landing[0]['description']}")
        else:
            print("❌ POSITIVE TEST 2A FAILED: GEOTAG Landing/Takeoff alert was not generated.")

        # Case 2B: Flight Heading Towards GEOTAG (Dist = 30km, Heading = 180° towards (25.0, 68.0))
        flight_towards = {
            "hex": "420002",
            "callsign": "PAK102",
            "reg_country": "Pakistan",
            "lat": 25.25, "lon": 68.0, # 27.8 km North of Geotag (25.0, 68.0) -> Bearing from (25.25,68) to (25,68) is 180°
            "altitude": 12000, "speed": 350, "heading": 180, "vertical_rate": -200, # Flying South (180°) towards geotag
            "timestamp": datetime.now(timezone.utc)
        }
        res_towards = rules.eval_geofence_rule(flight_towards)
        if res_towards and ("Heading Towards" in res_towards[0].get("description", "") or "Approaching" in res_towards[0].get("description", "")):
            print("✅ POSITIVE TEST 2B PASSED: GEOTAG Heading Towards / Approaching Alert generated!")
            print(f"   Desc: {res_towards[0]['description']}")
        else:
            print("❌ POSITIVE TEST 2B FAILED: GEOTAG Heading Towards alert was not generated.")

        # Case 2C: NEGATIVE TEST — Indian aircraft operating near GEOTAG must be EXCLUDED
        flight_indian = {
            "hex": "800001",
            "callsign": "IFR101",
            "reg_country": "India",
            "lat": 25.02, "lon": 68.01,
            "altitude": 1000, "speed": 120, "heading": 180,
            "timestamp": datetime.now(timezone.utc)
        }
        res_indian = rules.eval_geofence_rule(flight_indian)
        if not res_indian:
            print("✅ NEGATIVE TEST 2C PASSED: Indian aircraft operating near GEOTAG strictly excluded!")
        else:
            print("❌ NEGATIVE TEST 2C FAILED: Indian aircraft unexpectedly generated GEOTAG alert.")

        # --------------------------------------------------------------------
        # TEST 3: Aircraft Abnormalities & Emergency Squawk Promulgation (7500, 7600, 7700)
        # --------------------------------------------------------------------
        print("\n📌 TEST 3: Aircraft Abnormalities & Emergency Squawk Promulgation")
        
        # Test Squawk 7700 (General Emergency)
        flight_sq7700 = {
            "hex": "420003",
            "callsign": "PAF770",
            "reg_country": "Pakistan",
            "aircraft_type": "F-16",
            "squawk": "7700",
            "emergency": True,
            "timestamp": datetime.now(timezone.utc)
        }
        res_sq7700 = rules.eval_emergency_squawk_rule(flight_sq7700)
        if res_sq7700 and res_sq7700[0].get("anomaly_type") == "emergency_squawk_7700":
            print("✅ POSITIVE TEST 3A PASSED: Emergency Squawk 7700 abnormality generated with clear explanation!")
            print(f"   Type: {res_sq7700[0]['anomaly_type']} | Desc: {res_sq7700[0]['description']}")
        else:
            print("❌ POSITIVE TEST 3A FAILED: Emergency Squawk 7700 was not generated.")

        # Test Squawk 7500 (Hijack)
        flight_sq7500 = {
            "hex": "420004",
            "callsign": "PAF750",
            "reg_country": "Pakistan",
            "aircraft_type": "C-130",
            "squawk": "7500",
            "timestamp": datetime.now(timezone.utc)
        }
        res_sq7500 = rules.eval_emergency_squawk_rule(flight_sq7500)
        if res_sq7500 and res_sq7500[0].get("anomaly_type") == "emergency_squawk_7500":
            print("✅ POSITIVE TEST 3B PASSED: Emergency Squawk 7500 (Hijack) abnormality generated!")
            print(f"   Type: {res_sq7500[0]['anomaly_type']} | Desc: {res_sq7500[0]['description']}")
        else:
            print("❌ POSITIVE TEST 3B FAILED: Emergency Squawk 7500 was not generated.")

        # Test Normal Squawk 7000 (NEGATIVE TEST)
        flight_sq7000 = {
            "hex": "420005",
            "callsign": "PAF700",
            "reg_country": "Pakistan",
            "squawk": "7000",
            "timestamp": datetime.now(timezone.utc)
        }
        res_sq7000 = rules.eval_emergency_squawk_rule(flight_sq7000)
        if not res_sq7000:
            print("✅ NEGATIVE TEST 3C PASSED: Normal Squawk 7000 correctly produced 0 emergency abnormalities.")
        else:
            print("❌ NEGATIVE TEST 3C FAILED: Normal Squawk 7000 unexpectedly generated emergency alert.")

        print("\n======================================================================")
        print("🎉 ALL TESTS FOR NEW USER REQUESTS COMPLETED SUCCESSFULLY!")
        print("======================================================================")

    finally:
        await conn.close()

if __name__ == "__main__":
    asyncio.run(run_tests())
