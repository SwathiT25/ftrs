"""Dump every HTTP route of the assembled FastAPI app (including mounted sub-apps).

    python tools/dump_routes.py [--json]
"""
from __future__ import annotations

import json
import sys

from geoint.platform.route_inventory import collect_routes

if __name__ == "__main__":
    from geoint.main import app

    rows = collect_routes(app)
    if "--json" in sys.argv:
        print(json.dumps([r.__dict__ for r in rows], indent=1))
    else:
        for r in rows:
            print(f"{r.method:6s} {r.path:78s} {r.endpoint}")
        print(f"\n{len(rows)} routes")
