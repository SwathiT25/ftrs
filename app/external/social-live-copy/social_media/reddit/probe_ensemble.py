"""
Probe EnsembleData Reddit API health and remaining quota.
Exit code 0: Available (HTTP 200)
Exit code 1: Quota exhausted (HTTP 495), Rate limit (429), or error
"""
import os
import sys
import requests
from pathlib import Path
from dotenv import load_dotenv

_HERE = Path(__file__).resolve().parent
load_dotenv(_HERE.parent / ".env")
load_dotenv(_HERE / ".env")
load_dotenv()

API_URL = "https://ensembledata.com/apis/reddit/keyword/search"

def probe_ensemble_reddit(timeout=10) -> dict:
    token = os.environ.get("ENSEMBLEDATA_TOKEN", "").strip()
    if not token:
        return {"status": "NO_TOKEN", "code": 1, "message": "ENSEMBLEDATA_TOKEN not found"}

    params = {
        "name": "isro",
        "token": token,
        "sort": "relevance",
        "period": "day",
        "cursor": ""
    }

    try:
        resp = requests.get(API_URL, params=params, timeout=timeout)
        if resp.status_code == 200:
            return {
                "status": "AVAILABLE",
                "code": 0,
                "status_code": 200,
                "message": "EnsembleData Reddit API is operational."
            }
        elif resp.status_code == 495:
            return {
                "status": "QUOTA_EXHAUSTED",
                "code": 1,
                "status_code": 495,
                "message": "EnsembleData daily allowance exhausted (HTTP 495)."
            }
        elif resp.status_code == 429:
            return {
                "status": "RATE_LIMITED",
                "code": 1,
                "status_code": 429,
                "message": "EnsembleData rate limit exceeded (HTTP 429)."
            }
        else:
            return {
                "status": f"HTTP_{resp.status_code}",
                "code": 1,
                "status_code": resp.status_code,
                "message": f"EnsembleData returned HTTP {resp.status_code}: {resp.text[:100]}"
            }
    except Exception as exc:
        return {
            "status": "ERROR",
            "code": 1,
            "status_code": None,
            "message": f"Probe error: {exc}"
        }

if __name__ == "__main__":
    result = probe_ensemble_reddit()
    print(f"Status: {result['status']} | Message: {result['message']}")
    sys.exit(result["code"])
