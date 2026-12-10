import csv
from pathlib import Path

import numpy as np
import pytest
from netCDF4 import Dataset

from jpss_live.observation_quality import moon_fraction, base_rejection_flags, cloud_at_locations, apply_cloud_flags, REJECTION_FLAGS, QUALITY_VERSION
from jpss_live.preprocess import run_preprocess


def quality_config(tmp_path):
    return {"nas_output_root": str(tmp_path), "region_bbox": [77.7,27.9,78,28.1],
            "grid":{"origin_lon":77.7,"origin_lat":28.1,"res_deg":.01,"crs":"EPSG:4326"},
            "satellites":["NOAA20"], "noise_min_nW":.5, "solar_zenith_min_deg":108,
            "view_zenith_max_deg":60,"clear_confidence_required":"confident_clear",
            "moon_filter":{"enabled":True,"max_illumination":.5,"lunar_zenith_min_deg":90}}


def test_moon_percent_is_unpacked_once_then_converted_to_fraction(tmp_path):
    path = tmp_path/"moon.nc"
    with Dataset(path,"w") as ds:
        ds.createDimension("cell",3)
        v=ds.createVariable("moon","i2",("cell",),fill_value=-32768)
        v.units="percent"
        v.scale_factor=.01
        v[:]=[49.,51.,98.]
    with Dataset(path) as ds:
        v=ds.variables["moon"]
        np.testing.assert_allclose(moon_fraction(v[:],v.units),[.49,.51,.98])
    np.testing.assert_allclose(moon_fraction(np.array([.49,.98]),"fraction"),[.49,.98])
    assert np.isnan(moon_fraction(np.array([98.]),"fraction")[0])


def test_clouds_are_matched_by_geolocation_not_array_position():
    lon=np.array([[77.8,77.9,77.85]])
    lat=np.full(lon.shape,28.)
    cloud=np.array([[0,3]])
    aligned=cloud_at_locations(cloud,np.array([[28.,28.]]),np.array([[77.9,77.8]]),lat,lon,np.ones(lon.shape,dtype=bool))
    assert aligned.tolist()==[[3,0,-1]]
    flags=apply_cloud_flags(np.zeros(lon.shape,dtype=np.uint16),aligned)
    assert flags.tolist()==[[0,REJECTION_FLAGS['cloud_or_uncertain'],REJECTION_FLAGS['cloud_unknown_or_unmatched']]]


def test_bright_moon_above_horizon_rejected_but_low_moon_or_moon_below_horizon_retained(tmp_path):
    cfg=quality_config(tmp_path)
    a=np.ones((1,3))
    flags,_=base_rejection_flags(a*10e-9,a*0,a*28,a*77.8,a*125,a*20,np.array([[.49,.98,.98]]),np.array([[60,60,100]]),{},cfg)
    assert (flags==0).tolist()==[[True,False,True]]
    assert flags[0,1]&REJECTION_FLAGS['bright_moon']


