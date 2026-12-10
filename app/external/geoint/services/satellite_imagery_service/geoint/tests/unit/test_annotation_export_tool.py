"""tools/build_annotation_duckdb.py: the cases found in the real annotation tree stay handled."""
from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import duckdb
import pytest

def _find_tool() -> Path:
    """The repo's tools/ folder: next to services/ in a checkout, or mounted at /tools in the test container (tools/run-tests.sh)."""
    here = Path(__file__).resolve()
    for depth in (5, 4):
        if len(here.parents) > depth and (here.parents[depth] / "tools" / "build_annotation_duckdb.py").is_file():
            return here.parents[depth] / "tools" / "build_annotation_duckdb.py"
    return here.parents[min(5, len(here.parents) - 1)] / "tools" / "build_annotation_duckdb.py"


TOOL = _find_tool()
pytestmark = pytest.mark.skipif(not TOOL.is_file(), reason="tools/ is not available in this test environment")


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("build_annotation_duckdb", TOOL)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module          # dataclasses resolve string annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def _annotation(*colors: str) -> bytes:
    shapes = [{"color": c, "label": "x", "points": [{"x": 1, "y": 1}, {"x": 9, "y": 1}, {"x": 9, "y": 9}]} for c in colors]
    return json.dumps({"annotations_b": shapes, "annotations_a": []}).encode()


def _members(colors=("#b91c1c",), tile="15_23554_13136", prefix="", bom=False) -> dict[str, bytes]:
    files = {f"{prefix}past/a_{tile}.png": b"p", f"{prefix}present/a_{tile}.png": b"p", f"{prefix}mask/a_{tile}.png": b"m"}
    for i, color in enumerate(colors):
        raw = _annotation(color)
        files[f"{prefix}json/a{i}_{tile}.json"] = (b"\xef\xbb\xbf" + raw) if bom else raw
    return files


def _zip(path: Path, members: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)


@pytest.fixture
def exported(tool, tmp_path):
    root = tmp_path / "tree"
    a = root / "Alpha"
    _zip(a / "Alpha_01-02-2021_05-02-2021.zip", _members(("#b91c1c", "#ca8a04")))
    _zip(a / "Alpha_10-03-2021_15-03-2021 (1).zip", _members(("#15803d",)))                      # only copy has a browser suffix
    _zip(a / "Alpha_20-04-2021_25-04-2021.zip", _members(("#b91c1c",)))                          # original + richer copy
    _zip(a / "Alpha_20-04-2021_25-04-2021 (1).zip", _members(("#b91c1c", "#ca8a04", "#1d4ed8")))
    _zip(a / "Alpha_09-06-2021_07-05-2021.zip", _members())                                      # reversed dates
    _zip(a / "Alpha_01-07-2021_05-07-2021.zip", _members(bom=True))                              # UTF-8 BOM
    _zip(a / "Alpha_01-08-2021_05-08-2021.zip", _members(prefix="wrapper/"))                     # wrapper folder
    _zip(a / "Alpha_01-10-2021_05-10-2021.zip", {**_members(("#123456",), tile="18_123456_130000"), "json/broken.json": b"{oops"})
    (a / "Alpha_01-09-2021_05-09-2021.zip").write_bytes(b"not a zip")                           # corrupt
    (a / "notes.xlsx").write_bytes(b"x")
    folder = root / "Beta" / "Beta_02-02-2022_09-02-2022"                                         # unzipped pair
    for name, data in _members().items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    out = tmp_path / "out.duckdb"
    totals = tool.build(root, out, overwrite=False, workers=2, keep_json_text=True, limit=None, progress=lambda it: it)
    return out, totals


def _q(path, sql):
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_pair_with_only_a_browser_suffix_copy_is_not_dropped(exported):
    out, _ = exported
    assert _q(out, "SELECT variant, is_primary FROM annotation_pairs WHERE pair_key = 'Alpha|2021-03-10|2021-03-15'") == [("(1)", True)]


def test_duplicate_versions_are_all_kept_and_the_richest_is_primary(exported):
    out, _ = exported
    rows = _q(out, "SELECT variant, is_primary, accepted_shape_count FROM annotation_pairs WHERE pair_key = 'Alpha|2021-04-20|2021-04-25' ORDER BY accepted_shape_count")
    assert rows == [("", False, 1), ("(1)", True, 3)]


def test_reversed_dates_are_flagged_not_hidden(exported):
    out, _ = exported
    assert _q(out, "SELECT date_order_ok FROM annotation_pairs WHERE pair_key = 'Alpha|2021-06-09|2021-05-07'") == [(False,)]


def test_bom_json_wrapper_folder_and_unzipped_folder_are_read(exported):
    out, _ = exported
    got = dict(_q(out, "SELECT pair_key, accepted_shape_count FROM annotation_pairs"))
    assert got["Alpha|2021-07-01|2021-07-05"] == 1 and got["Alpha|2021-08-01|2021-08-05"] == 1 and got["Beta|2022-02-02|2022-02-09"] == 1


def test_high_zoom_tiles_parse_and_unmapped_colours_are_kept_but_not_accepted(exported):
    out, _ = exported
    assert _q(out, "SELECT s.tile_z, s.tile_x, s.tile_y, s.accepted_by_geoint FROM annotation_shapes s JOIN annotation_pairs p USING (pair_id) WHERE p.pair_key LIKE '%2021-10-01%'") == [(18, 123456, 130000, False)]


