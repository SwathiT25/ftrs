# Facebook Monitor (v4) — two separate pipelines

| | **PIPELINE 1: profiles** | **PIPELINE 2: keyword search** |
|---|---|---|
| Input | `sources.json` (46 profile URLs) | `keywords.json` (175 keywords) |
| What it scrapes | **every** post available on each profile, with all data | Facebook search results for each keyword, **newest first** |
| Filter | none | posted in the **last 36 h** · returned by Facebook search · **not** from a profile listed in `sources.json` |
| Then, per post | opens the post: full metadata + all comments, downloads media | same |
| Output JSON | `output/profile_posts.json` | `output/keyword_posts.json` |
| Run log | `output/profile_log.json` | `output/keyword_log.json` |
| Downloads | `downloads/profile_posts/` | `downloads/keyword_posts/` |

Both use the same consolidated schema (`schema/consolidated_facebook_metadata_schema.json`).

## Run in VS Code with uv

1. Open the folder (**File → Open Folder…**), open a terminal (**Terminal → New Terminal**).
2. First time only:
   ```powershell
   uv sync
   uv run python -m playwright install chromium
   uv run python save_session.py          # log in fully in the window; it closes itself when done
   uv run python main.py login-check      # must print: LOGIN CHECK: OK - logged in
   ```
   (Windows blocks the browser? set `"browser_channel": "msedge"` in `config.json`, then log in again.)
3. Test each pipeline small:
   ```powershell
   uv run python main.py profiles --only 21 --max-posts 3 -v
   uv run python main.py search --limit 3 -v
   ```
4. Full runs:
   ```powershell
   uv run python main.py profiles         # PIPELINE 1: all posts of all URLs
   uv run python main.py search           # PIPELINE 2: all keywords, last 36 h
   uv run python main.py all              # both
   ```
   You can also use **Run and Debug** (▶) in VS Code: five ready-made entries are in `.vscode/launch.json`.
5. `Ctrl+C` once stops safely; everything collected so far is saved, and re-running continues without duplicates.

### Useful options
`--only 1 2 3` (profile ids) · `--max-posts N` (0 = all) · `--keywords navy "south china sea"` (text or id) ·
`--limit N` (first N keywords) · `--hours 12` · `--headed` · `--no-download` · `-v`

## Download switches (top of `main.py`)
```python
DOWNLOAD_MEDIA = True            # master switch: download images / videos at all
DOWNLOAD_POST_MEDIA = True       #   ... of the posts themselves
DOWNLOAD_COMMENT_MEDIA = True    #   ... of comments (images, videos, GIFs, stickers)
DOWNLOAD_EMOJIS = True           #   ... emoji pictures used in comments (one shared copy each)
```
Set any to `False` to stop that kind of download. Layout:
```
downloads/<pipeline>_posts/posts/<NNN_page>/<post_id>/image_01.jpg, video_02.mp4
downloads/<pipeline>_posts/comments/<NNN_page>/<post_id>/<comment_id>/image_01.jpg
downloads/<pipeline>_posts/emojis/v9_tabc_2_16_1f600.png      (each emoji once)
downloads/<pipeline>_posts/manifest.json                      (file ↔ post/comment/url)
```
Emoji also stay in the **text** of posts/comments as characters (😀).

## Timestamps are never null
Order of evidence: Facebook's exact creation time (page data) → exact time in the hover tooltip → the visible text
converted to a real UTC time (`23h`, `4 days ago`, `Yesterday at 3 PM`, `14 July 2026`, `Oct 27` …) → scrape time.
Anything that is not exact is marked in `extraction.warnings`, e.g. `"timestamp estimated from '23h'"` or
`"timestamp unavailable on the page - set to scrape time"`. An exact time always replaces an estimate on a later run.
Comments get `published_at` the same way (exact when the page data has it, otherwise estimated from `3d`).

## Where the data comes from (and why fields were null before)
For each post page the monitor reads **Facebook's own page data** (the JSON the page itself loads) first, and uses what is
visible on screen only as fallback:

| Field | Source order |
|---|---|
| `reactions` split (like/love/care/haha/wow/sad/angry) | page data → "Like: 5 people" labels → reactions dialog. A reaction missing from a *complete* split is stored as `0`; an incomplete split leaves it `null` |
| `reactions_count`, `comments_count`, `shares_count`, `video_views_count` | page data (exact) → visible text (may be rounded `1.2K`; flagged `counts_abbreviated`) |
| `timestamp` | see above |
| `author_*`, `is_verified` | page data → post header |
| video `sd`/`hd` files | page data → network capture |
| comment time / commenter id / picture | page data → comment DOM |
| `followers_count` | page header → page data |
| text with emoji | in-page reader keeps emoji characters |

Always empty by design: `followers_list`, `following_list` (not public), `attachments_captions` (Facebook has no caption
for most media; auto-generated alt text is in `media_items[].alt_text`).

## If a field is still `null`
Facebook changes its internal field names. Set `"debug_dump_posts": 3` (default 2) in `config.json` and run a small test;
the first posts are saved to `output/debug/post_*.html / _graphql.json / .png`. Send me those files and the field name
that is null — they show exactly what Facebook delivered, and the miner (`extractor/embedded.py`) can be adjusted in minutes.

## Troubleshooting
* **`LOGIN CHECK: NOT logged in`** → `uv run python save_session.py`, finish every security screen; use a dedicated account.
* **Login page in `output/debug/`** → session rejected: delete `auth/`, log in again, test with `--headed`.
* **`no posts found:` line** → read the `url=… title=… articles=…` details in that line and the `empty_*.png` screenshot.
* **Keyword search finds nothing** → search needs a login; test one keyword in the visible browser:
  `uv run python main.py search --keywords "SIPRI" --headed -v`.

## Notes
* All times are UTC. Counts shown as `1.2K` are approximate unless page data supplied the exact number.
* Commenter names/URLs are personal data: keep outputs private; `"anonymize_commenters": true` hashes them.
* Automated scraping is restricted by Facebook's Terms; the Graph API is the permitted route for Pages you administer.
