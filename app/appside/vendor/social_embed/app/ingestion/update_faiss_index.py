#!/usr/bin/env python3
"""
Incrementally updates the FAISS index with newly-embedded rows, instead of
rebuilding the whole ~200k-vector index from scratch every run.

WHY THIS EXISTS ALONGSIDE build_faiss_index.py
-----------------------------------------------
build_faiss_index.py does a full rebuild: it re-fetches every embedding from
every table on every run, even when only a handful of rows are actually new.
That was fine as a one-off tool, but it's the wrong shape for something meant
to run unattended and often (e.g. every 30 minutes from a cron job) - each run
was re-transferring the *entire* corpus's vectors over the network (~200k x
1024 x 4 bytes, hundreds of MB) to reproduce an index that, apart from a
handful of new rows, was already correct.

This script instead:
  1. Loads the existing index + id_map.json (if present).
  2. For each table, fetches only the PKs that have an embedding (cheap - just
     PK values, not vectors) and diffs them against what id_map.json already
     has indexed for that table.
  3. Fetches full embedding vectors ONLY for the newly-found PKs.
  4. Adds just those vectors to the existing FAISS index with add_with_ids()
     and appends their entries to id_map.json - no full rebuild.

If no index exists yet (first run on a fresh checkout), it builds one from
everything currently embedded, same as build_faiss_index.py would.

WHEN TO USE build_faiss_index.py INSTEAD
------------------------------------------
This script only ever ADDS vectors - it has no way to know a row was deleted
or its embedding changed, so it can't remove stale entries. That's fine for
routine new-data ingestion (rows aren't normally deleted or re-embedded once
written), but after a deletion/dedup pass (like the one that removed ~86k
duplicate rows from reddit/instagram/telegram earlier in this project), run
build_faiss_index.py once to do a full, self-cleaning rebuild - then resume
using this script for routine updates.

Output (same files, same format, as build_faiss_index.py):
  faiss_index/content.index   - FAISS IndexIDMap2(IndexFlatIP) over normalized vectors
  faiss_index/id_map.json     - int64 faiss id -> {"table": ..., "pk": ...}
"""
import json

import faiss
import numpy as np
import psycopg2
import psycopg2.extras as extras

from app.config import EMBED, FAISS, PG
from app.models.platforms import PLATFORMS

DST = PG.as_dsn_kwargs()
OUT_DIR = FAISS.index_dir
DIM = EMBED.dim

TABLES = [(name, spec.pk_col) for name, spec in PLATFORMS.items()]


def load_existing_index_and_map():
    index_path = FAISS.index_path
    map_path = FAISS.id_map_path
    if not (index_path.exists() and map_path.exists()):
        return None, {}
    index = faiss.read_index(str(index_path))
    with open(map_path) as f:
        id_map = json.load(f)
    return index, id_map


def fetch_embedded_pks(conn, table, pk_col) -> set:
    sql = f"SELECT {pk_col}::text AS pk FROM {table} WHERE embedding IS NOT NULL"
    with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
        cur.execute(sql)
        return {r["pk"] for r in cur.fetchall()}


def fetch_embeddings_for_pks(conn, table, pk_col, pks: list):
    sql = f"""
        SELECT {pk_col}::text AS pk, embedding
        FROM {table}
        WHERE {pk_col}::text = ANY(%s)
    """
    with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
        cur.execute(sql, (pks,))
        for row in cur.fetchall():
            yield row["pk"], row["embedding"]


def parse_vector(v):
    # psycopg2 + pgvector returns embedding as a string like "[0.1,0.2,...]"
    if isinstance(v, str):
        return np.fromstring(v.strip("[]"), sep=",", dtype="float32")
    return np.asarray(v, dtype="float32")


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = psycopg2.connect(**DST)

    index, id_map = load_existing_index_and_map()
    fresh_build = index is None
    if fresh_build:
        print("No existing index found - this run will build one from scratch.")
        index = faiss.IndexIDMap2(faiss.IndexFlatIP(DIM))

    already_indexed: dict[str, set] = {}
    for entry in id_map.values():
        already_indexed.setdefault(entry["table"], set()).add(entry["pk"])

    next_id = max((int(k) for k in id_map.keys()), default=-1) + 1

    new_vectors = []
    new_ids = []
    total_new = 0

    try:
        for table, pk_col in TABLES:
            embedded_pks = fetch_embedded_pks(conn, table, pk_col)
            new_pks = list(embedded_pks - already_indexed.get(table, set()))

            if not new_pks:
                print(f"{table}: 0 new vectors (already up to date)")
                continue

            count = 0
            for pk, emb in fetch_embeddings_for_pks(conn, table, pk_col, new_pks):
                vec = parse_vector(emb)
                if vec.shape[0] != DIM:
                    print(f"  SKIP {table}:{pk} - unexpected dim {vec.shape[0]}")
                    continue
                new_vectors.append(vec)
                new_ids.append(next_id)
                id_map[str(next_id)] = {"table": table, "pk": pk}
                next_id += 1
                count += 1
            total_new += count
            print(f"{table}: {count} new vectors")
    finally:
        conn.close()

    if not new_vectors:
        print("No new vectors anywhere - index unchanged, nothing written.")
        return

    mat = np.vstack(new_vectors).astype("float32")
    faiss.normalize_L2(mat)  # so inner product == cosine similarity, matches existing vectors
    ids = np.array(new_ids, dtype="int64")
    index.add_with_ids(mat, ids)

    faiss.write_index(index, str(FAISS.index_path))
    with open(FAISS.id_map_path, "w") as f:
        json.dump(id_map, f)

    print(f"Added {total_new} new vector(s). Index now has {index.ntotal} total.")
    print(f"-> {FAISS.index_path}")
    print(f"-> {FAISS.id_map_path}")


if __name__ == "__main__":
    main()
