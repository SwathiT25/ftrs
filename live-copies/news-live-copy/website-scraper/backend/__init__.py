# Backend package initializer
import os as _os

# The crawler container has a read-only root filesystem, so webdriver-manager's ~/.wdm cache (and the Selenium fallback
# that needs it) failed with "Read-only file system". Point HOME at the writable logs mount when ~ cannot be written.
try:
    _home = _os.path.expanduser("~")
    if not _os.access(_home, _os.W_OK):
        _alt = _os.environ.get("KS_WRITABLE_HOME") or _os.path.join(_os.path.dirname(_os.path.dirname(__file__)), "logs", ".home")
        _os.makedirs(_alt, exist_ok=True)
        _os.environ["HOME"] = _alt
except Exception:
    pass

