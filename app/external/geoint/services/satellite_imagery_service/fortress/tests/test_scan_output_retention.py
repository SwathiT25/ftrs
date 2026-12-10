"""Scan products are temporary: a run folder is removed only once the database fully holds the run."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from fortress.modules.imagery.retention.application import retention
from fortress.modules.imagery.retention.application.retention import RunState, cleanup

TTL = 48 * 3600.0
NOW = 2_000_000_000.0
OLD = NOW - TTL - 3600          # older than the TTL
YOUNG = NOW - 3600


def _run(root: Path, run_id: str, *, age: float, change=True, cloud=True) -> Path:
    folder = root / "7" / "2026-09-25" / run_id
    (folder / "geojson").mkdir(parents=True)
    if change:
        (folder / "geojson" / "Place_2026-09-24_2026-09-25_mccanet.geojson").write_text("{}")
    if cloud:
        (folder / "geojson" / "Place_2026-09-24_2026-09-25_mccanet_cloud.geojson").write_text("{}")
    (folder / "change").mkdir()
    (folder / "change" / "heatmap.png").write_bytes(b"x" * 100)
    for path in [folder, *folder.iterdir()]:
        os.utime(path, (age, age))
    return folder


ID1, ID2, ID3, ID4 = ("aaaaaaaa-0000-4000-8000-00000000000%d" % i for i in (1, 2, 3, 4))
STORED = RunState("completed", 3, 3, True, True)


def _sweep(root, states, *, sync=lambda rid: None):
    calls = []
    report = cleanup(root, TTL, now=NOW, lookup=states.get, sync=lambda rid: (calls.append(rid), sync(rid)))
    return report, calls


def test_old_fully_stored_run_is_removed_and_empty_parents_pruned(tmp_path):
    folder = _run(tmp_path, ID1, age=OLD)
    report, calls = _sweep(tmp_path, {ID1: STORED})
    assert report.removed == 1 and not folder.exists() and calls == []
    assert not (tmp_path / "7").exists(), "empty location/date folders are cleaned up too"


def test_young_run_is_never_touched(tmp_path):
    folder = _run(tmp_path, ID1, age=YOUNG)
    report, _ = _sweep(tmp_path, {ID1: STORED})
    assert report.kept_young == 1 and folder.exists()


def test_run_that_is_still_active_is_kept(tmp_path):
    folder = _run(tmp_path, ID1, age=OLD)
    report, _ = _sweep(tmp_path, {ID1: RunState("running", 0, 0, False, False)})
    assert report.kept_active == 1 and folder.exists()


def test_unstored_run_is_synced_first_and_removed_only_when_the_sync_made_it_complete(tmp_path):
    folder = _run(tmp_path, ID1, age=OLD)
    states = {ID1: RunState("completed", 3, 0, False, False)}          # database holds nothing yet
    report, calls = _sweep(tmp_path, states, sync=lambda rid: states.update({rid: STORED}))
    assert calls == [ID1] and report.synced == 1 and report.removed == 1 and not folder.exists()


def test_run_that_cannot_be_stored_is_kept_and_reported(tmp_path):
    folder = _run(tmp_path, ID1, age=OLD)
    report, calls = _sweep(tmp_path, {ID1: RunState("completed", 3, 0, False, False)})      # sync does not help
    assert calls == [ID1] and report.kept_unsaved == [ID1] and report.removed == 0 and folder.exists()


def test_cloud_outlines_only_in_files_block_deletion(tmp_path):
    folder = _run(tmp_path, ID1, age=OLD, change=True, cloud=True)
    report, _ = _sweep(tmp_path, {ID1: RunState("completed", 3, 3, True, False)})            # change stored, cloud not
    assert report.kept_unsaved == [ID1] and folder.exists()


def test_no_cloud_file_means_no_cloud_outline_is_required(tmp_path):
    folder = _run(tmp_path, ID1, age=OLD, change=True, cloud=False)
    report, _ = _sweep(tmp_path, {ID1: RunState("completed", 3, 3, True, False)})
    assert report.removed == 1 and not folder.exists()


def test_folder_without_a_database_row_is_removed_after_the_ttl(tmp_path):
    folder = _run(tmp_path, ID1, age=OLD)
    report, _ = _sweep(tmp_path, {})
    assert report.orphans_removed == 1 and not folder.exists()


def test_one_failing_folder_does_not_stop_the_sweep(tmp_path):
    bad, good = _run(tmp_path, ID1, age=OLD), _run(tmp_path, ID2, age=OLD)
    def lookup(rid):
        if rid == ID1:
            raise RuntimeError("database hiccup")
        return STORED
    report = cleanup(tmp_path, TTL, now=NOW, lookup=lookup, sync=lambda r: None)
    assert report.errors == 1 and report.removed == 1 and bad.exists() and not good.exists()


def test_only_uuid_named_run_folders_are_considered(tmp_path):
    stray = tmp_path / "7" / "2026-09-25" / "not-a-run"
    stray.mkdir(parents=True)
    os.utime(stray, (OLD, OLD))
    report, _ = _sweep(tmp_path, {})
    assert report.removed == 0 and stray.exists()


def test_ttl_zero_keeps_everything(tmp_path, monkeypatch):
    folder = _run(tmp_path, ID1, age=OLD)
    assert cleanup(tmp_path, 0, now=NOW, lookup=lambda r: STORED, sync=lambda r: None).removed == 0 and folder.exists()
    monkeypatch.setenv("FORTRESS_CHANGE_OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setenv("FORTRESS_CHANGE_OUTPUT_TTL_HOURS", "0")
    assert retention.run_retention(force=True) is None


def test_default_ttl_is_48_hours(monkeypatch):
    monkeypatch.delenv("FORTRESS_CHANGE_OUTPUT_TTL_HOURS", raising=False)
    assert retention.ttl_seconds() == 48 * 3600
