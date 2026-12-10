# Chatbot source score

Every source cited in a chatbot answer (News, Social and Hybrid modes) gets a **source score**
between 0 and 1. It appears as a coloured indicator next to the source in the Sources list under
the answer: a green/yellow dot (section 6). By default the colour shows how well the source backs the
answer; the number described below is calculated but not shown. The score combines three things:

1. how closely the source matches the question,
2. how trustworthy the publisher is, and
3. whether other independent outlets back up the same statement in the answer.

Code: `backend/unified_chat/source_score.py` (calculation), `backend/unified_chat/synthesis.py`
(attaches the score to each citation), `src/layout/UnifiedSources.jsx` (the chip).

---

## 1. The formula

### News sources (news articles and SATP records)

```
score = relevance^0.75 × trust^0.25 × corroboration
```

### Social media posts

```
score = relevance
```

All social media sources count as trusted, and a social post cannot corroborate a news article, so
the trust and corroboration factors do not apply to social posts.

The result is rounded to two decimals and clamped to the range 0–1.

---

## 2. The three factors

### Relevance (0–1)

How well the source matches the question, scored by the **bge-reranker** cross-encoder. The
reranker reads the question and the source text together and returns a probability that the source
answers the question.

| Source | What the reranker reads | Scored against |
|---|---|---|
| News article | each retrieved passage of the article | the sub-query that retrieved it; if several passages or sub-queries matched, the best score is kept |
| SATP record | up to 1,200 characters of the record (retried at 600 if the reranker rejects the length) | each search sub-query; the best score is kept |
| Social post | up to 400 characters of the post | the sub-query that found it; if several found it, the best score is kept |

A complex question is split into several focused sub-queries, which is why each source is scored
against the sub-query that found it rather than against the whole question.

### Trust (news only)

| Publisher | Trust |
|---|---|
| Curated trusted news feeds (`scraped_articles_trusted`) | 1.0 |
| SATP (South Asia Terrorism Portal) | 1.0 |
| Any other news outlet | 0.6 |
| Social media (all platforms) | treated as trusted; the factor is not applied |

### Corroboration (news only)

The answer is split into sentences. For each cited news source, the system counts how many
**distinct news outlets** are cited in the same sentence as it, the source itself included. Several
articles from the same outlet count once. Social posts in the same sentence are not counted,
because a social post repeating a news story is not independent confirmation.

| Distinct outlets cited in the same sentence | Corroboration |
|---|---|
| 1 (cited alone) | 0.85 |
| 2 | 0.93 |
| 3 or more | 1.00 |

If a source is cited in several sentences, its outlet count combines all of them.

---

## 3. Why the formula has this shape

- **Multiplying, not adding.** Because the factors multiply, a source that barely matches the
  question cannot score high on trust alone. A trusted outlet with weak relevance still gets a low
  score.
- **Relevance weighs most.** The exponents 0.75 and 0.25 make relevance the dominant factor.
  - The trust gap is modest: an untrusted outlet's score is about 12 % lower than a trusted
    outlet's with the same relevance (0.6^0.25 ≈ 0.88).
  - Relevance is softened a little: 0.9 counts as 0.92, 0.5 as 0.60, 0.2 as 0.30.
- **Corroboration rewards confirmation.** A statement backed by three or more independent outlets
  keeps its full score. A statement resting on a single outlet loses 15 %.
- **The ceiling for a lone source is 0.85.** A news source cited on its own cannot score above
  0.85, however relevant and trusted it is. Reaching the top of the scale needs confirmation from
  other outlets.

---

## 4. Score bands (chip colour)

| Band | Score |
|---|---|
| High | 0.75 and above |
| Medium | 0.50 to 0.74 |
| Low | below 0.50 |

---

## 5. Worked examples

### News

