# News Intelligence POC: tasks, approach, models, measured accuracy and improvement options

Report date: 2026-11-25 (updated 11:40: entity retrains and fixes, grouping cross-validations, Claude pair audit, sub-themes, production-scorer and blocking check). Project folder: `/home/sherya/Sharan/Topic_Modelling_Event_Grouping/`.
Sources: `PROGRESS.md`, the result files under `store/` and `logs/`, `News_Intelligence_POC_Report.docx`, `/home/sherya/Sharan/MODELS_OVERVIEW.md`, and the code docstrings.

## 0. How to read the numbers (important)

- **There is no human-labelled gold set.** Every score below is *agreement with a reference*, not true accuracy. The reference is either **Claude blind labels** (dev: 81 items, held-out: about 64 items) or **Gemma-26B silver labels** (training data). The Claude references themselves disagree with each other (Claude-sonnet vs Claude-opus on actor frames: initiator F1 0.774, target F1 0.673; on secondary domains: precision 0.61). So **0.75 on initiators or 0.60 on targets is close to what this reference allows**; a score of 0.90 is not reachable on these tests.
- **Sets are small**: on 81 dev items a score has a 95% confidence interval of about ±0.07. Differences smaller than that are noise.
- "Training accuracy" is not reported, because it is not informative here; all figures are on dev, held-out or cross-validation.

## 1. The 8 tasks you listed, plus what was also planned

Your 8 tasks all exist in the plan. The plan also contains the items below, which your list did not name. They are part of the pipeline and are included in this report:

| Not in your list | Where it fits |
|---|---|
| **D00 scope gate** (decide "not relevant news" safely) | part of task 2 |
| **Multi-label secondary domains** (an event can belong to 2 or 3 domains) | part of task 2 |
| **Normalisation**: dates to ISO, locations to GeoNames (lat/lon, admin level), actor names to canonical IDs | part of tasks 4 and 5 |
| **Dynamic sub-themes** (BERTopic daily emerging themes) | the "unsupervised" half of task 3, **planned but not built** (see 3) |
| **Attention and priority scores** (how widely mentioned, `P = 0.7 S + 0.3 A`) | part of task 7 |
| **Story naming and summaries by Gemma** | part of task 6 |
| **Daily runner, resource monitoring UI, Gemma review band** | infrastructure |
| **Human validation of the references** | **missing**, the biggest gap (see 10) |

## 2. Overall approach (common to all tasks)

1. **Unit of analysis = the distinct news item** (an article may hold several; boilerplate is excluded). Item key: `article_id#item_id`.
2. **Encoders first**: segmentation, classification, entity spans and similarity are done by encoder models (fast, calibrated, deterministic). A decoder (Gemma) is the offline teacher and the fallback for uncertain cases.
3. **Gemma-26B as teacher**: produced silver labels (about 4,900 calls in the original plan, plus the extra relabelling in this session). Students cannot beat their teacher's label quality.
4. **Few real training runs, rules and algorithms elsewhere**: ModernBERT segmenter (task 1), heads on frozen BGE-M3 (tasks 2 and 3), GLiNER + DeBERTa linker (task 4), LightGBM/rule scorer (task 5), a rubric with Bradley-Terry weights (task 7). Event clustering, storylines and dynamics are algorithms, not trained models.
5. **Gates and fallbacks**: every trained part is scored on dev/held-out against the Claude reference; if a gate is missed, a defined fallback is used.
6. **Data**: about 3,700 items (3,544 train, 89 dev, 67 held-out) from about 3,300 articles; 87,935 legacy topic rows (filtered); public datasets (ACLED, RAMS, WikiEvents, DocEE, HuffPost) as extra training signal.

## 3. Task by task

### Task 1. Finding distinct news items inside an article (segmentation)

