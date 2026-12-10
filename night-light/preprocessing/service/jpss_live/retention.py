"""NAS 20-Day Retention & Storage Lifecycle Policy Engine.

Automatically tracks the age of raw and processed night-light satellite datasets stored in NAS.
When a particular observation date reaches or exceeds 20 days:
  - An interactive alert is flagged for the user.
  - User can choose "Yes" (delete from NAS to reclaim storage) or "No" (keep in NAS safely).
  - Every decision is recorded in the retention ledger and audit trail.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("jpss_live.retention")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("DATA_DIR", "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data"))

DATE_REGEX = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
FILENAME_DATE_REGEX = re.compile(r"(\d{4})[-_](\d{2})[-_](\d{2})")


class NASRetentionManager:
    def __init__(
        self,
        nas_root: Path | None = None,
        threshold_days: int = 90,
        ledger_path: Path | None = None,
    ):
        self.nas_root = nas_root or DATA_DIR
        self.threshold_days = threshold_days
        self.ledger_path = ledger_path or (PROJECT_ROOT / "data" / "nas_retention_ledger.json")
        self.audit_path = PROJECT_ROOT / "data" / "nas_cleanup_audit.log"
        self._ensure_paths()

    def _ensure_paths(self) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.ledger_path.is_file():
            self._save_ledger({
                "threshold_days": self.threshold_days,
                "last_scanned_at": None,
                "freed_storage_bytes": 0,
                "records": {},
            })

    def _load_ledger(self) -> dict[str, Any]:
        try:
            if self.ledger_path.is_file():
                return json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except Exception as e:
            LOGGER.warning("Could not read retention ledger: %s", e)
        return {
            "threshold_days": self.threshold_days,
            "last_scanned_at": None,
            "freed_storage_bytes": 0,
            "records": {},
        }

    def _save_ledger(self, data: dict[str, Any]) -> None:
        try:
            self.ledger_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as e:
            LOGGER.error("Failed to write retention ledger: %s", e)

    def _log_audit(self, message: str) -> None:
        try:
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with open(self.audit_path, "a", encoding="utf-8") as f:
                f.write(f"[{timestamp}] {message}\n")
        except Exception as e:
            LOGGER.warning("Failed to append to audit log: %s", e)

    def find_date_resources(self, date_str: str) -> dict[str, Any]:
        """Collect NAS raw paths, NAS processed paths, and file counts/sizes for a date."""
        raw_dirs: list[str] = []
        raw_files_count = 0
        raw_size = 0

        # 1. NAS Raw directories: raw/{product}/{sat}/{date_str}
        raw_base = self.nas_root / "raw"
        if raw_base.is_dir():
            for prod in ["dnb", "geo", "cloud", "fire", "img", "img_geo", "mod", "mod_geo"]:
                for sat in ["NOAA20", "NOAA21"]:
                    target_dir = raw_base / prod / sat / date_str
                    if target_dir.is_dir():
                        raw_dirs.append(str(target_dir))
                        try:
                            with os.scandir(target_dir) as it:
                                for entry in it:
                                    if entry.is_file():
                                        raw_files_count += 1
                                        try:
                                            raw_size += entry.stat().st_size
                                        except Exception:
                                            pass
                        except Exception:
                            pass

        # 2. NAS Processed files
        proc_files: list[str] = []
        proc_size = 0

        nas_proc_base = self.nas_root / "years" / "NOAA21" / "outputs" / "data" / "processed"
        if nas_proc_base.is_dir():
            try:
                with os.scandir(nas_proc_base) as it:
                    for entry in it:
                        if entry.is_file() and date_str in entry.name:
                            proc_files.append(str(entry.path))
                            try:
                                proc_size += entry.stat().st_size
                            except Exception:
                                pass
            except Exception:
                pass

        nas_preproc = self.nas_root / "preprocessed"
        if nas_preproc.is_dir():
            for prod in ["dnb", "geo", "cloud", "fire"]:
                p_dir = nas_preproc / prod
                if p_dir.is_dir():
                    try:
                        with os.scandir(p_dir) as it:
                            for entry in it:
                                if entry.is_file() and date_str in entry.name:
                                    proc_files.append(str(entry.path))
                                    try:
                                        proc_size += entry.stat().st_size
                                    except Exception:
                                        pass
                    except Exception:
                        pass

        # 3. Local nightly GeoTIFF outputs
        date_clean = date_str.replace("-", "")
        parts = date_str.split("-")
        if len(parts) == 3:
            local_nightly = PROJECT_ROOT / "outputs" / "nightly" / parts[0] / parts[1]
            if local_nightly.is_dir():
                try:
                    with os.scandir(local_nightly) as it:
                        for entry in it:
                            if entry.is_file() and date_clean in entry.name:
                                proc_files.append(str(entry.path))
                                try:
                                    proc_size += entry.stat().st_size
                                except Exception:
                                    pass
                except Exception:
                    pass

        return {
            "date": date_str,
            "raw_dirs": raw_dirs,
            "raw_files_count": raw_files_count,
            "raw_size_bytes": raw_size,
            "raw_size_mb": round(raw_size / (1024 * 1024), 2),
            "processed_files": proc_files,
            "processed_files_count": len(proc_files),
            "processed_size_bytes": proc_size,
            "processed_size_mb": round(proc_size / (1024 * 1024), 2),
            "total_size_mb": round((raw_size + proc_size) / (1024 * 1024), 2),
        }

    def scan_dates(self, force_refresh_sizes: bool = False) -> dict[str, Any]:
        """Fast scan of all distinct observation dates present in NAS and calculation of ages."""
        today = date.today()
        dates_set: set[str] = set()

        # Fast scan NAS raw directories: raw/{product}/{sat}/{date}
        raw_base = self.nas_root / "raw"
        if raw_base.is_dir():
            for prod in ["dnb", "geo", "cloud", "fire", "img", "mod"]:
                p_dir = raw_base / prod
                if p_dir.is_dir():
                    for sat in ["NOAA20", "NOAA21"]:
                        s_dir = p_dir / sat
                        if s_dir.is_dir():
                            try:
                                with os.scandir(s_dir) as it:
                                    for entry in it:
                                        if entry.is_dir() and DATE_REGEX.fullmatch(entry.name):
                                            dates_set.add(entry.name)
                            except Exception:
                                pass

        # Fast scan NAS processed directory
        proc_base = self.nas_root / "years" / "NOAA21" / "outputs" / "data" / "processed"
        if proc_base.is_dir():
            try:
                with os.scandir(proc_base) as it:
                    for entry in it:
                        if entry.is_file() and entry.name.endswith(".nc"):
                            m = FILENAME_DATE_REGEX.search(entry.name)
                            if m:
                                dates_set.add(f"{m.group(1)}-{m.group(2)}-{m.group(3)}")
            except Exception:
                pass

        # Fast scan local nightly
        local_nightly = PROJECT_ROOT / "outputs" / "nightly"
        if local_nightly.is_dir():
            for y_dir in local_nightly.iterdir():
                if y_dir.is_dir():
                    for m_dir in y_dir.iterdir():
                        if m_dir.is_dir():
                            try:
                                with os.scandir(m_dir) as it:
                                    for entry in it:
                                        if entry.is_file() and entry.name.endswith(".tif"):
                                            m = re.search(r"(\d{4})(\d{2})(\d{2})", entry.name)
                                            if m:
                                                dates_set.add(f"{m.group(1)}-{m.group(2)}-{m.group(3)}")
                            except Exception:
                                pass

        ledger = self._load_ledger()
        records = ledger.setdefault("records", {})
        now_str = datetime.now().isoformat()

        for date_str in sorted(dates_set):
            try:
                dt = datetime.strptime(date_str, "%Y-%m-%d").date()
                age_days = (today - dt).days
            except Exception:
                continue

            exceeds_threshold = age_days >= self.threshold_days
            existing = records.get(date_str, {})
            current_status = existing.get("status")

            # If user already explicitly decided to keep or delete, keep that record
            if current_status in ("deleted", "kept"):
                records[date_str]["age_days"] = age_days
                continue

            # Need resource metrics if not yet cached or if forced
            if force_refresh_sizes or "raw_size_mb" not in existing or not existing.get("raw_dirs"):
                res = self.find_date_resources(date_str)
                raw_dirs = res["raw_dirs"]
                raw_files_count = res["raw_files_count"]
                raw_size_mb = res["raw_size_mb"]
                processed_files_count = res["processed_files_count"]
                processed_size_mb = res["processed_size_mb"]
                total_size_mb = res["total_size_mb"]
            else:
                raw_dirs = existing.get("raw_dirs", [])
                raw_files_count = existing.get("raw_files_count", 0)
                raw_size_mb = existing.get("raw_size_mb", 0.0)
                processed_files_count = existing.get("processed_files_count", 0)
                processed_size_mb = existing.get("processed_size_mb", 0.0)
                total_size_mb = existing.get("total_size_mb", 0.0)

            if exceeds_threshold:
                status = "pending_alert"
                alert_time = existing.get("alert_triggered_at") or now_str
            else:
                status = "active"
                alert_time = None

            records[date_str] = {
                "date": date_str,
                "age_days": age_days,
                "exceeds_90_days": exceeds_threshold,
                "exceeds_20_days": exceeds_threshold,
                "exceeds_threshold": exceeds_threshold,
                "status": status,
                "decision": existing.get("decision", None),
                "decision_time": existing.get("decision_time", None),
                "alert_triggered_at": alert_time,
                "raw_dirs": raw_dirs,
                "raw_files_count": raw_files_count,
                "raw_size_mb": raw_size_mb,
                "processed_files_count": processed_files_count,
                "processed_size_mb": processed_size_mb,
                "total_size_mb": total_size_mb,
            }

        ledger["last_scanned_at"] = now_str
        ledger["threshold_days"] = self.threshold_days
        self._save_ledger(ledger)

        return self.get_summary()

    def get_summary(self) -> dict[str, Any]:
        """Return full summary of retention state and pending alerts."""
        ledger = self._load_ledger()
        records = ledger.get("records", {})

        pending_alerts = []
        active_dates = []
        kept_dates = []
        deleted_dates = []

        total_pending_mb = 0.0

        for d_str, rec in records.items():
            st = rec.get("status")
            if st == "pending_alert":
                pending_alerts.append(rec)
                total_pending_mb += float(rec.get("total_size_mb", 0.0))
            elif st == "kept":
                kept_dates.append(rec)
            elif st == "deleted":
                deleted_dates.append(rec)
            else:
                active_dates.append(rec)

        # Sort pending alerts by age descending (oldest first)
        pending_alerts.sort(key=lambda x: x.get("age_days", 0), reverse=True)

        return {
            "threshold_days": self.threshold_days,
            "last_scanned_at": ledger.get("last_scanned_at"),
            "nas_storage_root": str(self.nas_root),
            "pending_count": len(pending_alerts),
            "pending_storage_mb": round(total_pending_mb, 2),
            "kept_count": len(kept_dates),
            "deleted_count": len(deleted_dates),
            "active_count": len(active_dates),
            "total_freed_mb": round(float(ledger.get("freed_storage_bytes", 0)) / (1024 * 1024), 2),
            "pending_alerts": pending_alerts,
            "all_records": records,
        }

    def decide(self, date_str: str, action: str) -> dict[str, Any]:
        """Apply user decision: 'delete' (Yes, delete from NAS) or 'keep' (No, keep in NAS)."""
        if not DATE_REGEX.fullmatch(date_str):
            raise ValueError(f"Invalid date format: {date_str}, expected YYYY-MM-DD")

        action = action.strip().lower()
        if action not in ("delete", "keep"):
            raise ValueError(f"Invalid action '{action}'. Must be 'delete' (Yes) or 'keep' (No).")

        ledger = self._load_ledger()
        records = ledger.setdefault("records", {})
        now_str = datetime.now().isoformat()

        if action == "delete":
            # 1. Collect all resources for this date
            res = self.find_date_resources(date_str)
            bytes_freed = res["raw_size_bytes"] + res["processed_size_bytes"]

            # Remove raw directories on NAS
            deleted_raw_count = 0
            for d in res["raw_dirs"]:
                p = Path(d)
                if p.is_dir():
                    try:
                        shutil.rmtree(p)
                        deleted_raw_count += 1
                    except Exception as e:
                        LOGGER.warning("Failed to delete raw dir %s: %s", d, e)

            # Remove processed files on NAS
            deleted_proc_count = 0
            for f_path in res["processed_files"]:
                p = Path(f_path)
                if p.is_file():
                    try:
                        p.unlink()
                        deleted_proc_count += 1
                    except Exception as e:
                        LOGGER.warning("Failed to delete processed file %s: %s", f_path, e)

            freed_mb = round(bytes_freed / (1024 * 1024), 2)
            ledger["freed_storage_bytes"] = int(ledger.get("freed_storage_bytes", 0)) + bytes_freed

            records[date_str] = {
                "date": date_str,
                "status": "deleted",
                "decision": "yes_delete",
                "decision_time": now_str,
                "freed_mb": freed_mb,
                "deleted_raw_dirs": deleted_raw_count,
                "deleted_proc_files": deleted_proc_count,
            }

            self._log_audit(
                f"ACTION: USER CONFIRMED DELETE | Date: {date_str} | Freed: {freed_mb} MB | "
                f"Deleted {deleted_raw_count} raw dirs and {deleted_proc_count} processed files from NAS."
            )
            self._save_ledger(ledger)

            return {
                "success": True,
                "action": "delete",
                "date": date_str,
                "message": f"Successfully deleted data for {date_str} from NAS. Freed {freed_mb} MB.",
                "freed_mb": freed_mb,
                "summary": self.get_summary(),
            }

        else:  # action == "keep"
            existing = records.get(date_str, {})
            records[date_str] = {
                **existing,
                "date": date_str,
                "status": "kept",
                "decision": "no_keep",
                "decision_time": now_str,
            }

            self._log_audit(
                f"ACTION: USER CONFIRMED KEEP | Date: {date_str} | Preserved in NAS safely. Alert resolved."
            )
            self._save_ledger(ledger)

            return {
                "success": True,
                "action": "keep",
                "date": date_str,
                "message": f"Data for {date_str} marked as PRESERVED. It will be kept safely in NAS.",
                "summary": self.get_summary(),
            }

    def bulk_decide(self, action: str) -> dict[str, Any]:
        """Apply 'delete_all' or 'keep_all' across all pending alerts."""
        action = action.strip().lower()
        ledger = self._load_ledger()
        records = ledger.get("records", {})
        pending = [d for d, r in records.items() if r.get("status") == "pending_alert"]

        results = []
        if action in ("delete_all", "delete"):
            for d in pending:
                results.append(self.decide(d, "delete"))
            return {
                "success": True,
                "action": "delete_all",
                "count": len(results),
                "summary": self.get_summary(),
            }
        elif action in ("keep_all", "keep"):
            for d in pending:
                results.append(self.decide(d, "keep"))
            return {
                "success": True,
                "action": "keep_all",
                "count": len(results),
                "summary": self.get_summary(),
            }
        else:
            raise ValueError(f"Unknown bulk action '{action}'. Must be 'delete_all' or 'keep_all'.")


# Global singleton instance
nas_retention_manager = NASRetentionManager()
