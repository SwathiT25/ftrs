"""Fast health and credit balance probe for the Official X API.

Returns exit code:
  0: Official API is healthy and has spendable credits (> $0.00).
  1: Official API is reachable but credits are depleted ($0.00).
  2: Official API is unreachable, unauthorized, or encountered an error.

Outputs a single JSON line to stdout.
"""

import json
import sys
from pathlib import Path

# Ensure src package can be imported when run directly
SRC_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SRC_DIR.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from datetime import datetime, timezone
from src.config import load_settings
from src.credits import read_credit_balance
from src.storage.sql_store import SQLiteStore
from src.x_client import XClient


def check_official_api() -> tuple[int, dict]:
    try:
        settings = load_settings()
        client = XClient(settings.bearer_token)
        bal = read_credit_balance(client, "probe")
        if bal is None:
            return 2, {
                "status": "error",
                "healthy": False,
                "balance": 0.0,
                "message": "Could not read credit balance (check proxy / bearer token / network)",
            }

        # Check total account balance
        if bal.total <= 0.0:
            return 1, {
                "status": "depleted",
                "healthy": False,
                "balance": bal.total,
                "prepaid": bal.prepaid,
                "free": bal.free,
                "message": f"Credits depleted (${bal.total:.3f})",
            }

        # Check daily spending allowance limit
        spent_today = 0.0
        daily_limit = float(settings.max_daily_cost_usd or 0.0)
        if daily_limit > 0 and settings.sqlite_path:
            sqlite_path = Path(settings.sqlite_path)
            if not sqlite_path.is_absolute():
                sqlite_path = PROJECT_DIR / sqlite_path
            if sqlite_path.exists():
                try:
                    store = SQLiteStore(sqlite_path)
                    store.open()
                    day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
                    spent_today = store.credits_spent_since(day_start)
                    store.close()
                except Exception as err:
                    pass

        if daily_limit > 0 and spent_today >= daily_limit:
            return 1, {
                "status": "daily_limit_reached",
                "healthy": False,
                "balance": bal.total,
                "prepaid": bal.prepaid,
                "free": bal.free,
                "spent_today": spent_today,
                "daily_limit": daily_limit,
                "message": f"Daily credit allowance reached (${spent_today:.2f} of ${daily_limit:.2f} used today)",
            }

        allowance_left = daily_limit - spent_today if daily_limit > 0 else bal.total
        return 0, {
            "status": "ok",
            "healthy": True,
            "balance": bal.total,
            "prepaid": bal.prepaid,
            "free": bal.free,
            "spent_today": spent_today,
            "daily_limit": daily_limit,
            "allowance_left": max(allowance_left, 0.0),
            "message": f"Credit balance is positive (${bal.total:.3f}, ${max(allowance_left, 0.0):.2f} left today)",
        }
    except Exception as exc:
        return 2, {
            "status": "error",
            "healthy": False,
            "balance": 0.0,
            "message": f"API error: {type(exc).__name__}: {exc}",
        }


def main() -> int:
    code, res = check_official_api()
    print(json.dumps(res, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
