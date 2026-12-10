#!/usr/bin/env python3
"""
Pazil Verified Cold Backup
Source:      /home/pazil/website-scraper/keywordscout.db
Destination: /home/pazil/website-scraper/backups/keywordscout_pazil_verified_backup_20261114.db

Uses sqlite3.Connection.backup API while scraper service is running.
Verifies integrity via PRAGMA quick_check, compares 11 table counts against live DB,
verifies raw_html preservation, and calculates SHA-256 checksum.
"""

import os
import sys
import time
import json
import sqlite3
import hashlib

SOURCE_DB = "/home/pazil/website-scraper/keywordscout.db"
DEST_DIR = "/home/pazil/website-scraper/backups"
BACKUP_DB = os.path.join(DEST_DIR, "keywordscout_pazil_verified_backup_20261114.db")

def progress(status, remaining, total):
    if total > 0 and (remaining % 100000 == 0 or remaining == 0):
        done = total - remaining
        pct = (done / total) * 100
        print(f"[{time.strftime('%X')}] Backup progress: {done:,}/{total:,} pages ({pct:.1f}%)")

def main():
    print(f"=== Starting Pazil Verified Backup ===")
    print(f"Source DB:      {SOURCE_DB}")
    print(f"Destination DB: {BACKUP_DB}")

    if os.path.exists(BACKUP_DB):
        raise FileExistsError(f"Target backup file {BACKUP_DB} already exists! Aborting.")

    os.makedirs(DEST_DIR, exist_ok=True)

    # 1. Snapshot Live DB Table Counts & raw_html immediately before backup
    print("\n--- 1. Reading Live DB Counts ---")
    live_conn = sqlite3.connect(f"file:{SOURCE_DB}?mode=ro", uri=True)
    live_cur = live_conn.cursor()
    live_cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;")
    tables = [r[0] for r in live_cur.fetchall()]
    live_counts = {}
    for t in tables:
        live_cur.execute(f"SELECT count(*) FROM {t};")
        live_counts[t] = live_cur.fetchone()[0]
        print(f"  [Live] {t}: {live_counts[t]:,}")

    live_cur.execute("SELECT count(*) FROM crawled_urls WHERE raw_html IS NOT NULL;")
    live_raw_html = live_cur.fetchone()[0]
    print(f"  [Live] raw_html (non-NULL): {live_raw_html:,}")

    # 2. Perform Online Backup
    print("\n--- 2. Executing SQLite Online Backup API ---")
    t0 = time.time()
    dst_conn = sqlite3.connect(BACKUP_DB)
    with dst_conn:
        live_conn.backup(dst_conn, pages=10000, progress=progress)

    dst_conn.close()
    live_conn.close()
    backup_time = time.time() - t0
    backup_size = os.path.getsize(BACKUP_DB)
    print(f"Backup finished in {backup_time:.1f}s.")
    print(f"Backup file size: {backup_size:,} bytes ({backup_size / (1024**3):.2f} GiB)")

    # 3. Verify Backup Integrity via PRAGMA quick_check
    print("\n--- 3. Running PRAGMA quick_check on Backup ---")
    t1 = time.time()
    chk_conn = sqlite3.connect(f"file:{BACKUP_DB}?mode=ro", uri=True)
    chk_cur = chk_conn.cursor()
    chk_cur.execute("PRAGMA quick_check;")
    quick_res = chk_cur.fetchone()[0]
    quick_time = time.time() - t1
    print(f"PRAGMA quick_check result: {quick_res} (elapsed: {quick_time:.1f}s)")

    # 4. Compare All 11 Table Counts
    print("\n--- 4. Comparing Table Counts (Backup vs Live Baseline) ---")
    chk_cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;")
    backup_tables = [r[0] for r in chk_cur.fetchall()]
    backup_counts = {}
    for t in backup_tables:
        chk_cur.execute(f"SELECT count(*) FROM {t};")
        backup_counts[t] = chk_cur.fetchone()[0]
        match_str = "MATCH" if backup_counts[t] == live_counts.get(t) else f"DELTA: {backup_counts[t] - live_counts.get(t, 0):+d} (concurrent write during backup)"
        print(f"  {t:<28} Backup: {backup_counts[t]:>10,} | Live: {live_counts.get(t, 0):>10,} | {match_str}")

    # 5. Verify raw_html Count
    print("\n--- 5. Verifying raw_html Preservation ---")
    chk_cur.execute("SELECT count(*) FROM crawled_urls WHERE raw_html IS NOT NULL;")
    backup_raw_html = chk_cur.fetchone()[0]
    raw_html_match = "MATCH (100% PRESERVED)" if backup_raw_html == 64774 else f"MISMATCH: {backup_raw_html} != 64774"
    print(f"  raw_html (non-NULL): {backup_raw_html:,} | Expected: 64,774 | {raw_html_match}")

    chk_conn.close()

    # 6. Compute SHA-256 Checksum
    print("\n--- 6. Computing SHA-256 Checksum of Backup ---")
    t2 = time.time()
    h = hashlib.sha256()
    with open(BACKUP_DB, "rb") as f:
        while chunk := f.read(16 * 1024 * 1024):
            h.update(chunk)
    backup_sha256 = h.hexdigest()
    sha_time = time.time() - t2
    print(f"SHA-256: {backup_sha256} (elapsed: {sha_time:.1f}s)")

    all_tables_valid = len(backup_tables) == 11 and all(backup_counts[t] >= live_counts.get(t, 0) for t in backup_tables)
    pass_condition = (quick_res == "ok") and (backup_raw_html == 64774) and all_tables_valid

    summary = {
        "status": "PASS" if pass_condition else "FAIL",
        "backup_path": BACKUP_DB,
        "backup_size_bytes": backup_size,
        "sha256": backup_sha256,
        "quick_check": quick_res,
        "tables_count": len(backup_tables),
        "backup_counts": backup_counts,
        "live_counts": live_counts,
        "raw_html_count": backup_raw_html,
        "raw_html_expected": 64774,
        "backup_elapsed_s": round(backup_time, 1),
        "quick_check_elapsed_s": round(quick_time, 1),
        "sha256_elapsed_s": round(sha_time, 1)
    }

    print("\n=== FINAL VERIFICATION RESULT ===")
    print(f"VERDICT: {summary['status']}")
    print(f"EXACT BACKUP PATH: {BACKUP_DB}")
    print(json.dumps(summary, indent=2))

if __name__ == "__main__":
    main()

