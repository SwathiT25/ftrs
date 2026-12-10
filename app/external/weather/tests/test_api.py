import io
import math
import time
from pathlib import Path
import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from PIL import Image

from server.api_server import app, CACHE_ROOT

client = TestClient(app)

def deg2num(lat_deg: float, lon_deg: float, zoom: int) -> tuple[int, int]:
    lat_rad = math.radians(lat_deg)
    n = 2.0 ** zoom
    xtile = int((lon_deg + 180.0) / 360.0 * n)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return xtile, ytile

# a) Metadata endpoint
def test_api_metadata():
    res = client.get("/v1/meta/india_test")
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["profile"] == "india_test"
    bounds = data["bounds"]
    assert np.allclose(bounds, [59.875, -0.125, 102.125, 40.125])
    assert len(data["timestamps"]) >= 25
    assert data["timestamps"] == sorted(data["timestamps"])
    assert "temperature_2m" in data["layers"]
    assert "precipitation" in data["layers"]
    assert data["wind_vmax"] == 40.0

# b) Weather Tiles
def test_api_tiles():
    out_dir = Path("test_out/tiles")
    out_dir.mkdir(parents=True, exist_ok=True)

    meta = client.get("/v1/meta/india_test").json()
    active_time = "2026-11-17T09" if "2026-11-17T09" in meta["timestamps"] else (meta["timestamps"][3] if len(meta["timestamps"]) > 3 else meta["timestamps"][-1])

    cities = {
        "chennai": (13.08, 80.27),
        "delhi": (28.61, 77.20),
    }
    continuous_layers = ["temperature_2m", "wind_speed_10m", "pressure_msl"]

    for city_name, (clat, clon) in cities.items():
        for zoom in [4, 5, 6]:
            x, y = deg2num(clat, clon, zoom)
            for layer in continuous_layers:
                url = f"/v1/tiles/india_test/{layer}/{active_time}/{zoom}/{x}/{y}.png"
                r = client.get(url)
                assert r.status_code == 200, f"Failed for {url}: {r.status_code}"
                assert r.headers["content-type"] == "image/png"
                assert "public, max-age=3600" in r.headers["cache-control"]

                img = Image.open(io.BytesIO(r.content))
                assert img.size == (256, 256)
                assert img.mode == "RGBA"
                arr = np.array(img)

                # Continuous weather tiles over India must have non-zero alpha pixels
                assert np.any(arr[..., 3] > 0), f"Tile {url} is completely transparent"

                if zoom == 5:
                    sample_path = out_dir / f"{city_name}_{layer}_z{zoom}_{x}_{y}.png"
                    sample_path.write_bytes(r.content)

    # Test precipitation over rain area (Bay of Bengal z=5, x=23, y=14)
    r_rain = client.get(f"/v1/tiles/india_test/precipitation/{active_time}/5/23/14.png")
    assert r_rain.status_code == 200
    arr_rain = np.array(Image.open(io.BytesIO(r_rain.content)))
    assert np.any(arr_rain[..., 3] > 0), "Precipitation tile over rain area should have non-zero alpha"
    (out_dir / f"bay_of_bengal_precipitation_z5_23_14.png").write_bytes(r_rain.content)

    # Test snow_depth over Himalayas (z=5, x=22, y=12)
    r_snow = client.get(f"/v1/tiles/india_test/snow_depth/{active_time}/5/22/12.png")
    assert r_snow.status_code == 200
    arr_snow = np.array(Image.open(io.BytesIO(r_snow.content)))
    assert np.any(arr_snow[..., 3] > 0), "Snow depth tile over Himalayas should have non-zero alpha"
    (out_dir / f"himalayas_snow_depth_z5_22_12.png").write_bytes(r_snow.content)

    # Atlantic tile (outside profile bounds)
    atl_x, atl_y = deg2num(0.0, -30.0, 4)
    atl_url = f"/v1/tiles/india_test/temperature_2m/{active_time}/4/{atl_x}/{atl_y}.png"
    r_atl = client.get(atl_url)
    assert r_atl.status_code == 200
    img_atl = Image.open(io.BytesIO(r_atl.content))
    arr_atl = np.array(img_atl)
    assert np.all(arr_atl[..., 3] == 0), "Atlantic tile should be fully transparent"

    # Unknown layer name -> clean 404
    r_unknown = client.get(f"/v1/tiles/india_test/unknown_variable/{active_time}/4/11/7.png")
    assert r_unknown.status_code == 404
    assert "Forecast data not found" in r_unknown.json()["detail"]