| # | Situation | Relevance | Trust | Outlets in sentence | Calculation | Score | Band |
|---|---|---|---|---|---|---|---|
| 1 | Trusted feed, strong match, cited alone | 0.92 | 1.0 | 1 | 0.92^0.75 × 1.0^0.25 × 0.85 | **0.80** | High |
| 2 | Same article, confirmed by two other outlets | 0.92 | 1.0 | 3 | 0.92^0.75 × 1.0 × 1.00 | **0.94** | High |
| 3 | Same match from an outlet not on the trusted list, cited alone | 0.92 | 0.6 | 1 | 0.92^0.75 × 0.6^0.25 × 0.85 | **0.70** | Medium |
| 4 | Trusted feed, good match, one other outlet agrees | 0.80 | 1.0 | 2 | 0.80^0.75 × 1.0 × 0.93 | **0.79** | High |
| 5 | Other outlet, good match, cited alone | 0.80 | 0.6 | 1 | 0.80^0.75 × 0.6^0.25 × 0.85 | **0.63** | Medium |
| 6 | Trusted feed, weak match, but three outlets agree | 0.40 | 1.0 | 3 | 0.40^0.75 × 1.0 × 1.00 | **0.50** | Medium |
| 7 | Other outlet, weak match, cited alone | 0.40 | 0.6 | 1 | 0.40^0.75 × 0.6^0.25 × 0.85 | **0.38** | Low |
| 8 | Trusted feed, poor match, three outlets agree | 0.15 | 1.0 | 3 | 0.15^0.75 × 1.0 × 1.00 | **0.24** | Low |
| 9 | SATP record, moderate match, cited alone | 0.30 | 1.0 | 1 | 0.30^0.75 × 1.0 × 0.85 | **0.34** | Low |

What the examples show:

- **Examples 1 → 2:** independent confirmation lifts a strong source from 0.80 to 0.94.
- **Examples 1 → 3:** the same match from an outlet not on the trusted list drops a band, from
  0.80 to 0.70.
- **Example 8:** a trusted publisher and three agreeing outlets cannot rescue a source that does
  not match the question.

### Social media

| # | Situation | Relevance | Score | Band |
|---|---|---|---|---|
| 10 | Post directly about the question | 0.88 | **0.88** | High |
| 11 | Post partly on topic | 0.55 | **0.55** | Medium |
| 12 | Post loosely related | 0.12 | **0.12** | Low |

### Corroboration counting: an example

Suppose the answer contains this sentence:

> Security forces reported six soldiers killed in the Kech district attack [N-001, N-004, N-007, S-002].

- **N-001** is from `dawn.com`, **N-004** from `thehindu.com`, **N-007** from `dawn.com` again,
  and **S-002** is a social post.
- The distinct news outlets are `dawn.com` and `thehindu.com`, so there are **2 outlets**: N-007
  adds nothing new, and S-002 is not counted.
- N-001, N-004 and N-007 all get corroboration **0.93**. S-002 is scored on its relevance alone.

---

## 6. What the chat shows: colours only

The chat shows **no number**, only a coloured dot per source. The env flag
`UNIFIED_CHAT_SOURCE_SCORE_DISPLAY` in `backend/.env` chooses what the colour means. The score above is
still calculated for every source; it is not displayed in the two colour modes. The setting also applies to
saved conversations when they are reopened.

| Value | Colour means | Number shown |
|---|---|---|
| `support` (default) | how well the source backs the sentences of the answer that cite it | no |
| `colour` | how relevant the source is to the question (rules below) | no |
| `score` | the 0–1 score with high / medium / low colours (section 7) | yes |

### Support mode (default)

After the answer is written, one LLM call sees every cited source next to the answer sentences that cite
it and grades it:

| Grade | Meaning | Dot |
|---|---|---|
| supported | the source states or directly shows what the sentences attribute to it | **green** |
| partial | the source backs part of it, or is on the topic without stating the cited claim | **yellow** |
| unsupported | the source does not back the sentences | **yellow** |

A **trusted news source** (curated trusted feeds, SATP) is **always green**, whatever its grade.

- A sentence citing several sources is judged per source, for the part that source is cited for.
- A social post is cited for what people posted: it supports "users said X" when the post says X, whether or
  not X is true.
- A trusted news source (curated trusted feeds, SATP) is always green and carries a **"T"** in its dot. Its
  grade is still shown in the hover text.
- Hover text: "Supports the answer", "Partly supports the answer" or "Does not clearly support the answer"
  (prefixed "Trusted source ·" for trusted news).
- The grading adds about 3 s after the answer has been written; the colours arrive with the final answer.
- If grading fails (timeout, model error), that answer falls back to the relevance colours below.

Example: for "Militants ambushed a convoy in Kech, killing six soldiers [N-001, N-003]", an article
reporting six deaths (N-001) is green, and an article confirming the attack without casualty figures (N-003)
is yellow.

Why support rather than relevance: the reranker's relevance values are not comparable across questions. For
broad questions they collapse (on-topic posts about China scored 0.0001–0.0004, the same as unrelated text),
while unrelated text that shares a word can score high ("Bla Bla Bla" 0.16 for "BLA claims"). Checking the
claim against the cited text is the standard way to judge a citation.

