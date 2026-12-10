import json
import shutil
import sys
from pathlib import Path
import requests

def run_preflight():
    print("=== PHASE 0: PREFLIGHT CHECK ===")
    
    # 1. Versions
    import eccodes
    import rasterio
    import rio_tiler
    import xarray
    import cfgrib
    
    print(f"Python: {sys.version.split()[0]}")
    print(f"eccodes: {eccodes.__version__}")
    print(f"GDAL: {rasterio.__gdal_version__}")
    print(f"rasterio: {rasterio.__version__}")
    print(f"rio-tiler: {rio_tiler.__version__}")
    print(f"xarray: {xarray.__version__}")
    print(f"cfgrib: {cfgrib.__version__}")
    
    # Confirm eccodes definitions
    def_path = eccodes.codes_definition_path()
    print(f"eccodes definitions path: {def_path}")
    assert def_path, "eccodes definitions path not found!"
    
    # 2. HEAD-request NOAA S3
    s3_url = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
    try:
        resp = requests.head(s3_url, timeout=10)
        print(f"S3 HEAD {s3_url}: Status {resp.status_code}")
        # Note: AWS S3 root returns 200 or 403/405 without bucket listing, but confirms network reachability
        assert resp.status_code in (200, 403, 405), f"Unexpected status: {resp.status_code}"
    except Exception as e:
        print(f"FAILED network reachability to {s3_url}: {e}")
        raise
        
    # 3. Disk space and RAM
    usage = shutil.disk_usage(".")
    free_gb = usage.free / (1024 ** 3)
    print(f"Free disk space: {free_gb:.2f} GB")
    assert free_gb >= 5.0, f"Insufficient disk space: {free_gb:.2f} GB < 5 GB"
    
    # Check RAM
    import ctypes
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]
    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
    total_ram_gb = stat.ullTotalPhys / (1024 ** 3)
    avail_ram_gb = stat.ullAvailPhys / (1024 ** 3)
    print(f"Total RAM: {total_ram_gb:.2f} GB | Available RAM: {avail_ram_gb:.2f} GB")
    
    # 4. Validate config/weather_config.json
    cfg_path = Path("config/weather_config.json")
    assert cfg_path.exists(), "config/weather_config.json missing!"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "gfs" in cfg and "profiles" in cfg
    assert "global" in cfg["profiles"] and "india_test" in cfg["profiles"]
    
    for name, prof in cfg["profiles"].items():
        bbox = prof["bbox"]
        assert bbox["west"] < bbox["east"], f"Invalid lon range in {name}: {bbox['west']} >= {bbox['east']}"
        assert bbox["south"] < bbox["north"], f"Invalid lat range in {name}: {bbox['south']} >= {bbox['north']}"
        print(f"Profile '{name}': bbox west={bbox['west']}, south={bbox['south']}, east={bbox['east']}, north={bbox['north']} -> OK")
        
    print("\nPREFLIGHT STATUS: ALL PASS")

if __name__ == "__main__":
    run_preflight()