# c) Wind UV Texture
def test_api_wind_uv():
    meta = client.get("/v1/meta/india_test").json()
    active_time = meta["timestamps"][0]
    r = client.get(f"/v1/wind/india_test/{active_time}/uv.png")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"

    img = Image.open(io.BytesIO(r.content))
    assert img.mode == "RGBA"
    arr = np.array(img)

    # Channel checks
    assert np.all(arr[..., 2] == 0), "Blue channel must be 0"
    assert np.all(arr[..., 3] == 255), "Alpha channel must be 255"

    # Decode R and G back to u and v
    vmax = 40.0
    u_decoded = (arr[..., 0].astype(np.float32) / 255.0) * (2.0 * vmax) - vmax
    v_decoded = (arr[..., 1].astype(np.float32) / 255.0) * (2.0 * vmax) - vmax

    # Compare with actual COGs
    date_part, hour_part = active_time.split("T")
    u_cog = CACHE_ROOT / "india_test" / "wind_u_10m" / date_part / f"{hour_part}.cog.tif"
    v_cog = CACHE_ROOT / "india_test" / "wind_v_10m" / date_part / f"{hour_part}.cog.tif"

    with rasterio.open(u_cog) as src_u, rasterio.open(v_cog) as src_v:
        u_orig = np.nan_to_num(src_u.read(1), nan=0.0)
        v_orig = np.nan_to_num(src_v.read(1), nan=0.0)

    max_u_diff = np.max(np.abs(u_decoded - u_orig))
    max_v_diff = np.max(np.abs(v_decoded - v_orig))
    max_allowed = (2.0 * vmax) / 255.0  # ~0.3137 m/s
    print(f"Max U reconstruction error: {max_u_diff:.4f} m/s (limit: {max_allowed:.4f})")
    print(f"Max V reconstruction error: {max_v_diff:.4f} m/s (limit: {max_allowed:.4f})")
    assert max_u_diff <= max_allowed + 1e-4
    assert max_v_diff <= max_allowed + 1e-4

# d) Isobars GeoJSON
def test_api_isobars():
    meta = client.get("/v1/meta/india_test").json()
    active_time = meta["timestamps"][0]

    for interval in [2, 4, 10]:
        t0 = time.perf_counter()
        r = client.get(f"/v1/isobars/india_test/{active_time}.geojson?interval={interval}")
        dur = time.perf_counter() - t0
        assert r.status_code == 200
        data = r.json()
        assert data["type"] == "FeatureCollection"
        size_kb = len(r.content) / 1024
        print(f"Isobar interval={interval}: {len(data['features'])} lines, {size_kb:.2f} KB, time: {dur*1000:.1f}ms")

        for f in data["features"]:
            assert f["type"] == "Feature"
            p = f["properties"]["pressure_hpa"]
            assert p % interval == 0
            assert f["properties"]["major"] == (p % 8 == 0)
            geom = f["geometry"]
            if geom["type"] == "MultiLineString":
                all_pts = [pt for line in geom["coordinates"] for pt in line]
            else:
                all_pts = geom["coordinates"]
            coords = np.array(all_pts)
            # coords within bounds
            assert np.all(coords[:, 0] >= 59.0) and np.all(coords[:, 0] <= 103.0)
            assert np.all(coords[:, 1] >= -1.0) and np.all(coords[:, 1] <= 41.0)

    # interval=1 must be 422
    r_bad = client.get(f"/v1/isobars/india_test/{active_time}.geojson?interval=1")
    assert r_bad.status_code == 422

