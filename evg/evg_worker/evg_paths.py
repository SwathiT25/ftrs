"""Where the EVG worker finds the TME pipeline code and its helpers. Everything is env-overridable so the same
code runs from this repo on any host (no /home/<user> paths).

  EVG_TME_DIR      the Topic_Modelling_Event_Grouping folder (default: ../Topic_Modelling_Event_Grouping next to this folder)
  EVG_PYTHON       interpreter used for TME sub-processes (default: the interpreter running the worker)
  EVG_GEONAMES_DIR geonames files for the geo fallback (default: <TME>/external/geonames)
  EVG_S2_PATH      s2.py of the S2-grid backend (default: ../reference/s2.py in this repo)
TME also reads STORE_DIR (small model/heads files), MODEL_BACKEND, MODEL_SERVER_URL and MODEL_SERVER_KEY (see its README).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TME = Path(os.environ.get("EVG_TME_DIR") or HERE.parent / "Topic_Modelling_Event_Grouping")
PY = os.environ.get("EVG_PYTHON") or sys.executable
GEONAMES = Path(os.environ.get("EVG_GEONAMES_DIR") or TME / "external" / "geonames")
S2_PATH = Path(os.environ.get("EVG_S2_PATH") or HERE.parent / "reference" / "s2.py")
