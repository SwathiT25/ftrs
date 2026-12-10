"""Register the nights a project already has on disk in the night-light database, in either layout of the naming convention:

  nights/<YYYY>/<YYYY-MM-DD>/<sat>_<date>_radiance.tif        (the Fotress layout, `naming.radiance_tif_path`)
  nightly/<YYYY>/<MM>/vnl_<sat>_<YYYYMMDD>_radiance.tif       (the ui's own layout, read through `naming.parse_tif_name`)

The path stored is relative to the outputs folder; the version of a file is its modification time and size, so only a new or changed file is registered again. The number of cells and the mean
come from the catalogue the ui already writes (`nightly_catalogue.csv`) or from `qa/qa_<sat>_<date>.json`. A night that neither has is registered with 0 cells (the ui's own date list treats it the same
way and fills it in later), because reading a 300 MB raster off the NAS does not belong in a web request; `measure=True` (the command line's `--measure`) reads such rasters, in stripes, and stores
the real numbers. An empty or unreadable file is reported and skipped; the others go on."""
from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path
from typing import Any, Optional

from . import naming, repository


def convention_root() -> Optional[Path]:
    """The folder that follows the naming convention (`nights/<YYYY>/<date>/...`), $JPSS_NIGHTLIGHT_ROOT: on the NAS, `.../Common_Team/Geoint_Night_Light`. None when it is not set or not there."""
    import os

    v = os.environ.get("JPSS_NIGHTLIGHT_ROOT", "").strip()
    return Path(v) if v and Path(v).is_dir() else None


def find_rasters(outputs_dir: Path, roots: Optional[list[Path]] = None) -> list[tuple[str, str, Path]]:
    """(satellite, YYYY-MM-DD, path) of every radiance GeoTIFF, both layouts. `roots` are searched in order (default: the convention folder if there is one, then the outputs folder); when a night
    is in several, the first root wins, and inside a root the Fotress layout (`nights/`) wins over the ui's (`nightly/`)."""
    roots = roots if roots is not None else [r for r in (convention_root(), outputs_dir) if r is not None]
    found: dict[tuple[str, str], Path] = {}
    for base in roots:
        here: dict[tuple[str, str], Path] = {}
        for sub in ("nightly", "nights"):
            root = base / sub
            if not root.is_dir():
                continue
            for p in sorted(root.glob("**/*_radiance.tif")):
                hit = naming.parse_tif_name(p.name)
                if hit and p.is_file() and p.stat().st_size > 0:
                    key = (hit[0], hit[1])
                    if key not in here or sub == "nights":
                        here[key] = p
        for k, p in here.items():
            found.setdefault(k, p)
    return sorted(((s, d, p) for (s, d), p in found.items()), key=lambda x: (x[1], x[0]))


def stored_path(path: Path, outputs_dir: Path) -> str:
    """How a file is stored in the database: relative to the outputs folder when it is under it, otherwise the full path (the NAS convention folder)."""
    try:
        return path.relative_to(outputs_dir).as_posix()
    except ValueError:
        return path.as_posix()


def resolve_stored(stored: str, outputs_dir: Path) -> Path:
    p = Path(stored)
    return p if p.is_absolute() else Path(outputs_dir) / p


def _catalogue(outputs_dir: Path, extra: Optional[list[Path]] = None) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    files = [outputs_dir / "nightly_catalogue.csv", outputs_dir / "catalogue.csv"]
    for base in (extra or []):
        files += [base / "catalogue.csv", base / "nightly_catalogue.csv"]
    for f in files:                                  # a later file wins: the convention folder's catalogue is the one kept up to date
        if not f.is_file():
            continue
        try:
            with open(f, newline="", encoding="utf-8") as fh:
                for r in csv.DictReader(fh):
                    out[(str(r.get("satellite", "")).lower(), r.get("date", ""))] = {
                        "granules": int(float(r.get("granules") or 0)), "valid_cells": int(float(r.get("valid_cells") or 0)), "mean_radiance": float(r.get("mean_radiance_nW") or r.get("mean_radiance_nw") or 0.0)}
        except (OSError, ValueError, KeyError):
            continue
    return out


