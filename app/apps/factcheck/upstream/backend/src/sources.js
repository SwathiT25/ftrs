// What is read from the source databases and how each row is mapped. All SQL is SELECT-only (see pg.js).
import { clean, dupKey, domainOf, isoOrNull, normLang, safeUrl, scriptLang } from './text.js';

// ---- fact-checks (factchecker_db.fact_checks) ----------------------------------------------------------------------------

export const FC_COLUMNS = `id, site, platform, org, country, source_tier, url, lang, title, claim, verdict_raw, verdict_basis, verdict_std,
  is_fact_check, published, claim_date, left(description, 600) AS description, left(body, 1800) AS body, lead_image, title_en, claim_en,
  updated_at::text AS updated_txt`;

const BARE_DOMAIN = /^(https?:\/\/)?[a-z0-9][a-z0-9.-]*\.[a-z]{2,}\/?$/i;
const usable = (t) => { const s = String(t || '').trim(); return !!s && !BARE_DOMAIN.test(s); };
const RATINGS = new Set(['FAKE', 'MISLEADING', 'LEGIT']);

export function mapFactcheck(r, now = new Date()) {
  if (r.is_fact_check === false) return null;
  if (!usable(r.title) && !usable(r.claim)) return null;
  const std = String(r.verdict_std || '').toUpperCase();
  const rating = RATINGS.has(std) ? std : 'UNRATED';
  const basisRaw = String(r.verdict_basis || '');
  const ratingBasis = rating === 'UNRATED' ? 'none' : basisRaw === 'claimreview' ? 'fact_checker' : 'auto';
  let published = r.published instanceof Date ? r.published : null;
  if (published && published.getTime() > now.getTime() + 86400000) published = null;
  const title = clean(r.title, 400), claim = clean(r.claim, 600);
  const titleEn = clean(r.title_en, 400), claimEn = clean(r.claim_en, 600);
  const summary = clean(r.description, 320) || clean(r.body, 320);
  const site = String(r.site || '').toLowerCase() === 'pibfactcheck' ? 'pib_factcheck' : String(r.site || '').toLowerCase();
  return {
    id: String(r.id), org: clean(r.org, 120) || site, site, channel: String(r.platform || 'web').toLowerCase(),
    country: clean(r.country, 8) || null, tier: clean(r.source_tier, 30) || null, url: safeUrl(r.url),
    lang: normLang(r.lang) || scriptLang(title + ' ' + claim), title, claim, title_en: titleEn, claim_en: claimEn,
    rating, rating_raw: clean(r.verdict_raw, 300), rating_basis: ratingBasis, summary,
    body: clean(r.body, 1800), published: isoOrNull(published), claim_date: clean(r.claim_date, 12) || null,
    image: safeUrl(r.lead_image), updated_at: r.updated_txt || null,
    dupkey: dupKey(claimEn, claim, titleEn, title),
  };
}

export const fcSearchText = (f) => [f.title, f.claim, f.title_en, f.claim_en].filter(Boolean).join('\n');
/** What gets embedded: the claim first (that is what is matched), then the headline. */
export const fcEmbedText = (f) => `${f.claim_en || f.claim || ''}. ${f.title_en || f.title || ''}`.trim().slice(0, 600);

// ---- social posts (shaktidb_social.public.*_posts) -------------------------------------------------------------------------

const q = (c) => `"${c}"`;
const first = (...cols) => `coalesce(${cols.map((c) => `nullif(btrim((${q(c)})::text), '')`).join(', ')})`;
const lang = (...cols) => (cols.length ? `coalesce(${cols.map((c) => (c === 'language'
  ? `nullif(nullif(btrim((${q(c)})::text), ''), 'unknown')` : `nullif(btrim((${q(c)})::text), '')`)).join(', ')})` : 'NULL::text');
const eng = (...cols) => (cols.length
  ? `CASE WHEN ${cols.map((c) => `${q(c)} IS NULL`).join(' AND ')} THEN NULL ELSE (${cols.map((c) => `coalesce(${q(c)}, 0)`).join(' + ')})::bigint END`
  : 'NULL::bigint');