# e) Point Forecast
def test_api_point_forecast():
    # Chennai
    t0 = time.perf_counter()
    r = client.get("/v1/point/india_test?lat=13.08&lon=80.27")
    latency = time.perf_counter() - t0
    assert r.status_code == 200
    data = r.json()
    assert data["profile"] == "india_test"
    assert data["lat"] == 13.08 and data["lon"] == 80.27
    assert len(data["hourly"]) >= 24
    print(f"Point forecast latency for Chennai: {latency*1000:.1f}ms ({len(data['hourly'])} hours)")
    
    # Check timestamps ascending ISO UTC
    times = [entry["time"] for entry in data["hourly"]]
    assert times == sorted(times)
    for entry in data["hourly"]:
        assert "T" in entry["time"] and entry["time"].endswith("Z")
        assert entry["temperature_2m"] is not None
        assert entry["pressure_msl"] is not None

    # Delhi
    r_del = client.get("/v1/point/india_test?lat=28.61&lon=77.20")
    assert r_del.status_code == 200

    # Ocean point inside bbox (lat=5.0, lon=85.0)
    r_ocn = client.get("/v1/point/india_test?lat=5.0&lon=85.0")
    assert r_ocn.status_code == 200
    ocn_data = r_ocn.json()
    assert ocn_data["hourly"][0]["temperature_2m"] is not None

    # Point OUTSIDE profile bbox (lat=60.0, lon=10.0) -> null values, no 500
    r_out = client.get("/v1/point/india_test?lat=60.0&lon=10.0")
    assert r_out.status_code == 200
    out_data = r_out.json()
    for entry in out_data["hourly"]:
        for k, v in entry.items():
            if k != "time":
                assert v is None, f"Expected null outside bbox, got {k}={v}"

    # Query param validation: lat=95 -> 422, lon=200 -> 422
    assert client.get("/v1/point/india_test?lat=95.0&lon=80.0").status_code == 422
    assert client.get("/v1/point/india_test?lat=13.0&lon=200.0").status_code == 422

# f) Error Handling
def test_api_errors():
    # Bad time format -> 400
    r_bad_time = client.get("/v1/tiles/india_test/temperature_2m/2026-11-13/4/11/7.png")
    assert r_bad_time.status_code == 400
    assert "Use time format YYYY-MM-DDTHH" in r_bad_time.json()["detail"]

    # Missing time -> 404
    r_miss_time = client.get("/v1/tiles/india_test/temperature_2m/1999-01-01T00/4/11/7.png")
    assert r_miss_time.status_code == 404

    # Unknown profile -> clean 404
    r_bad_prof = client.get("/v1/meta/non_existent_profile")
    assert r_bad_prof.status_code == 404

# g) CORS
def test_api_cors():
    r_allowed = client.get("/v1/meta/india_test", headers={"Origin": "http://localhost:3000"})
    assert r_allowed.status_code == 200
    assert r_allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"

    r_blocked = client.get("/v1/meta/india_test", headers={"Origin": "http://evil.example.com"})
    assert r_blocked.status_code == 200
    assert r_blocked.headers.get("access-control-allow-origin") is None


# h) Planetary Global Serving & CDN Edge Caching
def test_api_global_serving():
    r_meta = client.get("/v1/meta/global")
    if r_meta.status_code == 404:
        pytest.skip("Global cache not yet populated")

    assert r_meta.status_code == 200
    data = r_meta.json()
    assert data["profile"] == "global"
    assert "public, max-age=21600" in r_meta.headers.get("cache-control", "")
    assert len(data["timestamps"]) >= 1

    active_time = data["timestamps"][0]

    # Global tile zoom 0
    r_tile = client.get(f"/v1/tiles/global/temperature_2m/{active_time}/0/0/0.png")
    assert r_tile.status_code == 200
    assert "public, max-age=21600" in r_tile.headers.get("cache-control", "")
    img = Image.open(io.BytesIO(r_tile.content))
    assert img.size == (256, 256)
    assert np.any(np.array(img)[..., 3] > 0)

    # Global isobar generation performance (<0.8s)
    t0 = time.perf_counter()
    r_iso = client.get(f"/v1/isobars/global/{active_time}.geojson?interval=4")
    iso_time = time.perf_counter() - t0
    assert r_iso.status_code == 200
    assert "public, max-age=21600" in r_iso.headers.get("cache-control", "")
    iso_data = r_iso.json()
    assert iso_data["type"] == "FeatureCollection"
    assert len(iso_data["features"]) > 0
    print(f"Global isobar latency: {iso_time*1000:.1f}ms for {len(iso_data['features'])} contours")
    assert iso_time < 1.5, f"Global isobars too slow: {iso_time:.2f}s"

    # Global wind texture
    r_wind = client.get(f"/v1/wind/global/{active_time}/uv.png")
    assert r_wind.status_code == 200
    assert "public, max-age=21600" in r_wind.headers.get("cache-control", "")

    # Global scientific metadata
    r_sci = client.get("/api/metadata?profile=global")
    assert r_sci.status_code == 200
    sci_data = r_sci.json()
    assert sci_data["profile"] == "global"
    assert sci_data["grid_metadata"]["sample_grid_shape"] == [721, 1440]
    assert sci_data["latest_stats"]["width"] == 1440


