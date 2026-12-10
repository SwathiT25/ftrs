"""In-memory run counters for run.py (no database needed while the VPN is on).

BaiduImageClient and Translator call these methods exactly as they used to call
the DB pipeline logger. run.py writes the totals into the output JSON, and
push_to_db.py turns them into the `baidu_image_pipeline_run` row later.
"""
import threading
import uuid


class RunStats:
    def __init__(self):
        self.run_id = str(uuid.uuid4())
        self._lock = threading.Lock()
        self.api_requests = 0
        self.translation_failures = 0
        self.warning_count = 0
        self.warning_summary = {}
        self.error_count = 0
        self.error_summary = {}

    def increment_api_requests(self, n=1):
        with self._lock:
            self.api_requests += n

    def increment_translation_failures(self, n=1):
        with self._lock:
            self.translation_failures += n

    def warning(self, message):
        with self._lock:
            self.warning_count += 1
            self.warning_summary[message] = self.warning_summary.get(message, 0) + 1

    def error(self, message):
        with self._lock:
            self.error_count += 1
            self.error_summary[message] = self.error_summary.get(message, 0) + 1
