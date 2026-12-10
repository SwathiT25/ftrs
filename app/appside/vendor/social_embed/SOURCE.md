# Vendored: social embedding + FAISS scripts

Copied on 02/12/2026, read-only, from the live social server: `/home/pazil/Social-Media-centralization/social_media/app/`
(`config.py`, `models/platforms.py`, `ingestion/embed_ingest.py`, `ingestion/update_faiss_index.py`,
`ingestion/build_faiss_index.py`). **These files are untracked on the server: they are in no git repository** (add to
G-66's server-only list). The pipeline's stage 5 (`embed_and_index.py`) runs them with `.venv/bin/python`
(Python 3.12.3, faiss 1.15.0, numpy 2.5.2, psycopg2 2.9.12, requests 2.34.2, python-dotenv 1.2.2); the image's
`/opt/venv-embed` uses those versions.

Changes made here: none to the logic. Empty `__init__.py` files added so `python -m app.ingestion...` resolves.
`tools/scrub.py` redacted 2 spots (`SCRUBBED.txt`): a project name in a docstring and a tracing project-name default
that matched a vault value; no credential was in these files. Run through `enrich/social_embed.py`, never directly.
embed_ingest.py: build_select_sql honours EMBED_MAX_ROWS_PER_TABLE (rewamp patch: newest-first bounded run).
