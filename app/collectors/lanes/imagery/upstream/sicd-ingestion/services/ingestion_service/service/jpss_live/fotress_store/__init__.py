"""The Fotress night-light pieces, brought into the JPSS ui project: the NASA DOWNLOADER, the night-light DATABASE and the NAMING CONVENTION.

Where each piece comes from (Fotress_SICD, Dev). Nothing in that repository is changed; these are copies, so a later Fotress improvement can be diffed in:
  downloader.py   = services/ingestion_service/.../infrastructure/nightlight/laads.py   (the only edit: its import of the naming module)
  naming.py       = services/ingestion_service/.../infrastructure/nightlight/paths.py   (identical)
  db.py           = services/satellite_imagery_service/geoint/.../modules/nightlight/infrastructure/db.py          (the DDL is the same; the connection no longer needs the Fotress operations database)
  repository.py   = the night rows of .../nightlight/infrastructure/repository.py                                   (plain dicts instead of the Fotress `Night` class)
New here (the connection to the ui):
  download_cli.py the command the ui's Data Hub starts: the same flags as download/download.py, run by the Fotress downloader
  index.py        registers the nights the ui already has on disk (both layouts) in the database
  bridge.py       what the ui's endpoints call: the nights from the database, the file of a night

Watching (added later; independent of the switch below, new routes only): watch_store.py (SQL), watch_rules.py (pure rules), watch_engine.py (measure + judge + run),
watch_api.py (/api/v1/watch/*). See docs/FORTRESS_DB_INTEGRATION.md.

It is OFF unless JPSS_STORE=fotress is set in the environment of the ui service (`enabled()`); with it off the ui behaves exactly as before.

The naming convention (`naming.py`): `nights/<YYYY>/<YYYY-MM-DD>/<sat>_<date>_radiance.tif`, `..._qa.json`, `passes/pass_<NN>_<date>_<HHMM>IST_<sat>/<sat>_<date>_<HHMM>IST_<kind>.nc`, `catalogue.csv`,
`download_manifest.csv`, `candidates_log.csv`; the older `nightly/<YYYY>/<MM>/vnl_<sat>_<YYYYMMDD>_radiance.tif` (the ui's own layout) is read as well.
"""
from __future__ import annotations

import os


def enabled() -> bool:
    """True when the ui should use the Fotress downloader, database and naming (JPSS_STORE=fotress)."""
    return os.environ.get("JPSS_STORE", "").strip().lower() == "fotress"
