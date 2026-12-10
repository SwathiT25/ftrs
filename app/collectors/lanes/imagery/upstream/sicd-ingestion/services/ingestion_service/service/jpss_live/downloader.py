"""Runtime JPSS granule downloader based on the working Night-Light downloader.

CMR supplies the LAADS data links. The Earthdata token is used only in the
file request and is never written to a URL, manifest, log, or report.
"""

from __future__ import annotations

import csv
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests

from .cmr import normalise_laads_download_url


ProgressCallback = Callable[[str], None]
CancelCallback = Callable[[], bool]


class DownloadCancelled(Exception):
    """Raised when the UI requests cancellation."""


def _emit(progress: ProgressCallback | None, message: str) -> None:
    if progress:
        progress(message)


def _check_cancelled(cancelled: CancelCallback | None) -> None:
    if cancelled and cancelled():
        raise DownloadCancelled("Download cancelled by user")


def _safe_filename(filename: str) -> str:
    clean = Path(filename).name
    if not clean or clean in {".", ".."} or clean != filename:
        raise ValueError("NASA returned an unsafe filename")
    return clean


def _parse_unc_path(unc_path: str) -> tuple[str, str, str]:
    match = re.fullmatch(r"\\\\([^\\]+)\\([^\\]+)(?:\\(.*))?", unc_path.strip())
    if not match:
        raise ValueError(r"NAS path must be a UNC path such as \\10.10.180.51\Nets\folder")
    server, share, root = match.groups()
    return server, share, (root or "").replace("\\", "/").strip("/")


def _smb_quote(value: str) -> str:
    return '"' + value.replace("\\", "/").replace('"', '\\"') + '"'


def _download_to_path(
    file_url: str,
    token: str,
    destination: Path,
    requires_token: bool,
    cancelled: CancelCallback | None,
    retries: int,
    backoff_s: float,
    progress: ProgressCallback | None,
) -> tuple[int, str]:
    """Download one file with Bearer auth, retries, and a SHA-256 checksum."""
    if requires_token and not token.strip():
        raise ValueError("NASA Earthdata token is required for download")
    headers = {"Authorization": f"Bearer {token}"} if requires_token else {}
    last_error: Exception | None = None
    for attempt in range(1, max(1, retries) + 1):
        _check_cancelled(cancelled)
        try:
            with requests.get(
                file_url,
                headers=headers,
                stream=True,
                timeout=(30, 300),
            ) as response:
                if response.status_code in {401, 403}:
                    raise RuntimeError(f"NASA Earthdata authentication failed ({response.status_code})")
                response.raise_for_status()
                digest = hashlib.sha256()
                size = 0
                with destination.open("wb") as output:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        _check_cancelled(cancelled)
                        if chunk:
                            output.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                if size == 0:
                    raise RuntimeError("NASA returned an empty file")
                return size, digest.hexdigest()
        except DownloadCancelled:
            raise
        except RuntimeError:
            raise
        except requests.RequestException as exc:
            last_error = exc
            if attempt < max(1, retries):
                _emit(progress, f"NASA retry {attempt}/{retries} after a network failure")
                time.sleep(backoff_s * attempt)
        except OSError as exc:
            last_error = exc
            if attempt < max(1, retries):
                time.sleep(backoff_s * attempt)
    raise RuntimeError("NASA download failed after retries") from last_error


class LocalTarget:
    def __init__(self, base_dir: str | Path):
        self.base_dir = Path(base_dir).expanduser().resolve()

    def __enter__(self) -> "LocalTarget":
        self.base_dir.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def _path(self, relative_path: str) -> Path:
        candidate = (self.base_dir / relative_path).resolve()
        if candidate != self.base_dir and self.base_dir not in candidate.parents:
            raise ValueError("Download path escaped destination")
        return candidate

    def ensure_dir(self, relative_path: str) -> None:
        self._path(relative_path).mkdir(parents=True, exist_ok=True)

    def exists_valid(self, relative_path: str, minimum_size: int = 1024) -> bool:
        path = self._path(relative_path)
        return path.is_file() and path.stat().st_size > minimum_size

    def save(self, url: str, token: str, relative_path: str, requires_token: bool, cancelled: CancelCallback | None, retries: int, backoff_s: float, progress: ProgressCallback | None) -> tuple[int, str]:
        destination = self._path(relative_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".part", dir=destination.parent)
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            size, checksum = _download_to_path(url, token, temporary, requires_token, cancelled, retries, backoff_s, progress)
            os.replace(temporary, destination)
            return size, checksum
        finally:
            temporary.unlink(missing_ok=True)


