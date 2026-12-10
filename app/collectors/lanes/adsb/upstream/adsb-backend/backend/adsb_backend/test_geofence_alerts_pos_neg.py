import os
import sys
import asyncio
import asyncpg
import json

import dotenv

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
dotenv.load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

import rules

async def run_pos_neg_tests():
    print("=" * 80)
    print("🚀 RUNNING POSITIVE & NEGATIVE TEST SUITE FOR GEOFENCE ALERTS (GEO-001)")
    print("=" * 80)

    # 1. DB Setup & Rule Cache Initialization
    url = os.getenv("ADSB_DATABASE_URL") or f"postgresql://{os.getenv('FORTRESS_PG_USER')}:{os.getenv('FORTRESS_DB_PASSWORD')}@{os.getenv('FORTRESS_PG_HOST')}:{os.getenv('FORTRESS_PG_PORT')}/{os.getenv('FORTRESS_PG_DBNAME')}"
    conn = await asyncpg.connect(url)

    try:
        await rules.load_rules_from_db(conn)

        # Set up a test geofence zone in GEO-001 rule
        test_gf = {
            'id': 'gf_test_pos_neg',
            'name': 'Tactical Border Perimeter Test Sector',
            'lat': 28.6139,  # New Delhi reference coordinate for test
            'lon': 77.2090,
            'radius_km': 50.0
        }

        rule_config = rules.get_rule_by_code('GEO-001') or {}
        rule_config['enabled'] = True
        rule_config['monitored_geofences'] = [test_gf]
        rules._RULES_CACHE['GEO-001'] = rule_config

        print(f"📌 Active Test Geofence Zone: '{test_gf['name']}' at {test_gf['lat']}°N, {test_gf['lon']}°E (Radius: {test_gf['radius_km']} km)")
        print("-" * 80)

        # -------------------------------------------------------------------------
        # POSITIVE TEST 1: Foreign Helicopter inside Geofence (Landing/Takeoff)
        # -------------------------------------------------------------------------
        print("\n[POSITIVE TEST 1] Foreign Helicopter inside Geofence (Alt: 500ft, Speed: 40kts)...")
        pos_heli = {
            'hex': '76A111',
            'callsign': 'PAKF01',
            'registration': 'PAF-111',
            'lat': 28.6200,  # ~0.7 km from center
            'lon': 77.2100,
            'altitude': 500,
            'speed': 40.0,
            'aircraft_category': 'Helicopter',
            'aircraft_type': 'Helicopter',
            'country': 'Pakistan'
        }
        anoms1 = rules.eval_geofence_rule(pos_heli)
        assert len(anoms1) == 1, f"❌ Positive Test 1 Failed: Expected 1 alert, got {len(anoms1)}"
        assert anoms1[0]['rule_code'] == 'GEO-001', "❌ Expected rule_code GEO-001"
        assert 'Landing/Takeoff' in anoms1[0]['description'], "❌ Expected Landing/Takeoff in description"
        print("✅ POSITIVE TEST 1 PASSED: Alert triggered successfully!")
        print(f"   Alert Output: {anoms1[0]['description']}")

        # -------------------------------------------------------------------------
        # POSITIVE TEST 2: Unidentified Aircraft (Missing Callsign & Registration)
        # -------------------------------------------------------------------------
        print("\n[POSITIVE TEST 2] Unidentified Foreign Aircraft inside Geofence (Missing Callsign/Reg)...")
        pos_unid = {
            'hex': '76B999',
            'callsign': '',
            'registration': None,
            'lat': 28.6300,  # ~1.8 km from center
            'lon': 77.2150,
            'altitude': 3500,
            'speed': 220.0,
            'aircraft_category': 'UAV',
            'aircraft_type': 'Drone',
            'country': 'China'
        }
        anoms2 = rules.eval_geofence_rule(pos_unid)
        assert len(anoms2) == 1, f"❌ Positive Test 2 Failed: Expected 1 alert, got {len(anoms2)}"
        assert 'UNIDENTIFIED-76B999' in anoms2[0]['description'], "❌ Expected fallback callsign UNIDENTIFIED-76B999"
        assert 'Geofence Incursion' in anoms2[0]['description'], "❌ Expected Geofence Incursion in description"
        print("✅ POSITIVE TEST 2 PASSED: Fallback callsign alert triggered successfully!")
        print(f"   Alert Output: {anoms2[0]['description']}")

        # -------------------------------------------------------------------------
        # POSITIVE TEST 3: Foreign Fixed-Wing Aircraft inside Geofence (Low Alt & Speed)
        # -------------------------------------------------------------------------
        print("\n[POSITIVE TEST 3] Foreign Fixed-Wing Aircraft inside Geofence (Alt: 1500ft, Speed: 120kts)...")
        pos_fw = {
            'hex': '76C222',
            'callsign': 'CHAF02',
            'registration': 'B-8802',
            'lat': 28.6500,
            'lon': 77.2200,
            'altitude': 1500,
            'speed': 120.0,
            'aircraft_category': 'FixedWing',
            'country': 'China'
        }
        anoms3 = rules.eval_geofence_rule(pos_fw)
        assert len(anoms3) == 1, f"❌ Positive Test 3 Failed: Expected 1 alert, got {len(anoms3)}"
        assert 'Landing/Takeoff' in anoms3[0]['description'], "❌ Expected Landing/Takeoff in description"
        print("✅ POSITIVE TEST 3 PASSED: Fixed-wing landing alert triggered successfully!")
        print(f"   Alert Output: {anoms3[0]['description']}")

        # -------------------------------------------------------------------------
        # NEGATIVE TEST 1: Indian Aircraft inside Geofence (Must be EXCLUDED)
        # -------------------------------------------------------------------------
        print("\n[NEGATIVE TEST 1] Indian Aircraft inside Geofence (Alt: 500ft, Speed: 50kts)...")
        neg_indian = {
            'hex': '800123',  # Indian ICAO block (800000 - 83FFFF)
            'callsign': 'IFR101',
            'registration': 'VT-IND',
            'lat': 28.6139,
            'lon': 77.2090,
            'altitude': 500,
            'speed': 50.0,
            'aircraft_category': 'Helicopter',
            'country': 'India'
        }
        anoms_neg1 = rules.eval_geofence_rule(neg_indian)
        assert len(anoms_neg1) == 0, f"❌ Negative Test 1 Failed: Indian aircraft should be EXCLUDED, got {len(anoms_neg1)} alerts"
        print("✅ NEGATIVE TEST 1 PASSED: Indian aircraft correctly excluded (0 alerts).")

        # -------------------------------------------------------------------------
        # NEGATIVE TEST 2: Foreign Aircraft Far Outside Geofence (150 km away)
        # -------------------------------------------------------------------------
        print("\n[NEGATIVE TEST 2] Foreign Aircraft 150 km Outside Geofence...")
        neg_outside = {
            'hex': '76D444',
            'callsign': 'PAKF05',
            'registration': 'PAF-555',
            'lat': 30.0000,  # ~150 km away
            'lon': 77.2090,
            'altitude': 800,
            'speed': 60.0,
            'aircraft_category': 'Helicopter',
            'country': 'Pakistan'
        }
        anoms_neg2 = rules.eval_geofence_rule(neg_outside)
        assert len(anoms_neg2) == 0, f"❌ Negative Test 2 Failed: Aircraft outside geofence should give 0 alerts, got {len(anoms_neg2)}"
        print("✅ NEGATIVE TEST 2 PASSED: Aircraft outside boundary correctly ignored (0 alerts).")

        # -------------------------------------------------------------------------
        # NEGATIVE TEST 3: Disabled GEO-001 Rule
        # -------------------------------------------------------------------------
        print("\n[NEGATIVE TEST 3] Disabled GEO-001 Rule Evaluation...")
        rules._RULES_CACHE['GEO-001']['enabled'] = False
        anoms_neg3 = rules.eval_geofence_rule(pos_heli)
        assert len(anoms_neg3) == 0, f"❌ Negative Test 3 Failed: Disabled rule should return 0 alerts, got {len(anoms_neg3)}"
        print("✅ NEGATIVE TEST 3 PASSED: Disabled rule produces 0 alerts as expected.")

        # Restore enabled state
        rules._RULES_CACHE['GEO-001']['enabled'] = True

        print("\n" + "=" * 80)
        print("🎉 ALL 3 POSITIVE AND 3 NEGATIVE TESTS PASSED WITH 100% SUCCESS!")
        print("=" * 80)

    finally:
        await conn.close()

if __name__ == '__main__':
    asyncio.run(run_pos_neg_tests())
