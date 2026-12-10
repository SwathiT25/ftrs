# What the Chaisvr DBA has to do once (processing zone, GPU server 10.10.180.68)

1. **pg_hba.conf** (Chaisvr landing-pg): `preproc` is allowed on `landing_news` from the GPU server's docker subnet today, but **not on
   `landing_social`** (`FATAL: pg_hba.conf rejects connection for host "172.25.0.7", user "preproc", database "landing_social"`).
   Add the same line for `landing_social` as for `landing_news`, then reload. `landing_admin` stays blocked from the GPU server.
2. Run `infra/db/processing_grants.sql` once per database (first as `BEGIN; ...; ROLLBACK;` to rehearse).
3. Decide section 3b of that file (CREATE on schema public of landing_social for the translator's `translation_logs` DDL), yes/no.
4. Verify from the GPU server (read-only): `python infra/db/verify_processing_grants.py` prints PASS/FAIL per privilege.
5. **Missing `translated_*` columns on landing_social** (measured 2026-12-08): `detected_language` and `embedding` exist on every post table, but the
   `translated_title` / `translated_text` columns exist on only some (e.g. present on reddit_posts, telegram_posts, twitter_posts; absent on
   chirpwire_posts, discord_posts, facebook_posts, instagram_posts, tiktok_posts, youtube_*, ...). The social translator adds missing columns itself with
   `ALTER TABLE ... ADD COLUMN`, which `preproc` cannot do (the tables belong to `collector_social`). Either run
   `collectors/deploy/compose/landing/enrichment_columns.sql` once as the table owner for the translatable text columns, or let the translator run once
   as the owner. Without them the Social Summarizer / Translator page only show translations for the tables that already have the column.
