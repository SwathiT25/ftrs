"""
backend/config_io.py

Low-level, dependency-free helpers for reading/writing the JSON files in
config/ (config/urls.json, config/keywords.json, etc.) atomically.

Extracted out of backend/main.py (app.md Phase 3) so that
backend/services/trusted_sources_config.py can reuse the exact same
read/write behavior without creating a circular import (main.py ->
routers/trusted_sources.py -> services/trusted_sources_config.py ->
main.py would otherwise be a cycle). backend/main.py's own call sites are
updated to import from here; their behavior is unchanged byte-for-byte.
"""
import json as _json
import os
import tempfile

from fastapi import HTTPException


def get_config_path(filename: str) -> str:
    """Returns the absolute path to a file inside config/ at the project root."""
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(project_root, "config", filename)


def read_config_file(filename: str) -> dict:
    """Reads and parses a JSON file from config/. Raises HTTPException on error."""
    path = get_config_path(filename)
    if not os.path.exists(path):
        raise HTTPException(status_code=404,
            detail=f"Config file not found: config/{filename}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return _json.load(f)
    except Exception as e:
        raise HTTPException(status_code=422,
            detail=f"Failed to read config/{filename}: {e}")


def write_config_file(filename: str, data: dict) -> None:
    """Writes a dict to a JSON file in config/ atomically. Raises HTTPException on error."""
    path = get_config_path(filename)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        dir_name = os.path.dirname(path)
        with tempfile.NamedTemporaryFile("w", dir=dir_name, delete=False, encoding="utf-8", suffix=".tmp") as f:
            _json.dump(data, f, indent=2, ensure_ascii=False)
            temp_path = f.name
        os.replace(temp_path, path)
    except Exception as e:
        if 'temp_path' in locals() and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass
        raise HTTPException(status_code=500,
            detail=f"Failed to write config/{filename}: {e}")
