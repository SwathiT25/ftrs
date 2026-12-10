"""
Unit test suite for History tab telemetry coordinates and database search resolution.
Verifies that coordinates (lat, lon) are valid, non-null, within real-world geographic bounds,
and that flight identifiers (hex, callsign, registration) resolve correctly across tactical tables.
"""
import pytest
import asyncpg
import asyncio
import os
import sys

# Add parent directory to path to import main_v3
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main_v3

DB_CONFIG = {
    "user": os.getenv("POSTGRES_USER", "sherya"),
    "password": os.getenv("POSTGRES_PASSWORD", "sherya"),
    "database": os.getenv("POSTGRES_DB", "fortress_ntxx_db"),
    "host": os.getenv("POSTGRES_HOST", "127.0.0.1"),
    "port": int(os.getenv("POSTGRES_PORT", "5433")),
}


@pytest.mark.asyncio
async def test_resolve_flight_identifiers():
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        # Test callsign resolution
        hexes, callsigns = await main_v3._resolve_flight_identifiers(conn, "VENOM")
        assert len(hexes) > 0, "Should resolve hexes for VENOM"
        assert "VENOM" in callsigns, "Should resolve callsign VENOM"

        # Test lowercase hex resolution
        hexes_lower, _ = await main_v3._resolve_flight_identifiers(conn, "419a7bc2")
        assert "419A7BC2" in hexes_lower, "Should convert hex to uppercase"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_telemetry_coordinates_validity():
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        # Get sample flight hexes from tactical_flight_history
        rows = await conn.fetch(
            "SELECT DISTINCT hex FROM tactical_flight_history LIMIT 5"
        )
        assert len(rows) > 0, "tactical_flight_history should contain flight records"

        for r in rows:
            hex_code = r["hex"]
            # Fetch telemetry rows directly
            tel_rows = await conn.fetch(
                """
                SELECT timestamp, lat, lon, alt_baro, alt_geom, ground_speed, heading
                FROM tactical_flight_history
                WHERE hex = $1
                ORDER BY timestamp DESC
                LIMIT 50
                """,
                hex_code
            )
            assert len(tel_rows) > 0, f"No telemetry rows for hex {hex_code}"

            for row in tel_rows:
                lat = row["lat"]
                lon = row["lon"]
                assert lat is not None, f"Latitude is null for hex {hex_code}"
                assert lon is not None, f"Longitude is null for hex {hex_code}"
                assert -90.0 <= lat <= 90.0, f"Latitude {lat} out of bounds for hex {hex_code}"
                assert -180.0 <= lon <= 180.0, f"Longitude {lon} out of bounds for hex {hex_code}"
                # Useful coordinate check (not 0,0 default unless at sea equator)
                assert (lat != 0.0 or lon != 0.0), f"Coordinate (0,0) suspect for hex {hex_code}"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_venom_history_coordinates():
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        hexes, callsigns = await main_v3._resolve_flight_identifiers(conn, "VENOM")
        tel_rows = await conn.fetch(
            """
            SELECT timestamp, lat, lon, alt_baro, alt_geom, ground_speed, heading, vertical_rate
            FROM tactical_flight_history
            WHERE hex = ANY($1) OR UPPER(callsign) = ANY($2)
            ORDER BY timestamp DESC
            LIMIT 100
            """,
            hexes, callsigns
        )
        assert len(tel_rows) > 0, "VENOM should have historical telemetry rows"
        print(f"Verified {len(tel_rows)} telemetry points for VENOM")

        first_pt = tel_rows[0]
        assert first_pt["lat"] > 0, f"VENOM lat should be positive (India region): {first_pt['lat']}"
        assert first_pt["lon"] > 0, f"VENOM lon should be positive (India region): {first_pt['lon']}"
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(test_resolve_flight_identifiers())
    asyncio.run(test_telemetry_coordinates_validity())
    asyncio.run(test_venom_history_coordinates())
    print("ALL HISTORY TELEMETRY UNIT TESTS PASSED SUCCESSFULLY!")
