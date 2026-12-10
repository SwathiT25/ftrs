from pathlib import Path
import numpy as np
import xarray as xr


class GRIBProcessor:
    @staticmethod
    def _open_group(grib_path: Path, filter_keys: dict) -> xr.Dataset:
        return xr.open_dataset(
            grib_path,
            engine="cfgrib",
            backend_kwargs={"filter_by_keys": filter_keys, "indexpath": ""},
        )

    def decode_global_hour(self, grib_path: Path, fhour: int) -> dict[str, np.ndarray]:
        """Decodes a full global 0.25° GRIB2 slice into normalized North->South, West->East arrays."""
        groups = [
            self._open_group(grib_path, {"typeOfLevel": "heightAboveGround", "level": 2}),
            self._open_group(grib_path, {"typeOfLevel": "heightAboveGround", "level": 10}),
            self._open_group(grib_path, {"typeOfLevel": "meanSea"}),
            self._open_group(grib_path, {"typeOfLevel": "surface", "stepType": "instant"}),
            self._open_group(grib_path, {"typeOfLevel": "atmosphere", "stepType": "instant"}),
        ]
        if fhour > 0:
            groups.append(self._open_group(grib_path, {"typeOfLevel": "surface", "stepType": "accum"}))

        ds = xr.merge(groups, compat="override")

        # Roll longitude from [0, 360) to standard [-180, 180)
        ds = ds.assign_coords(longitude=(((ds.longitude + 180) % 360) - 180)).sortby("longitude")

        # Enforce North (+90) to South (-90) latitude row ordering
        if float(ds.latitude[0]) < float(ds.latitude[-1]):
            ds = ds.sortby("latitude", ascending=False)

        u10 = ds["u10"].values.astype(np.float32)
        v10 = ds["v10"].values.astype(np.float32)
        wind_speed = np.hypot(u10, v10).astype(np.float32)
        wind_dir = ((np.degrees(np.arctan2(-u10, -v10)) + 360.0) % 360.0).astype(np.float32)

        raw_apcp = ds["tp"].values.astype(np.float32) if (fhour > 0 and "tp" in ds) else np.zeros_like(u10)
        snow_mm = (ds["sde"].values * 1000.0).astype(np.float32) if "sde" in ds else np.zeros_like(u10)

        result = {
            "temperature_2m": (ds["t2m"].values - 273.15).astype(np.float32),
            "relative_humidity_2m": np.clip(ds["r2"].values, 0.0, 100.0).astype(np.float32),
            "wind_u_10m": u10,
            "wind_v_10m": v10,
            "wind_speed_10m": wind_speed,
            "wind_direction_10m": wind_dir,
            "wind_gusts_10m": ds["gust"].values.astype(np.float32),
            "pressure_msl": (ds["prmsl"].values / 100.0).astype(np.float32),
            "cloud_cover": np.clip(ds["tcc"].values, 0.0, 100.0).astype(np.float32),
            "snow_depth": np.clip(snow_mm, 0.0, None).astype(np.float32),
            "_raw_apcp": np.clip(raw_apcp, 0.0, None).astype(np.float32),
            "_lats": ds.latitude.values.astype(np.float64),
            "_lons": ds.longitude.values.astype(np.float64),
        }

        for g in groups:
            g.close()

        return result

    @staticmethod
    def crop_to_bbox(fields: dict[str, np.ndarray], bbox: dict) -> dict[str, np.ndarray]:
        """Slices global arrays to a regional bounding box without re-downloading."""
        lats = fields["_lats"]
        lons = fields["_lons"]

        lat_mask = (lats <= bbox["north"]) & (lats >= bbox["south"])
        lon_mask = (lons >= bbox["west"]) & (lons <= bbox["east"])

        lat_idx = np.where(lat_mask)[0]
        lon_idx = np.where(lon_mask)[0]

        cropped = {}
        for k, v in fields.items():
            if k == "_lats":
                cropped[k] = lats[lat_idx]
            elif k == "_lons":
                cropped[k] = lons[lon_idx]
            else:
                cropped[k] = v[np.ix_(lat_idx, lon_idx)]
        return cropped