def test_every_problem_is_recorded_and_nothing_partial_is_left(exported):
    out, totals = exported
    codes = {c for (c,) in _q(out, "SELECT code FROM annotation_issues")}
    assert {"invalid_json", "unreadable_source", "reversed_dates", "duplicate_suffix", "duplicate_pair_versions", "ignored_file"} <= codes
    assert not out.with_name(out.name + ".partial").exists()
    assert totals.pairs == 9


def test_existing_output_is_protected(tool, exported):
    out, _ = exported
    with pytest.raises(SystemExit):
        tool.build(out.parent / "tree", out, overwrite=False, workers=1, keep_json_text=True, limit=None, progress=lambda it: it)


def test_tile_coordinates_use_the_last_match_and_reject_impossible_tiles(tool):
    assert tool.tile_coordinates("Place_2020-09-28_T113504IST_15_23554_13136.png") == (15, 23554, 13136)
    assert tool.tile_coordinates("a_18_123456_130000_annotation.png") == (18, 123456, 130000)
    assert tool.tile_coordinates("x_3_99999_1.png") is None


# ---------------------------------------------------------------- unzipped-first, zip as the fallback
def _folder(path: Path, members: dict[str, bytes]) -> None:
    for name, data in members.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _run(tool, roots, tmp_path):
    out = tmp_path / "rule.duckdb"
    totals = tool.build(roots, out, overwrite=False, workers=2, keep_json_text=True, limit=None, progress=lambda it: it)
    return out, totals


def test_unzipped_folder_wins_and_the_zip_is_not_read(tool, tmp_path):
    root = tmp_path / "one_root"
    _folder(root / "Alpha" / "Alpha_01-02-2021_05-02-2021", _members(("#b91c1c",)))                  # unzipped: 1 polygon
    _zip(root / "Alpha" / "Alpha_01-02-2021_05-02-2021.zip", _members(("#b91c1c", "#ca8a04", "#1d4ed8")))   # zip beside it: 3 polygons
    out, _ = _run(tool, [root], tmp_path)
    assert _q(out, "SELECT source_kind, accepted_shape_count FROM annotation_pairs") == [("directory", 1)]
    assert _q(out, "SELECT COUNT(*) FROM annotation_issues WHERE code = 'zip_ignored_unzipped_exists'") == [(1,)]


def test_zip_is_used_when_there_is_no_unzipped_folder(tool, tmp_path):
    root = tmp_path / "one_root"
    _zip(root / "Alpha" / "Alpha_01-02-2021_05-02-2021.zip", _members(("#b91c1c", "#ca8a04")))
    _folder(root / "Alpha" / "Alpha_10-03-2021_15-03-2021", _members(("#15803d",)))
    out, _ = _run(tool, [root], tmp_path)
    assert dict(_q(out, "SELECT pair_key, source_kind FROM annotation_pairs")) == {"Alpha|2021-02-01|2021-02-05": "zip", "Alpha|2021-03-10|2021-03-15": "directory"}


def test_unusable_unzipped_folder_falls_back_to_the_zip(tool, tmp_path):
    root = tmp_path / "one_root"
    _folder(root / "Alpha" / "Alpha_01-02-2021_05-02-2021", {"past/a_15_1_1.png": b"p"})             # extracted without any JSON
    _zip(root / "Alpha" / "Alpha_01-02-2021_05-02-2021.zip", _members(("#b91c1c", "#ca8a04")))
    out, _ = _run(tool, [root], tmp_path)
    primary = _q(out, "SELECT source_kind, accepted_shape_count FROM annotation_pairs WHERE is_primary")
    assert primary == [("zip", 2)]
    assert _q(out, "SELECT COUNT(*) FROM annotation_issues WHERE code = 'fell_back_to_zip'") == [(1,)]


def test_two_roots_are_combined_unzipped_first(tool, tmp_path):
    unzipped, zipped = tmp_path / "annotations_unzipped", tmp_path / "annotations"
    _folder(unzipped / "Alpha" / "Alpha_01-02-2021_05-02-2021", _members(("#b91c1c",)))
    _zip(zipped / "Alpha" / "Alpha_01-02-2021_05-02-2021.zip", _members(("#b91c1c", "#ca8a04")))    # same pair: folder must win
    _zip(zipped / "Alpha" / "Alpha_10-03-2021_15-03-2021.zip", _members(("#15803d",)))              # only zipped
    _folder(unzipped / "Beta" / "Beta_02-02-2022_09-02-2022", _members(("#1d4ed8",)))               # only unzipped
    out, totals = _run(tool, [unzipped, zipped], tmp_path)
    rows = dict(_q(out, "SELECT pair_key, source_kind FROM annotation_pairs"))
    assert rows == {"Alpha|2021-02-01|2021-02-05": "directory", "Alpha|2021-03-10|2021-03-15": "zip", "Beta|2022-02-02|2022-02-09": "directory"}
    assert totals.pairs == 3
    assert _q(out, "SELECT value FROM export_manifest WHERE key = 'source_root'")[0][0].count("|") == 1
    assert {r[0] for r in _q(out, "SELECT source_root FROM annotation_pairs")} == {str(unzipped.resolve()), str(zipped.resolve())}
