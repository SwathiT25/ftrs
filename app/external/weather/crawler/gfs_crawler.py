import datetime as dt
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import requests

from crawler.download_manager import download_manager
from crawler.retry_handler import retry_call
from server.logging_config import setup_logging

logger = setup_logging("gfs_crawler")


class GFSIngestor:
    BASE_URL = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"

    TARGET_RECORDS = (
        ":TMP:2 m above ground:",
        ":RH:2 m above ground:",
        ":UGRD:10 m above ground:",
        ":VGRD:10 m above ground:",
        ":GUST:surface:",
        ":PRMSL:mean sea level:",
        ":APCP:surface:",
        ":SNOD:surface:",
        ":TCDC:entire atmosphere:",
    )

    def __init__(self, raw_dir: Path, max_workers: int = 6):
        self.raw_dir = Path(raw_dir)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.max_workers = max_workers

    def find_latest_cycle(self) -> tuple[str, str]:
        """Finds the latest published NOAA GFS synoptic cycle (00, 06, 12, 18 UTC)."""
        now_utc = dt.datetime.now(dt.timezone.utc)
        for hours_back in range(0, 24, 6):
            candidate = now_utc - dt.timedelta(hours=hours_back)
            date_str = candidate.strftime("%Y%m%d")
            cycle = f"{(candidate.hour // 6) * 6:02d}"
            idx_url = f"{self.BASE_URL}/gfs.{date_str}/{cycle}/atmos/gfs.t{cycle}z.pgrb2.0p25.f001.idx"
            try:
                resp = requests.head(idx_url, timeout=10)
                if resp.status_code == 200:
                    return date_str, cycle
            except requests.RequestException:
                continue

        # Offline / cached fallback
        local_runs = sorted(
            [d.name for d in self.raw_dir.iterdir() if d.is_dir() and "_" in d.name],
            reverse=True,
        )
        if local_runs:
            d_str, c_str = local_runs[0].split("_")
            return d_str, c_str

        raise RuntimeError("Could not locate an available NOAA GFS cycle on AWS S3 or local cache.")

    def _download_hour(self, date_str: str, cycle: str, fhour: int) -> tuple[int, Path]:
        run_dir = self.raw_dir / f"{date_str}_{cycle}"
        run_dir.mkdir(parents=True, exist_ok=True)
        out_path = run_dir / f"gfs_f{fhour:03d}.grib2"

        if out_path.exists() and out_path.stat().st_size > 100_000:
            download_manager.mark_hour(fhour, "completed")
            return fhour, out_path

        download_manager.mark_hour(fhour, "downloading")
        prefix = f"{self.BASE_URL}/gfs.{date_str}/{cycle}/atmos/gfs.t{cycle}z.pgrb2.0p25.f{fhour:03d}"

        try:
            idx_resp = retry_call(
                lambda: requests.get(f"{prefix}.idx", timeout=20),
                retries=3,
                on_retry=lambda _a, _e: download_manager.record_retry(),
            )
            idx_resp.raise_for_status()
            idx_lines = idx_resp.text.strip().splitlines()

            ranges = []
            for i, line in enumerate(idx_lines):
                if fhour == 0 and ":APCP:surface:" in line:
                    continue
                if any(sig in line for sig in self.TARGET_RECORDS):
                    start = int(line.split(":")[1])
                    end = int(idx_lines[i + 1].split(":")[1]) - 1 if i + 1 < len(idx_lines) else ""
                    ranges.append((start, end))

            tmp_path = out_path.with_suffix(".tmp")
            total_bytes = 0
            with open(tmp_path, "wb") as f:
                for start, end in ranges:
                    def _fetch_range(s=start, e=end):
                        resp = requests.get(prefix, headers={"Range": f"bytes={s}-{e}"}, timeout=30)
                        resp.raise_for_status()
                        return resp

                    r = retry_call(_fetch_range, retries=3, on_retry=lambda _a, _e: download_manager.record_retry())
                    f.write(r.content)
                    total_bytes += len(r.content)

            tmp_path.replace(out_path)
            download_manager.mark_hour(fhour, "completed", num_bytes=total_bytes)
            return fhour, out_path
        except Exception as exc:
            download_manager.mark_hour(fhour, "failed", error=str(exc))
            logger.error("Failed downloading %s %sZ f%03d: %s", date_str, cycle, fhour, exc)
            raise

    def download_window(self, date_str: str, cycle: str, hours: int) -> dict[int, Path]:
        """Downloads forecast hours 0..hours in parallel."""
        files: dict[int, Path] = {}
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futures = {
                pool.submit(self._download_hour, date_str, cycle, h): h
                for h in range(0, hours + 1)
            }
            for fut in as_completed(futures):
                fhour, path = fut.result()
                files[fhour] = path
        return dict(sorted(files.items()))