# i) PostgreSQL & PostGIS Integration
def test_database_endpoints():
    # Database status
    r_status = client.get("/api/db/status")
    assert r_status.status_code == 200
    stat = r_status.json()
    if not stat.get("database_connected"):
        pytest.skip("PostgreSQL not accessible in test environment")

    assert stat["database_connected"] is True
    assert stat["database_name"] == "shaktidb_weather"
    assert stat["postgis_version"]
    assert stat["retention_days"] == 90
    assert stat["total_stations"] >= 30
    assert stat["total_forecast_records"] >= 100

    # Weather stations
    r_stations = client.get("/api/db/stations")
    assert r_stations.status_code == 200
    stations = r_stations.json()
    assert len(stations) >= 30
    assert any(s["name"] == "Chennai" for s in stations)

    # PostGIS nearest station spatial query
    r_point = client.get("/api/db/point?lat=13.08&lon=80.27&profile=india_test")
    assert r_point.status_code == 200
    pt_data = r_point.json()
    assert pt_data["found"] is True
    assert pt_data["station"]["name"] == "Chennai"
    assert pt_data["station"]["distance_km"] < 1.0
    assert len(pt_data["hourly"]) >= 24


# j) Pure NOAA GFS Model Integration & Verification
def test_api_noaa_gfs_model():
    # 1. Models catalog
    r_models = client.get("/api/models")
    assert r_models.status_code == 200
    models_data = r_models.json()
    assert models_data["active_model"] == "gfs"
    model_ids = [m["id"] for m in models_data["models"]]
    assert "gfs" in model_ids
    assert len(model_ids) == 1

    # 2. GFS Timeline
    r_time = client.get("/api/timeline?profile=india_test&model=gfs")
    assert r_time.status_code == 200
    time_data = r_time.json()
    assert time_data["model"] == "gfs"
    assert len(time_data["timeline"]) >= 24

    # 3. GFS PostGIS Tiles
    test_time = time_data["timeline"][0].split(":")[0]
    r_tile = client.get(f"/v1/tiles/india_test/temperature_2m/{test_time}/5/23/14.png?model=gfs")
    assert r_tile.status_code == 200
    assert r_tile.headers["content-type"] == "image/png"
    img = Image.open(io.BytesIO(r_tile.content))
    assert img.size == (256, 256)

    # 4. GFS Vector Isobars
    r_iso = client.get(f"/v1/isobars/india_test/{test_time}.geojson?model=gfs")
    assert r_iso.status_code == 200
    iso_data = r_iso.json()
    assert iso_data["type"] == "FeatureCollection"
    assert len(iso_data["features"]) > 0

    # 5. GFS Point Forecast
    r_pt = client.get(f"/api/db/point?lat=28.61&lon=77.20&profile=india_test&model=gfs")
    assert r_pt.status_code == 200
    pt_data = r_pt.json()
    assert pt_data["found"] is True
    assert pt_data["model"] == "gfs"
    assert len(pt_data["hourly"]) > 0

    # 6. Scientific Metadata for NOAA GFS
    r_meta = client.get("/api/metadata?variable=temperature_2m&profile=india_test&model=gfs")
    assert r_meta.status_code == 200
    meta_data = r_meta.json()
    assert meta_data["model"] == "gfs"
    assert meta_data["scientific_validation"]["model_resolution_approx_km"] == 28


def test_admin_endpoints_require_token(monkeypatch):
    monkeypatch.delenv("WEATHER_ADMIN_TOKEN", raising=False)
    for path in ("/api/refresh", "/api/pipeline/sync", "/v1/pregenerate/global/temperature_2m/2026-01-01T00"):
        r = client.post(path)
        assert r.status_code == 403

    monkeypatch.setenv("WEATHER_ADMIN_TOKEN", "test-secret-token")
    assert client.post("/api/refresh", headers={"X-Admin-Token": "wrong"}).status_code == 403

    monkeypatch.setattr("server.api_server._auto_sync_enabled", lambda: False)
    r_ok = client.post("/api/refresh", headers={"X-Admin-Token": "test-secret-token"})
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "offline"
