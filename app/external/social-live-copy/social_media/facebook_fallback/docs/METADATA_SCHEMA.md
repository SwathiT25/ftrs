# Metadata schema — consolidated Facebook post metadata

Source of truth: `schema/consolidated_facebook_metadata_schema.json` (your uploaded file, unchanged).
Every record is validated against it at the end of each run. Example: `output/sample_record.json`.
**Unavailable values are `null` / `[]` — nothing is ever invented.**

## Fields (44)

| Field | Meaning / how it is filled |
|---|---|
| `id` | System record id (`fbr_…`, hash of source + post_id). Distinct from `post_id` |
| `url` | Clean post permalink |
| `timestamp` | Publication time, ISO-8601 UTC. Only from an absolute timestamp; never from "2h" |
| `post_text` | Full post text, **stored once** (see de-duplication) |
| `reactions_count` | Total reactions shown |
| `reactions` | Breakdown `like love care haha wow sad angry` (null where not shown) |
| `comments_count` | Total comments shown by Facebook |
| `shares_count` | Shares |
| `post_id` | From the permalink (`pfbid…`/numeric); `text_<hash>` only if no permalink exists |
| `author_id` / `author_name` / `author_profile_url` | Publisher (id only for `profile.php?id=` profiles) |
| `attachments_type` / `attachments_url` / `attachments_captions` | **Parallel arrays** — index *i* of each, plus `media_items[i]`, describe the same attachment |
| `scraped_at` | When the post was last scraped (updated on every re-scrape) |
| `ingested_at` | When it was first written to the output file (never changes) |
| `keywords` | Matched keywords (from `keywords.json`) |
| `is_verified` | Publisher verified badge |
| `followers_count` / `following_count` | From the page header, when the publisher is the page itself |
| `followers_list` / `following_list` | Always `[]` — Facebook does not publicly expose these lists and they are not collected |
| `platform` | `"Facebook"` |
| `post_type` | `reel video photo link share status post` |
| `source_id` / `source_url` / `page_name` | Entry from `sources.json` |
| `author_profile_picture_url` | Publisher picture URL |
| `hashtags`, `mentions[{name,url}]`, `links_in_text` | Entities inside the text |
| `video_views_count`, `images_count`, `videos_count` | Counts (images count includes "+N" hidden photos) |
| `media_items[]` | `thumbnail_url`, `alt_text`, `video_files {sd, hd}` — aligned with the attachments arrays |
| `external_link`, `shared_post`, `event`, `group` | Link card / reshared post / event / group, or null |
| `comments[]` | All comments and replies: `comment_id`, `parent_comment_id`, `is_reply`, `depth`, `comment_url`, `text`, `published_text` ("3d"), `published_at`, `author{id,name,url,profile_picture_url,is_verified}`, `reactions_count`, `replies_count`, `media[]` (images / videos / GIFs / stickers inside the comment), `mentions[]` |
| `matched_keyword_ids`, `category` | Keyword ids and their categories |
| `extraction` | `detail_page_visited`, `logged_in`, `comments_status` (`not_requested none complete partial unavailable`), `comments_extracted_count`, `counts_abbreviated`, `warnings`, `updated_at` |

`attachments_captions` stays `null` per attachment: Facebook's auto-generated alt text ("May be a graphic of text") is
not a caption, so it is kept in `media_items[].alt_text` instead.

## De-duplication rules (why each fact appears once)

| Problem seen in the output | Cause | Fix |
|---|---|---|
| `post_text` repeated | several message nodes matched; their text was concatenated | only the outermost message node is read, identical texts dropped, and any `A + A` repeat is collapsed |
| Same image URL listed twice | one picture served under URLs that differ only in `?oh=…&_nc_gid=…` | media identity = URL path (query ignored); widest variant kept; `images_count` corrected |
| Video poster counted as an image | the poster frame is also an `<img>` | poster frames are not added as images |
| Repeated hashtags / mentions / links / keywords | merged lists | all lists de-duplicated |
| Duplicate comments | same comment captured under two ids | de-duplicated by id and by (author, text, media, parent) |
| Same post stored twice | different id/URL form, or re-run | key `(source_url, post_id)` **plus** `(source_url, text fingerprint)`; merged, never appended |
| Old output files | produced by earlier versions | repaired automatically when loaded (v1 and v2 formats are upgraded) |

## Downloaded media

Files go to `downloads/` (not in the JSON — your schema has no field for local paths):

```
downloads/manifest.json                                  what was saved, from which URL, status, size, sha256
downloads/posts/<NNN_page>/<post_id>/image_01.jpg        post images / video_02.mp4 ...
downloads/comments/<NNN_page>/<post_id>/<comment_id>/image_01.jpg
```
`manifest.json` links every file to `post_id` / `comment_id` / `url`. Each file is saved once; re-runs skip existing files.


## v4 additions (rules, no schema change)

* **`timestamp` is never null.** Exact (page data / tooltip) > estimated from visible text > scrape time. The quality is
  recorded in `extraction.warnings` (`timestamp estimated from '23h'`, `timestamp unavailable …`); no warning = exact.
* **`reactions`** is the per-type split. A type absent from a *complete* split (sum = `reactions_count`) is `0`;
  otherwise it stays `null` (Facebook did not tell us).
* **Keyword pipeline records:** `source_url` is always `https://www.facebook.com/search/posts/`, `source_id` is `null`,
  `page_name` = the author. `keywords` / `matched_keyword_ids` / `category` accumulate when several keywords find the same post.
* **Profile pipeline records:** every post of the profile is stored, even without keyword matches (`keywords` may be `[]`).
  Posts without caption have `post_text: null`.
* **Comments:** `published_at` exact when page data has it, else estimated from `published_text`.
  Emoji pictures appear in `comments[].media` as `type: "sticker"` (`alt_text` = the emoji) only when `DOWNLOAD_EMOJIS` is `True`.
