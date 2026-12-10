# fortress-collectors

The Fortress **crawler service**: the only component allowed to reach the internet. Four lanes (social,
news, adsb, imagery) run in the crawler VLAN behind the egress gateway. Plan: `docs/prod/architecture/15`
and `16` in the analysis repo (to be copied into `docs/` here).

| Path | What |
|---|---|
| `kit/fortress_collect/` | runner kit v2 (Friday cut): jobs + services, clean child env, secrets from files, egress profiles, `PGAPPNAME`, `WRITE_MODE`, SQLite ledger, `/health` `/metrics` control API |
| `lanes/<lane>/upstream/<name>/` | upstream crawler code, imported at a pinned commit by `tools/import_lane.sh`, **credentials scrubbed** (`SCRUBBED.txt`, `UPSTREAM`). Do not edit here: change upstream or our fork and re-import |
| `tools/` | `import_lane.sh`, `scrub.py`, `secret_scan.py` |
| `security/scan-allowlist.txt` | reviewed scanner false positives (exact file:line) |

Before every commit: `python tools/secret_scan.py lanes --values <vault files> --allow-file security/scan-allowlist.txt` must exit 0.
Never commit `.env` files or session/cookie files; secrets are mounted at deploy (SOPS + Docker secrets).
