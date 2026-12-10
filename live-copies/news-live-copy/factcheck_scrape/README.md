# Fact-checker social scrape (self-contained; nothing here touches social_media/ or the shared DB)

Output: `../factcheckers.jsonl` (one JSON record per post, article-site schema + `platform`, `engagement`, `is_fact_check`).
Sources: green rows of `backend/Fact checkers.xlsx` (see `common.SOURCES`; red rows excluded).

- `vendor/` – read-only copies of the social_media scrapers (telegram, instagram, whatsapp), a Telegram session copy,
  an Instagram session copy (+ WARP proxy var only), a WhatsApp Chrome profile copy, **no DB credentials**. SECRETS: never commit/share.
- `run_telegram.py` (Telethon, vendored `_scrape_channel`), `run_instagram.py` (Playwright profile-grid scroll),
  `run_whatsapp.py` (Selenium, virtualised-list walk) -> `raw/*.jsonl`
- `llm_enrich.py` – Gemma (http://10.10.180.241:30004/v1) extracts claim / verdict / claimant per post -> `enrich_cache.jsonl`
- `common.py` – mapping; `python common.py` re-merges raw/ (+ cache) into ../factcheckers.jsonl (dedupe by id, 3-year window)

Refresh: run the three scrapers, `llm_enrich.py` (only new posts are sent), then `python common.py`.
Use `/home/sherya/rakshitha/fortress_env/bin/python -I`.

Limits: WhatsApp channels only serve ~30 days of history. Instagram image/video URLs are signed CDN links that expire.
verdict_* / claim for non-LLM fallbacks are heuristic; LLM output is marked in claim_basis / verdict_basis.

---

## `source_tier` values

| value | meaning | used for |
|---|---|---|
| `ifcn` | Organisation is (to our knowledge) a verified signatory of the **IFCN** (International Fact-Checking Network, run by the Poynter Institute; signatories commit to a Code of Principles: nonpartisanship, transparent sources/funding/methodology, open corrections). | Alt News, BOOM Live, Factly, Newschecker, India Today Fact Check |
| `government` | Fact-check / counter-disinformation unit of a government or the EU. Not an independent fact-checker. | PIB Fact Check, EUvsDisinfo |
| `osint` | Independent open-source investigations outfit; not an IFCN fact-checking signatory. | Bellingcat |

`ifcn` follows the value in the reference sample record. `government` and `osint` are labels chosen here (not taken from an
existing vocabulary). IFCN status was NOT checked against the live signatory list (it lapses/renews). Edit `ORGS` in `common.py`
and re-run `python common.py` to change them.

## Field reference for `factcheckers.jsonl` (one JSON object per line)

The first block matches the fact-check article schema. "always empty" fields exist only so the schema is identical to the
article-site records; social posts have nothing to put there.

### Identity / source
| field | contents |
|---|---|
| `id` | Unique key `<site>:<platform>:<native id>`. Native id = Telegram message number; Instagram shortcode (the part after `/p/` or `/reel/`); WhatsApp = first 16 hex chars of md5(channel + timestamp + text). |
| `site` | Organisation slug: `pibfactcheck`, `altnews`, `boomlive`, `bellingcat`, `factly`, `newschecker`, `indiatoday`, `euvsdisinfo`. |
| `org` | Organisation display name (from `Fact checkers.xlsx`). |
| `country` | ISO country of the organisation (not of the audience): `IN`, `NL` (Bellingcat), `EU` (EUvsDisinfo). |
| `source_tier` | `ifcn` / `government` / `osint` (see above). |
| `platform` | Where the post was scraped: `telegram`, `instagram`, `whatsapp`. *(extra field, not in article schema)* |
| `author` | Channel/account the post came from: Telegram handle, Instagram username, WhatsApp channel name. |
| `url` | Permalink of the post. Empty for WhatsApp (WhatsApp has no per-message link). |
| `lang` | ISO 639-1 language of the post text (`en`, `hi`, `te`, ...). Detected with langdetect; empty if the text is too short/absent (~41 records). |

### The claim and its verdict
Extracted by Gemma (`gemma-4-26b-a4b-it`) from the post text only; marked in the `*_basis` fields.

| field | contents |
|---|---|
| `title` | First non-empty line of the post text, max 200 chars. Often just a header such as "FAKE NEWS ALERT", which is why `claim` is separate. |
| `claim` | The specific claim/rumour that is being checked, as one self-contained sentence in the post's own language. Empty if the post is not a fact check (promo, news, tip, announcement). |
| `claim_basis` | How `claim` was obtained: `llm:gemma-4-26b-a4b-it`; `none` (post is not a fact check, claim intentionally empty); `post_first_line` (fallback, only for the ~39 posts with no text, so Gemma was not run). |
| `verdict_raw` | Shortest phrase copied from the post that states the verdict (e.g. "This claim is Misleading", "यह दावा फर्जी है"). Empty if the post states none. |
| `verdict_norm` | Normalised verdict: `FAKE` (false / fabricated / AI-generated / scam), `MISLEADING` (misleading, out of context, old media shown as new, partly false), `TRUE`, `UNVERIFIED`, or empty if the post gives no verdict. |
| `verdict_basis` | `llm:gemma-4-26b-a4b-it` when a verdict was found, otherwise empty. |
| `is_fact_check` | `true` if the post reports the checking of a specific claim. Present on every record Gemma processed. *(extra)* |
| `claimant` | Who made/spread the claim, when the post names them (person, page, channel, outlet). Often empty. |
| `rating_value` | Always empty (numeric rating field of article sites; not applicable). |
| `claim_date`, `claim_date_basis`, `claim_date_candidates` | Always `""`, `"none"`, `[]`: the date a claim originated is not extracted for social posts. |
| `claim_urls` | Always `[]`: URLs of the original claim are not extracted separately (see `links`). |

### Timestamps
| field | contents |
|---|---|
| `published` | Time the post was published, ISO 8601 in UTC. Telegram/Instagram: exact. WhatsApp: minute precision (taken from the displayed time in the browser, converted to UTC). |
| `modified` | Same as `published` (edit times are not available). |
| `scraped_at` | When this post was scraped, ISO 8601 UTC. |

### Content
| field | contents |
|---|---|
| `body` | Full post text (Telegram markdown `**bold**` and `[text](url)` removed). For Instagram this is the caption. |
| `description` | `body` cut to 300 chars. |
| `tags` | Hashtags found in the text, without `#` (e.g. `PIBFactCheck`, `FAKE`). |
| `categories` | Always `[]`. |
| `links` | External URLs found in the post: `[{"url": ..., "text": ""}]` (`text` is always empty). Telegram/Instagram: from the text; WhatsApp: from the message's link elements. |
| `images` | Instagram only: `[{"url", "alt", "caption", "role"}]`, first entry `role: "lead"`; carousels list every slide. **Signed CDN URLs that expire.** Empty for Telegram/WhatsApp (see `engagement`). |
| `videos` | Instagram only: `[{"url"}]` for videos/reels (also expiring URLs). Otherwise `[]`. |
| `lead_image` | URL of the first image, or `""`. |
| `social_embeds` | Always `[]`. |

### Engagement (`engagement` object, differs per platform) *(extra)*
| platform | keys |
|---|---|
| `telegram` | `views`, `forwards`, `has_media` (`photo` / `document` / empty) |
| `instagram` | `likes`, `comments` (may be null if hidden), `is_reel`, `pinned`, `location` |
| `whatsapp` | `media`: list of media kinds seen in the message (`image`, `video`, `document`, ...) |