def _qa_json(outputs_dir: Path, sat: str, day: str, tif: Path) -> Optional[dict[str, Any]]:
    y, m, d = day.split("-")
    for cand in (tif.with_name(f"{sat}_{day}_qa.json"), outputs_dir / "qa" / f"qa_{sat}_{y}{m}{d}.json"):
        if cand.is_file():
            try:
                j = json.loads(cand.read_text(encoding="utf-8"))
                return {"granules": int(j.get("granules_processed", 0)), "valid_cells": int(j.get("surviving_clean_pixels", 0)), "qa": cand}
            except (OSError, ValueError):
                continue
    return None


def measure_raster(path: Path) -> dict[str, Any]:
    """Cells with light and their mean, read in stripes (a night raster is never loaded whole). Also its bounds."""
    import numpy as np
    import rasterio
    from rasterio.windows import Window

    with rasterio.open(path) as src:
        n, total = 0, 0.0
        for row in range(0, src.height, 2048):
            a = src.read(1, window=Window(0, row, src.width, min(2048, src.height - row)), masked=False)
            ok = np.isfinite(a) & (a > 0)
            n += int(ok.sum())
            total += float(a[ok].sum(dtype="float64"))
        b = src.bounds
        return {"valid_cells": n, "mean_radiance": (total / n) if n else 0.0, "bounds": (float(b.left), float(b.bottom), float(b.right), float(b.top))}


def _bounds(path: Path) -> tuple[float, float, float, float]:
    import rasterio

    with rasterio.open(path) as src:
        b = src.bounds
        return float(b.left), float(b.bottom), float(b.right), float(b.top)


def index_outputs(outputs_dir: Path, measure: bool = False, roots: Optional[list[Path]] = None) -> dict[str, Any]:
    """Register every night under `outputs_dir` that is new or changed. Returns {registered: [...], skipped: n, errors: [...]}.
    With `measure`, a night that has no catalogue or QA numbers is read and its real cell count and mean stored (even when its file did not change)."""
    outputs_dir = Path(outputs_dir)
    have = repository.known_versions()
    roots = roots if roots is not None else [r for r in (convention_root(), outputs_dir) if r is not None]
    cat = _catalogue(outputs_dir, [r for r in roots if r != outputs_dir])
    registered, skipped, errors = [], 0, []
    for sat, day, tif in find_rasters(outputs_dir, roots):
        st = tif.stat()
        version = f"{st.st_mtime_ns}-{st.st_size}"
        qa = _qa_json(outputs_dir, sat, day, tif)
        row = cat.get((sat, day)) or qa
        needs_measure = bool(measure and row is None)
        if have.get(day, {}).get(sat) == version and not needs_measure:
            skipped += 1
            continue
        try:
            bounds = _bounds(tif)
            if row is None:
                if needs_measure:
                    m = measure_raster(tif)
                    row = {"granules": 0, "valid_cells": m["valid_cells"], "mean_radiance": m["mean_radiance"]}
                else:
                    row = {"granules": 0, "valid_cells": 0, "mean_radiance": 0.0}
            rel = stored_path(tif, outputs_dir)
            repository.upsert_night(date.fromisoformat(day), version, [{"satellite": sat, "tif": rel, "granules": row.get("granules", 0), "valid_cells": row.get("valid_cells", 0),
                                                                        "mean_radiance": row.get("mean_radiance", 0.0), "qa": (stored_path(qa["qa"], outputs_dir) if qa else None)}],
                                    {sat: bounds})
            registered.append(f"{day} {sat}")
        except Exception as exc:  # noqa: BLE001 - one unreadable raster must not stop the others
            errors.append(f"{day} {sat}: {type(exc).__name__}: {str(exc)[:120]}")
    return {"registered": registered, "skipped": skipped, "errors": errors}


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    import os

    ap = argparse.ArgumentParser(description="Register the nights found under the outputs folder in the night-light database.")
    root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path(__file__).resolve().parents[3]))
    ap.add_argument("--outputs", default=str(root / "outputs"))
    ap.add_argument("--measure", action="store_true", help="read the rasters that have no catalogue or QA numbers and store their real cell count and mean (slow: 200-370 MB each)")
    a = ap.parse_args(argv)
    from . import db

    print(f"database: {db.init()}")                                  # created here when it is not there yet
    print(json.dumps(index_outputs(Path(a.outputs), measure=a.measure), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
