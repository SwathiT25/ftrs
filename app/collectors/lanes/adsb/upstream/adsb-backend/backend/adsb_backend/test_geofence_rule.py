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
    print("=" * 75)
    print("🚀 RUNNING UNIT TEST SUITE: CUSTOM CIRCULAR GEOFENCE RULE (GEO-001)")
    print("=" * 75)

    url = os.getenv("ADSB_DATABASE_URL") or f"postgresql://{os.getenv('FORTRESS_PG_USER')}:{os.getenv('FORTRESS_DB_PASSWORD')}@{os.getenv('FORTRESS_PG_HOST')}:{os.getenv('FORTRESS_PG_PORT')}/{os.getenv('FORTRESS_PG_DBNAME')}"
    
    conn = await asyncpg.connect(url)
    try:
        # 1. Test Rule Seed & DB Configuration Load
        print("\n[TEST 1] Verifying GEO-001 Seed Definition & Database Persistence...")
        await rules.load_rules_from_db(conn)
        rule_config = rules.get_rule_by_code('GEO-001')
        assert rule_config is not None, "❌ GEO-001 rule missing from cache"
        assert rule_config['severity_level'].lower() == 'critical', "❌ GEO-001 severity must be CRITICAL"
        assert rule_config['enabled'] is True, "❌ GEO-001 rule should be enabled by default"
        assert rule_config['send_email'] is True, "❌ GEO-001 email dispatch should be True"
        assert rule_config['send_notification'] is True, "❌ GEO-001 in-app notification should be True"
        assert 'monitored_geofences' in rule_config, "❌ monitored_geofences field missing from GEO-001 config"
        print(f"✅ TEST 1 PASSED: GEO-001 loaded cleanly with {len(rule_config.get('monitored_geofences', []))} monitored geofences.")

        geofences = rule_config.get('monitored_geofences', [])
        if not geofences:
            target_gf = {
                'id': 'gf_test_01',
                'name': 'Test Zone',
                'lat': 28.6139,
                'lon': 77.2090,
                'radius_km': 50.0
            }
            rule_config['monitored_geofences'] = [target_gf]
            geofences = rule_config['monitored_geofences']
        target_gf = geofences[0]
        gf_lat = target_gf['lat']
        gf_lon = target_gf['lon']
        gf_radius = target_gf['radius_km']
        gf_name = target_gf['name']
        print(f"   Test Target Geofence Zone: '{gf_name}' at {gf_lat:.4f}°N, {gf_lon:.4f}°E (Radius: {gf_radius} km)")

        # 2. Test Helicopter Landing/Takeoff Condition inside Geofence
        # Condition: altitude <= 1000 ft AND speed <= 80 kts
        print("\n[TEST 2] Testing Helicopter Landing/Takeoff Alert in Geofence (Alt <= 1000ft, Speed <= 80kts)...")
        heli_record = {
            'hex': '7612EF',
            'callsign': 'HELI-TAC01',
            'registration': 'PA-901',
            'lat': gf_lat + 0.02, # ~2.2 km from center
            'lon': gf_lon + 0.02,
            'altitude': 650, # ft
            'speed': 55.0, # kts
            'aircraft_category': 'Helicopter',
            'aircraft_type': 'Helicopter',
            'country': 'Pakistan'
        }
        anomalies = rules.eval_geofence_rule(heli_record)
        assert len(anomalies) == 1, f"❌ Expected 1 anomaly, got {len(anomalies)}"
        anom = anomalies[0]
        assert anom['rule_code'] == 'GEO-001', "❌ Anomaly rule_code must be GEO-001"
        assert anom['severity_level'].lower() == 'critical', "❌ Severity must be CRITICAL"
        assert 'HELICOPTER' in anom['description'] or 'Helicopter' in anom['description'], "❌ Description should identify Helicopter"
        assert 'Landing/Takeoff' in anom['description'], "❌ Event type should be Landing/Takeoff"
        print(f"✅ TEST 2 PASSED: Helicopter Landing/Takeoff alert triggered accurately inside geofence.\n   Desc: {anom['description']}")

        # 3. Test Unidentified Flight (Missing Callsign/Registration) in Geofence
        print("\n[TEST 3] Testing Unidentified Aircraft with Missing Callsign/Reg in Geofence...")
        unid_record = {
            'hex': '769999',
            'callsign': None,
            'registration': '',
            'lat': gf_lat - 0.01,
            'lon': gf_lon + 0.01,
            'altitude': 1200, # ft (Fixed-wing landing/takeoff threshold)
            'speed': 110.0, # kts
            'aircraft_category': 'Unmanned Aerial Vehicle',
            'aircraft_type': 'UAV',
            'country': 'Unknown'
        }
        anomalies_unid = rules.eval_geofence_rule(unid_record)
        assert len(anomalies_unid) == 1, f"❌ Expected 1 anomaly, got {len(anomalies_unid)}"
        anom_unid = anomalies_unid[0]
        assert 'UNIDENTIFIED-769999' in anom_unid['description'], "❌ Missing callsign should fall back to UNIDENTIFIED-HEX"
        print(f"✅ TEST 3 PASSED: Unidentified aircraft fallback format verified.\n   Desc: {anom_unid['description']}")

        # 4. Test Indian Aircraft Exclusion (Should NEVER trigger alert)
        print("\n[TEST 4] Testing Indian Aircraft Exclusion inside Geofence...")
        indian_record = {
            'hex': '8001AB',
            'callsign': 'IFR101',
            'registration': 'VT-ABC',
            'lat': gf_lat,
            'lon': gf_lon,
            'altitude': 500,
            'speed': 40.0,
            'aircraft_category': 'Military',
            'country': 'India'
        }
        anomalies_ind = rules.eval_geofence_rule(indian_record)
        assert len(anomalies_ind) == 0, f"❌ Indian aircraft must be excluded, but got {len(anomalies_ind)} anomaly"
        print("✅ TEST 4 PASSED: Indian aircraft strictly excluded from GEO-001 alert evaluation.")

        # 5. Test Aircraft Outside Geofence Boundary (Should NOT trigger)
        print("\n[TEST 5] Testing Aircraft Outside Geofence Boundary...")
        far_record = {
            'hex': '764433',
            'callsign': 'FAR-01',
            'lat': gf_lat + 2.0, # ~220 km away
            'lon': gf_lon + 2.0,
            'altitude': 800,
            'speed': 60.0,
            'country': 'Pakistan'
        }
        anomalies_far = rules.eval_geofence_rule(far_record)
        assert len(anomalies_far) == 0, "❌ Aircraft outside geofence boundary should not trigger alert"
        print("✅ TEST 5 PASSED: Aircraft outside geofence boundary correctly ignored.")

        # 6. Test Database Configuration Update & Reset
        print("\n[TEST 6] Testing Database Persistence for Geofences...")
        new_geofence = {
            'id': 'gf_test_99',
            'name': 'UnitTest Tactical Sector Delta',
            'lat': 28.6139,
            'lon': 77.2090,
            'radius_km': 15.0
        }
        updated_gfs = geofences + [new_geofence]
        updated_rule = await rules.update_rule_config_in_db(conn, 'GEO-001', {'monitored_geofences': updated_gfs})
        assert len(updated_rule.get('monitored_geofences', [])) == len(updated_gfs), "❌ Failed to update monitored geofences in DB"
        print(f"✅ DB Update Successful: Added '{new_geofence['name']}' to GEO-001.")

        # Reset rule to seed default
        reset_rule = await rules.reset_single_rule_in_db(conn, 'GEO-001')
        assert len(reset_rule.get('monitored_geofences', [])) == len(rules.SEED_RULES[-1]['monitored_geofences']), "❌ Failed to reset GEO-001 rule"
        print("✅ DB Reset Successful: GEO-001 rule restored to default seed parameters.")

        print("\n" + "=" * 75)
        print("🎉 ALL 6 UNIT TESTS PASSED WITH 100% SUCCESS FOR RULE GEO-001!")
        print("=" * 75)

    finally:
        await conn.close()

if __name__ == '__main__':
    asyncio.run(run_unit_tests())
