// A second opinion on the matches of one claim: which of the published fact-checks found for it check the SAME specific allegation or event.
// Similarity search finds fact-checks about the same people or topic; this keeps only those that are about the claim itself. Model-judged,
// so it works in any language. Any problem (model down, unreadable reply) keeps every match: nothing is hidden on a guess.
import { askModel } from './brief.js';

export const JUDGE_SYSTEM = 'You compare one CLAIM with numbered titles of published fact-checks. '
  + 'A fact-check is about the same claim when it checks the same specific allegation or event as the claim - the same subject doing or being the same thing - even if it reaches the opposite conclusion or words it differently. '
  + 'A fact-check that only shares a person, place or topic with the claim but checks a different allegation (a different video, photo, quote, statement, number or event) is NOT about the same claim. '
  + 'Return ONLY JSON of the form {"same": [numbers of the fact-checks that are about the same claim]}, with an empty list when none is.';

export const NEWS_JUDGE_SYSTEM = 'You compare one CLAIM with numbered headlines of news articles. '
  + 'An article is about the same claim when it reports the same specific event, announcement, figure or statement as the claim - the same subject, the same action, and the same amount, date or place where the claim gives one - even if it words it differently. '
  + 'An article that only shares an organisation, person, place, year or general topic with the claim but reports something else (another announcement, another amount, another auction, another country, an unrelated page) is NOT about the same claim. '
  + 'Return ONLY JSON of the form {"same": [numbers of the articles that are about the same claim]}, with an empty list when none is.';

/** The numbers (1-based) of the fact-checks (or, with `system`, articles) the model judged to be about the claim, or null when it could not say. */
export async function judgeIndexes(claimText, titles, conf, fetchImpl, asked = '', system = JUDGE_SYSTEM, noun = 'FACT-CHECKS') {
  if (!titles.length) return [];
  const list = titles.map((t, i) => `${i + 1}. ${String(t).replace(/\s+/g, ' ').slice(0, 220)}`).join('\n');
  const raw = await askModel(
    [{ role: 'system', content: system }, { role: 'user', content: `CLAIM: ${String(claimText).replace(/\s+/g, ' ').slice(0, 800)}${asked ? `\n(The person asked: ${asked})` : ''}\n\n${noun}:\n${list}` }],
    conf && { ...conf, timeoutMs: Math.max(conf.timeoutMs || 0, 15000) }, fetchImpl, { raw: true, maxTokens: 120, min: 2 },
  );
  if (!raw) return null;
  const a = raw.indexOf('{'), z = raw.lastIndexOf('}');
  if (a < 0 || z <= a) return null;
  try {
    const same = JSON.parse(raw.slice(a, z + 1))?.same;
    if (!Array.isArray(same)) return null;
    return [...new Set(same.map(Number).filter((n) => Number.isInteger(n) && n >= 1 && n <= titles.length))];
  } catch { return null; }
}

/**
 * Returns a copy of a check in which the fact-checks that are shown (close or very close) but are about something else
 * are lowered to "loosely related", so the card only counts them as left out.
 */
export async function judgeCheck(check, claimText, conf, fetchImpl, asked = '') {
  const matches = check?.factchecks?.matches || [];
  const shown = matches.map((m, i) => ({ m, i })).filter(({ m }) => (m.strength ?? 0) >= 2);
  if (!shown.length) return check;
  const keep = await judgeIndexes(claimText, shown.map(({ m }) => m.title || m.claim || ''), conf, fetchImpl, asked);
  if (keep == null) return check;
  const drop = new Set(shown.filter((_, k) => !keep.includes(k + 1)).map(({ i }) => i));
  if (!drop.size) return check;
  return { ...check, factchecks: { ...check.factchecks, matches: matches.map((m, i) => (drop.has(i) ? { ...m, strength: 1, strengthLabel: 'Related' } : m)) } };
}

/** Never lowered on the model's say-so: the re-ranker already read the article as a restatement of the claim. */
const SURE = 0.9;

/**
 * The same for trusted-news articles: those that are shown (close or very close) but report something else than the claim (another
 * announcement, another amount, a page of another country that shares only a year) are lowered to "loosely related".
 */
export async function judgeNews(check, claimText, conf, fetchImpl, asked = '') {
  const arts = check?.news?.articles || [];
  const shown = arts.map((a, i) => ({ a, i })).filter(({ a }) => (a.strength ?? 0) >= 2 && (a.relevance ?? 0) < SURE);
  if (!shown.length) return check;
  const keep = await judgeIndexes(claimText, shown.map(({ a }) => `${a.title || ''}${a.excerpt ? ` - ${String(a.excerpt).slice(0, 140)}` : ''}`), conf, fetchImpl, asked, NEWS_JUDGE_SYSTEM, 'ARTICLES');
  if (keep == null) return check;
  const drop = new Set(shown.filter((_, k) => !keep.includes(k + 1)).map(({ i }) => i));
  if (!drop.size) return check;
  const articles = arts.map((a, i) => (drop.has(i) ? { ...a, strength: 1, strengthLabel: 'Related' } : a));
  return { ...check, news: { ...check.news, articles, outlets: Math.max(0, articles.filter((a) => a.strength >= 2 && a.timing === 'around').length), backgroundOutlets: articles.filter((a) => a.strength >= 2 && a.timing !== 'around').length } };
}
