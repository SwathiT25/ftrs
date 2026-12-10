"""The Python border-corridor maths reproduces the original browser pipeline's numbers exactly, and its building blocks are sound."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fortress.modules.medium_resolution.border_blocks.application import areas, planner
from fortress.modules.medium_resolution.border_blocks.infrastructure import reference
from fortress.modules.medium_resolution.border_blocks.domain import tiles

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "border_counts_from_original_pipeline.json").read_text())["cases"]


@pytest.fixture(scope="module")
def model():
    return reference.atlas_model()


@pytest.mark.parametrize("case", sorted(FIXTURE))
def test_counts_match_the_original_pipeline(model, case):
    india_n, foreign_n = (int(v) for v in case.split(","))
    chosen = tiles.corridors(model.centers, model.scan, india_n, foreign_n, metric="square")        # the original pipeline measured with square distance
    for code, corridor in chosen.items():
        s, want = corridor.stats(), FIXTURE[case][code]
        assert (s["border_tiles"], s["india_tiles"], s["foreign_tiles"], s["total_tiles"], s["area_km2"]) == \
               (want["center"], want["india"], want["foreign"], want["total"], want["area"]), (case, code)
    total, want = tiles.summarise(chosen)["total"], FIXTURE[case]["ALL"]
    assert (total["border_tiles"], total["india_tiles"], total["foreign_tiles"], total["total_tiles"], total["area_km2"]) == \
           (want["center"], want["india"], want["foreign"], want["total"], want["area"])


def test_run_arithmetic():
    a = {1: [[0, 4], [10, 12]]}
    b = {1: [[3, 10]], 2: [[0, 1]]}
    assert tiles.runs_subtract(a, b) == {1: [[0, 2], [11, 12]]}
    assert tiles.runs_count(a) == 8
    assert tiles.runs_union([a, b]) == {1: [[0, 12]], 2: [[0, 1]]}
    assert tiles.merge_intervals([[5, 6], [1, 2], [3, 4]]) == [[1, 6]]            # touching intervals merge


def test_a_segment_crosses_every_tile_it_touches():
    seen: set = set()
    tiles._crossed(seen, (0.5, 0.5), (3.5, 1.5))
    assert (0, 0) in seen and (3, 1) in seen and len(seen) >= 4
    assert all(0 <= x <= 3 and 0 <= y <= 1 for x, y in seen)


def test_tile_bounds_round_trip():
    west, south, east, north = tiles.tile_bounds(22896, 13092)                     # the Peshawar sample tile of the original pipeline
    x, y = tiles.lonlat_to_tile((west + east) / 2, (north + south) / 2)
    assert (int(x), int(y)) == (22896, 13092)


def test_corridors_split_into_disjoint_sides(model):
    chosen = tiles.corridors({"BTN": model.centers["BTN"]}, model.scan, 4, 3)
    c = chosen["BTN"]
    assert tiles.runs_count(tiles.runs_subtract(c.india, c.border)) == tiles.runs_count(c.india)
    assert tiles.runs_count(tiles.runs_subtract(c.foreign, c.india)) == tiles.runs_count(c.foreign)
    assert tiles.runs_count(c.india) > 0 and tiles.runs_count(c.foreign) > 0


def test_blocks_cover_every_corridor_tile(model):
    chosen = tiles.corridors({"AFG": model.centers["AFG"]}, model.scan, 2, 2)
    blocks = planner.plan_blocks(chosen, 6)
    assert sum(b.tiles for b in blocks) == chosen["AFG"].stats()["total_tiles"]
    assert blocks == sorted(blocks, key=lambda b: (b.by, b.bx))                    # stable north-to-south order for batching
    lat, lon, radius = planner.block_area(blocks[0].bx, blocks[0].by, 6)
    assert 20 < lat < 40 and 60 < lon < 80 and 2000 < radius < 4000                # ~6 tiles of ~1 km at this latitude


def test_parse_codes():
    known = ["PAK", "AFG", "CHN"]
    assert planner.parse_codes(None, known) == known and planner.parse_codes(["all"], known) == known
    assert planner.parse_codes(["chn", "pak"], known) == ["PAK", "CHN"]
    with pytest.raises(ValueError):
        planner.parse_codes(["XXX"], known)
    with pytest.raises(ValueError):
        planner.plan_blocks({}, 1)


# ------------------------------------------------------------------------------------------------ walk order, states, two points
def test_the_walk_lists_each_tile_once_in_line_order(model):
    geometry = {"type": "LineString", "coordinates": [[78.0, 30.0], [78.05, 30.0], [78.05, 30.04]]}
    walk = tiles.border_tile_walk(geometry)
    assert len(walk) == len(set(walk)) and set(walk) == tiles.border_tiles(geometry)
    assert walk[0] == tuple(int(v) for v in tiles.lonlat_to_tile(78.0, 30.0)) and walk[-1] == tuple(int(v) for v in tiles.lonlat_to_tile(78.05, 30.04))
    assert sorted(model.order["BTN"].values()) == list(range(len(model.order["BTN"]))) and set(model.order["BTN"]) == {(x, y) for y, iv in model.centers["BTN"].items() for a, b in iv for x in range(a, b + 1)}


def test_run_intersect_and_dilate():
    a = {1: [[0, 4], [10, 12]], 2: [[0, 1]]}
    assert tiles.runs_intersect(a, {1: [[3, 10]], 3: [[0, 9]]}) == {1: [[3, 4], [10, 10]]}
    assert tiles.runs_dilate({5: [[5, 5]]}, 1) == {4: [[4, 6]], 5: [[4, 6]], 6: [[4, 6]]}
    assert tiles.runs_dilate({5: [[5, 5]]}, 0) == {5: [[5, 5]]}


def test_state_names_are_read_through_the_boundary_layer_spelling():
    assert areas.state_key("ARUN>CHAL PRADESH") == "ARUNACHAL PRADESH" and areas.state_key("CHHAtT|SGARH") == "CHHATTISGARH"
    assert areas.state_key("  jammu and kashm|r ") == "JAMMU AND KASHMIR" and areas.state_title("JAMMU AND KASHMIR") == "Jammu and Kashmir"


@pytest.fixture(scope="module")
def states():
    return reference.state_model()


def test_only_states_on_a_land_border_are_listed(states):
    assert {"ARUNACHAL PRADESH", "LADAKH", "RAJASTHAN", "WEST BENGAL", "SIKKIM"} <= set(states.runs)
    assert not {"KERALA", "DELHI", "GOA"} & set(states.runs)
    assert set(states.runs["ARUNACHAL PRADESH"]) == {"CHN", "BTN", "MMR"}
    assert set(states.runs["RAJASTHAN"]) == {"PAK"}


def test_the_states_together_cover_every_border_tile(model, states):
    for code, whole in model.centers.items():
        union = tiles.runs_union([per[code] for per in states.runs.values() if code in per])
        assert tiles.runs_count(union) >= 0.995 * tiles.runs_count(whole), code
        assert tiles.runs_count(tiles.runs_subtract(union, whole)) == 0                   # a state never adds tiles the border does not cross


def test_a_stretch_between_two_points_follows_the_border(model):
    stretch = areas.stretch_between(model.lines, (27.6, 91.8), (28.2, 97.0))                # Tawang side -> Kibithu side
    assert stretch.code == "CHN" and 900 < stretch.length_km < 1200
    assert stretch.public()["a"]["off_km"] < 50
    back = areas.stretch_between(model.lines, (28.2, 97.0), (27.6, 91.8), "CHN")           # either way round gives the same tiles
    assert set(tiles.border_tile_walk(back.geometry())) == set(tiles.border_tile_walk(stretch.geometry()))


@pytest.mark.parametrize("a,b,message", [((10.0, 78.0), (11.0, 79.0), "from the border"), ((27.6, 91.8), (27.6, 91.8), "same place")])
def test_a_bad_pair_of_points_is_explained(model, a, b, message):
    with pytest.raises(areas.AreaError, match=message):
        areas.stretch_between(model.lines, a, b)


def test_walk_order_changes_the_queue_order_not_the_targets(model):
    chosen = tiles.corridors({"AFG": model.centers["AFG"], "BTN": model.centers["BTN"]}, model.scan, 1, 1)
    plain, walked = planner.plan_blocks(chosen, 6), planner.plan_blocks(chosen, 6, model.order)
    assert {(b.bx, b.by) for b in plain} == {(b.bx, b.by) for b in walked} and len(plain) == len(walked)
    assert {b.codes[0] for b in walked[:3]} == {"AFG"}                                       # borders one after the other, in the atlas order
    hops = lambda blocks: sum(max(abs(p.bx - q.bx), abs(p.by - q.by)) for p, q in zip(blocks, blocks[1:]))     # noqa: E731
    assert hops(walked) <= hops(plain)                                                       # neighbours are queued next to each other


def test_clipping_a_line_to_tiles_keeps_only_those_stretches():
    line = {"type": "LineString", "coordinates": [[78.00 + i * 0.01, 30.0] for i in range(60)]}
    walk = tiles.border_tile_walk(line)
    keep = tiles.tiles_to_runs(walk[: len(walk) // 2])
    clipped = areas.clip_line(line, keep)
    points = [p for part in clipped["coordinates"] for p in part]
    assert points and max(p[0] for p in points) < 78.00 + 59 * 0.01 and points[0][0] == 78.0
    assert areas.clip_line(line, {})["coordinates"] == []
    assert areas.parse_state_choice("Arunachal Pradesh:chn") == ("ARUNACHAL PRADESH", "CHN") and areas.parse_state_choice("Sikkim") == ("SIKKIM", None)


# ------------------------------------------------------------------------------------------------ round corridors: exactly n tiles each side
def _border_and_india(points, india_where):
    border = tiles.tiles_to_runs(points)
    scan = {y: [list(i) for i in india_where(y)] for y in range(-60, 260)}
    return border, scan


def _brute(border_tiles, india_tiles, n, inside):
    xs = [x for x, _ in border_tiles]; ys = [y for _, y in border_tiles]
    out = set()
    for x in range(min(xs) - n, max(xs) + n + 1):
        for y in range(min(ys) - n, max(ys) + n + 1):
            if (x, y) in border_tiles or ((x, y) in india_tiles) != inside:
                continue
            if min((x - bx) ** 2 + (y - by) ** 2 for bx, by in border_tiles) <= n * n:
                out.add((x, y))
    return out


def test_a_straight_border_gets_exactly_n_tiles_on_each_side():
    border, scan = _border_and_india([(x, 100) for x in range(0, 61)], lambda y: [[-100, 300]] if y < 100 else [])
    c = tiles.corridors({"T": border}, scan, 5, 3)["T"]
    column = lambda runs, x: sorted(y for y, iv in runs.items() for a, b in iv if a <= x <= b)           # noqa: E731
    assert column(c.india, 30) == [95, 96, 97, 98, 99]                                  # exactly 5 tiles on the India side
    assert column(c.foreign, 30) == [101, 102, 103]                                     # exactly 3 on the other side
    assert tiles.runs_count(c.border) == 61


def test_a_diagonal_border_is_not_wider_than_asked():
    diagonal = [(i, i) for i in range(0, 81)]
    inside = lambda y: [[y + 1, 400]]                                                     # India is the part east of the line          # noqa: E731
    border, scan = _border_and_india(diagonal, inside)
    n = 8
    india_tiles = {(x, y) for y, iv in scan.items() for a, b in iv for x in range(a, b + 1) if -60 <= x <= 300}
    c = tiles.corridors({"T": border}, scan, n, n)["T"]
    got = {(x, y) for y, iv in c.india.items() for a, b in iv for x in range(a, b + 1)}
    assert got == _brute(set(diagonal), india_tiles, n, True)                           # every tile within n tiles in a straight line, and no others
    square = tiles.corridors({"T": border}, scan, n, n, metric="square")["T"]
    assert tiles.runs_count(c.india) < tiles.runs_count(square.india)                   # the old square distance over-reached on a diagonal
    assert tiles.runs_count(tiles.runs_subtract(c.india, square.india)) == 0            # and the round strip is wholly inside the old one


def test_the_numpy_round_dilation_matches_the_exact_distance():
    np = pytest.importorskip("numpy")
    ndimage = pytest.importorskip("scipy.ndimage")
    grid = np.random.default_rng(3).random((45, 70)) > 0.985
    for n in (1, 2, 7, 12):
        assert (tiles._disk_dilate_numpy(grid, n) == (ndimage.distance_transform_edt(~grid) <= n)).all()


# ------------------------------------------------------------------------------------------------ the border tiles follow the true line
def test_a_line_through_tile_corners_still_gives_a_chain_that_touches_edge_to_edge():
    seen: set = set()
    tiles._crossed(seen, (0.5, 0.5), (4.5, 4.5))                                  # exactly through the corners of (0,0),(1,1),(2,2)...
    assert all(min(abs(a[0] - b[0]) + abs(a[1] - b[1]) for b in seen - {a}) == 1 for a in seen)       # every tile has an edge neighbour
    plain: set = set()
    tiles._crossed(plain, (0.5, 0.5), (4.5, 4.5), connect=False)
    assert plain == {(i, i) for i in range(5)} and plain < seen                   # without it the tiles touch only at corners


def test_the_true_border_line_only_ever_passes_through_border_tiles(model):
    import numpy as np
    for code, geometry in model.lines.items():
        border = {(x, y) for y, iv in model.centers[code].items() for a, b in iv for x in range(a, b + 1)}
        for piece in areas._pieces(geometry):
            pts = np.array([tiles.lonlat_to_tile(lon, lat) for lon, lat in piece])
            for p, q in zip(pts[:-1], pts[1:]):
                steps = max(2, int(np.hypot(*(q - p)) / 0.25) + 1)
                for x, y in np.floor(p + (q - p) * np.linspace(0, 1, steps)[:, None]).astype(int):
                    assert (int(x), int(y)) in border, (code, x, y)


def test_the_two_sides_of_a_border_are_balanced(model):
    for code in ("PAK", "CHN", "BTN", "NPL"):
        c = tiles.corridors({code: model.centers[code]}, model.scan, 5, 5)[code].stats()
        assert 0.9 < c["india_tiles"] / c["foreign_tiles"] < 1.1, code                # equal n each side gives near-equal strips
