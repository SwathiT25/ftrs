# Vendored: social translation scripts

Copied on 02/12/2026, read-only, from the live social server
(`/home/pazil/Social-Media-centralization/social_media/translation/`), NOT from git: the server runs repo commit
`a9859c0` with uncommitted changes to `config.py`, `language_detector.py` and `run.py` (the `TRANSLATE_SINCE`
backlog limit). Vendoring the server's copy keeps "works as before".

Changes made here: none to the logic. `tools/scrub.py` blanked 4 credential defaults (see `SCRUBBED.txt`; values are
never recorded). Not copied: `.env`, logs, `translation_progress.json`, `venv/`, `lid.176.bin` (the model is baked
into the image at build time, sha256 `7e69ec54...362764e`, the same file as on the server).

Run through `enrich/social_translate.py`, never directly.
db.py: ensure_translation_logs_table returns early when public.translation_logs exists (processing role is not the owner; rewamp patch).
run.py and language_detector.py: one added `conn.rollback()` after each SELECT ... fetchall() (ends the read transaction before the slow translate/detect work; rewamp patch, see PROGRESS.md 4c).
