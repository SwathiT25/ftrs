import csv
import json

import numpy as np
import pytest
import rasterio
from fastapi import HTTPException
from netCDF4 import Dataset
from PIL import Image

from jpss_live import api
from jpss_live.observation_quality import REJECTION_FLAGS as F
from jpss_live.quality_layers import accumulate_flags, build_quality_layers, rgba_masks


def test_flag_aggregation_uses_geolocation_and_keeps_overlapping_reasons():
    grid = np.zeros((2,2),np.uint16)
    lon = np.array([[70.011,70.012,70.032,71,np.nan]])
    lat = np.array([[29.99]*5])
    flags = np.array([[F['bright_moon'],F['bad_dnb_quality'],F['outside_region'],F['not_night'],F['view_angle']]],np.uint16)
    accumulate_flags(grid,lon,lat,flags,[70,29.96,70.04,30])
    assert grid.tolist() == [[F['bright_moon']|F['bad_dnb_quality'],0],[0,0]]
    cloud,noise = rgba_masks(grid,np.array([[F['cloud_or_uncertain'],F['cloud_unknown_or_unmatched']],[0,0]],np.uint16))
    assert cloud[0,0].tolist() == [192,132,252,180]
    assert noise[0,0].tolist() == [245,158,11,180]
    assert cloud[1,1,3] == noise[1,1,3] == 0


def test_every_rejected_date_has_independent_cloud_and_noise_layers(tmp_path,monkeypatch):
    target = tmp_path/'quality'
    (target/'manifests').mkdir(parents=True)
    cfg = {'nas_output_root':str(tmp_path/'raw'),'quality_display_root':str(target),
           'supporting_reference_bbox':[70,29.96,70.04,30]}
    geo,cloud,mask = (tmp_path/name for name in ('geo.nc','cloud.nc','mask.nc'))
    lon = np.array([[70.01,70.03],[70.01,70.03]])
    lat = np.array([[29.99,29.99],[29.97,29.97]])
    for path,is_cloud in ((geo,False),(cloud,True)):
        with Dataset(path,'w') as ds:
            ds.createDimension('row',2);ds.createDimension('col',2)
            group = ds.createGroup('geolocation_data')
            group.createVariable('latitude','f8',('row','col'))[:] = lat
            group.createVariable('longitude','f8',('row','col'))[:] = lon
            if is_cloud:
                group = ds.createGroup('geophysical_data')
                # Cloud positions are independent of the moon rejection mask.
                group.createVariable('Integer_Cloud_Mask','i2',('row','col'))[:] = [[0,3],[2,-1]]
    with Dataset(mask,'w') as ds:
        ds.createDimension('row',2);ds.createDimension('col',2)
        ds.row_offset = ds.col_offset = 0
        ds.createVariable('rejection_flags','u2',('row','col'))[:] = np.full((2,2),F['bright_moon'])
    nights = ['2026-08-25','2026-08-26']
    pairs = [dict(night_id=night,satellite='NOAA21',match_key=night,
                  geo_resolved_path=str(geo),cloud_mask_resolved_path=str(cloud)) for night in nights]
    with (target/'manifests/pairing_manifest.csv').open('w') as handle:
        writer = csv.DictWriter(handle,fieldnames=pairs[0]);writer.writeheader();writer.writerows(pairs)
    report = {'available_dates':[],'granules':[dict(night_id=night,satellite='NOAA21',match_key=night,
              accepted=0,rejection_mask=str(mask),rejected_by_reason={'bright_moon':4}) for night in nights]}
    assert build_quality_layers(cfg,report,progress=lambda text:None) == nights
    root = target/'data/quality_layers'
    for night in nights+['range']:
        folder = root/'range' if night == 'range' else root/'daily'/night
        with np.load(folder/'geographic_flags.npz') as flags:
            assert np.count_nonzero(flags['rejected'] == F['bright_moon']) == 4
            assert flags['cloud'][0,0] == F['cloud_or_uncertain']
            assert flags['cloud'][0,1] == 0
        with rasterio.open(folder/'quality_flags.tif') as ds:
            assert ds.count == 2
            np.testing.assert_array_equal(np.asarray(Image.open(folder/'cloud_mask.png'))[...,3] > 0,ds.read(2) != 0)
    # Resuming must reuse completed, unchanged masks.
    modified = (root/'daily'/nights[0]/'quality_flags.tif').stat().st_mtime_ns
    build_quality_layers(cfg,report,progress=lambda text:None)
    assert (root/'daily'/nights[0]/'quality_flags.tif').stat().st_mtime_ns == modified
    raw = tmp_path/'raw/data/overlays/daily'/nights[1]
    raw.mkdir(parents=True)
    (raw/'night_light_basemap.json').write_text(json.dumps({'bounds':[70,29.96,70.04,30]}))
    (raw/'night_light_basemap.png').touch()
    monkeypatch.setattr(api,'config',lambda:cfg)
    monkeypatch.setattr(api,'_quality_root',lambda:target)
    monkeypatch.setattr(api,'_quality_report',lambda:report)
    monkeypatch.setattr(api,'_available_dnb_dates',lambda:[])
    dates = api.analysis_inspection_dates()['nights']
    assert len(dates) == 2 and not any(d['clean_available'] for d in dates)
    assert dates[1]['raw_available'] and all(d['masks_available'] for d in dates)
    metadata = api.analysis_inspection_layers(nights[1])
    assert metadata['raw_dnb']['quality_filtered'] is False
    assert metadata['noise'] and metadata['cloud'] and not metadata['clean_available']
    assert api.inspection_export(nights[1],'cloud_mask.png').path == root/'daily'/nights[1]/'cloud_mask.png'
    with pytest.raises(HTTPException): api.inspection_export(nights[1],'geographic_flags.npz')
    with pytest.raises(HTTPException): api._inspection_folder('..',True)
    # A retained raw file must never become a fallback for accepted detections.
    with pytest.raises(HTTPException): api._dnb_map_path(nights[1])
