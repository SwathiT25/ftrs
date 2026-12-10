#!/usr/bin/env bash
set -euo pipefail
PROJECT_ROOT="/home/sherya/anjali/news_media/acled_scraper"
PYTHON="/home/sherya/anjali/news_media/venv/bin/python"
cd "$PROJECT_ROOT"
"$PYTHON" scripts/run_incremental_ingestion.py
"$PYTHON" scripts/run_deleted_sync.py
