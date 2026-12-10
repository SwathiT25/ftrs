#!/usr/bin/env python3
"""Run change detection on a georeferenced before/after pair and zip the result.

Inputs are two PNG + PGW pairs.  The images are staged in the container's
/data/workspace mount, the already-running CD service inside the backend
container is called, and every artifact it writes is zipped on the host.

Usage:
    ./run_cd_zip.py PRE.png PRE.pgw POST.png POST.pgw [--run-id ID]
                    [--threshold 0.5] [--model mccanet]

Result:
    <geoint>/data/tmp/cd-outputs/<run_id>.zip
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

DEFAULT_GEOINT_DIR = Path(__file__).resolve().parents[1]      # the repository root, wherever it is checked out
DEFAULT_CONTAINER = "geoint-fortress-backend"

INNER_PREDICT = textwrap.dedent(
    """
    import json, sys, requests

    run_id, threshold, model = sys.argv[1], float(sys.argv[2]), sys.argv[3]
    resp = requests.post(
        f"http://127.0.0.1:8000/predict_paths/{model}",
        data={
            "pre_path":  f"/data/workspace/cd_runs/{run_id}/{run_id}_pre.png",
            "post_path": f"/data/workspace/cd_runs/{run_id}/{run_id}_post.png",
            "threshold": threshold,
            "window_overlap": 16,
            "generate_outputs": "true",
            "file_id": run_id,
            "output_dir": f"/app/outputs/{run_id}",
        },
        timeout=3600,
    )
    print("HTTP", resp.status_code)
    try:
        d = resp.json()
    except ValueError:
        print(resp.text[:1000])
        sys.exit(1)

    for key in ("status", "model", "changed_area_pct", "area_changed",
                "total_area", "polygon_count", "file_id"):
        print(f"{key} = {d.get(key)}")
    print("features =", len((d.get("geojson") or {}).get("features", [])))
    sys.exit(0 if resp.status_code == 200 else 1)
    """
)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("pre_png", type=Path)
    p.add_argument("pre_pgw", type=Path)
    p.add_argument("post_png", type=Path)
    p.add_argument("post_pgw", type=Path)
    p.add_argument("--run-id", default=None)
    p.add_argument("--threshold", type=float, default=0.5)
    p.add_argument("--model", default="mccanet")
    p.add_argument("--container", default=DEFAULT_CONTAINER)
    p.add_argument("--geoint-dir", type=Path, default=DEFAULT_GEOINT_DIR)
    return p.parse_args()


def docker(*args: str, stdin: str | None = None) -> int:
    return subprocess.run(
        ["docker", *args],
        input=stdin,
        text=True,
        check=False,
    ).returncode


def main() -> int:
    args = parse_args()

    for path in (args.pre_png, args.pre_pgw, args.post_png, args.post_pgw):
        if not path.is_file():
            print(f"missing file: {path}", file=sys.stderr)
            return 2

    run_id = args.run_id or f"cd_{time.strftime('%Y%m%d_%H%M%S')}"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        print("run id may only contain letters, digits, _ and -", file=sys.stderr)
        return 2

    geoint_dir = args.geoint_dir.expanduser().resolve()
    host_in = geoint_dir / "data" / "workspace" / "cd_runs" / run_id
    host_in.mkdir(parents=True, exist_ok=True)

    shutil.copy2(args.pre_png, host_in / f"{run_id}_pre.png")
    shutil.copy2(args.pre_pgw, host_in / f"{run_id}_pre.pgw")
    shutil.copy2(args.post_png, host_in / f"{run_id}_post.png")
    shutil.copy2(args.post_pgw, host_in / f"{run_id}_post.pgw")

    predict_rc = docker(
        "exec", "-i", "-u", "root", args.container,
        "python", "-c", INNER_PREDICT, run_id, str(args.threshold), args.model,
    )

    out_dir = geoint_dir / "data" / "tmp" / "cd-outputs" / run_id
    zip_path = out_dir.with_suffix(".zip")
    if out_dir.is_dir():
        zip_path.unlink(missing_ok=True)
        shutil.make_archive(str(out_dir), "zip", root_dir=str(out_dir.parent), base_dir=run_id)

    docker("exec", "-u", "root", args.container, "chown", "-R",
           f"{os.getuid()}:{os.getgid()}",
           f"/app/outputs/{run_id}", f"/app/outputs/{run_id}.zip")

    if not zip_path.is_file() or zip_path.stat().st_size == 0:
        print("no zip produced", file=sys.stderr)
        return 1

    print(f"ZIP: {zip_path}")
    return 0 if predict_rc == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
