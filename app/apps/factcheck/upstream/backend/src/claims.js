// Splits a chatbot answer into the separate factual claims it makes, so each can be fact-checked on its own.
//
// A language model does the splitting when one is configured (the same one that writes the summary); if it is not, is slow, or returns
// nothing usable, a rule-based splitter picks the checkable sentences instead. Either way the claim wording comes from the answer itself,
// and each claim keeps the citation ids (N-016, S-003 ...) that the answer attached to it, which is how a claim gets its date.

import { askModel } from './brief.js';

export const MAX_CLAIMS = 6;
const CITE_RUN = /\[?\s*[NS]-\d{1,4}(?:\s*,\s*[NS]-\d{1,4})*\s*\]?/g;
const CITE_ID = /\b[NS]-\d{1,4}\b/g;

/** The ids cited in a piece of text, in order, without repeats. */
export const citesIn = (text) => [...new Set(String(text || '').match(CITE_ID) || [])];

/** The text without citation ids: what is searched, and what is shown as the claim. */
export const stripCites = (text) => String(text || '')
  .replace(CITE_RUN, ' ')
  .replace(/\(\s*\)/g, ' ')
  .replace(/\(\s+/g, '(').replace(/\s+\)/g, ')')
  .replace(/\s+([.,;:!?])/g, '$1')
  .replace(/\s+/g, ' ')
  .trim();

