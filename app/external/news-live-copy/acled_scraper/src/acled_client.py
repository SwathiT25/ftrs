import os
import requests
from dotenv import load_dotenv


load_dotenv()

ACLED_USERNAME = os.getenv("ACLED_USERNAME")
ACLED_PASSWORD = os.getenv("ACLED_PASSWORD")

TOKEN_URL = "https://acleddata.com/oauth/token"
API_URL = "https://acleddata.com/api/acled/read"


def get_access_token():
    if not ACLED_USERNAME or not ACLED_PASSWORD:
        raise RuntimeError("ACLED_USERNAME or ACLED_PASSWORD is missing")

    payload = {
        "username": ACLED_USERNAME,
        "password": ACLED_PASSWORD,
        "grant_type": "password",
        "client_id": "acled",
    }

    response = requests.post(
        TOKEN_URL,
        data=payload,
        timeout=30,
    )

    response.raise_for_status()

    token_data = response.json()
    access_token = token_data.get("access_token")

    if not access_token:
        raise RuntimeError("ACLED response did not contain an access token")

    return access_token


def fetch_acled_data(access_token, limit=5000):
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }

    params = {
        "limit": limit,
    }

    response = requests.get(
        API_URL,
        headers=headers,
        params=params,
        timeout=120,
    )

    response.raise_for_status()

    return response.json()

def fetch_acled_page(access_token, cursor=0, limit=5000):
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }

    params = {
        "limit": limit,
        "cursor": cursor,
    }

    response = requests.get(
        API_URL,
        headers=headers,
        params=params,
        timeout=120,
    )

    response.raise_for_status()

    result = response.json()

    return result    


if __name__ == "__main__":
    print("Requesting ACLED access token...")

    token = get_access_token()

    print("Authentication successful.")
    print("Access token received: YES")

    print("\nRequesting ACLED data...")

    result = fetch_acled_data(token)

    records = result.get("data", [])

    print("Data request successful.")
    print(f"Records received: {len(records)}")

    if records:
        print("\nFirst record:")
        print(records[0])
