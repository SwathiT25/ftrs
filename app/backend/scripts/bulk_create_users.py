"""Create accounts UserN (UserN@userN.com) for N in a range, through the admin API.

Usage (from any machine that can reach the platform):
    python bulk_create_users.py --base http://HOST:8301 --admin admin --admin-password '...'
Accounts that already exist (409) are skipped, so it is safe to re-run.
"""
import argparse
import json
import urllib.error
import urllib.request


def call(base, path, body, token=None):
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True, help="e.g. http://HOST:8301 (frontend) or :8300 (backend)")
    p.add_argument("--admin", required=True)
    p.add_argument("--admin-password", required=True)
    p.add_argument("--start", type=int, default=40)
    p.add_argument("--end", type=int, default=104)
    p.add_argument("--password", default="Password@12345")
    a = p.parse_args()

    status, body = call(a.base, "/api/auth/login", {"username": a.admin, "password": a.admin_password})
    if status != 200:
        raise SystemExit(f"admin login failed: {status} {body}")
    token = body["access_token"]

    created = skipped = failed = 0
    for n in range(a.start, a.end + 1):
        status, body = call(a.base, "/api/users", {
            "username": f"user{n}",
            "full_name": f"User{n}",
            "email": f"User{n}@user{n}.com",
            "password": a.password,
            "role": "user",
        }, token)
        if status in (200, 201):
            created += 1
        elif status == 409:
            skipped += 1
            print(f"user{n}: already exists, skipped")
        else:
            failed += 1
            print(f"user{n}: FAILED {status} {body}")
    print(f"created {created}, skipped {skipped}, failed {failed}")


if __name__ == "__main__":
    main()
