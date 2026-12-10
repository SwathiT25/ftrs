"""Reading the NAS for pictures: new ones are added once, known ones are not read again, and only the asked-for places are looked at."""
from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from PIL import Image

from geoint.infrastructure.database.schema import run_migrations
from fortress.modules.imagery.ingestion.application import scanner


def _place(root: Path, name: str, dates: list[str]) -> None:
    folder = root / name / "mosaics"
    folder.mkdir(parents=True)
    for d in dates:
        Image.new("RGB", (4, 4)).save(folder / f"mosaic_{d}_zoom15.png")
        (folder / f"mosaic_{d}_zoom15.pgw").write_text("1.0\n0\n0\n-1.0\n78.0\n30.0\n")


@pytest.fixture()
def nas(tmp_path, monkeypatch):
    db = tmp_path / "master.duckdb"
    monkeypatch.setenv("FORTRESS_LOCK_DIR", str(tmp_path / "locks"))
    run_migrations(str(db))
    root = tmp_path / "nas" / "All locations images" / "zoom_15"
    _place(root, "Alpha", ["2026-09-01", "2026-09-02"])
    _place(root, "Beta", ["2026-09-01"])
    return db, root


def _count(db: Path) -> int:
    from geoint.platform.database import get_shared_duckdb
    return get_shared_duckdb(str(db), load_spatial=True, read_only=False).cursor().execute("SELECT COUNT(*) FROM mosaics").fetchone()[0]


def test_new_pictures_are_added_once(nas):
    db, root = nas
    first = scanner.ingest_mosaics(str(root), str(db))
    assert first.inserted == 3 and first.errors == []
    again = scanner.ingest_mosaics(str(root), str(db))
    assert again.inserted == 0 and again.skipped_existing == 3
    assert _count(db) == 3


def test_only_the_asked_for_places_are_read(nas):
    db, root = nas
    out = scanner.ingest_mosaics(str(root), str(db), only_names={"alpha"})
    assert out.scanned == 1 and out.inserted == 2 and _count(db) == 2


def test_a_known_place_gets_only_its_new_day(nas):
    db, root = nas
    scanner.ingest_mosaics(str(root), str(db))
    _place_new = root / "Alpha" / "mosaics"
    Image.new("RGB", (4, 4)).save(_place_new / "mosaic_2026-09-03_zoom15.png")
    (_place_new / "mosaic_2026-09-03_zoom15.pgw").write_text("1.0\n0\n0\n-1.0\n78.0\n30.0\n")
    out = scanner.ingest_mosaics(str(root), str(db))
    assert out.inserted == 1 and out.skipped_existing == 3 and _count(db) == 4
