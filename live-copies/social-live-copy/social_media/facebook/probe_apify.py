"""Apify quota and account health probe for Facebook.

Queries Apify user limits endpoint (https://api.apify.com/v2/users/me/limits)
to check whether the monthly usage exceeds the account limit.

Exit code 0: Apify has remaining quota / is healthy.
Exit code 1: Quota depleted / limit reached / rate-limited / error.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
import urllib.error
from pathlib import Path

FACEBOOK_DIR = Path(__file__).resolve().parent
CONFIG_PATH = FACEBOOK_DIR / "config" / "config.json"


def check_apify_quota() -> tuple[bool, str]:
    token = os.getenv("APIFY_TOKEN")
    if not token and CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                token = cfg.get("APIFY", {}).get("TOKEN")
        except Exception as e:
            return False, f"Failed to read Apify config: {e}"

    if not token:
        return False, "No Apify token found in environment or config.json"

    url = f"https://api.apify.com/v2/users/me/limits?token={token}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200:
                return False, f"Apify limits API returned HTTP {resp.status}"
            raw = json.loads(resp.read().decode("utf-8"))
            data = raw.get("data", {})
            current = data.get("current", {})
            limits = data.get("limits", {})

            monthly_usage = current.get("monthlyUsageUsd", data.get("monthlyUsageUsd", 0.0))
            max_monthly = limits.get("maxMonthlyUsageUsd", data.get("maxMonthlyUsageUsd", 0.0))

            if max_monthly and monthly_usage >= max_monthly:
                return False, f"Monthly quota exhausted (${monthly_usage:.2f} / ${max_monthly:.2f})"
            return True, f"Quota available (${monthly_usage:.2f} / ${max_monthly:.2f})"

    except urllib.error.HTTPError as e:
        if e.code == 429:
            return False, "Apify rate limit exceeded (HTTP 429)"
        if e.code == 401 or e.code == 403:
            return False, f"Apify auth failed (HTTP {e.code})"
        return False, f"Apify limits check HTTP error: {e}"
    except Exception as e:
        return False, f"Apify limits check error: {e}"


def main() -> int:
    healthy, msg = check_apify_quota()
    print(f"APIFY_HEALTH={healthy} | {msg}")
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
