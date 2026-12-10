import os
import requests
import json
import psycopg2

BASE_URL = "http://localhost:8320/api/adsb/api"
DB_URL = os.environ["ADSB_TEST_DSN"]

def run_tests():
    print("=== 1. Test GET /aircraft/registry/live-flights ===")
    res = requests.get(f"{BASE_URL}/aircraft/registry/live-flights")
    assert res.status_code == 200, f"Failed live flights: {res.status_code} {res.text}"
    data = res.json()
    assert data.get("status") == "success", "Expected status: success"
    flights = data.get("flights", [])
    print(f"✅ Fetched {len(flights)} live flights with registry join.")
    if flights:
        f0 = flights[0]
        print(f"Sample live flight: hex={f0.get('hex')}, callsign={f0.get('callsign')}, country={f0.get('reg_country')}, is_verified={f0.get('is_user_verified')}")

    print("\n=== 2. Test GET /aircraft/registry/overrides ===")
    res = requests.get(f"{BASE_URL}/aircraft/registry/overrides")
    assert res.status_code == 200, f"Failed overrides: {res.status_code} {res.text}"
    overrides = res.json().get("overrides", [])
    print(f"✅ Fetched {len(overrides)} user-verified overrides.")

    print("\n=== 3. Test POST /watchlist/search across Live, History, and Master DB ===")
    res = requests.post(f"{BASE_URL}/watchlist/search", json={"query": "UBG"})
    assert res.status_code == 200, f"Search failed: {res.status_code} {res.text}"
    results = res.json().get("results", [])
    print(f"✅ Search for 'UBG' returned {len(results)} results.")
    for r in results[:3]:
        print(f"   Result: hex={r.get('icao_hex')}, callsign={r.get('callsign')}, source={r.get('source')}")

    print("\n=== 4. Test POST /aircraft/registry/override with is_user_verified = True ===")
    test_hex = "TEST99"
    payload = {
        "hex": test_hex,
        "registration": "TEST-REG-99",
        "reg_country": "Morocco",
        "aircraft_category": "Military",
        "aircraft_subcategory": "Fighter",
        "aircraft_model": "Mirage F1",
        "manufacturer": "Dassault",
        "registered_owner": "Royal Moroccan Air Force",
        "verification_notes": "Unit test verified military fighter",
        "verified_by": "TestRunner",
        "is_user_verified": True
    }
    res = requests.post(f"{BASE_URL}/aircraft/registry/override", json=payload)
    assert res.status_code == 200, f"Override failed: {res.status_code} {res.text}"
    resp_data = res.json()
    assert resp_data.get("status") == "success"
    assert resp_data["data"]["is_user_verified"] == True
    print(f"✅ Successfully saved override for {test_hex} with is_user_verified=True")

    print("\n=== 5. Test Dynamic Anomaly Detection on Metadata Change (Civilian vs Foreign Military) ===")
    # Insert test tactical flight in inner zone
    conn = psycopg2.connect(DB_URL)
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO flight_tracking_adsb.tactical_flights (
            hex, callsign, registration, reg_country, aircraft_category, aircraft_subcategory,
            lat, lon, in_inner_zone, border_proximity_km, border_zone, updated_at
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW()
        ) ON CONFLICT (hex) DO UPDATE SET
            reg_country = EXCLUDED.reg_country,
            aircraft_category = EXCLUDED.aircraft_category,
            aircraft_subcategory = EXCLUDED.aircraft_subcategory,
            in_inner_zone = EXCLUDED.in_inner_zone,
            border_proximity_km = EXCLUDED.border_proximity_km,
            border_zone = EXCLUDED.border_zone,
            updated_at = NOW();
    """, (test_hex, "MOR99", "TEST-REG-99", "Morocco", "Military", "Fighter", 24.5, 69.5, True, 10.0, "INNER"))
    conn.commit()

    # Trigger override update to Military -> Expect Anomaly Triggered
    res = requests.post(f"{BASE_URL}/aircraft/registry/override", json=payload)
    assert res.status_code == 200
    res_json = res.json()
    print(f"Military in border zone anomaly triggered: {res_json['data'].get('anomaly_alert_triggered')} - {res_json['data'].get('anomaly_description')}")
    assert res_json['data'].get('anomaly_alert_triggered') == True, "Expected anomaly to be triggered for foreign military inside inner zone!"

    # Now change category to Commercial (Civilian) -> Expect Anomaly Cleared
    payload_civilian = dict(payload)
    payload_civilian["aircraft_category"] = "Commercial"
    payload_civilian["aircraft_subcategory"] = "Passenger"
    res_civ = requests.post(f"{BASE_URL}/aircraft/registry/override", json=payload_civilian)
    assert res_civ.status_code == 200
    print(f"Civilian change anomaly triggered: {res_civ.json()['data'].get('anomaly_alert_triggered')}")
    assert res_civ.json()['data'].get('anomaly_alert_triggered') == False, "Expected no anomaly for civilian flight!"

    # Verify database anomalies table cleaned up
    cur.execute("SELECT COUNT(*) FROM flight_tracking_adsb.flight_anomalies WHERE hex = %s;", (test_hex,))
    anom_count = cur.fetchone()[0]
    print(f"Anomalies count in DB after civilian change: {anom_count}")
    assert anom_count == 0, "Expected military anomalies to be purged when changed to civilian!"

    # Cleanup test flight
    cur.execute("DELETE FROM flight_tracking_adsb.tactical_flights WHERE hex = %s;", (test_hex,))
    cur.execute("DELETE FROM flight_tracking_adsb.classification_master_aircraft_registry WHERE icao24 = %s;", (test_hex,))
    conn.commit()
    cur.close()
    conn.close()

    print("\n✅ ALL TEST CASES PASSED SUCCESSFULLY!")

if __name__ == "__main__":
    run_tests()
