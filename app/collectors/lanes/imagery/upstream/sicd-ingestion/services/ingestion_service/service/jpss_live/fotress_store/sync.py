"""Keep the NAS convention folder in step with the ui's own nights.

The ui's pipeline writes `outputs/nightly/<YYYY>/<MM>/vnl_<sat>_<YYYYMMDD>_radiance.tif` (+ `qa/qa_<sat>_<YYYYMMDD>.json`); the convention (`naming.py`, the Fotress layout) is
`nights/<YYYY>/<YYYY-MM-DD>/<sat>_<date>_radiance.tif` (+ `<sat>_<date>_qa.json`). `plan()` lists the nights the ui has that the convention folder does not; `apply()` copies exactly those, writing a
temporary file and renaming it, and never overwriting a file that is already there. By default it only PLANS: a dry run changes nothing (the convention folder on the NAS is shared with Fotress)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from . import index, naming


def plan(outputs_dir: Path, root: Path, days: "set[str] | None" = None) -> dict[str, Any]:
    """{present: n, missing: [{satellite, date, source, target, qa_source, qa_target}], extra: [...nights only the convention folder has]}. `days` (YYYY-MM-DD) limits it to those nights."""
    outputs_dir, root = Path(outputs_dir), Path(root)
    mine = {(s, d): p for s, d, p in index.find_rasters(outputs_dir, [outputs_dir]) if days is None or d in days}
    theirs = {(s, d): p for s, d, p in index.find_rasters(outputs_dir, [root]) if days is None or d in days}
    missing = []
    for (sat, day), src in sorted(mine.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if (sat, day) in theirs:
            continue
        y, m, d = day.split("-")
        qa = outputs_dir / "qa" / f"qa_{sat}_{y}{m}{d}.json"
        missing.append({"satellite": sat, "date": day, "source": str(src), "target": str(naming.radiance_tif_path(root, day, sat)),
                        "qa_source": str(qa) if qa.is_file() else None, "qa_target": str(naming.qa_json_path(root, day, sat))})
    return {"present": len(set(mine) & set(theirs)), "missing": missing, "extra": sorted(f"{d} {s}" for (s, d) in set(theirs) - set(mine))}


def apply(outputs_dir: Path, root: Path, days: "set[str] | None" = None) -> dict[str, Any]:
    """Copy what `plan` found missing (only the nights in `days`, when given). Returns {copied: [...], errors: [...]}."""
    result: dict[str, Any] = {"copied": [], "errors": []}
    for m in plan(outputs_dir, root, days)["missing"]:
        try:
            for src, dst in ((m["source"], m["target"]), (m["qa_source"], m["qa_target"])):
                if not src:
                    continue
                dst_p = Path(dst)
                if dst_p.exists():
                    continue                                              # never overwrite
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                tmp = dst_p.with_name(dst_p.name + ".tmp")
                shutil.copy2(src, tmp)
                tmp.replace(dst_p)
            result["copied"].append(f"{m['date']} {m['satellite']}")
        except OSError as exc:
            result["errors"].append(f"{m['date']} {m['satellite']}: {type(exc).__name__}: {str(exc)[:120]}")
    return result


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    import os

    here = Path(__file__).resolve()
    ap = argparse.ArgumentParser(description="Compare the ui's nights with the NAS convention folder, and (with --apply) copy the missing ones.")
    ap.add_argument("--outputs", default=str(Path(os.environ.get("JPSS_PROJECT_ROOT", here.parents[3])) / "outputs"))
    ap.add_argument("--root", default=os.environ.get("JPSS_NIGHTLIGHT_ROOT", ""), help="the convention folder (default $JPSS_NIGHTLIGHT_ROOT)")
    ap.add_argument("--apply", action="store_true", help="copy the missing nights (default: only report)")
    a = ap.parse_args(argv)
    if not a.root:
        ap.error("give --root or set JPSS_NIGHTLIGHT_ROOT")
    p = plan(Path(a.outputs), Path(a.root))
    print(json.dumps({"in_sync": not p["missing"], "present_in_both": p["present"], "missing_in_convention_folder": [f"{m['date']} {m['satellite']}" for m in p["missing"]], "only_in_convention_folder": p["extra"]}, indent=2))
    if a.apply and p["missing"]:
        print(json.dumps(apply(Path(a.outputs), Path(a.root)), indent=2))
    return 0 if not p["missing"] or a.apply else 1


if __name__ == "__main__":
    raise SystemExit(main())