const L = lang('language', 'detected_language');
const tbl = (platform, idCol, time, body, author, url, language = L, engagement = 'NULL::bigint', title = 'NULL::text') =>
  ({ platform, id: q(idCol), time, title, body, author, url, lang: language, eng: engagement });

// Time notes: Facebook-profile and Tieba times are Asia/Kolkata wall-clock, Discord is UTC, TikTok uses epoch seconds.
// facebook_posts holds India wall-clock time labelled as UTC (its posted and scraped times both run 5.5 h ahead of reality),
// so 5 h 30 min is subtracted. The other timestamps are already UTC.
export const SOCIAL = {
  instagram_posts: tbl('instagram', 'id', q('posted_at'), first('caption'), first('user_name'), first('post_url'), L, eng('likes_count', 'comment_count', 'shares_count')),
  twitter_posts: tbl('twitter', 'id', q('posted_at'), first('text'), first('author_username'), first('post_url'), L, eng('like_count', 'retweet_count', 'reply_count', 'quote_count')),
  x_posts: tbl('x', 'tweet_id', q('posted_at'), first('text'), first('author_username'), first('post_url'), L, eng('like_count', 'retweet_count', 'reply_count', 'quote_count')),
  telegram_posts: tbl('telegram', 'id', q('posted_at'), first('text'), first('channel_name'), first('post_url'), L, eng('views')),
  reddit_posts: tbl('reddit', 'id', q('posted_at'), first('body'), first('author'), first('url'), L, 'NULL::bigint', first('title')),
  mastodon_posts: tbl('mastodon', 'id', q('created_at'), first('content_text', 'content_html'), first('account_acct'), first('url'), L, eng('reblogs_count', 'favourites_count', 'replies_count')),
  facebook_posts: tbl('facebook', 'id', `(${q('posted_time')} - interval '5 hours 30 minutes')`, first('post_text'), first('author_name'), first('url'), L, eng('reactions_count', 'comments_count', 'shares_count')),
  facebook_profile_posts: tbl('facebook', 'id', `(${q('posted_time')} AT TIME ZONE 'Asia/Kolkata')`, first('message'), first('author_name'), first('url'), L, eng('reactions_count', 'comments_count', 'reshare_count')),
  linkedin_posts: tbl('linkedin', 'id', q('posted_at'), first('main_text'), first('author_page'), first('post_url'), L, eng('reaction_count', 'comment_count'), first('title')),
  tiktok_posts: tbl('tiktok', 'post_id', `to_timestamp(${q('create_time')})`, first('desc'), first('author_username'), first('share_url', 'video_url'), lang('language', 'desc_language', 'detected_language'), eng('digg_count', 'comment_count', 'share_count')),
  snapchat_posts: tbl('snapchat', 'id', q('posted_at'), first('caption'), first('creator'), first('spotlight_url'), L, eng('likes', 'comments', 'shares'), first('title')),
  truthsocial_posts: tbl('truthsocial', 'post_id', q('created_at'), first('text_plain', 'text_html'), first('author_handle'), first('url'), L, eng('reblogs_count', 'favourites_count', 'replies_count')),
  discord_posts: tbl('discord', 'id', `(${q('timestamp')} AT TIME ZONE 'UTC')`, first('content'), first('author'), first('url'), lang()),
  whatsapp_posts: tbl('whatsapp', 'id', q('posted_at'), first('text', 'caption'), first('channel_id'), 'NULL::text', L),
  pinterest_posts: tbl('pinterest', 'id', q('posted_at'), first('description', 'comment_text'), first('creator_username', 'creator_name'), first('pin_url'), L, eng('comment_count'), first('title')),
  baidu_tieba_posts: tbl('baidu_tieba', 'id', `(${q('posted_time')} AT TIME ZONE 'Asia/Kolkata')`, first('content'), first('author_name'), first('post_url'), L, eng('like_count', 'reply_count'), first('title')),
  // platforms that were not read before
  youtube_videos: tbl('youtube', 'video_id', q('video_published_at'), first('video_description'), first('channel_name'), first('video_url'), L, eng('video_like_count', 'video_comment_count'), first('video_title')),
  weibo_posts: tbl('weibo', 'id', q('posted_at'), first('text'), first('author_name'), first('post_url'), L, eng('reposts_count', 'comments_count', 'attitudes_count')),
  baidu_video_posts: tbl('baidu_video', 'id', q('posted_time'), first('title'), first('author', 'source'), first('video_url'), L, eng('likes', 'comment_count', 'share_count')),
  chirpwire_posts: tbl('chirpwire', 'id', q('posted_at'), first('post_text'), first('author_name', 'author_handle'), first('thread_url'), L, eng('comments_count', 'likes_count', 'reposts_count')),
  kashmirfight_posts: tbl('kashmirfight', 'id', q('posted_at'), first('message_content'), first('username'), first('source_url', 'element_web_link'), L),
  rocketchat_messages: tbl('rocketchat', 'id', q('posted_at'), first('text'), first('author_name', 'author_username'), first('channel_url'), L),
};

