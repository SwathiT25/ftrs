"""Faster scans: Planet tiles spread over four hosts with failover, and a limit on how many blocks run change detection at once."""
from __future__ import annotations

import io
import threading
import time
from collections import Counter

import requests
from PIL import Image

from fortress.modules.medium_resolution.daily_scan.application import pipeline
from geoint.modules.imagery.infrastructure import planet_adapter as planet


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), (10, 120, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


class _Response:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else _png()
        self.headers = {"Content-Type": "image/png"}
        self.text = "x"

    def iter_content(self, chunk_size):
        yield self._body

    def json(self):
        return {"message": "no"}

    def close(self):
        pass


class _Session:
    def __init__(self, behave=None):
        self.urls: list[str] = []
        self.behave = behave or (lambda url: _Response())

    def get(self, url, **_kwargs):
        self.urls.append(url)
        result = self.behave(url)
        if isinstance(result, Exception):
            raise result
        return result


def test_default_hosts_are_the_four_planet_tile_hosts(monkeypatch):
    monkeypatch.delenv("FORTRESS_PLANET_TILE_HOSTS", raising=False)
    assert planet.tile_hosts() == [f"https://tiles{n}.planet.com" for n in range(4)]
    monkeypatch.setenv("FORTRESS_PLANET_TILE_HOSTS", "https://a.example, http://insecure.example,https://b.example/")
    assert planet.tile_hosts() == ["https://a.example", "https://b.example"]               # https only, trailing slash dropped


def test_tiles_are_shared_evenly_over_the_four_hosts(tmp_path, monkeypatch):
    monkeypatch.delenv("FORTRESS_PLANET_TILE_HOSTS", raising=False)
    session = _Session()
    for x in range(24474, 24480):
        for y in range(13788, 13794):
            ok, status, _ = planet._request_scene_tile("k", {"scene_id": "s", "z": 15, "x": x, "y": y}, tmp_path / f"{x}_{y}.png", session)
            assert ok and status == 200
    per_host = Counter(url.split("/data/")[0] for url in session.urls)
    assert set(per_host) == {f"https://tiles{n}.planet.com" for n in range(4)} and all(7 <= n <= 11 for n in per_host.values())   # 36 tiles: about 9 each
    assert all("/data/v1/PSScene/s/15/" in url for url in session.urls)


def test_a_failing_or_throttled_host_is_replaced_by_the_next_one(tmp_path, monkeypatch):
    monkeypatch.delenv("FORTRESS_PLANET_TILE_HOSTS", raising=False)
    monkeypatch.setattr(planet.time, "sleep", lambda _s: None)
    entry = {"scene_id": "s", "z": 15, "x": 2, "y": 2}                                       # (2 + 2) % 4 = 0: tiles0 is asked first
    for first_fails in (requests.ConnectionError("reset"), _Response(503), _Response(429)):
        session = _Session(lambda url, first=first_fails: first if "tiles0" in url else _Response())
        ok, status, _ = planet._request_scene_tile("k", entry, tmp_path / "t.png", session)
        assert ok and status == 200
        assert [u.split("/data/")[0] for u in session.urls] == ["https://tiles0.planet.com", "https://tiles1.planet.com"]


def test_a_missing_tile_is_final_and_every_host_down_gives_a_failure(tmp_path, monkeypatch):
    monkeypatch.delenv("FORTRESS_PLANET_TILE_HOSTS", raising=False)
    monkeypatch.setattr(planet.time, "sleep", lambda _s: None)
    entry = {"scene_id": "s", "z": 15, "x": 1, "y": 0}
    missing = _Session(lambda url: _Response(404))
    assert planet._request_scene_tile("k", entry, tmp_path / "a.png", missing)[:2] == (False, 404) and len(missing.urls) == 1      # a real answer is not retried
    down = _Session(lambda url: requests.ConnectionError("down"))
    ok, status, detail = planet._request_scene_tile("k", entry, tmp_path / "b.png", down)
    assert not ok and status == 0 and detail == "ConnectionError" and len(down.urls) == 4                                       # all four hosts were tried
    assert not (tmp_path / "b.png").exists()


def test_only_a_limited_number_of_blocks_run_change_detection_at_once(monkeypatch):
    monkeypatch.setattr(pipeline, "_CD_SLOTS", threading.BoundedSemaphore(2))
    state = {"now": 0, "max": 0}
    lock = threading.Lock()

    def fake_cd(*_args):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.15)
        with lock:
            state["now"] -= 1
        return {"change_run_id": "x"}

    monkeypatch.setattr(pipeline, "_run_change_detection", fake_cd)
    threads = [threading.Thread(target=pipeline._run_change_detection_limited, args=({}, {}, {}, {}, lambda: None)) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert state["max"] == 2 and state["now"] == 0                          # eight blocks asked, never more than two at once


def test_waiting_for_a_change_detection_slot_still_honours_cancel(monkeypatch):
    held = threading.BoundedSemaphore(1)
    held.acquire()
    monkeypatch.setattr(pipeline, "_CD_SLOTS", held)

    class Stop(Exception):
        pass

    def cancel():
        raise Stop()

    try:
        pipeline._run_change_detection_limited({}, {}, {}, {}, cancel)
    except Stop:
        return
    raise AssertionError("a cancelled block kept waiting for a slot")
