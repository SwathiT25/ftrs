import csv
import json

import numpy as np
import pytest
from fastapi import HTTPException
from netCDF4 import Dataset

from jpss_live import api
from jpss_live.observation_quality import REJECTION_FLAGS as F
from jpss_live.qa_fractions import CATEGORIES, accumulate_counts, build_qa_fractions, fraction_rgba


def test_denominator_includes_accepted_and_categories_preserve_overlap():
    counts = np.zeros((6, 2, 2), np.uint32)
    lon = np.array([70.01] * 6 + [np.nan, 71])
    lat = np.array([29.99] * 8)
    flags = np.array([0, 0, F['bright_moon'], F['bright_moon'] | F['bad_dnb_quality'],
                      F['below_noise_floor'], F['outside_region'], 0, 0], np.uint16)
    accumulate_counts(counts, lon, lat, flags, [70, 29.96, 70.04, 30])
    assert counts[:, 0, 0].tolist() == [5, 1, 2, 0, 1, 0]
    moon = fraction_rgba(counts[2], counts[0], CATEGORIES['moon']['color'])
    instrument = fraction_rgba(counts[1], counts[0], CATEGORIES['instrument']['color'])
    assert moon[0, 0, 3] == 80  # 2/5, not 100% because one observation failed.
    assert instrument[0, 0, 3] == 40
    assert moon[1, 1, 3] == 0


def test_range_pools_counts_instead_of_any_flag_and_exports_are_validated(tmp_path, monkeypatch):
    quality = tmp_path / 'quality'
    (quality / 'manifests').mkdir(parents=True)
    cfg = dict(quality_display_root=str(quality), nas_output_root=str(tmp_path / 'raw'), supporting_reference_bbox=[70, 29.96, 70.04, 30])
    geo = tmp_path / 'geo.nc'
    with Dataset(geo, 'w') as ds:
        ds.createDimension('row', 1); ds.createDimension('col', 3)
        group = ds.createGroup('geolocation_data')
        group.createVariable('latitude', 'f8', ('row', 'col'))[:] = [[29.99] * 3]
        group.createVariable('longitude', 'f8', ('row', 'col'))[:] = [[70.01] * 3]
    nights = ['2026-08-25', '2026-08-26']
    records, pairs = [], []
    for index, night in enumerate(nights):
        mask = tmp_path / f'{night}.nc'
        with Dataset(mask, 'w') as ds:
            ds.createDimension('row', 1); ds.createDimension('col', 1 if index == 0 else 3)
            ds.row_offset = ds.col_offset = 0
            ds.createVariable('rejection_flags', 'u2', ('row', 'col'))[:] = F['bright_moon'] if index == 0 else 0
        records.append(dict(night_id=night, satellite='NOAA21', match_key=night, rejection_mask=str(mask)))
        pairs.append(dict(night_id=night, satellite='NOAA21', match_key=night, geo_resolved_path=str(geo)))
    with (quality / 'manifests/pairing_manifest.csv').open('w') as handle:
        writer = csv.DictWriter(handle, fieldnames=pairs[0]); writer.writeheader(); writer.writerows(pairs)
    report = dict(granules=records)
    assert build_qa_fractions(cfg, report, progress=lambda message: None) == nights
    root = quality / 'data/qa_fractions'
    metadata = json.loads((root / 'range/metadata.json').read_text())
    assert metadata['observations'] == 4
    assert metadata['categories']['moon']['affected_percent'] == 25
    with np.load(root / 'range/geographic_counts.npz') as data:
        assert data['counts'][:, 0, 0].tolist() == [4, 0, 1, 0, 0, 0]
    modified = (root / 'daily' / nights[0] / 'qa_counts.tif').stat().st_mtime_ns
    build_qa_fractions(cfg, report, progress=lambda message: None)
    assert (root / 'daily' / nights[0] / 'qa_counts.tif').stat().st_mtime_ns == modified
    monkeypatch.setattr(api, 'config', lambda: cfg)
    monkeypatch.setattr(api, '_quality_root', lambda: quality)
    monkeypatch.setattr(api, '_available_dnb_dates', lambda: [])
    result = api.analysis_inspection_layers('range')['qa']
    assert result['observations'] == 4
    assert result['categories']['moon']['url'].endswith('/qa_moon.png')
    assert api.inspection_export('range', 'qa_moon.png').path == root / 'range/qa_moon.png'
    cell = api.analysis_qa_cell('range', lon=70.01, lat=29.99)
    assert cell['observations'] == 4
    assert cell['categories']['moon']['affected_percent'] == 25
    clear = api.analysis_qa_cell(nights[1], lon=70.01, lat=29.99)
    assert clear['observations'] == 3
    assert clear['categories']['moon']['affected_percent'] == 0
    missing = api.analysis_qa_cell('range', lon=71, lat=29)
    assert missing['observations'] == 0
    assert missing['categories']['moon']['affected_percent'] is None
    with pytest.raises(HTTPException): api.inspection_export('..', 'qa_moon.png')
    with pytest.raises(HTTPException): api.inspection_export('range', 'qa_other.png')