// The English text each source table stores next to the original (the column name differs by table).
const TRANS = {
  instagram_posts: first('translated_caption'), twitter_posts: first('translated_text'), x_posts: first('translated_text'), telegram_posts: first('translated_text'),
  reddit_posts: first('translated_body', 'translated_text'), mastodon_posts: first('translated_content_text'), facebook_posts: first('translated_post_text'),
  facebook_profile_posts: first('translated_message'), linkedin_posts: first('translated_main_text'), tiktok_posts: first('translated_desc'),
  snapchat_posts: first('translated_caption'), truthsocial_posts: first('translated_text_plain'), discord_posts: first('translated_content'),
  whatsapp_posts: first('translated_text', 'translated_caption'), pinterest_posts: first('translated_description', 'translated_comment_text'),
  baidu_tieba_posts: first('translated_content'), youtube_videos: first('translated_video_description', 'translated_video_title'), weibo_posts: first('translated_text'),
  baidu_video_posts: first('translated_title'), chirpwire_posts: first('translated_post_text'), kashmirfight_posts: first('translated_message_content'),
  rocketchat_messages: first('translated_text'),
};
for (const [t, c] of Object.entries(SOCIAL)) c.trans = TRANS[t] || 'NULL::text';

/** Newest first, paged with a (time, id) keyset. `lo` = oldest time wanted; `kt`/`kid` = last row of the previous page. */
export function socialSql(cfgRow, keyset) {
  const t = cfgRow.time, id = cfgRow.id;
  let sql = `SELECT (${id})::text AS sid, ${t} AS ts, left(${cfgRow.title}, 300) AS title, left(${cfgRow.body}, 4000) AS body,
    left(${cfgRow.author}, 120) AS author, left(${cfgRow.url}, 600) AS url, ${cfgRow.lang} AS lang, ${cfgRow.eng} AS eng, left(${cfgRow.trans}, 4000) AS body_en
    FROM public.{table} WHERE ${t} >= $1 AND ${t} <= now() + interval '10 minutes'`;
  if (keyset) sql += ` AND (${t}, ${id}) < ($2, $3)`;
  return sql + ` ORDER BY ${t} DESC, ${id} DESC LIMIT ${keyset ? '$4' : '$2'}`;
}

/** Posts in [$1, $2) newest first, optional text filter $3 (ILIKE); used when a person asks for dates older than the local cache. */
export function socialRangeSql(cfgRow, withText, limit) {
  const t = cfgRow.time, id = cfgRow.id;
  return `SELECT (${id})::text AS sid, ${t} AS ts, left(${cfgRow.title}, 300) AS title, left(${cfgRow.body}, 4000) AS body,
    left(${cfgRow.author}, 120) AS author, left(${cfgRow.url}, 600) AS url, ${cfgRow.lang} AS lang, ${cfgRow.eng} AS eng, left(${cfgRow.trans}, 4000) AS body_en
    FROM public.{table} WHERE ${t} >= $1 AND ${t} < $2${withText ? ` AND (${cfgRow.body}) ILIKE $3` : ''}
    ORDER BY ${t} DESC, ${id} DESC LIMIT ${Number(limit) | 0}`;
}

