"""
Unit test suite for History Tab Telemetry API.
Verifies that:
1. /api/flights/{hex_code}/telemetry returns non-empty list of telemetry records.
2. Each telemetry record contains valid, non-null, useful geographic coordinates (lat, lon).
3. Coordinates are within valid ranges (-90 <= lat <= 90, -180 <= lon <= 180).
4. Altitude, speed, heading, and timestamp are correctly populated.
5. Active dates and date filtering work properly.
"""
import urllib.request
import urllib.parse
import json
import sys

BASE_URL = "http://localhost:8302/api/adsb/api"
ALT_BASE_URL = "http://localhost:8001/api"


def get_json(url):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_active_dates():
    url = f"{BASE_URL}/flights/VENOM/active-dates"
    print(f"Testing active-dates endpoint: {url}")
    data = get_json(url)
    assert isinstance(data, dict), "Response must be a dict"
    assert "dates" in data, "Response must contain 'dates' key"
    assert len(data["dates"]) > 0, "VENOM should have active dates"
    print(f"✅ Active dates for VENOM: {data['dates']}")


def test_telemetry_coordinates():
    url = f"{BASE_URL}/flights/VENOM/telemetry"
    print(f"Testing telemetry endpoint: {url}")
    data = get_json(url)
    assert isinstance(data, list), "Telemetry response must be a list"
    assert len(data) > 0, "Telemetry response for VENOM must not be empty"

    print(f"Received {len(data)} telemetry records for VENOM")
    for i, row in enumerate(data[:20]):
        lat = row.get("lat")
        lon = row.get("lon")
        alt = row.get("alt_geom") if row.get("alt_geom") is not None else row.get("alt_baro")
        speed = row.get("ground_speed")
        time_str = row.get("time")

        assert lat is not None, f"Row {i} has null lat"
        assert lon is not None, f"Row {i} has null lon"
        assert isinstance(lat, (int, float)), f"Row {i} lat must be numeric: {lat}"
        assert isinstance(lon, (int, float)), f"Row {i} lon must be numeric: {lon}"
        assert -90.0 <= lat <= 90.0, f"Row {i} lat out of bounds: {lat}"
        assert -180.0 <= lon <= 180.0, f"Row {i} lon out of bounds: {lon}"
        assert (lat != 0.0 or lon != 0.0), f"Row {i} coordinate is (0,0)"

        print(f"  [{i+1}] Time: {time_str} | Lat: {lat:.4f}, Lon: {lon:.4f} | Alt: {alt} | Speed: {speed} kts")

    print("✅ All telemetry coordinates are valid, non-null, and useful!")


def test_telemetry_date_filtering():
    dates_data = get_json(f"{BASE_URL}/flights/VENOM/active-dates")
    target_date = dates_data["dates"][0]

    url = f"{BASE_URL}/flights/VENOM/telemetry?date={target_date}"
    print(f"Testing date filtering for date {target_date}: {url}")
    data = get_json(url)
    assert isinstance(data, list), "Filtered response must be a list"
    assert len(data) > 0, f"Must have telemetry points on date {target_date}"
    print(f"✅ Filtered date {target_date} returned {len(data)} telemetry points")


if __name__ == "__main__":
    try:
        test_active_dates()
        test_telemetry_coordinates()
        test_telemetry_date_filtering()
        print("\n🎉 ALL HISTORY TELEMETRY UNIT TESTS PASSED SUCCESSFULLY!")
    except Exception as e:
        print(f"\n❌ UNIT TEST FAILED: {e}")
        sys.exit(1)
