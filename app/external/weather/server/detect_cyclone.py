from pathlib import Path
import datetime as dt
import numpy as np
from server.grib_processor import GRIBProcessor

def track_cyclone():
    processor = GRIBProcessor()
    raw_dir = Path("data/raw_grib/20261117_00")
    grib_files = sorted(raw_dir.glob("gfs_f*.grib2"))
    
    india_bbox = {"west": 65.0, "south": 5.0, "east": 100.0, "north": 25.0} # Bay of Bengal & Arabian Sea
    
    print(f"Found {len(grib_files)} GRIB files for 20261117 00Z")
    print("-" * 80)
    print(f"{'Hour':<6} {'Valid UTC':<20} {'Eye Lat':<10} {'Eye Lon':<10} {'Min MSL (hPa)':<15} {'Max Wind (km/h)':<18} {'Category'}")
    print("-" * 80)
    
    track = []
    base_dt = dt.datetime(2026, 11, 17, 0, 0, tzinfo=dt.timezone.utc)
    
    for f in grib_files:
        fhour_str = f.stem.replace("gfs_f", "")
        fhour = int(fhour_str)
        valid_dt = base_dt + dt.timedelta(hours=fhour)
        
        fields = processor.decode_global_hour(f, fhour)
        cropped = processor.crop_to_bbox(fields, india_bbox)
        
        msl = cropped["pressure_msl"]
        wspd = cropped["wind_speed_10m"] * 3.6 # m/s to km/h
        lats = cropped["_lats"]
        lons = cropped["_lons"]
        
        min_idx = np.unravel_index(np.argmin(msl), msl.shape)
        min_p = float(msl[min_idx])
        eye_lat = float(lats[min_idx[0]])
        eye_lon = float(lons[min_idx[1]])
        
        # Max wind within 3 degrees of eye
        dist_mask = ((lats[:, None] - eye_lat)**2 + (lons[None, :] - eye_lon)**2) <= 9.0
        max_wind_near_eye = float(np.max(wspd[dist_mask])) if np.any(dist_mask) else float(np.max(wspd))
        
        # IMD Cyclone Classification
        if max_wind_near_eye < 31:
            category = "Low Pressure Area"
        elif max_wind_near_eye < 50:
            category = "Depression"
        elif max_wind_near_eye < 62:
            category = "Deep Depression"
        elif max_wind_near_eye < 89:
            category = "Cyclonic Storm"
        elif max_wind_near_eye < 118:
            category = "Severe Cyclonic Storm"
        else:
            category = "Very Severe Cyclonic Storm"
            
        print(f"f{fhour:03d}   {valid_dt.strftime('%Y-%m-%d %H:%M')}   {eye_lat:<10.2f} {eye_lon:<10.2f} {min_p:<15.2f} {max_wind_near_eye:<18.1f} {category}")
        
        track.append({
            "fhour": fhour,
            "time": valid_dt.strftime("%Y-%m-%dT%H:00:00Z"),
            "lat": eye_lat,
            "lon": eye_lon,
            "min_pressure_hpa": round(min_p, 1),
            "max_wind_kmh": round(max_wind_near_eye, 1),
            "category": category,
        })
        
    return track

if __name__ == "__main__":
    track_cyclone()