/** One post by its source id. */
export function socialByIdSql(cfgRow) {
  return `SELECT (${cfgRow.id})::text AS sid, ${cfgRow.time} AS ts, left(${cfgRow.title}, 300) AS title, left(${cfgRow.body}, 4000) AS body,
    left(${cfgRow.author}, 120) AS author, left(${cfgRow.url}, 600) AS url, ${cfgRow.lang} AS lang, ${cfgRow.eng} AS eng, left(${cfgRow.trans}, 4000) AS body_en
    FROM public.{table} WHERE ${cfgRow.id} = $1 LIMIT 1`;
}

export const PLATFORM_ORDER = ['telegram', 'twitter', 'x', 'instagram', 'facebook', 'reddit', 'tiktok', 'mastodon', 'truthsocial', 'linkedin', 'snapchat', 'pinterest', 'discord', 'whatsapp', 'baidu_tieba', 'youtube', 'weibo', 'baidu_video', 'chirpwire', 'kashmirfight', 'rocketchat'];

export function mapPost(table, r, syncedAt) {
  const cfgRow = SOCIAL[table];
  const title = clean(r.title, 300);
  let body = clean(r.body, 3500);
  if (title && !body.startsWith(title)) body = body ? `${title}\n\n${body}` : title;
  if (body.replace(/\s|https?:\/\/\S+/g, '').length < 12 || !(r.ts instanceof Date) || Number.isNaN(r.ts.getTime())) return null;
  return {
    id: `${table}:${r.sid}`, platform: cfgRow.platform, source_table: table, source_id: r.sid,
    author: clean(r.author, 120) || null, title: title || null, text: body, url: safeUrl(r.url),
    lang: normLang(r.lang) || scriptLang(body), posted_at: r.ts.toISOString(),
    engagement: r.eng == null ? null : Number(r.eng), synced_at: syncedAt,
    text_en: clean(r.body_en, 3500) && clean(r.body_en, 3500) !== body ? clean(r.body_en, 3500) : null,
  };
}

// ---- trusted news articles (shaktidb_news.raw.scraped_articles_trusted) ---------------------------------------------------

export const NEWS_SQL = `SELECT id::text AS sid, scraped_at AS ts, sourceurl AS url, source, left(article_title, 400) AS title,
  left(article_content, 1500) AS body, published_date AS pub, country, language AS lang
  FROM raw.scraped_articles_trusted WHERE scraped_at >= $1 AND scraped_at <= now() + interval '1 day'`;
export const NEWS_PAGE = ` AND (scraped_at, id) < ($2, $3) ORDER BY scraped_at DESC, id DESC LIMIT $4`;
export const NEWS_FIRST = ` ORDER BY scraped_at DESC, id DESC LIMIT $2`;

export function mapNews(r, now = new Date()) {
  const title = clean(r.title, 300);
  let excerpt = clean(r.body, 900);
  if (excerpt.startsWith('%PDF-') || (excerpt.match(/�/g) || []).length > 5) excerpt = '';
  if ((!title && !excerpt) || !(r.ts instanceof Date)) return null;
  let pub = null, basis = 'scraped';
  if (r.pub instanceof Date && r.pub.getTime() >= Date.UTC(2015, 0, 1) && r.pub.getTime() <= now.getTime() + 12 * 3600000) { pub = r.pub; basis = 'published'; }
  const url = safeUrl(r.url);
  return {
    id: `trusted:${r.sid}`, domain: domainOf(url, r.source), url, title: title || null, excerpt,
    published_at: pub ? pub.toISOString() : null, scraped_at: r.ts.toISOString(), date_basis: basis,
    country: clean(r.country, 60) || null, lang: normLang(r.lang),
  };
}

export const newsSearchText = (n) => `${n.title || ''}\n${n.excerpt || ''}`;
export const newsEmbedText = (n) => `${n.title || ''}. ${(n.excerpt || '').slice(0, 320)}`.trim();