| | |
|---|---|
| **Approach** | Split the article into numbered units (the pipeline's own deterministic splitter). A model labels each unit *news / non-news* and whether a news unit *continues the previous item* (handles items made of several ranges). Deterministic duplicate and headline-list overrides are applied afterwards. |
| **Model** | ModernBERT-large unit tagger (`seg/`, weights `store/seg_model`), two heads: news flag, same-item link. |
| **Training data** | About 3,300 real labelled articles plus about 3,000 **synthetic roundups** (2 to 4 real single-item articles joined with real separators, datelines, "Meanwhile" openers and real boilerplate). Only about 6% of real articles have several items, so the synthetic roundups teach splitting. |
| **Fallback** | Low-confidence articles are routed to Gemma stage 1. At confidence 0.3 about 18% of articles are routed and 4 of 7 errors are caught. |

| Measured | Dev (72 articles) | Held-out (54 articles) | Gate |
|---|---|---|---|
| Item-count match | 0.944 | 0.944 | ≥ 0.95 |
| Boundary F1 | 0.944 | 0.975 | ≥ 0.95 |
| Over-split rate | 0.000 | 0.023 | ≤ 0.023 |
| Multi-item articles only | 0.69 (13 articles) | 0.90 count match, 0.97 boundary F1 (10 articles) | |

Gemma itself: 0.963 / 0.975 / 0.023 on held-out. **Verdict:** at Gemma's level; the held-out count match (0.944) is a hair under its gate. Dev has only 13 multi-item articles, so that 0.69 is uncertain.

### Task 2. Domain classification (D00 to D09)

| | |
|---|---|
| **Approach** | A frozen BGE-M3 encoder (568M) embeds the item; small heads are trained on top: **(a) D00 gate**, **(b) multi-label domain membership** (soft targets from Gemma vote fractions), **(c) primary domain** (softmax D00 to D09), **(d) topic head masked to the domain**. Trained in two fits: fit 1 on the 3.7k items, then the legacy 87,935 topic rows are kept only where the model agrees with the legacy label at probability ≥ 0.7 (49k kept), fit 2 on items (high weight) plus filtered legacy rows (low weight). 5 seeds averaged. |
| **Why frozen** | In earlier tests a frozen ensemble matched LoRA fine-tuning (macro-F1 0.8875 vs 0.8884, not significant), so freezing costs no accuracy and trains in minutes. |
| **D00 gate design** | A security-signal veto (armed group, force, weapon, vessel from a gazetteer means never auto-D00), three zones (auto-D00, in-scope, review band that goes to Gemma, limited to 15%), prior correction, no kNN, never deleted, audited daily. |
| **Multi-label** | An item gets one primary path and at most two secondary paths. A secondary domain is kept only if its supporting units cover ≥ 25% of the item text (evidence-share gate). |

| Measured (v4) | Dev (81) | Held-out (64) | Gate / reference |
|---|---|---|---|
| Primary domain, exact match | 0.778 | 0.828 | ≥ 0.82; Gemma 0.840 / 0.859 |
| Primary domain, auto-decided items only | 0.808 | 0.852 | |
| Agreement with Gemma, out-of-fold (5-fold) | 0.854 | | |
| D00 gate AUC (out-of-fold) | 0.9835 | | |
| Auto-D00 precision (out-of-fold) | 0.877 | | target 0.98 |
| Secondary domains: precision / recall | 0.543 / 0.322 | | target 0.85 precision |

**Verdict.** Primary domain is within noise of the Gemma teacher and meets the gate on held-out. Two gates cannot be met because of the reference, not the model: the D00 target of 0.98 (Claude and Gemma agree on only 5 of 11 D00 items) and secondary precision 0.85 (even Claude-vs-Claude only gets 0.61). No in-scope item was auto-dropped as D00 on dev.

### Task 3. Sub-classification (topic, category, subtopic) and dynamic themes

The plan is a **hybrid**: supervised heads for the known hierarchy, plus unsupervised themes for what the hierarchy does not cover.

| Part | Approach / model | Measured |
|---|---|---|
| **Topic** (about 38 classes) | Masked head on frozen BGE-M3 (as in task 2) | Exact match given the domain: **0.841 dev, 0.868 held-out** |
| **Category** (105 classes) | Head learned mainly from filtered legacy rows | **0.870 accuracy** given the topic, macro-F1 0.826 |
| **Subtopic** | Head, only for the 161 of 297 subtopics with ≥ 100 rows | **0.749** on those subtopics |
| **Dynamic themes** (unsupervised) | Per-domain BERTopic (UMAP + HDBSCAN + c-TF-IDF) on BGE-M3 vectors (`cls/themes.py`); each theme is linked to the nearest known topic or flagged EMERGING | **Built.** Check on train items against the silver topics: mean NMI 0.30, Hungarian-mapped accuracy 0.40 (supervised heads: 0.84 to 0.87), so the hybrid design stays. Stream Nov 7 to 20: 35 themes in 5 domains (4 domains have under 30 items and are skipped); 19 flagged EMERGING with an uncalibrated threshold (too many); terms are generic and Gemma has not named them. |
| Earlier, separate topic work | Frozen-BGE-M3 5-seed ensemble, 37 topics + D00 | Macro-F1 0.8875 on its validation set, silver labels, somewhat optimistic |

**Verdict.** The supervised part is at the Gemma/legacy label ceiling. The unsupervised themes are built but rough (threshold and naming still to do).

### Task 4. Fixed entity extraction (date, initiator, initiator location, target, target location) and dynamic entities

**Fixed entities (the actor frame of the item's main event)**

| | |
|---|---|
| **Approach** | A span model proposes *initiator / target / location / date* spans (the item text is prefixed by its headline and summary as the "main event"). An optional role verifier re-scores each candidate actor span. A location is attached to each actor by rules first (location written inside the name, demonym such as "Iranian" means Iran) and then by a pair linker. If no date is in the text, the article **publish date** is used. |
| **Models** | GLiNER-large (fine-tuned from the clean DEE entity model), DeBERTa-v3-base **pair linker** (actor, location), DeBERTa-v3-base **role verifier** (initiator / target / none), rules and gazetteer. |
| **Training data** | Gemma frames (3,544 items; relabelled this session with 2 samples per item), ACLED notes (distant supervision), RAMS, WikiEvents, DocEE. |

| Measured on dev (81 items, CI about ±0.07) | Initiator F1 | Target F1 | Initiator-location recall | Target-location recall | Date F1 |
|---|---|---|---|---|---|
| **GLiNER v1 + linker (in production)** | **0.680** | **0.459** | 0.82 | 0.61 | 0.73 |
| GLiNER v2 (new labels, DocEE), no role verifier | 0.646 | 0.438 | 0.88 | 0.67 | 0.74 |
| GLiNER v2 + role verifier, re-tuned thresholds | 0.699 | 0.452 | 0.79 | 0.67 | 0.74 |
| Gemma, 2 samples, union (the teacher) | 0.747 | 0.598 | 0.86 | 0.69 | |
| Claude-sonnet vs Claude-opus (reference ceiling) | 0.774 | 0.673 | | | |
| Held-out key-entity recall (v1) | 0.62 initiator | 0.54 target | | | |
| ACLED random-sample test (v1) | 0.93 | 0.72 | | | 1.00 |

Role verifier alone: macro-F1 0.689 (initiator 0.79, target 0.59, none 0.69). Date and location by publish-date fallback: you chose not to over-focus on dates.

**What was tried, with results**
- Adding more ACLED and MAVEN-Arg did not help; DocEE raised initiator F1 (0.708 in a short run).
- A free-generation Gemma annotator with retrieved examples missed its acceptance bars (target 0.628 vs 0.63, initiator 0.715 to 0.744 vs 0.76), so the plain 2-sample relabel was used.
- Verifying uncertain actors by yes/no questions: target F1 0.598 to 0.608 (small).
- The retrained GLiNER v2 did **not** beat v1, and neither did v2b (Gemma-verified labels): v2b + role verifier initiator 0.634, target 0.438 (without the role verifier 0.619 / 0.417), held-out recall 0.533 / 0.667.
- **Cheap inference fixes** (sliding windows for long items, co-actor list split, actor cap 5), dev 81 items: none adopted. Windows find more targets (never proposed 29 down to 20) but add false positives (target FP 47 up to 56); list split and cap change F1 by less than 0.01. v1 0.680 / 0.459 becomes at best 0.672 / 0.467; v2 + role 0.699 / 0.452 becomes 0.682 / 0.472.
- **Error analysis (target role):** of 68 missed reference targets, 39 (57%) are also missed by Gemma, so they are ambiguous or reference-convention cases; only 29 are learnable.
- **Routing study:** sending the student's least-confident items to Gemma is no better than sending random items. Routing on disagreement between the student and one Gemma call sends 72% (v1) to 78% (v2) of items to Gemma, so it saves nothing (0.756 / 0.594). One Gemma call for every item gives 0.743 / 0.585; two calls 0.747 / 0.598; Gemma alone beats every mix.
- **Gates (T3):** initiator ≥ 0.73 (v1 0.68: not met), date ≥ 0.72 (met), target ≥ 0.50 (0.46: not met), zero grounding violations (met). The student misses two gates; Gemma alone would meet both.

**Dynamic entities (casualties, weapons, vessels, money, groups, and so on)**

| | |
|---|---|
| **What and how** | The existing, separately trained DEE entity model (GLiNER-large "M2", `t2_m2_s1`, 98 entity types) run on the item with per-domain label tables and per-type thresholds, in overlapping windows. **No new training.** Outputs types such as `HRM_KILLED`, `HRM_WOUNDED`, `AMT_MONEY`, `WPN_*`, `LOC_MARITIME`. |
| **Why we extract them (purpose)** | (1) **Severity**: casualties, money, tariffs, weapon class and area sizes are scored as severity factors. (2) **Event grouping**: casualty compatibility and actor/place overlap are features that help decide whether two reports are the same event. (3) **Dynamics**: cumulative casualties and spread over time. (4) **Analyst detail**: the facts that make an event card useful. |
| **Focus** | The fixed 5-entity frame is the core product and is scored. Dynamic entities are supporting evidence, mainly for severity. |
| **Measured** | The model's own sentence-level score: F1 about 0.63 dev (about 0.55 micro F1 on its fold-0 article test). **Item-level accuracy on this project's data was not measured** (no gold). Casualty counts for severity are parsed by a separate rule-based, context-aware parser (it ignores historical and cumulative totals); it is tested only by sanity checks. |

### Task 5. Event grouping (same event reported by different articles)

| | |
|---|---|
| **Approach** | MinHash de-duplication of near-identical copies, then **blocking** (domain-set overlap, publication date within 1 day, FAISS top-50 nearest neighbours on BGE-M3), then a **pair score**, then **average-linkage clustering with cannot-link constraints** (two items of the same article never merge), and the event label is the consensus of members. Uncertain pairs near the threshold can be checked by the Gemma "same event" prompt. |
| **Models** | BGE-M3 embeddings, the pretrained **bge-reranker-v2-m3** (not fine-tuned) as a feature, and a pair scorer. The scorer is a hand-set **rule score** (threshold 0.55) because only a few real positives exist; LightGBM and logistic modes exist and need ≥ 300 labelled pairs. |
| **Data for evaluation** | 1,277 Gemma-labelled real pairs (91 same-event); 221 of them re-checked blind by Claude (Sonnet, headline + summary), giving **65 same-event pairs after adjustment**; 1,400 synthetic pairs (train only). |

| Measured | Value |
|---|---|
| Stream run (Nov 7 to 20): 860 items, 549 dated, 392 candidate pairs | 536 events, only **10 multi-article events** |
| **Claude pair audit** of 218 pairs (88 Gemma positives + 130 hardest Gemma negatives) | Claude confirms 55 of 88 Gemma positives (62%); 8 of the 130 hardest Gemma negatives are same-event (6%); 26 of Claude's 63 "same" pairs are syndicated copies |
| **5-fold cross-validation, cleaned labels in training and test (65 positives)**: BGE-M3 cosine | AUC 0.969, AP 0.777, best F1 0.707, precision at recall 0.8: 0.46 |
| Same: fine-tuned bge-reranker (longer text, real pairs x3) | AUC 0.921, AP 0.753, F1 0.704, precision at recall 0.8: 0.57 |
| Same: rank-average blend of fine-tuned and cosine | AUC 0.960, AP 0.787, F1 0.733, precision at recall 0.8: 0.55 |
| Same: fine-tuned + 5,000 human-curated WCEP pairs | AUC 0.884, AP 0.734, F1 0.721, precision at recall 0.8: 0.21 (WCEP did not help) |
| **Production rule score** on the pipeline's own candidate pairs (389 labelled, 28 Claude-adjusted positives) | AUC 0.991, AP 0.929, best F1 0.852 (cosine alone: AP 0.887); at the production threshold 0.55: precision 0.95, recall 0.71 of the candidates it sees |
| **Blocking recall** (1-day date-gap rule plus the other candidate rules) | Only **44%** of the 64 real same-event pairs are proposed as candidates; overall recall at threshold 0.55 is about 31% |
| **Relaxing the blocking date gap** (stream replication, `group/gap_study.py`): 1 / 2 / 3 / 4 days | blocking recall 41% / 53% / 56% / 61%; true pairs found at the threshold 18 / 23 / 24 / 24, precision 0.95 to 0.96 with one false positive among labelled candidates |

**Verdict.** The production rule score ranks the pairs it sees well (precision 0.95), and no trained scorer beats plain cosine by more than noise on 65 positives. The real loss is upstream: **blocking drops about half of the real pairs**, mostly because reports of one event are published 2 or more days apart. Relaxing the gap to 2 or 3 days finds 5 to 6 more real pairs (about +30% recall) at the same precision. An earlier blend figure of AP 0.84 used the cleaned labels for testing only and should not be quoted. Nothing is deployed: the production scorer and `gap_days` are unchanged.

### Task 6. Tracking the same event across the timeline (storylines)

| | |
|---|---|
| **Approach** | Build an **event graph**: link score `= (w_actor·actor Jaccard + w_loc·place match + w_topic·topic match + w_emb·embedding cosine + w_prior·"points back" cue such as "again", "latest", "in response") × exp(−Δt/τ_domain)`. Detect communities with **Leiden**, keep **persistent story IDs** across days by Jaccard matching to the previous run, split each story into **phases** (onset, escalation, peak, de-escalation, dormant) with **ruptures** change-point detection on its daily volume. Optional Gemma story title and summary. |
| **Models** | Algorithms only (Leiden, ruptures); no training. |
| **Measured** | The Nov 7 to 20 stream produced **24 stories from 57 event links**. **No accuracy figure exists**: the dev set has too few multi-article events (7 of 579 items), and there is no human-labelled storyline reference. Persistence of story IDs across days and phase logic work by construction and by inspection. |

### Task 7. Severity of each event per domain

| | |
|---|---|
| **Approach** | A transparent rubric, per domain (nine rubrics): `S = 100 × certainty × Σ w·factor / Σ w`, plus hard floors for catastrophic facts, mapped to levels 1 to 5. Factors: action intensity (a 1-to-5 table), casualties (context-aware parser), money and tariffs, crowd or area size, weapon class, actor rank, location sensitivity, chokepoint or critical sector. **Attention** `A` = percentile of unique sources and mentions; **priority** `P = 0.7 S + 0.3 A` with an escalation boost. Weights are fitted by **Bradley-Terry** on 1,130 consistent Gemma pairwise "which is more severe" judgements. |
| **Models** | A rule rubric plus a small Bradley-Terry fit; no neural training. |

| Measured | Value |
|---|---|
| Pairwise agreement, 5-fold CV (non-tie pairs) | rubric weights 0.744, fitted weights **0.797** |
| Held-out pair agreement | 0.744 to 0.788 after fitting |
| Rank stability under ±20% weight perturbation | 0.996 |
| Monotonicity checks (more deaths, more money: S never decreases) | pass |
| Correlation with ACLED fatalities (proxy, notes to S) | Spearman 0.66 |
| Gemma pairwise labels used | 1,350 pairs, 83.7% order-consistent |

**Verdict:** decent and explainable, but "ground truth" is Gemma's judgement and an external proxy; there is no expert severity rating.

### Task 8. Acceleration, velocity and other metrics

| | |
|---|---|
| **Approach** | Per entity (event, story, actor, location, domain) daily series: items and unique sources per day, **velocity** = change in the exponentially weighted moving average, **acceleration** = change in velocity, **Kleinberg bursts** and burst z-score, spread (new places and actors, dispersion radius), cumulative casualties, persistence and half-life, cross-domain spillover, contestation (claimed vs confirmed), lead/lag by source tier, and a 7-day outlook (a small ETS model). |
| **Models** | Statistical algorithms only (pandas, numpy, scipy, own ETS code); no training. |
| **Measured** | Backtest on ACLED daily series for known crises: **8 of 10 spikes flagged within ±3 days**. Series are continuous across the 14-day stream by construction. |

## 4. Summary table

| # | Task | Model / algorithm | Key measured score (vs reference) | Status |
|---|---|---|---|---|
| 1 | Distinct news items | ModernBERT-large tagger | boundary F1 0.944 dev / 0.975 held-out | At Gemma level |
| 2 | Domain D00 to D09 | Frozen BGE-M3 + heads, D00 gate | primary 0.778 dev / 0.828 held-out; D00 precision 0.877 | At teacher level; D00 and secondary gates capped by label noise |
| 3 | Topic, category, subtopic, themes | Same heads (topic, category, subtopic) + BERTopic themes | topic 0.84 / 0.87, category 0.87, subtopic 0.75; themes NMI 0.30 | Supervised OK; themes built, need tuning |
| 4a | Fixed entities | GLiNER-large + DeBERTa linker + role verifier + rules | initiator 0.68, target 0.46, init-loc 0.82, tgt-loc 0.61 | 2 of 4 gates missed; retrains, inference fixes and routing gave no gain; Gemma alone 0.75 / 0.60 |
| 4b | Dynamic entities | Existing DEE GLiNER (98 types), no new training | not measured at item level | Used as severity and grouping inputs |
| 5 | Event grouping | BGE-M3 + reranker + rule scorer + clustering | rule score precision 0.95 on its candidates; cosine AP 0.78; fine-tuned not better; blocking proposes only 44% of real pairs | Limited by blocking and data |
| 6 | Storylines over time | Event graph + Leiden + ruptures | none (no reference) | Built, not accuracy-tested |
| 7 | Severity per domain | Rubric + Bradley-Terry weights | pair agreement 0.79; ACLED Spearman 0.66 | Explainable, proxy-validated |
| 8 | Velocity, acceleration | EWMA, Kleinberg, ETS | 8 of 10 spikes within ±3 days | Works on backtest |

## 5. Why some scores cannot be pushed much higher

- **The reference limits the test**: two Claude models only agree 0.77 / 0.67 on actors and 0.61 on secondary domains.
- **A student cannot beat its teacher**: Gemma labels reach 0.75 / 0.60, and the entity student sits at 0.68 to 0.70 / 0.46.
- **Few real positives, and blocking**: grouping has only 65 same-event pairs after the Claude check, a fine-tuned model could not beat cosine on them, and blocking drops about half of the real pairs before scoring.

## 6. Improvements, by task, with the method

| Task | Improvement | Method | Expected effect |
|---|---|---|---|
| **All** | **Create a small human-checked gold set** | Use the annotator tool (`/home/sherya/Sharan/dee_annotator`, port 8890) to check about 300 items: segmentation, domain, actor frame, same-event pairs | Makes every score a true accuracy and lifts the ceiling; the single most valuable step |
| 1 | More real multi-item test articles; threshold calibration | Collect roundup articles for dev; tune the link threshold | Tighter estimate; multi-item score 0.69 may rise |
| 2 | Better D00 and secondary labels | Add the hard D00 cases from the audit to training, use Gemma review band on the uncertain 15%, calibrate per-label thresholds, optionally a larger or LoRA-tuned encoder if a gate still fails | D00 precision 0.88 toward 0.92 or higher; limited above that by label noise |
| 3 | Tune the dynamic themes | Calibrate the EMERGING threshold on held-out days, merge tiny themes, have Gemma name each theme (about 40 short calls), run on a longer stream so D04 to D08 have enough items | A usable emerging-theme list with fewer false flags |
| 4a | **Use Gemma two-sample extraction for entities** (kept optional, you chose to leave the daily run unchanged) | Gemma for every item, or GLiNER only as fast fallback; first validate on about 300 hand-checked items | About +0.07 initiator and +0.14 target against v1 |
| 4a | Better reference and span handling | Recheck role conventions with the gold set; list-of-co-actors policy; train with partial-annotation masks (done) | Shrinks the reference-noise share of errors |
| 4b | Measure it | Hand-check about 100 items for casualty, money and weapon facts | Gives a real accuracy number |
| 5 | **Relax blocking, then more real positives** | Set the blocking date gap to 2 to 3 days (`gap_days` in the `candidate_pairs` call of `group/run_daily.py`, currently 1); consider a lower threshold (0.3 gave precision 0.91 and recall 0.75 on the candidates); then collect more stream days and Gemma-label uncertain pairs; fine-tune only at 300 or more positives | About +30% recall at the same precision (measured on 65 positives); fine-tuning gains stay small |
| 6 | Evaluate with a human storyline reference | Label about 30 story links; compare Leiden settings and `τ_domain` | Gives the first accuracy figure |
| 7 | Expert severity ratings | Have analysts rank about 200 event pairs; refit the Bradley-Terry weights; compare with ACLED | Replaces Gemma judgement as ground truth |
| 8 | Longer streams | Run ≥ 60 days; backtest against more labelled crises; tune EWMA span and burst thresholds | Steadier estimates of spike detection |

## 7. Open items right now

- GLiNER v2b was evaluated and does not beat v1; v1 stays in production.
- The grouping cross-validations are finished; the kept model is `store/grp_pair_ce_v2`. Nothing is deployed.
- Decision needed: change the blocking date gap in the daily run from 1 to 2 or 3 days. Measured (see task 5), not applied.
- Not done: 15-item manual spot-check of relabelled items; ACLED random-sample test on a new model; Gemma naming of the sub-themes; any quality figure for story names and summaries; the Claude steps for extraction-prompt rules and ambiguous D00 items (on hold because of the token cap); the Qwen LoRA student (deferred).
- Daily run, `store/ext_gliner/final`, `store/ext_link`, `store/ext_thresholds.json` and the grouping scorer are unchanged.
