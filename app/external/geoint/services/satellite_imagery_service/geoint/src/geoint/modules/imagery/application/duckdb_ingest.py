"""NAS -> DuckDB ingestion endpoints backing "Add Data -> Databases -> DuckDB
-> Ingest Data" in the desktop app.

The actual ingestion logic (NAS scanning, schema-exact inserts, dedup) lives
in this package's `scanner.py`. This module is a thin job-queue wrapper around
it, following
the same submit-then-poll shape `packages/processing/src/sidecar-client.ts`'s
conversion/raster jobs already use: `POST .../run` returns a job id
immediately, `GET .../jobs/{id}` is polled for progress/result.

`data/db/` is mounted read-write into this container at `/app/db` (see
docker-compose.yml); source imagery mounts are read-only. The NAS itself is reached through the
same read-only CIFS mount `GEOINT_MOSAIC_MOUNT` already provides (see
mosaics.py) -- ingestion only ever reads from the NAS.

Target database files are a fixed, hardcoded mapping (not client-supplied
paths) so a request can never point this at an arbitrary file on the
container's filesystem.
"""

from __future__ import annotations

import os
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel


DB_DIR = Path(os.environ.get("GEOINT_DUCKDB_DIR", "/app/db"))
MASTER_DB_FILE = Path(
    os.environ.get("GEOINT_MASTER_DB_PATH", "/app/db/geoint_master.duckdb")
).name
# Two DIFFERENT NAS mounts -- declared in .env / docker-compose.yml's
# environment block, not defaulted here (an unset var just means that
# dataset reports itself unavailable rather than silently falling back to
# some other deployment's real NAS path):
#   - mosaics read the Data_Annotations share via GEOINT_MOSAIC_MOUNT.
#   - annotations reads the separate Nets share via GEOINT_ANNOTATIONS_MOUNT
#     (see .env's GEOINT_ANNOTATIONS_SMB_SERVER/SHARE) -- this used to
#     wrongly share NAS_MOUNT with the other two datasets, silently pointing
#     the "Annotated" ingest picker at the wrong NAS/share entirely.
NAS_MOUNT = Path(os.environ.get("GEOINT_MOSAIC_MOUNT", ""))
ANNOTATIONS_MOUNT = Path(os.environ.get("GEOINT_ANNOTATIONS_MOUNT", ""))
# Where the real annotation pairs live under the Nets share (see .env's
# GEOINT_ANNOTATIONS_UNC_PREFIX comment) -- e.g. "Medium_Satellite_Image/
# Common_Team". GEOINT_ANNOTATIONS_INGEST_SUBDIR (default "annotations_unzipped",
# matching the already-unzipped layout scanner.py's `_resolve_root` looks for)
# lets a deployment point at the raw `.zip` layout ("annotations") instead by
# overriding it -- both env vars, so a different deployment's folder layout
# never has to touch code.
_ANNOTATIONS_UNC_PREFIX = os.environ.get("GEOINT_ANNOTATIONS_UNC_PREFIX", "").strip("/")
# `or` (not just a dict.get default) because docker-compose's
# `${VAR:-default}` substitution, when GEOINT_ANNOTATIONS_INGEST_SUBDIR is
# unset on the host, still sets the container's env var to an empty string
# rather than leaving it absent -- os.environ.get's own default only fires on
# a truly missing key, so an empty string would otherwise silently defeat it.
_ANNOTATIONS_INGEST_SUBDIR = (
    os.environ.get("GEOINT_ANNOTATIONS_INGEST_SUBDIR", "").strip("/") or "annotations_unzipped"
)
ANNOTATIONS_DEFAULT_ROOT = "/".join(p for p in (_ANNOTATIONS_UNC_PREFIX, _ANNOTATIONS_INGEST_SUBDIR) if p)

Dataset = Literal["mosaics", "annotations"]

# Every dataset's target file, the ingest.py function that scans it, which
# NAS mount it reads from, and (for `annotations` only) a fixed default root
# the UI locks the folder picker to instead of letting the user navigate --
# see scanner.py's module docstring for the exact subfolder each
# expects underneath its mount.
_DATASET_CONFIG: dict[str, dict[str, Any]] = {
    "mosaics": {
        "db_file": MASTER_DB_FILE,
        "ingest_fn": "ingest_mosaics",
        "mount": NAS_MOUNT,
        "default_root": "",
        "fixed_root": False,
    },
    "annotations": {
        "db_file": MASTER_DB_FILE,
        "ingest_fn": "ingest_annotations",
        "mount": ANNOTATIONS_MOUNT,
        "default_root": ANNOTATIONS_DEFAULT_ROOT,
        "fixed_root": True,
    },
}

def _load_ingest_module():
    """Import the in-package scanner so availability is reported gracefully."""
    from geoint.platform.mosaic_catalog import ingestion_module
    return ingestion_module()


def _safe_resolve(rel_path: str, mount: Path) -> Path:
    """Resolve a NAS-relative path, confined to `mount` -- rejects any
    attempt (via `..` or an absolute path) to browse outside it."""
    candidate = (mount / rel_path.lstrip("/")).resolve()
    try:
        candidate.relative_to(mount.resolve())
    except ValueError:
        raise HTTPException(status_code=400, detail="Path escapes the Data Store root.") from None
    return candidate


@dataclass
class _Job:
    id: str
    dataset: str
    status: str = "running"  # running | succeeded | failed
    messages: list[str] = field(default_factory=list)
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def log(self, message: str) -> None:
        with self._lock:
            self.messages.append(message)
            # Bounded so a huge ingestion run (tens of thousands of lines,
            # e.g. mosaics) can't grow a job's memory footprint unbounded --
            # the dialog only ever needs the recent tail plus the final
            # summary in `result`, not a full transcript.
            if len(self.messages) > 200:
                self.messages = self.messages[-200:]

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "id": self.id,
                "dataset": self.dataset,
                "status": self.status,
                "messages": list(self.messages),
                "result": self.result,
                "error": self.error,
            }


_jobs: dict[str, _Job] = {}
_jobs_lock = threading.Lock()


class IngestRunRequest(BaseModel):
    dataset: Dataset
    nas_root: str
    dry_run: bool = False


