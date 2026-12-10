# Offline article classification (A0r, taxonomy v4.1)

This folder classifies news articles into the 4-level taxonomy (10 domains, 38 topics, 105 categories, 297 sub-topics) **on its own**:
no database, no OpenSearch, no internet, no credentials. Everything the classifier needs is inside this folder.

| What | Where |
|---|---|
| Text encoder BAAI/bge-m3 (revision `5617a9f6...`, 2.2 GB, MIT licence) | `assets/hf_cache/` (HF cache layout; loaded offline) |
| 5 trained linear heads (frozen), taxonomy, category prior | `assets/heads/`, `assets/taxonomy_v41.json`, `assets/category_prior.json` |
| Integrity checks | `assets/CHECKSUMS.sha256` (heads, verified on every run), `assets/MODEL_CHECKSUMS.sha256` (encoder) |
| Code | `tmc/classify/embed.py` (encoder), `tmc/classify/a0_model.py` (heads + decode), `scripts/classify_text.py` (command line) |
| Evaluation, verifier, training and reference code (not needed to classify) | `extras/` (see `extras/README.md`; needs data that is not shipped) |

Step-by-step usage guide (command line, Python, database pipeline, troubleshooting): `HOW_TO_CLASSIFY.md`.

## Quick start

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-classify.txt            # CPU-only machine: see the comment at the top of that file
python scripts/classify_text.py --selftest          # 3 built-in demo articles (about 30 s on CPU)
python scripts/classify_text.py --input examples/sample_articles.jsonl --output predictions.csv
python scripts/classify_text.py --title "Headline" --content "Article body ..."
```

Input: `.jsonl` or `.csv` with `title`, `content` and optional `id`. Output: `.csv` or `.jsonl`. Options: `--device cpu|cuda|auto`, `--batch-size`, `--threads`.
Long articles are fine (the encoder reads up to 8,192 tokens). Content shorter than 300 characters is flagged in the `warning` column.
To use the machine's own Hugging Face cache instead of the shipped encoder, set `TMC_USE_SYSTEM_HF_CACHE=1`.

## Output columns

`category_id/name`, `topic_id/name`, `domain_id/name`, `subtopic_id/name`: the production decode (category = argmax of the 105-way head; topic and
domain are its parents; sub-topic is restricted to the category's children). `category_confidence`, `category_margin` (top-1 minus top-2), `top3`.
Informational columns, **no threshold applied**: `topic_mass`, `domain_mass` (sum of the category head's probabilities over a topic's / domain's categories),
`p_cat_d00`, `p_domain_head_d00`, `g0_in_scope`, `head_*` (the separate tier heads, kept for audit; they disagree with the chain on about 45% of articles).

## How far to trust it (measured on this model, 2026-10)

- **Use domain and topic; do not rely on category or sub-topic.** Against the legacy training labels (held-out): topic accuracy 87.9%, domain 92.6%; keeping only
  predictions with `topic_mass >= 0.65` gives 93.7% topic accuracy on 86% of articles. Category and sub-topic accuracy were not evaluated.
- **The labels are not ground truth.** Against ChatGPT's independent labels topic accuracy is about 50% (the legacy training labels themselves agree with ChatGPT only
  about 51%). Expect disagreement with a second annotator.
- **The model cannot say "this is not news about conflict/politics/economy".** It always returns a real category for most irrelevant articles (sport, film, commentary,
  crime reports), often with high confidence. `p_cat_d00` and `p_domain_head_d00` are weak hints (the best combination catches roughly a quarter of such articles at a few percent
  in-scope loss), not a filter. A high `category_confidence` does not mean the article is relevant.
- Short texts (< 300 characters) and non-news pages give unreliable labels. English-centric training data.
- These figures come from development evaluations (`TM_V2_Approach` protocol `scope_eval_v1`); the untouched final test has not been scored.

## Notes

- Results are deterministic for a given text and device. GPU and CPU float differences can move a probability in the 4th decimal.
- The integrity check refuses to run if a head file or `taxonomy_v41.json` differs from `assets/CHECKSUMS.sha256`. Verify the encoder with
  `cd assets/hf_cache && sha256sum -c ../MODEL_CHECKSUMS.sha256`.
- This command is the standalone path. The database pipeline (`scripts/classify_articles.py`, `run_cycle.py`, ...) additionally needs `.env`
  (see `.env.example`), PostgreSQL and OpenSearch, and uses stored OpenSearch vectors when available; see `README.md` / `PIPELINE.md`.
- **Never share `.env`, `.venv`, `logs/`, `populations/`, `reports/`.** Build the clean shareable archive with `scripts/make_share_package.py`.
