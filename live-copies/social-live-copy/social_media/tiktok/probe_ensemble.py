"""
Probe EnsembleData TikTok API health and remaining quota.
Exit code 0: Available (HTTP 200 / Operational)
Exit code 1: Quota exhausted (HTTP 495), Rate limit (429), or error
"""
import os
import sys
from pathlib import Path
from dotenv import load_dotenv

_HERE = Path(__file__).resolve().parent
load_dotenv(_HERE.parent / ".env")
load_dotenv(_HERE / ".env")
load_dotenv()

from ensembledata.api import EDClient

def probe_ensemble_tiktok(timeout: int = 10) -> dict:
    token = os.environ.get("ENSEMBLEDATA_TOKEN", "").strip()
    if not token:
        return {"status": "NO_TOKEN", "code": 1, "message": "ENSEMBLEDATA_TOKEN not found"}

    try:
        client = EDClient(token)
        # Quick search query for health check
        res = client.tiktok.keyword_search(keyword="isro", period=1)
        if res and hasattr(res, "data"):
            return {
                "status": "AVAILABLE",
                "code": 0,
                "message": "EnsembleData TikTok API is operational."
            }
        else:
            return {
                "status": "UNEXPECTED_RESPONSE",
                "code": 1,
                "message": f"Unexpected response format: {type(res)}"
            }
    except Exception as exc:
        err_msg = str(exc)
        if "495" in err_msg or "allowance" in err_msg.lower():
            return {
                "status": "QUOTA_EXHAUSTED",
                "code": 1,
                "message": f"EnsembleData daily allowance exhausted (HTTP 495): {err_msg}"
            }
        elif "429" in err_msg or "rate limit" in err_msg.lower():
            return {
                "status": "RATE_LIMITED",
                "code": 1,
                "message": f"EnsembleData rate limit exceeded (HTTP 429): {err_msg}"
            }
        else:
            return {
                "status": "ERROR",
                "code": 1,
                "message": f"EnsembleData TikTok error: {err_msg}"
            }

if __name__ == "__main__":
    result = probe_ensemble_tiktok()
    print(f"Status: {result['status']} | Message: {result['message']}")
    sys.exit(result["code"])
