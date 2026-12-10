#!/usr/bin/env python3
"""
Build a single combined FAISS index from the embedding columns across all
10 platform tables in shaktidb_social.

Postgres remains the source of truth for vectors + content; FAISS is only
used for fast nearest-neighbor search (the pgvector ANN index build crashes
the server in this environment, so we index client-side instead).

Output:
  faiss_index/content.index   - FAISS IndexIDMap2(IndexFlatIP) over normalized vectors
  faiss_index/id_map.json     - int64 faiss id -> {"table": ..., "pk": ...}

Search flow: embed query -> normalize -> faiss.search -> ids -> id_map.json
             -> SELECT ... FROM <table> WHERE <pk_col> = ANY(...) in Postgres
             for full row content.
"""
import json
import numpy as np
import faiss
import psycopg2
import psycopg2.extras as extras

from app.config import EMBED, FAISS, PG
from app.models.platforms import PLATFORMS

DST = PG.as_dsn_kwargs()
OUT_DIR = FAISS.index_dir
DIM = EMBED.dim

# (table, primary_key_col) - pk read as text for uniform id_map storage.
# youtube_videos is now embedded too (title+description only, not transcripts -
# those stay keyword-search-only via text_search until the chunk+summarize pipeline exists).
TABLES = [(name, spec.pk_col) for name, spec in PLATFORMS.items()]


def fetch_all_embeddings(conn, table, pk_col):
    sql = f"""
        SELECT {pk_col}::text AS pk, embedding
        FROM {table}
        WHERE embedding IS NOT NULL
    """
    with conn.cursor(name=f'faiss_cur_{table}', cursor_factory=extras.RealDictCursor) as cur:
        cur.itersize = 5000
        cur.execute(sql)
        while True:
            rows = cur.fetchmany(5000)
            if not rows:
                break
            for r in rows:
                yield r['pk'], r['embedding']


def parse_vector(v):
    # psycopg2 + pgvector returns embedding as a string like "[0.1,0.2,...]"
    if isinstance(v, str):
        return np.fromstring(v.strip('[]'), sep=',', dtype='float32')
    return np.asarray(v, dtype='float32')


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = psycopg2.connect(**DST)

    # Preallocated and grown by doubling, rather than accumulating a Python list of
    # ~105k separate (1024,) arrays and vstack-ing at the end. The list-of-arrays form
    # held every vector twice at the moment of the vstack (once in the list, once in
    # the new contiguous buffer) plus per-array object overhead, so peak memory was
    # roughly double the final matrix and grew linearly with the corpus.
    capacity = 65536
    mat = np.empty((capacity, DIM), dtype='float32')
    id_map = {}
    next_id = 0

    try:
        for table, pk_col in TABLES:
            count = 0
            for pk, emb in fetch_all_embeddings(conn, table, pk_col):
                vec = parse_vector(emb)
                if vec.shape[0] != DIM:
                    print(f"  SKIP {table}:{pk} - unexpected dim {vec.shape[0]}")
                    continue
                if next_id >= capacity:
                    capacity *= 2
                    mat.resize((capacity, DIM), refcheck=False)
                mat[next_id] = vec
                id_map[str(next_id)] = {"table": table, "pk": pk}
                next_id += 1
                count += 1
            print(f"{table}: {count} vectors loaded")
    finally:
        conn.close()

    if next_id == 0:
        print("No vectors found - nothing to index.")
        return

    mat = mat[:next_id]              # trim unused tail
    faiss.normalize_L2(mat)          # so inner product == cosine similarity
    ids = np.arange(next_id, dtype='int64')

    index = faiss.IndexIDMap2(faiss.IndexFlatIP(DIM))
    index.add_with_ids(mat, ids)

    index_path = FAISS.index_path
    map_path = FAISS.id_map_path
    faiss.write_index(index, str(index_path))
    with open(map_path, 'w') as f:
        json.dump(id_map, f)

    print(f"Indexed {index.ntotal} vectors -> {index_path}")
    print(f"ID map ({len(id_map)} entries) -> {map_path}")


if __name__ == '__main__':
    main()