def test_preprocess_preserves_reasons_and_only_aggregates_accepted_observations(tmp_path):
    cfg=quality_config(tmp_path)
    def create(path,groups):
        with Dataset(path,"w") as ds:
            ds.createDimension("row",1);ds.createDimension("col",6)
            for name,variables in groups.items():
                group=ds.createGroup(name)
                for name,(values,units) in variables.items():
                    variable=group.createVariable(name,"f8",("row","col"))
                    variable[:]=np.array([values])
                    variable.units=units
    geo=tmp_path/'geo.nc';dnb=tmp_path/'dnb.nc';cloud=tmp_path/'cloud.nc'
    lon=[77.80,77.82,77.84,77.86,77.88,77.90]
    create(geo,{"geolocation_data":{
        "latitude":([28]*6,"degrees"),"longitude":(lon,"degrees"),"solar_zenith":([125]*6,"degrees"),
        "sensor_zenith":([20]*6,"degrees"),"lunar_zenith":([60]*6,"degrees"),
        "moon_illumination_fraction":([49,49,98,49,np.nan,49],"percent"),"land_water_mask":([1]*6,"1")}})
    create(dnb,{"observation_data":{"DNB_observations":([10e-9]*5+[.1e-9],"W/cm2/sr"),"DNB_quality_flags":([0,0,0,1,0,0],"1")}})
    order=[1,0,5,3,2,4]
    codes=[3,0,3,3,3,3]
    create(cloud,{"geolocation_data":{"latitude":([28]*6,"degrees"),"longitude":([lon[i] for i in order],"degrees")},
                  "geophysical_data":{"Integer_Cloud_Mask":([codes[i] for i in order],"1")}})
    row={"night_id":"2026-01-01","satellite":"NOAA20","match_key":"2026-001-0000","match_status":"paired","cloud_mask_match_status":"matched_exact",
         "dnb_resolved_path":str(dnb),"geo_resolved_path":str(geo),"cloud_mask_resolved_path":str(cloud)}
    (tmp_path/'manifests').mkdir()
    with (tmp_path/'manifests/pairing_manifest.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=list(row));writer.writeheader();writer.writerow(row)
    result=run_preprocess(tmp_path,cfg)
    assert result['quality_version']==QUALITY_VERSION
    assert result['nights'][0]['cells']==1
    record=result['quality_records'][0]
    assert record['accepted']==1
    for name in ['cloud_or_uncertain','bright_moon','bad_dnb_quality','moon_metadata_unknown','below_noise_floor']:
        assert record['rejected_by_reason'][name]==1
    with Dataset(result['nights'][0]['path']) as ds:
        np.testing.assert_allclose(ds.variables['moon_illum'][:],[.49])
        np.testing.assert_allclose(ds.variables['rad_nW'][:],[10])
        assert ds.quality_version==QUALITY_VERSION
        assert ds.noise_floor_nW==.5
    with Dataset(record['rejection_mask']) as ds:
        assert ds.variables['rejection_flags'][0,1]&REJECTION_FLAGS['cloud_or_uncertain']


def test_missing_or_old_quality_release_never_falls_back_to_raw(tmp_path,monkeypatch):
    import json
    from fastapi import HTTPException
    from jpss_live import api
    monkeypatch.setattr(api,"config",lambda:{"quality_display_root":str(tmp_path/"quality")})
    monkeypatch.setattr(api,"output_root",lambda cfg:tmp_path/"raw")
    raw=tmp_path/"raw/data/overlays/daily/2026-01-01"
    raw.mkdir(parents=True);(raw/"original_dnb_range.tif").touch()
    # no processed nightly raster and no quality release: the unfiltered raw overlay must never be served (404 "no raster", or 503 "not ready")
    with pytest.raises(HTTPException) as error:api._dnb_map_path("2026-01-01")
    assert error.value.status_code in (404,503)
    (tmp_path/"quality").mkdir()
    (tmp_path/"quality/quality_report.json").write_text(json.dumps({"status":"COMPLETE","quality_version":"old"}))
    with pytest.raises(HTTPException) as error:api._dnb_map_path("2026-01-01")
    assert error.value.status_code in (404,503)


def test_clean_display_keeps_rejected_holes_transparent(tmp_path):
    import rasterio
    from PIL import Image
    from tools.build_daily_dnb_overlays import write_daily_output
    values=np.zeros((5,5),dtype=np.float32)
    values[2,2]=40e-9
    metadata=write_daily_output(tmp_path,"2026-01-01",(77.7,27.9,77.8,28.0),values,(values>0).astype(np.uint16),[],[],["NOAA20"],
                                quality_metadata={"quality_filtered":True,"quality_version":QUALITY_VERSION})
    folder=tmp_path/"daily/2026-01-01"
    with rasterio.open(folder/"original_dnb_range.tif") as raster:valid=raster.read(1)>0
    rgba=np.asarray(Image.open(folder/"night_light_basemap.png"))
    assert np.array_equal(rgba[...,3]>0,valid)
    assert np.count_nonzero(valid)<valid.size
    assert metadata["stretch"]["smoothing_sigma_cells"]==0
