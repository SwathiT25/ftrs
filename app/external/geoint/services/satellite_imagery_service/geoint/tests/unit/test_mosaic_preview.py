"""Smaller cached copies of a picture: same shape, no dark edges, made once, remade when the source changes."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from geoint.modules.imagery.mosaics import preview


@pytest.fixture()
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(preview, "get_settings", lambda: SimpleNamespace(mosaic_cache=str(tmp_path / "cache")))
    monkeypatch.setattr(preview, "_last_prune", 0.0)
    return tmp_path


def _png(path, width, height, mode="RGB", seed=1):
    rng = np.random.RandomState(seed)
    Image.fromarray(rng.randint(0, 255, (height, width, 3 if mode == "RGB" else 4), dtype=np.uint8), mode).save(path)
    return path


def test_a_picture_already_small_enough_is_sent_as_it_is(cache):
    source = _png(cache / "a.png", 300, 200)
    assert preview.preview(source, 400) == source


def test_a_big_picture_is_shrunk_to_the_asked_long_side_keeping_its_shape(cache):
    source = _png(cache / "big.png", 2000, 1000)
    small = preview.preview(source, 500)
    assert small != source and small.is_relative_to(cache / "cache") and small.suffix == ".webp"
    with Image.open(small) as image:
        assert image.size == (500, 250) and image.format == "WEBP"


def test_pictures_of_one_size_are_shrunk_the_same_so_overlays_stay_in_step(cache):
    a, b = _png(cache / "a.png", 1800, 1200, seed=1), _png(cache / "b.png", 1800, 1200, "RGBA", seed=2)
    with Image.open(preview.preview(a, 600)) as pa, Image.open(preview.preview(b, 600)) as pb:
        assert pa.size == pb.size == (600, 400)


def test_a_transparent_edge_is_not_darkened(cache):
    array = np.zeros((1000, 1000, 4), np.uint8)
    array[:, :500] = (255, 255, 255, 255)                                    # white on the left half, fully transparent on the right
    Image.fromarray(array, "RGBA").save(cache / "edge.png")
    with Image.open(preview.preview(cache / "edge.png", 250)) as small:
        rgba = np.asarray(small.convert("RGBA"))
    solid = rgba[..., 3] == 255
    assert solid.any() and (rgba[..., :3][solid] >= 254).all()
    assert (rgba[..., 3][:, -20:] == 0).all()


def test_the_copy_is_made_once_and_remade_when_the_source_changes(cache):
    source = _png(cache / "c.png", 1600, 1600)
    first = preview.preview(source, 400)
    stamp = first.stat().st_mtime_ns
    assert preview.preview(source, 400) == first and first.stat().st_mtime_ns == stamp
    _png(source, 1600, 1600, seed=9)
    os.utime(source, (time.time() + 5, time.time() + 5))
    assert preview.preview(source, 400) != first


def test_the_asked_size_is_kept_within_sane_limits(cache):
    source = _png(cache / "d.png", 5000, 100)
    with Image.open(preview.preview(source, 1)) as image:
        assert image.size[0] == 64
    with Image.open(preview.preview(source, 99999)) as image:
        assert image.size[0] == 4096


def test_old_copies_are_removed_but_fresh_ones_stay(cache, monkeypatch):
    source = _png(cache / "e.png", 1600, 1600)
    old = preview.preview(source, 300)
    os.utime(old, (time.time() - 90 * 86400,) * 2)
    fresh = preview.preview(_png(cache / "f.png", 1600, 1600, seed=5), 300)
    monkeypatch.setattr(preview, "_last_prune", 0.0)
    preview._prune(cache / "cache" / "previews")
    assert not old.exists() and fresh.exists()


def test_a_photograph_becomes_a_much_smaller_file_and_a_mask_keeps_its_edges(cache):
    ramp = (np.arange(1600)[None, :] * 0.15 + np.arange(1600)[:, None] * 0.1).clip(0, 255)
    photo = np.stack([ramp, ramp * 0.7 + 30, ramp * 0.4 + 60], axis=-1).astype(np.uint8)
    noise = np.random.RandomState(3).randint(-6, 6, photo.shape)
    Image.fromarray((photo.astype(int) + noise).clip(0, 255).astype(np.uint8)).save(cache / "photo.png")
    assert preview.preview(cache / "photo.png", 800).stat().st_size < (cache / "photo.png").stat().st_size / 3
    mask = np.zeros((1600, 1600, 4), np.uint8)
    mask[400:1200, 400:1200] = (239, 68, 68, 255)                                    # a red block on a transparent field
    Image.fromarray(mask, "RGBA").save(cache / "mask.png")
    with Image.open(preview.preview(cache / "mask.png", 800)) as small:
        rgba = np.asarray(small.convert("RGBA"))
    assert tuple(rgba[400, 400]) == (239, 68, 68, 255) and rgba[100, 100, 3] == 0        # exact colour inside, nothing outside, no grey halo
    assert {tuple(c) for c in rgba[395:405, 400] if c[3] == 255} == {(239, 68, 68, 255)}


def test_an_opaque_alpha_channel_is_treated_as_an_ordinary_picture(cache):
    array = np.full((1000, 1000, 4), 255, np.uint8)
    array[..., :3] = np.random.RandomState(2).randint(0, 255, (1000, 1000, 3))
    Image.fromarray(array, "RGBA").save(cache / "opaque.png")
    with Image.open(preview.preview(cache / "opaque.png", 400)) as small:
        assert small.mode == "RGB"
