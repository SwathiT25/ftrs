# Vendored: social NER worker

Copied on 08/12/2026, unchanged, from `Social-Media-Centralization_latest_2026-12-08.zip` (`social_media/ner_service/`):
`ner_pipeline/`, `tests/`, `sql/`, `README.md`, `requirements.txt`, `Dockerfile`. Model: `paniyoor/ModernBERT_NER_SocialMedia_v6` (public on Hugging Face,
baked into the image at build time).

Not copied: `tools/` (one-off backfill / reset scripts that write to the database: `reset_baidu_images_entities.py`, `backfill_youtube_comments.py`,
`ner_entities_job.py`, `add_handles.py`), `HANDOVER_REPORT.md`, `POST_INTEGRATION_TESTING.md`.

Run through `processing/jobs/ner_social.sh` (feed `ner-social`), never from here. Image: `fortress/ner:dev` (`./fortress.sh processing images`).
Writes only the `entities` jsonb column of the platform tables on `landing_social`, as the processing role (`preproc`: UPDATE on `entities`).

Rewamp addition (not from the zip): `Dockerfile.gpu` (CUDA torch, image `fortress/ner:gpu`); `processing/jobs/ner_social.sh` uses it with `--gpus` when `NER_DEVICE=cuda` (default).
