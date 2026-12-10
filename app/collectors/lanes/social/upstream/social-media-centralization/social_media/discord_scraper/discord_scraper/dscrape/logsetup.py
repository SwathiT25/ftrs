import logging, sys
from datetime import datetime
from pathlib import Path

class MonthlyFileHandler(logging.Handler):
    """Writes to logs/YYYY-MM.log and switches file automatically when the month changes."""
    def __init__(self, directory):
        super().__init__()
        self.dir = Path(directory); self.dir.mkdir(parents=True, exist_ok=True)
        self.cur = None; self.fh = None

    def emit(self, record):
        try:
            month = datetime.now().strftime("%Y-%m")
            if month != self.cur:
                if self.fh: self.fh.close()
                self.fh = open(self.dir / f"{month}.log", "a", encoding="utf-8")
                self.cur = month
            self.fh.write(self.format(record) + "\n"); self.fh.flush()
        except Exception:
            self.handleError(record)

def setup_logging(log_dir, debug=False):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    for h in (MonthlyFileHandler(log_dir), logging.StreamHandler(sys.stdout)):
        h.setFormatter(fmt); root.addHandler(h)