// sentences that are about the search itself or about missing data, not about the world
const META = /^(there (is|are) no\b|no (specific |relevant |recent )?(news|information|data|posts|reports|evidence)\b|i (could not|cannot|can't|am unable)|please\b|ask me\b|note[:,]|news:|social:|sources\b|based on the (available|provided)|the (available|provided) (evidence|reports|news)|showing \d+|more are available|while not direct)/i;
const META_ANYWHERE = /(more are available|search was incomplete|ask me to continue|usable evidence|not available in the provided|provided evidence)/i;

/** Rule-based splitter: whole sentences that state something checkable (a number, a named person or place, a quote, or a cited fact). */
export function ruleClaims(text, max = MAX_CLAIMS) {
  const sentences = String(text || '').split(/(?<=[.!?])\s+(?=[A-Z"“'0-9ऀ-ॿ])/);
  const scored = [];
  sentences.forEach((raw, order) => {
    const cites = citesIn(raw);
    const claim = stripCites(raw).replace(/^[A-Za-z][A-Za-z &/-]{2,40}:\s+(?=[A-Z])/, '');   // drop a leading heading like "Legal Dispute:"
    if (claim.length < 40 || claim.length > 420) return;
    if (META.test(claim) || META_ANYWHERE.test(claim)) return;
    const digits = (claim.match(/\d/g) || []).length > 0 ? 1 : 0;
    const names = Math.min(3, (claim.slice(1).match(/\b[A-Z][a-z]{2,}/g) || []).length);
    const quote = /["“”]/.test(claim) ? 1 : 0;
    const score = cites.length * 2 + digits + names + quote;
    if (score < 2) return;
    scored.push({ claim, cites, score, order });
  });
  const seen = new Set();
  return scored
    .sort((a, b) => b.score - a.score || a.order - b.order)
    .filter((c) => { const k = c.claim.toLowerCase().slice(0, 80); if (seen.has(k)) return false; seen.add(k); return true; })
    .slice(0, max)
    .sort((a, b) => a.order - b.order)
    .map((c) => ({ text: c.claim, cites: c.cites }));
}

export const SYSTEM = 'You turn a question and the chatbot answer to it into the claims that can be fact-checked. '
  + 'Return ONLY a JSON object {"overview": boolean, "claims": [...]} where claims has at most ' + MAX_CLAIMS + ' items, each {"claim": string, "cites": [citation ids], "main": boolean, "specific": boolean}. Rules: '
  + 'FIRST decide "overview": true when the answer is only an overview or digest of several unrelated developments, topics or opinions (for example what is new, trending or being said about a country, a topic or a platform), so that there is no single claim the question is about; otherwise false. When overview is true, NO item may have "main": true - list only the specific claims. '
  + 'ITEM 1 is the MAIN claim ("main": true): the one check-worthy claim that the question and answer are about, as a fact-checker would title it - a short, general statement of fact about the world (who did what, to what, when if known), at most 25 words, in the language of the answer. '
  + 'Choose it like this: if the question or the answer already states a good, specific, checkable claim, take that claim (as a plain statement, not a question). If the question is vague or broad, or the claim in it is too detailed, generalise: state the most significant concrete event or statement that the answer reports in answer to the question, without minor detail such as vote counts, document titles, quotes or reasons, and keep the subject and action the question asks about. '
  + 'The main claim must always be a statement about the world itself, never a description of the question, the answer, or what the sources contain. Also leave the main claim out if the answer reports no concrete, checkable event or statement at all. '
  + 'The other items are the answer\'s own most important specific claims ("main": false): each ONE self-contained sentence in the same language as the answer, naming who or what it is about and when (no pronouns, nothing like "the platform" or "it"), keeping the answer\'s wording, names and numbers exactly, adding nothing. '
  + 'All claims must be statements of fact that could be checked (events, numbers, quotes, who said or did what, legal or official outcomes) - never opinions, advice, or sentences about missing data or the search itself; skip lead-in or summary sentences that only introduce a list or an event, or only say that there were developments, discussions, reactions or news about a topic, without stating a specific fact; merge claims that say the same thing; most important first. '
  + '"specific" is true only when the claim states a concrete fact - a named person or organisation doing or saying something, a number, a date, a named event or decision; it is false for a general statement that only says there were developments, discussions, reactions or news about a topic, and for a statement that something is unknown, not specified, not announced or not reported, and such an item must be left out of the list altogether. '
  + '"cites" holds only citation ids such as N-016 or S-003 that appear in the answer next to that statement (an empty list if none). '
  + 'WHEN THE ANSWER FINDS NOTHING: if the answer says that no announcement, report or evidence supporting what the question asks was found, or lists search results it calls unrelated, irrelevant or not addressing the question, then the claim stated in the question is the MAIN claim (stated as a plain statement of what the person asked about, e.g. "The Indian government announced that everyone will get Rs 15 lakh before December 2026"), and the unrelated items the answer lists are NOT claims of the answer: return only that main claim, with no other items. '
  + 'If nothing in the answer is checkable, return {"overview": false, "claims": []}.';

// An answer that reports finding nothing relevant and then lists what the search returned instead: those listed items are not claims it makes.
export const NOTHING_FOUND = /\b(unrelated|irrelevant|do(es)? not (address|contain|include|support|mention)|did not (find|contain)|not directly (related|address)|none of (the|these) (reports|articles|posts|sources|results)|no (\w+ ){0,2}(announcements?|reports?|evidence|information|mentions?|coverage))\b/i;
export const NOTHING_FOUND_LISTING = /\b(unrelated|irrelevant|not (directly )?(related|address|relevant)|do(es)? not (address|contain|include))/i;


/** Pulls the JSON array out of a model reply (it may be wrapped in a code fence or a sentence). */
export function parseModelClaims(raw, answer, { keepMain = false } = {}) {
  const s = String(raw || '');
  let arr, overview = false;
  const o1 = s.indexOf('{'), o2 = s.lastIndexOf('}'), a1 = s.indexOf('['), a2 = s.lastIndexOf(']');
  if (o1 >= 0 && o2 > o1 && (a1 < 0 || o1 < a1)) {   // the object form {overview, claims}
    try { const obj = JSON.parse(s.slice(o1, o2 + 1)); arr = obj?.claims; overview = obj?.overview === true; } catch { return null; }
  } else if (a1 >= 0 && a2 > a1) {                     // a bare array of claims
    try { arr = JSON.parse(s.slice(a1, a2 + 1)); } catch { return null; }
  } else return null;
  if (!Array.isArray(arr)) return null;
  const present = new Set(citesIn(answer));
  const seen = new Set();
  const out = [];
  for (const it of arr) {
    const claim = stripCites(typeof it === 'string' ? it : it?.claim).replace(/[\s,;:]+$/, '');
    if (claim.length < 20 || claim.length > 420) continue;
    const k = claim.toLowerCase().slice(0, 80);
    if (seen.has(k)) continue;
    seen.add(k);
    const given = Array.isArray(it?.cites) ? it.cites.map(String).filter((c) => present.has(c)) : [];
    if (it?.specific === false && !(keepMain && it?.main === true)) continue;   // the model itself judged this a general statement, not a concrete fact
    if (overview && it?.main === true) continue;   // the model judged the answer an overview: its summary sentence is not a claim
    out.push({ text: claim, cites: [...new Set(given)].slice(0, 12), main: it?.main === true });
    if (out.length >= MAX_CLAIMS) break;
  }
  // the main claim, if any, comes first and is the only one; it borrows the dates of the sources behind the specific claims
  const main = out.find((c) => c.main);
  const rest = out.filter((c) => c !== main).map((c) => ({ text: c.text, cites: c.cites }));
  if (!main) return Object.defineProperty(rest, 'overview', { value: overview });   // not enumerable: the list still compares equal to a plain array
  const all = [...new Set([...main.cites, ...rest.flatMap((c) => c.cites)])].slice(0, 12);
  return [{ text: main.text, cites: main.cites.length ? main.cites : all, main: true }, ...rest];
}

/** The claims of an answer: from the model when possible, otherwise from the rules. `by` says which. */
export async function extractClaims(answer, question, conf, fetchImpl) {
  const text = String(answer || '');
  const raw = await askModel(
    [{ role: 'system', content: SYSTEM }, { role: 'user', content: `${question ? `Question: ${question}\n\n` : ''}Answer:\n${text.slice(0, 5000)}` }],
    conf && { ...conf, timeoutMs: Math.max(conf.timeoutMs || 0, 30000) }, fetchImpl, { raw: true, maxTokens: 1000, min: 2 },
  );
  let fromModel = raw ? parseModelClaims(raw, text) : null;
  const nothing = NOTHING_FOUND.test(text.slice(0, 700)) && NOTHING_FOUND_LISTING.test(text);
  // No main claim (the model worded the question's claim as a denial, or judged it "not specific" because nothing was confirmed, or left
  // it out): ask once for the claim stated in the question, as a plain positive statement. When the answer found nothing and lists
  // unrelated results, that claim is the only one: the listed items are not claims of the answer. A question that states no claim
  // (what, who, how, why) gives an empty list and nothing is added.
  if (fromModel && question && !fromModel.overview && (nothing || !fromModel.some((c) => c.main))) {
    const again = await askModel(
      [{ role: 'system', content: SYSTEM }, { role: 'user', content: `Question: ${question}\n\nNOTE: return ONLY the claim that is stated in the question, as a plain positive statement (not a denial, not "no evidence"), as the single MAIN claim and no other items. If the question states no claim to check (it only asks what, who, how or why), return {"overview": false, "claims": []}.\n\nAnswer:\n${text.slice(0, 1500)}` }],
      conf && { ...conf, timeoutMs: Math.max(conf.timeoutMs || 0, 30000) }, fetchImpl, { raw: true, maxTokens: 400, min: 2 });
    const mainClaim = (again ? parseModelClaims(again, text, { keepMain: true }) || [] : []).find((c) => c.main);
    if (nothing) fromModel = mainClaim ? [mainClaim] : [];
    else if (mainClaim) {
      const all = [...new Set(fromModel.flatMap((c) => c.cites))].slice(0, 12);
      fromModel = [{ ...mainClaim, cites: mainClaim.cites.length ? mainClaim.cites : all }, ...fromModel].slice(0, MAX_CLAIMS);
    }
  }
  if (fromModel) return { claims: fromModel, by: 'model' };
  return { claims: nothing ? [] : ruleClaims(text), by: 'rules' };
}
