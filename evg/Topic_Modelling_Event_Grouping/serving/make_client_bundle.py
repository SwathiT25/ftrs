"""Build the tarball for the pipeline (client) server: code + the small data files + vendored helper modules from the news_split_pipeline.
  python -m serving.make_client_bundle [-o dist/news_pipeline_client.tar.gz]
Needs no model weights. After unpacking on the other server: see serving/README.md (section 'Client server')."""
import sys, shutil, tarfile, argparse, pathlib, tempfile
import numpy as np
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config

CODE_DIRS = ["cls", "norm", "group", "story", "severity", "dynamics"]
CODE_FILES = ["config.py", "run_daily.py", "assemble_items.py", "run_stream_assemble.py"]
SEG_FILES = ["units.py", "common.py"]
STORE_FILES = ["gaz_armed_actors.json", "acled.parquet", "acled_places.parquet",          # T2 nets (t2_final_nets.pt, t2_cat_net.pt, legacy_keep.npz) are no longer shipped: T2 runs on the server (/v1/classify)
               "group_tau.json", "severity_baseline.json", "severity_weights_bt.json", "teacher_g3_intensity.json",
               "group_g2_spotcheck.parquet", "group_scorer.json"]
OPTIONAL = {"group_scorer.json"}            # absent today (the rule scorer is used); every other file must exist: code falls back SILENTLY when a file is missing (e.g. severity intensity table -> prior)
GEONAMES = ["cities15000.txt", "countryInfo.txt", "admin1CodesASCII.txt", "geo_admin1_prior.parquet"]
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.bak*", "*.bak_*")

ENV = """# source this file (set -a; . ./client.env; set +a) before running run_daily.py on the client server
MODEL_BACKEND=remote
MODEL_SERVER_URL=http://10.10.180.68:8400
MODEL_SERVER_KEY=CHANGE_ME
# paths inside this unpacked directory (run_client.sh fills them in)
NEWS_PIPE_DIR=@HERE@/vendor/pipe
TAXONOMY_JSON=@HERE@/data/taxonomy_v41.json
LEGACY_NPZ=@HERE@/data/legacy_meta.npz
T2_DEVICE=cpu
"""
RUN = """#!/usr/bin/env bash
# usage: ./run_client.sh --input articles.parquet --out runs/2026-12-08 [--stages seg,cls,ext,group,story,sev,dyn]
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ -f "$HERE/client.env" ] || { echo "create $HERE/client.env from client.env.example first"; exit 1; }
set -a; sed "s|@HERE@|$HERE|g" "$HERE/client.env" > "$HERE/.client.env.resolved"; . "$HERE/.client.env.resolved"; set +a
cd "$HERE"
exec "${PYTHON:-python3}" run_daily.py "$@"
"""


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("-o", default=str(ROOT / "dist/news_pipeline_client.tar.gz"))
    out = pathlib.Path(ap.parse_args().o); out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        B = pathlib.Path(td) / "news_pipeline_client"; (B / "store").mkdir(parents=True); (B / "data").mkdir(); (B / "vendor/pipe").mkdir(parents=True)
        for d in CODE_DIRS:
            shutil.copytree(ROOT / d, B / d, ignore=IGNORE)
        for f in CODE_FILES:
            shutil.copy2(ROOT / f, B / f)
        (B / "seg").mkdir()
        for f in SEG_FILES:
            shutil.copy2(ROOT / "seg" / f, B / "seg" / f)
        shutil.copytree(ROOT / "serving", B / "serving", ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "server.env", "test_parity.py", "server.py", "*.service", "run_server.sh"))
        for f in STORE_FILES:
            if (config.STORE / f).exists():
                shutil.copy2(config.STORE / f, B / "store" / f)
            elif f not in OPTIONAL:
                raise SystemExit(f"required store file missing: {config.STORE / f}")
        (B / "external/geonames").mkdir(parents=True)
        for f in GEONAMES:
            shutil.copy2(config.EXT / "geonames" / f, B / "external/geonames" / f)
        for f in ("preprocess.py", "demonyms.py"):
            shutil.copy2(config.PIPE / f, B / "vendor/pipe" / f)
        shutil.copy2(config.TAXONOMY, B / "data/taxonomy_v41.json")
        z = np.load(config.LEGACY_NPZ, allow_pickle=True)                   # T2 only needs the label names and y_sub from the 184 MB legacy file
        np.savez_compressed(B / "data/legacy_meta.npz", cats=z["cats"], subs=z["subs"], y_sub=z["y_sub"])
        (B / "client.env.example").write_text(ENV.replace("@HERE@", "@HERE@"))
        (B / "run_client.sh").write_text(RUN); (B / "run_client.sh").chmod(0o755)
        (B / "logs").mkdir()
        with tarfile.open(out, "w:gz") as t:
            t.add(B, arcname="news_pipeline_client")
    print("wrote", out, f"{out.stat().st_size / 2**20:.0f} MB")


if __name__ == "__main__":
    main()
