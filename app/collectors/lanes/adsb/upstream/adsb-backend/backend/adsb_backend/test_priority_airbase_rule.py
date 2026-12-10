import asyncio
import os
import sys
import json
import dotenv
import asyncpg
from datetime import datetime

# Set path & load environment
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
dotenv.load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

try:
    import rules
    import notifications
except ImportError:
    from adsb_backend import rules, notifications

async def run_unit_tests():
    print("=" * 70)
    print("🚀 RUNNING UNIT TEST SUITE: PRIORITY AIRBASE RULE (AIR-001)")
    print("=" * 70)

    url = os.getenv("ADSB_DATABASE_URL") or f"postgresql://{os.getenv('FORTRESS_PG_USER')}:{os.getenv('FORTRESS_DB_PASSWORD')}@{os.getenv('FORTRESS_PG_HOST')}:{os.getenv('FORTRESS_PG_PORT')}/{os.getenv('FORTRESS_PG_DBNAME')}"
    
    conn = await asyncpg.connect(url)
    try:
        # 1. Test Rule Seed & DB Configuration Load
        print("\n[TEST 1] Verifying AIR-001 Seed Definition & Database Sync...")
        await rules.load_rules_from_db(conn)
        rule_config = rules.get_rule_by_code('AIR-001')
        assert rule_config is not None, "❌ AIR-001 rule missing from cache"
        assert rule_config['severity_level'].lower() == 'critical', "❌ AIR-001 severity must be CRITICAL"
        assert rule_config['enabled'] is True, "❌ AIR-001 rule should be enabled by default"
        assert rule_config['send_email'] is True, "❌ AIR-001 email dispatch should be True"
        assert rule_config['send_notification'] is True, "❌ AIR-001 in-app notification should be True"
        assert 'monitored_airports' in rule_config, "❌ monitored_airports field missing from AIR-001 config"
        print(f"✅ TEST 1 PASSED: AIR-001 loaded correctly with {len(rule_config.get('monitored_airports', []))} monitored airbases.")

        # Ensure airbase coords cache has airbases
        await rules.update_airbase_cache_from_db(conn)
        assert len(rules._AIRBASE_COORDS_CACHE) > 0, "❌ Airbase coords cache is empty"
        print(f"   Loaded {len(rules._AIRBASE_COORDS_CACHE)} master airbase locations into cache.")

        # Pick a target airbase: OPRN (PAF Base Nur Khan, lat: 33.6167, lon: 73.0992)
        target_ab = rules._AIRBASE_COORDS_CACHE.get('OPRN') or list(rules._AIRBASE_COORDS_CACHE.values())[0]
        ab_lat = target_ab['lat']
        ab_lon = target_ab['lon']
        ab_ident = target_ab['ident']
        ab_name = target_ab['name']
        print(f"   Target test airbase: {ab_name} ({ab_ident}) at {ab_lat:.4f}°N, {ab_lon:.4f}°E")

        # 2. Test Helicopter Landing/Takeoff Condition
        # Condition: altitude <= 1000 ft AND speed <= 80 kts
        print("\n[TEST 2] Testing Helicopter Landing/Takeoff Alert (Alt <= 1000ft, Speed <= 80kts)...")
        heli_record = {
            'hex': '761234',
            'callsign': 'HELI-01',
            'registration': 'PA-761',
            'reg_country': 'Pakistan',
            'aircraft_type': 'helicopter',
            'aircraft_category': 'Rotorcraft',
            'lat': ab_lat + 0.02, # ~2.2 km away from airbase
            'lon': ab_lon + 0.02,
            'alt_baro': '850',
            'alt_geom': 850,
            'speed': 65,
            'gs': 65,
            'timestamp': datetime.now()
        }

        heli_anoms = rules.eval_priority_airbase_rule(heli_record)
        assert len(heli_anoms) > 0, "❌ Failed: Helicopter landing/takeoff near airbase did not trigger AIR-001"
        assert heli_anoms[0]['rule_code'] == 'AIR-001', "❌ Wrong rule code"
        assert heli_anoms[0]['severity_level'] == 'critical', "❌ Severity must be CRITICAL"
        assert heli_anoms[0]['airbase_ident'] == ab_ident, "❌ Airbase ident mismatch"
        print(f"✅ TEST 2 PASSED: Helicopter alert triggered correctly!")
        print(f"   Description: {heli_anoms[0]['description']}")

        # 3. Test Fixed-Wing / Jet / UAV Landing/Takeoff Condition
        # Condition: altitude <= 2000 ft AND speed <= 160 kts
        print("\n[TEST 3] Testing Fixed-Wing/UAV Landing/Takeoff Alert (Alt <= 2000ft, Speed <= 160kts)...")
        uav_record = {
            'hex': '789ABC',
            'callsign': 'UAV-M04',
            'registration': 'UAV-99',
            'reg_country': 'Foreign',
            'aircraft_type': 'UAV',
            'aircraft_category': 'Unmanned',
            'lat': ab_lat + 0.03, # ~3.3 km away
            'lon': ab_lon + 0.03,
            'alt_baro': '1500',
            'alt_geom': 1500,
            'speed': 135,
            'gs': 135,
            'timestamp': datetime.now()
        }

        uav_anoms = rules.eval_priority_airbase_rule(uav_record)
        assert len(uav_anoms) > 0, "❌ Failed: UAV landing/takeoff near airbase did not trigger AIR-001"
        assert uav_anoms[0]['severity'] == 'critical', "❌ Severity must be CRITICAL"
        print(f"✅ TEST 3 PASSED: UAV/Other aircraft alert triggered correctly!")
        print(f"   Description: {uav_anoms[0]['description']}")

        # 4. Test High-Altitude Transit Exclusion
        print("\n[TEST 4] Testing High-Altitude Transit Exclusion (Alt = 35000ft, Speed = 450kts)...")
        transit_record = {
            'hex': '998877',
            'callsign': 'TRANSIT99',
            'registration': 'N999XX',
            'reg_country': 'United States',
            'aircraft_type': 'B777',
            'lat': ab_lat + 2.0, # ~220 km away
            'lon': ab_lon + 2.0,
            'alt_baro': '35000',
            'alt_geom': 35000,
            'speed': 450,
            'gs': 450,
            'timestamp': datetime.now()
        }

        transit_anoms = rules.eval_priority_airbase_rule(transit_record)
        assert len(transit_anoms) == 0, "❌ Failed: High-altitude distant flight triggered false positive AIR-001"
        print("✅ TEST 4 PASSED: High-altitude transit correctly ignored.")

        # 5. Test Indian Aircraft Absolute Exclusion
        print("\n[TEST 5] Testing Absolute Exclusion for Indian Aircraft...")
        indian_record = {
            'hex': '800123',
            'callsign': 'VT-IND',
            'registration': 'VT-IND',
            'reg_country': 'India',
            'aircraft_type': 'C17',
            'lat': ab_lat + 0.01,
            'lon': ab_lon + 0.01,
            'alt_baro': '500',
            'alt_geom': 500,
            'speed': 50,
            'gs': 50,
            'timestamp': datetime.now()
        }

        indian_anoms = rules.eval_priority_airbase_rule(indian_record)
        assert len(indian_anoms) == 0, "❌ Failed: Indian aircraft triggered AIR-001 alert (VIOLATION)"
        print("✅ TEST 5 PASSED: Indian aircraft strictly excluded from AIR-001 alerts.")

        # 6. Test Database Configuration Update (Add/Remove Airbase)
        print("\n[TEST 6] Testing Airbase Configuration Add/Remove Database Persistence...")
        current_airports = rule_config.get('monitored_airports', [])
        new_airports = list(set(current_airports + ['TEST_ICAO']))
        updated = await rules.update_rule_config_in_db(conn, 'AIR-001', {'monitored_airports': new_airports})
        assert 'TEST_ICAO' in updated['monitored_airports'], "❌ Monitored airports DB update failed"
        
        # Reset back to default seed
        reset_rule = await rules.reset_single_rule_in_db(conn, 'AIR-001')
        assert 'OPRN' in reset_rule['monitored_airports'], "❌ Reset rule failed"
        print("✅ TEST 6 PASSED: Database configuration update & reset verified.")

        print("\n" + "=" * 70)
        print("🎉 ALL UNIT TESTS PASSED SUCCESSFULLY! (100% SUCCESS)")
        print("=" * 70)

    finally:
        await conn.close()

if __name__ == '__main__':
    asyncio.run(run_unit_tests())
