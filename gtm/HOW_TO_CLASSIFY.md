# How to use this pipeline to classify articles

This folder classifies news articles into the taxonomy v4.1 (10 domains, 38 topics, 105 categories, 297 sub-topics) with the frozen **A0r** model:
a BGE-M3 text encoder plus five linear heads, averaged. There are three ways to use it. Most people need **Mode 1**.

| Mode | Needs | Use it when |
|---|---|---|
| 1. Command line, offline | this folder only | you have articles in a file, or a few pasted texts |
| 2. Python, offline | this folder only | you want to call it from your own code |
| 3. Database pipeline | PostgreSQL + OpenSearch + `.env` | you classify the live article feed and map events to GDELT |

## 0. One-time setup (Modes 1 and 2)

```bash
cd Topic_mod_clasf_metics_Pipeline
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-classify.txt        # CPU-only machine: see the comment at the top of that file for the CPU torch wheel
python scripts/classify_text.py --selftest       # classifies 3 demo articles; first run loads the 2.2 GB encoder (~30 s on CPU)
```

Nothing is downloaded: the encoder is in `assets/hf_cache/`, the trained heads in `assets/heads/`. No internet, database or credentials are needed.
If the selftest prints three lines starting with `- demo-`, the installation works.

## 1. Command line (offline)

**Input file.** One article per line in `.jsonl`, or a `.csv`, with the fields `title`, `content` and an optional `id`:

```json
{"id": "a1", "title": "Central bank raises rates", "content": "The central bank raised its benchmark rate by half a point on Thursday ..."}
```

```bash
# a file of articles -> a results table
python scripts/classify_text.py --input my_articles.jsonl --output predictions.csv
python scripts/classify_text.py --input my_articles.csv   --output predictions.jsonl

# one article typed on the command line (prints the result, writes nothing)
python scripts/classify_text.py --title "Headline" --content "Article body ..."

# useful options
--device cpu|cuda|auto     # default auto (uses a GPU if one is visible; use cpu on a shared GPU)
--batch-size 2             # encoder batch size; raise it on a big GPU
--threads 8                # CPU threads for torch
--limit 50                 # classify only the first 50 articles (quick test)
```

Speed (measured on a shared 96-core CPU): about 20 s to load the encoder, then roughly 1-2 s per article (long articles are slower; the encoder reads up to 8,192 tokens). Results do not depend on the batch size.

## 2. Python (offline)

```python
import sys
sys.path.insert(0, "scripts")                 # run from the folder root
import classify_text as ct                    # importing it points the encoder at assets/hf_cache (offline)

articles = [
    {"id": "a1", "title": "Border clash leaves soldiers dead", "content": "Troops exchanged heavy fire ..."},
    {"id": "a2", "title": "Central bank raises rates",         "content": "The central bank raised ..."},
]
results = ct.classify(articles, device="cpu")          # list of dicts, same order as the input
for r in results:
    print(r["id"], r["domain_id"], r["topic_id"], r["topic_name"], round(r["topic_mass"], 2))
```

Load once, classify many times: `ct.classify` loads the encoder and heads on every call, so pass all your articles in one call (or inject your own `encoder=` and `model=`
objects, see the function signature).

## 3. Database pipeline (live feed)

Needs a PostgreSQL schema `tmc`, the OpenSearch `full-articles` index and a `.env` (copy `.env.example`, fill in your own values; never share `.env`).
It uses the vector already stored in OpenSearch and only runs the encoder for articles without one.

```bash
python scripts/run_cycle.py --status                       # freshness, last success, failures (JSON)
python scripts/run_cycle.py --once                         # one full cycle: classify -> QA -> map to GDELT -> metrics
python scripts/run_cycle.py --clear-halt                   # only after fixing the cause of a halt

# a fixed set of articles instead of the live feed
python scripts/classify_articles.py --population-file my_keys.csv --dry-run     # CSV columns: source_table,article_id
python scripts/classify_articles.py --population-file my_keys.csv               # writes to tmc.article_label (one transaction)
python scripts/map_events.py --run-id <id>                 # link a classify run to GDELT events
python scripts/build_metrics.py --days 7                   # rebuild the metrics tables
```

Always try `--dry-run` first: it does everything except the database writes. The cycle halts on any QA failure and refuses to run until `--clear-halt`.
Details of every stage: `PIPELINE.md`.

## 4. Reading the output

| Column | Meaning |
|---|---|
| `domain_id/name`, `topic_id/name` | **the levels to use.** Topic and domain are the parents of the predicted category. |
| `category_id/name`, `subtopic_id/name` | finer labels; not evaluated, do not rely on them |
| `category_confidence`, `category_margin` | top-1 probability and top-1 minus top-2 |
| `topic_mass`, `topic_id_by_mass`, `domain_mass` | the topic view: sum of the category probabilities inside a topic / domain. A topic with `topic_mass >= 0.65` was right 93.7% of the time against the training labels (86% of articles reach it) |
| `p_cat_d00`, `p_domain_head_d00`, `g0_in_scope` | hints that an article is "Non-relevant / Other" (D00). Weak: not a filter |
| `top3` | the three best categories with probabilities (JSON) |
| `embedding_source` | `8192_fallback` = fresh encode (Modes 1-2); `opensearch` = stored vector (Mode 3) |
| `warning` | for example text shorter than 300 characters, or an empty article |

**Recommended use:** take `domain_id` and `topic_id`; treat articles with low `topic_mass` (below about 0.65) as "unassigned"; ignore category and sub-topic.

## 5. What to expect (read before relying on it)

- Measured on held-out data against the legacy training labels: topic accuracy 87.9%, domain 92.6%. Against an independent second annotator (ChatGPT) topic accuracy is about 50%,
  because the two sets of labels disagree about half the time.
- The model has no "none of these" answer. Sport, film, commentary and crime reports usually receive a real category, often with high confidence (the film-festival example in
  `README_CLASSIFY.md`). `p_cat_d00` and `p_domain_head_d00` catch only a minority of them.
- Content under 300 characters, non-news pages and non-English text are less reliable. The training data is English-centric.
- Results are deterministic for the same text and device.

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| `ModuleNotFoundError: torch` / `sentence_transformers` | activate the venv and run `pip install -r requirements-classify.txt` |
| It tries to download BGE-M3 or complains it is offline | `assets/hf_cache/` is missing or incomplete; check it with `cd assets/hf_cache && sha256sum -c ../MODEL_CHECKSUMS.sha256` |
| `AssetIntegrityError` | a head file or `taxonomy_v41.json` differs from `assets/CHECKSUMS.sha256`; restore the original files |
| `input file not found` / `needs 'title' and 'content' fields` | check the path and the field names in your file |
| CUDA out of memory, or the GPU is shared | add `--device cpu` |
| Very slow | lower `--threads` only if the machine is shared; otherwise use a GPU (`--device cuda`) |
| Mode 3: `TMC_PG_DSN is not set` | create `.env` from `.env.example` |

## 7. Sharing this folder

Do not zip the live folder. Build the clean archive instead (code, heads, encoder, docs; no `.env`, `.venv`, logs or population data; credentials are scanned for and redacted in docs):

```bash
python scripts/make_share_package.py --dry-run      # shows what would be packed and runs the secret scan
python scripts/make_share_package.py                # writes ../tmc_classifier_share_<date>.tar.gz (about 1.4 GB)
```

The recipient extracts it and follows section 0 of this guide.
