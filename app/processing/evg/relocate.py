#!/usr/bin/env python3
"""Rewrite the absolute paths of the original machine to the folder this package was unpacked in.

    python3 relocate.py            # dry run: lists the files and the number of replacements
    python3 relocate.py --apply    # rewrite in place (idempotent; run again after copying new code over)

Only *.py and *.sh files are touched. Afterwards `grep -rn /home/sherya .` should print nothing but this file and the docs.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
R = str(ROOT)
# longest / most specific first
MAP = [
    ("/home/sherya/Sharan/Fotress_SNSF_extracted/Fotress_SNSF/backend/s2grid_backend/s2.py", f"{R}/reference/s2.py"),
    ("/home/sherya/Sharan/Fotress_SNSF_extracted/Fotress_SNSF/backend/.env", f"{R}/evg_worker/news_pg.env"),
    ("/home/sherya/Sharan/Fotress_SNSF_extracted/Fotress_SNSF/backend", f"{R}/backend"),
    ("/home/sherya/Sharan/Complete_pipeline_test/evg_worker", f"{R}/evg_worker"),
    ("/home/sherya/Sharan/Complete_pipeline_test/dev", f"{R}/dev"),
    ("/home/sherya/Sharan/Topic_Modelling_Event_Grouping", f"{R}/Topic_Modelling_Event_Grouping"),
    ("/home/sherya/Sharan/Multi_model_Training", f"{R}/Multi_model_Training"),
    ("/home/sherya/anjali/news_media", R),   # news_split_pipeline/ and LAYA_pack_full/... sit directly under the package root
]


def main() -> int:
    apply = "--apply" in sys.argv
    total = 0
    for p in sorted(ROOT.rglob("*")):
        if p.suffix not in (".py", ".sh") or p.name == "relocate.py" or not p.is_file() or ".venv" in p.parts:
            continue
        s = p.read_text(encoding="utf-8", errors="replace")
        n = 0
        for old, new in MAP:
            c = s.count(old)
            if c:
                s, n = s.replace(old, new), n + c
        if n:
            total += n
            print(f"{n:3d}  {p.relative_to(ROOT)}")
            if apply:
                p.write_text(s, encoding="utf-8")
    print(f"{'rewrote' if apply else 'would rewrite'} {total} paths")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
