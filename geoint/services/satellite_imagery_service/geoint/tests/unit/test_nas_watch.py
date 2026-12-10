"""The stale NAS folder watchdog."""
from __future__ import annotations

import errno
import os

from geoint.platform import nas_watch


def test_only_the_stale_handle_error_counts(monkeypatch, tmp_path):
    ok, stale, down = str(tmp_path), "/mnt/stale", "/mnt/down"

    def fake_stat(path, *a, **k):
        if path == stale:
            raise OSError(errno.ESTALE, "Stale file handle")
        if path == down:
            raise OSError(errno.EIO, "Input/output error")
        return os.stat_result((0,) * 10)

    monkeypatch.setattr(nas_watch.os, "stat", fake_stat)
    assert nas_watch.stale_paths([ok, stale, down]) == [stale]


def test_watched_paths_default_to_the_scan_folders(monkeypatch):
    monkeypatch.delenv("GEOINT_NAS_WATCH_PATHS", raising=False)
    monkeypatch.setenv("FORTRESS_LIVE_IMAGE_ROOT", "/a"); monkeypatch.setenv("FORTRESS_BORDER_IMAGE_ROOT", "/b")
    monkeypatch.setenv("FORTRESS_CHANGE_OUTPUT_ROOT", "/a"); monkeypatch.setenv("GEOINT_BACKUP_DIR", "")
    assert nas_watch.watched_paths() == ["/a", "/b"]
    monkeypatch.setenv("GEOINT_NAS_WATCH_PATHS", "/x, /y")
    assert nas_watch.watched_paths() == ["/x", "/y"]


def test_restart_limit_per_hour():
    assert nas_watch.restart_allowed([], 10_000, 3)
    assert nas_watch.restart_allowed([9_000, 9_500], 10_000, 3)
    assert not nas_watch.restart_allowed([8_000, 9_000, 9_500], 10_000, 3)
    assert nas_watch.restart_allowed([1_000, 2_000, 3_000], 10_000, 3)       # older than an hour: forgotten


def test_heal_stops_the_master_once_then_respects_the_limit(monkeypatch, tmp_path):
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "m.duckdb"))
    monkeypatch.setenv("GEOINT_NAS_WATCH_MAX_RESTARTS", "2")
    killed = []
    monkeypatch.setattr(nas_watch.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    assert nas_watch.heal(["/mnt/x"], now=1000.0) and nas_watch.heal(["/mnt/x"], now=1100.0)
    assert not nas_watch.heal(["/mnt/x"], now=1200.0)
    assert len(killed) == 2
