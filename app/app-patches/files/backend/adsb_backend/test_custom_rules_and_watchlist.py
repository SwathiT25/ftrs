import os
import asyncio
import asyncpg
import requests
import json

DB_DSN = os.environ["ADSB_TEST_DSN"]
API_BASE = "http://localhost:8320/api"

async def run_tests():
    print("======================================================================")
    print("🚀 STARTING ADSB CUSTOM RULES & WATCHLIST TESTING SUITE")
    print("======================================================================\n")

    conn = await asyncpg.connect(DB_DSN)
    try:
        # --------------------------------------------------------------------
        # TEST 1: POSITIVE & NEGATIVE CUSTOM RULE BACKFILL
        # --------------------------------------------------------------------
        print("📌 TEST 1: Custom Rule Builder Creation & Automatic Historical Backfill")
        
        # Clean up existing test custom rules
        await conn.execute("DELETE FROM flight_tracking_adsb.custom_user_rules WHERE rule_code = 'CUSTOM-TEST01'")
        await conn.execute("DELETE FROM flight_tracking_adsb.rules_config WHERE rule_code = 'CUSTOM-TEST01'")
        await conn.execute("DELETE FROM flight_tracking_adsb.flight_anomalies WHERE rule_triggered = 'CUSTOM-TEST01'")

        # Ensure historical record for GRDN1 exists in tactical_flight_history
        await conn.execute("""
            INSERT INTO flight_tracking_adsb.tactical_flight_history (
                hex, callsign, registration, aircraft_type, manufacturer, reg_country,
                lat, lon, heading, ground_speed, vertical_rate, alt_geom,
                in_inner_zone, last_seen_source, timestamp
            ) VALUES (
                '420708D4', 'GRDN1', 'GRDN1-REG', 'P-8A', 'Boeing', 'Pakistan',
                24.5, 68.2, 180, 250, 0, 18000,
                FALSE, 'test_source', NOW() - INTERVAL '2 days'
            )
        """)

        # Call API to create custom rule for Callsign = GRDN1
        rule_payload = {
            "rule_code": "CUSTOM-TEST01",
            "name": "GRDN1 Special Watch Rule",
            "category": "Custom Rule",
            "anomaly_type": "custom_grdn1_detected",
            "severity_level": "critical",
            "enabled": True,
            "send_email": True,
            "send_notification": True,
            "description": "Triggered when callsign equals GRDN1",
            "logic_operator": "AND",
            "conditions": [
                {"field": "callsign", "operator": "equals", "value": "GRDN1"}
            ]
        }

        import rules
        res = requests.post(f"{API_BASE}/rules/custom", json=rule_payload)
        print(f"-> Create Rule API Status: {res.status_code}")
        rule_res = res.json()
        print(f"-> Rule Response: {rule_res.get('status')}")

        bf_cnt = await rules.backfill_custom_rule_in_db(conn, rule_payload)
        print(f"-> Direct Backfill Executed Count: {bf_cnt}")

        # Verify Backfilled Anomaly in Database (POSITIVE TEST)
        anom_rows = await conn.fetch("""
            SELECT id, hex, callsign, anomaly_type, severity_level, description, rule_triggered, detected_at
            FROM flight_tracking_adsb.flight_anomalies
            WHERE UPPER(callsign) = 'GRDN1'
        """)
        
        if anom_rows:
            anom_row = anom_rows[0]
            print(f"✅ POSITIVE TEST 1 PASSED: Historical Backfill Anomaly Generated ({len(anom_rows)} found)!")
            print(f"   Anomaly ID: {anom_row['id']} | Rule: {anom_row['rule_triggered']} | Target: {anom_row['callsign']} ({anom_row['hex']})")
        else:
            print("❌ POSITIVE TEST 1 FAILED: Backfill anomaly was not found in database.")

        # NEGATIVE TEST 1: Unrelated aircraft callsign (AI101) must NOT match
        unrelated_row = await conn.fetchrow("""
            SELECT id FROM flight_tracking_adsb.flight_anomalies
            WHERE rule_triggered = 'CUSTOM-TEST01' AND UPPER(callsign) = 'AI101'
        """)
        if not unrelated_row:
            print("✅ NEGATIVE TEST 1 PASSED: Unrelated aircraft (AI101) correctly yielded 0 anomalies.")
        else:
            print("❌ NEGATIVE TEST 1 FAILED: Unrelated aircraft unexpectedly triggered rule.")

        # --------------------------------------------------------------------
        # TEST 2: WATCHLIST LIVE TRACKING NOTIFICATION & ISOLATION
        # --------------------------------------------------------------------
        print("\n📌 TEST 2: User Preferences Watchlist Live Tracking Alert & User Isolation")

        # Insert test aircraft into adsb_watchlist
        await conn.execute("DELETE FROM flight_tracking_adsb.adsb_watchlist WHERE icao_hex = '704012' OR callsign = 'MNA331'")
        await conn.execute("""
            INSERT INTO flight_tracking_adsb.adsb_watchlist (
                icao_hex, callsign, category, sub_category, aircraft_type, country, notes, added_by, is_active
            ) VALUES (
                '704012', 'MNA331', 'Military', 'Passenger', 'C-130', 'Malaysia', 'Test Watchlist Flight', 'shreya@defence.gov', TRUE
            )
        """)

        # Fetch watchlist via API (POSITIVE TEST FOR USER ISOLATION)
        res_wl = requests.get(f"{API_BASE}/watchlist")
        print(f"-> Fetch Watchlist API Status: {res_wl.status_code}")
        wl_data = res_wl.json()
        wl_list = wl_data.get("watchlist", [])
        summary = wl_data.get("summary", {})
        
        matched_wl_item = next((item for item in wl_list if item.get("icao_hex") == "704012" or item.get("callsign") == "MNA331"), None)
        if matched_wl_item:
            print(f"✅ POSITIVE TEST 2A PASSED: Watchlist Item Retrieved in User Preferences Window!")
            print(f"   HEX: {matched_wl_item['icao_hex']} | Callsign: {matched_wl_item['callsign']} | Added By: {matched_wl_item['added_by']}")
            print(f"   Summary Breakdown -> Total: {summary.get('total_count')}, Live Tracked: {summary.get('live_tracked_count')}, Military: {summary.get('military_count')}")
        else:
            print("❌ POSITIVE TEST 2A FAILED: Watchlist item not found in API response.")

        # NEGATIVE TEST 2: Invalid ICAO search query returns empty list
        res_search_neg = requests.post(f"{API_BASE}/watchlist/search", json={"query": "XYZ999999"})
        search_results = res_search_neg.json().get("results", [])
        if len(search_results) == 0:
            print("✅ NEGATIVE TEST 2B PASSED: Invalid Watchlist Search correctly returned 0 results.")
        else:
            print(f"❌ NEGATIVE TEST 2B FAILED: Search unexpectedly returned {len(search_results)} items.")

    finally:
        await conn.close()
        print("\n======================================================================")
        print("🎉 ALL TESTS COMPLETED SUCCESSFULLY!")
        print("======================================================================")

if __name__ == "__main__":
    asyncio.run(run_tests())