class NasTarget:
    """SMB target matching the reference downloader, with runtime-only auth."""

    def __init__(self, unc_path: str, username: str, password: str, domain: str = ""):
        self.server, self.share, self.root = _parse_unc_path(unc_path)
        self.username = username.strip()
        self.password = password
        self.domain = domain.strip()
        self.service = f"//{self.server}/{self.share}"
        self._auth_file: str | None = None

    def __enter__(self) -> "NasTarget":
        if not self.username or not self.password:
            raise ValueError("NAS username and password are required")
        if shutil.which("smbclient") is None:
            raise RuntimeError("The system smbclient command is not installed")
        fd, auth_name = tempfile.mkstemp(prefix="jpss_smb_", text=True)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as auth_file:
            auth_file.write(f"username = {self.username}\npassword = {self.password}\n")
            if self.domain:
                auth_file.write(f"domain = {self.domain}\n")
        self._auth_file = auth_name
        try:
            self._run("dir", check=True)
            self._mkdirs(self.root)
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_: object) -> None:
        if self._auth_file:
            Path(self._auth_file).unlink(missing_ok=True)
            self._auth_file = None

    def _run(self, command: str, check: bool, timeout: int = 300) -> subprocess.CompletedProcess[str]:
        if not self._auth_file:
            raise RuntimeError("NAS connection is not open")
        result = subprocess.run(
            ["smbclient", self.service, "-A", self._auth_file, "-c", command],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout).strip().splitlines()
            raise RuntimeError(f"NAS operation failed: {detail[-1] if detail else 'unknown SMB error'}")
        return result

    def _remote_path(self, relative_path: str) -> str:
        return "/".join(piece.strip("/") for piece in (self.root, relative_path) if piece.strip("/"))

    def _mkdirs(self, remote_dir: str) -> None:
        current: list[str] = []
        for piece in [p for p in remote_dir.replace("\\", "/").split("/") if p]:
            current.append(piece)
            self._run(f"mkdir {_smb_quote('/'.join(current))}", check=False)

    def ensure_dir(self, relative_path: str) -> None:
        self._mkdirs(self._remote_path(relative_path))

    def exists_valid(self, relative_path: str, minimum_size: int = 1024) -> bool:
        return self._run(f"dir {_smb_quote(self._remote_path(relative_path))}", check=False).returncode == 0

    def save(self, url: str, token: str, relative_path: str, requires_token: bool, cancelled: CancelCallback | None, retries: int, backoff_s: float, progress: ProgressCallback | None) -> tuple[int, str]:
        fd, temporary_name = tempfile.mkstemp(prefix="jpss_download_", suffix=".part")
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            size, checksum = _download_to_path(url, token, temporary, requires_token, cancelled, retries, backoff_s, progress)
            self.ensure_dir(relative_path.rsplit("/", 1)[0])
            self._run(f"put {_smb_quote(str(temporary))} {_smb_quote(self._remote_path(relative_path))}", check=True, timeout=3600)
            return size, checksum
        finally:
            temporary.unlink(missing_ok=True)


def download_plan(
    rows: list[dict[str, Any]],
    token: str,
    destination: str | Path,
    manifest_path: str | Path,
    retries: int = 5,
    backoff_s: float = 5.0,
    nas_username: str = "",
    nas_password: str = "",
    nas_domain: str = "",
    progress: ProgressCallback | None = None,
    cancelled: CancelCallback | None = None,
    stop_on_failure: bool = False,
) -> dict[str, int]:
    """Download planned rows, optionally stopping so the caller can resume."""
    if any(bool(row.get("requires_token", True)) for row in rows) and not token.strip():
        raise ValueError("NASA Earthdata token is required")
    destination_text = str(destination).strip()
    target = NasTarget(destination_text, nas_username, nas_password, nas_domain) if destination_text.startswith("\\\\") else LocalTarget(destination_text)
    manifest = Path(manifest_path)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["night_id", "satellite", "family", "provider", "product", "granule_id", "start_time_utc", "size", "checksum", "local_path", "status", "error"]
    stats = {"found": len(rows), "downloaded": 0, "skipped": 0, "failed": 0}
    with manifest.open("w", encoding="utf-8", newline="") as handle, target:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for index, row in enumerate(rows, start=1):
            _check_cancelled(cancelled)
            base = {key: row.get(key, "") for key in fieldnames}
            base.update({"local_path": "", "size": "", "checksum": "", "error": ""})
            try:
                product = str(row.get("product", ""))
                download_url = normalise_laads_download_url(str(row.get("download_url", "")), product)
                filename = _safe_filename(download_url.rstrip("/").rsplit("/", 1)[-1])
                when = datetime.fromisoformat(str(row["start_time_utc"]).replace("Z", "+00:00"))
                relative_path = str(row.get("relative_path") or f"{row['satellite']}/{when.strftime('%Y-%j')}/{filename}")
                requires_token = bool(row.get("requires_token", True))
            except Exception as exc:
                stats["failed"] += 1
                base.update({"status": "failed", "error": f"invalid plan row: {exc}"})
                _emit(progress, f"FETCH NASA {index}/{len(rows)}: FAILED invalid plan row: {exc}")
                writer.writerow(base)
                handle.flush()
                if stop_on_failure:
                    _emit(progress, "DOWNLOAD PAUSED: stopping after the first failed file; the next pass will resume from it")
                    break
                continue
            base["local_path"] = f"{destination_text.rstrip('/' + chr(92))}/{relative_path}"
            _emit(progress, f"FETCH NASA {index}/{len(rows)}: {filename}")
            try:
                if target.exists_valid(relative_path):
                    stats["skipped"] += 1
                    base["status"] = "skipped"
                    _emit(progress, f"SAVE NAS: SKIP {relative_path} (already exists)")
                else:
                    size, checksum = target.save(download_url, token, relative_path, requires_token, cancelled, retries, backoff_s, progress)
                    stats["downloaded"] += 1
                    base.update({"status": "downloaded", "size": size, "checksum": checksum})
                    _emit(progress, f"SAVE NAS: saved {relative_path}")
            except DownloadCancelled:
                raise
            except Exception as exc:
                stats["failed"] += 1
                base.update({"status": "failed", "error": str(exc)})
                _emit(progress, f"SAVE NAS: FAILED {relative_path}: {exc}")
            writer.writerow(base)
            handle.flush()
            if stop_on_failure and base["status"] == "failed":
                _emit(progress, "DOWNLOAD PAUSED: stopping after the first failed file; the next pass will resume from it")
                break
    return stats