### Colour mode (relevance)

| Source | Green | Yellow |
|---|---|---|
| Trusted news (curated trusted feeds, SATP) | always (with a "T") | — |
| Other news | relevance ≥ 0.50 | relevance below 0.50 |
| Social media | relevance ≥ 0.10 | relevance below 0.10 |

Social posts get a lower threshold because the reranker gives them much lower values than news articles
(recently cited sources: median 0.84 for news, 0.15 for social posts). The thresholds can be changed with
`UNIFIED_CHAT_RELEVANT_NEWS` and `UNIFIED_CHAT_RELEVANT_SOCIAL`. A source with no relevance shows no dot,
unless it is a trusted news source.

---

## 7. What the chip shows (score mode)

- **Chip text:** the score with two decimals, e.g. `0.79`. News sources from a trusted publisher
  also show ` · Trusted`. Social posts never show the label, since all social sources count as
  trusted.
- **Hover text:** the breakdown, for example:
  - News: `Source score 0.79 · Relevance 0.80 · trusted source · backed by 2 outlets in the answer`
  - News, untrusted: `Source score 0.63 · Relevance 0.80 · not on the trusted list`
  - Social: `Source score 0.88 · Relevance 0.88`

The "backed by N outlets" part appears only when N is 2 or more.

---

## 8. When no score is shown

A source gets **no chip** when it has no reranker relevance, for example because:

- the reranker was unavailable or timed out for that request, or
- the reranker scored only part of the social posts.

In those cases the sources are ordered by a fallback method (reciprocal rank fusion), whose numbers
are on a different scale from reranker probabilities. A chip from that scale would be misleading, so
none is shown.

Social posts with a complete rerank below **0.05** relevance are removed before the answer is
written, so a cited social post always has a relevance of at least 0.05.

---

## 9. API representation

Each citation in the chatbot response carries a `score` field:

```json
{
  "id": "N-001",
  "source": "news",
  "title": "...",
  "url": "...",
  "score": {
    "value": 0.79,
    "band": "high",
    "relevance": 0.8,
    "trusted": true,
    "outlets": 2,
    "support": "supported",
    "display": "support",
    "colour": "green"
  }
}
```

| Field | Meaning |
|---|---|
| `value` | the source score, 0–1, two decimals |
| `band` | `high`, `medium` or `low` |
| `relevance` | the reranker relevance, two decimals |
| `trusted` | `true` for trusted news publishers and for every social post |
| `outlets` | news only: distinct outlets cited with this source in a sentence (minimum 1); `null` for social |
| `support` | support mode: `supported`, `partial` or `unsupported` |
| `display` | `support`, `colour` or `score`, from `UNIFIED_CHAT_SOURCE_SCORE_DISPLAY` |
| `colour` | support and colour modes: `green` or `yellow` |

`score` is `null` when no relevance is available (section 8), except a trusted news source in colour mode.

---

## 10. Constants

| Constant | Value | Meaning |
|---|---|---|
| `RELEVANCE_WEIGHT` | 0.75 | exponent on relevance |
| `TRUST_WEIGHT` | 0.25 | exponent on trust |
| `TRUST_OTHER_NEWS` | 0.6 | trust of a news outlet not on the trusted list |
| `CORROBORATION` | 1 → 0.85, 2 → 0.93, 3+ → 1.0 | factor by distinct outlets in the sentence |
| `BANDS` | high ≥ 0.75, medium ≥ 0.50 | chip colour thresholds |
| Social relevance floor | 0.05 | social posts below this are dropped (complete rerank only) |
| SATP relevance floor | 0.05 | SATP records below this are not used |
| `UNIFIED_CHAT_SOURCE_SCORE_DISPLAY` | `support` | `support` (dot by support), `colour` (dot by relevance) or `score` (number chip) |
| `UNIFIED_CHAT_RELEVANT_NEWS` | 0.50 | colour mode: relevance at or above which other news is green |
| `UNIFIED_CHAT_RELEVANT_SOCIAL` | 0.10 | colour mode: relevance at or above which a social post is green |

### Design references

The multiplicative combination follows source-reliability-prior and multiplicative-gate designs
for retrieval-augmented generation (arXiv 2607.22584; VG-RAG). The corroboration factor follows
the independent-confirmation idea in ClaimTrust (arXiv 2503.10702).
