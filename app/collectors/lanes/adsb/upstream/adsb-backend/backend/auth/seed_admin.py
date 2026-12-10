"""Create or recover the bootstrap admin account.

    python -m auth.seed_admin            # create it if missing
    python -m auth.seed_admin --reset    # force-reset that account's password

Run from ``backend/`` locally, or in the container with:

    docker compose exec backend python -m auth.seed_admin

Startup already runs the create-if-missing path (see news_backend/main.py), so
this exists mainly for the locked-out case: ``--reset`` re-applies
AUTH_BOOTSTRAP_ADMIN_PASSWORD to the named account and re-enables it. Startup
deliberately never does that on its own.
"""

from __future__ import annotations

import argparse
import logging
import sys

from .user_store import ensure_user_schema, seed_bootstrap_admin

_OUTCOME_TEXT = {
    "created": "Bootstrap admin created. Sign in and rotate the password.",
    "exists": "Bootstrap admin already exists; nothing changed. "
              "Use --reset to force a password reset.",
    "reset": "Bootstrap admin password reset and account re-enabled.",
    "skipped_unset": "AUTH_BOOTSTRAP_ADMIN_USERNAME / "
                     "AUTH_BOOTSTRAP_ADMIN_PASSWORD are not set in backend/.env.",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m auth.seed_admin")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="reset the password of the configured admin if it already exists",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    try:
        ensure_user_schema()
        outcome = seed_bootstrap_admin(reset_password=args.reset)
    except Exception as exc:  # noqa: BLE001 - CLI boundary, report and exit
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1

    print(f"{outcome}: {_OUTCOME_TEXT.get(outcome, '')}".rstrip(": "))
    return 1 if outcome == "skipped_unset" else 0


if __name__ == "__main__":
    raise SystemExit(main())
