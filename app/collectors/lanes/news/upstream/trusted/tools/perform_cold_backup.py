#!/usr/bin/env python3
"""
Pazil Cold Backup Script
Performs a fully consistent SQLite online backup from live keywordscout.db
into an independent, self-contained backup database file.
Verifies integrity, all 11 table counts, raw_html count, and SHA-256 checksum.
"""

import os
import sys
import time
import json
import sqlite3
import hashlib

SOURCE_DB = "/home/pazil/website-scraper/keywordscout.db"
BACKUP_DB = "/home/pazil/website-scraper/keywordscout_cold_backup_20261114.db"

def progress(status, remaining, total):
    if total > 0 and (remaining % 100000 == 0 or remaining == 0):
        done = total - remaining
        pct = (done / total) * 100
        print(f"[{time.strftime('%X')}] Backup progress: {done:,}/{total:,} pages ({pct:.1f}%)")

def main():
    print(f"=== Starting Pazil Cold Database Backup ===")
    print(f"Source database: {SOURCE_DB}")
    print(f"Backup target:   {BACKUP_DB}")

    if os.path.exists(BACKUP_DB):
        raise FileExistsError(f"Backup target already exists: {BACKUP_DB}. Aborting to prevent overwrite.")

    # 1. Perform SQLite Online Backup
    t0 = time.time()
    src_conn = sqlite3.connect(f"file:{SOURCE_DB}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(BACKUP_DB)

    print(f"Initiating SQLite online backup API...")
    with dst_conn:
        src_conn.backup(dst_conn, pages=10000, progress=progress)

    dst_conn.close()
    src_conn.close()
    backup_time = time.time() - t0
    backup_size = os.path.getsize(BACKUP_DB)
    print(f"Backup completed in {backup_time:.1f}s. File size: {backup_size:,} bytes ({backup_size / (1024**3):.2f} GiB)")

    # 2. Verify Backup Integrity via PRAGMA quick_check
    print(f"Verifying backup integrity via PRAGMA quick_check...")
    t1 = time.time()
    chk_conn = sqlite3.connect(f"file:{BACKUP_DB}?mode=ro", uri=True)
    cur = chk_conn.cursor()
    cur.execute("PRAGMA quick_check;")
    quick_res = cur.fetchone()[0]
    quick_time = time.time() - t1
    print(f"PRAGMA quick_check: {quick_res} (elapsed: {quick_time:.1f}s)")

    # 3. Verify All 11 Table Counts
    print(f"Counting all tables in backup...")
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;")
    tables = [r[0] for r in cur.fetchall()]
    counts = {}
    for t in tables:
        cur.execute(f"SELECT count(*) FROM {t};")
        counts[t] = cur.fetchone()[0]
        print(f"  {t}: {counts[t]:,}")

    # 4. Verify raw_html Count
    cur.execute("SELECT count(*) FROM crawled_urls WHERE raw_html IS NOT NULL;")
    raw_html_count = cur.fetchone()[0]
    print(f"  raw_html (non-NULL): {raw_html_count:,}")

    chk_conn.close()

    # 5. Compute SHA-256 Checksum of Backup
    print(f"Computing SHA-256 checksum of {BACKUP_DB}...")
    t2 = time.time()
    h = hashlib.sha256()
    with open(BACKUP_DB, "rb") as f:
        while chunk := f.read(16 * 1024 * 1024):
            h.update(chunk)
    backup_sha256 = h.hexdigest()
    sha_time = time.time() - t2
    print(f"SHA-256: {backup_sha256} (elapsed: {sha_time:.1f}s)")

    results = {
        "status": "SUCCESS" if quick_res == "ok" else "FAILED",
        "backup_path": BACKUP_DB,
        "file_size": backup_size,
        "sha256": backup_sha256,
        "quick_check": quick_res,
        "tables_count": len(tables),
        "counts": counts,
        "raw_html_count": raw_html_count,
        "backup_elapsed_s": round(backup_time, 1),
        "quick_check_elapsed_s": round(quick_time, 1),
        "sha256_elapsed_s": round(sha_time, 1)
    }

    print("\n=== FINAL BACKUP SUMMARY ===")
    print(json.dumps(results, indent=2))

if __name__ == "__main__":
    main()

