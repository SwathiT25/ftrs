#!/usr/bin/env python3
"""Standalone launcher for the Night-light downloader CLI (Primary: NASA Token CMR+NRT, Secondary: earthaccess)."""
from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ingestion_service.infrastructure.nightlight.download_script import main

if __name__ == "__main__":
    raise SystemExit(main())
