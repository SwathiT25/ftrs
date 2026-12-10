// Text helpers shared by the sync, matching and review code.
import crypto from 'node:crypto';

const STOP = new Set(('a an and are as at be but by for from has have he her his i if in into is it its of on or our she so that the their them ' +
  'there these they this to was we were what when where which who will with you your not no yes do does did can could should would may might ' +
  'about after all also any been being just more most new now one only other out over said says than then up very via how why rt amp http https www com').split(' '));

export function clean(s, max = 4000) {
  if (s == null) return '';
  let t = String(s).replace(/\u0000/g, '').replace(/<[^>]{0,200}>/g, ' ').replace(/&amp;/g, '&').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&nbsp;/g, ' ');
  t = t.replace(/\r\n?/g, '\n').replace(/[ \t\f\v ]+/g, ' ').replace(/ ?\n ?/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
  return t.length > max ? t.slice(0, max) : t;
}

const HAN = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u;
const TOKEN = /[\p{L}\p{N}][\p{L}\p{M}\p{N}]*/gu;

export function tokens(text) {
  const out = [];
  const t = String(text || '').normalize('NFKC').toLowerCase().replace(/https?:\/\/\S+/g, ' ');
  for (const m of t.matchAll(TOKEN)) {
    let w = m[0];
    if (HAN.test(w)) {                       // no spaces in these scripts: character bigrams
      const cs = [...w];
      if (cs.length === 1) out.push(w);
      for (let i = 0; i + 1 < cs.length; i++) out.push(cs[i] + cs[i + 1]);
      continue;
    }
    if (w.length < 2 || STOP.has(w)) continue;
    if (/^[a-z]+$/.test(w) && w.length > 4) {                    // very light English stemming
      if (w.endsWith('ies')) w = w.slice(0, -3) + 'y';
      else if (w.endsWith('s') && !w.endsWith('ss')) w = w.slice(0, -1);
    }
    out.push(w);
  }
  return out;
}

/** Key used to group the same story posted on several channels. */
export function dupKey(...parts) {
  const t = parts.find((p) => p && String(p).trim().length > 8) || parts.find(Boolean) || '';
  return String(t).normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim().slice(0, 110);
}

export const sha1 = (s) => crypto.createHash('sha1').update(String(s)).digest('hex');

/** Code-point length: review offsets are Unicode code points (same as Python str indices). */
export const cpLength = (s) => [...String(s)].length;
export const cpSlice = (s, a, b) => [...String(s)].slice(a, b).join('');

const SCRIPTS = [
  ['hi', /[ऀ-ॿ]/g], ['bn', /[ঀ-৿]/g], ['pa', /[਀-੿]/g], ['gu', /[઀-૿]/g],
  ['or', /[଀-୿]/g], ['ta', /[஀-௿]/g], ['te', /[ఀ-౿]/g], ['kn', /[ಀ-೿]/g],
  ['ml', /[ഀ-ൿ]/g], ['si', /[඀-෿]/g], ['th', /[฀-๿]/g], ['my', /[က-႟]/g],
  ['ar', /[؀-ۿ]/g], ['ru', /[Ѐ-ӿ]/g], ['ko', /[가-힯]/g], ['ja', /[぀-ヿ]/g], ['zh', /[一-鿿]/g],
];

/** Script-based language guess; returns null for Latin text (cannot tell English from other Latin-script languages). */
export function scriptLang(text) {
  const t = String(text || '');
  const letters = (t.match(/\p{L}/gu) || []).length;
  if (letters < 6) return null;
  let best = null, bestN = 0;
  for (const [lang, re] of SCRIPTS) {
    const n = (t.match(re) || []).length;
    if (n > bestN) { best = lang; bestN = n; }
  }
  return bestN / letters > 0.4 ? best : null;
}

const LANG_NAMES = { english: 'en', hindi: 'hi', urdu: 'ur', bengali: 'bn', bangla: 'bn', tamil: 'ta', telugu: 'te', marathi: 'mr', gujarati: 'gu',
  punjabi: 'pa', chinese: 'zh', arabic: 'ar', russian: 'ru', french: 'fr', spanish: 'es', german: 'de', persian: 'fa', nepali: 'ne', sinhala: 'si',
  burmese: 'my', pashto: 'ps', portuguese: 'pt', turkish: 'tr', indonesian: 'id', japanese: 'ja', korean: 'ko', malayalam: 'ml', kannada: 'kn', odia: 'or' };

export function normLang(v) {
  const s = String(v || '').trim().toLowerCase();
  if (!s || s === 'unknown' || s === 'und' || s === 'null') return null;
  if (LANG_NAMES[s]) return LANG_NAMES[s];
  const m = s.match(/^([a-z]{2,3})([-_].*)?$/);
  return m ? m[1] : null;
}

export const isoOrNull = (d) => (d instanceof Date && !Number.isNaN(d.getTime()) ? d.toISOString() : null);

export function safeUrl(u) {
  try {
    const x = new URL(String(u || '').trim());
    return x.protocol === 'http:' || x.protocol === 'https:' ? x.href.slice(0, 600) : null;
  } catch { return null; }
}

export function domainOf(url, fallback) {
  try {
    const h = new URL(url).hostname.toLowerCase().replace(/^www\./, '');
    if (h) return h.slice(0, 120);
  } catch { /* fall through */ }
  const f = String(fallback || '').trim().toLowerCase();
  return f.includes('.') && !f.includes(' ') ? f.split('/')[0].replace(/^www\./, '').slice(0, 120) : null;
}

/** The text of a news article as it is reviewed and scanned by the models: headline, then the excerpt. */
export const newsReviewText = (n) => `${n.title || ''}\n\n${n.excerpt || ''}`.trim().slice(0, 3000);

/**
 * The same post is often stored several times (re-collected under another keyword, each time with a new id). Same platform, same author,
 * same moment and the same opening words = the same post.
 */
const SECOND_EXACT = new Set(['facebook', 'instagram']);   // a page does not publish two posts in the same second; the copies differ only in links or spacing
const keyText = (t) => String(t || '').toLowerCase().replace(/https?:\/\/\S+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 80);
export const feedDupKey = (r) => (SECOND_EXACT.has(r.platform) && r.author && r.posted_at
  ? `${r.platform}|${r.author}|${r.posted_at}`
  : [r.platform, r.author || '', r.posted_at || '', keyText(r.text)].join('|'));

/** The distinct hashtags in a text, lower case (#2026 and other all-digit tags are not topics). */
export const hashtagsOf = (text) => [...new Set([...String(text || '').matchAll(/#([\p{L}\p{N}_]{2,60})/gu)].map((m) => m[1].toLowerCase()).filter((t) => !/^\d+$/.test(t)))];

// ---- garbled text ("mojibake") -------------------------------------------------------------------------------------------
// Some pages are stored with their UTF-8 bytes read as Windows-1252 (a Japanese title becomes "ãƒŸã‚¹..."). Such text means nothing to a
// reader and attracts odd matches, so it is repaired when the bytes are all there, and treated as unusable when they are not.
const CP1252 = { 0x20AC: 0x80, 0x201A: 0x82, 0x0192: 0x83, 0x201E: 0x84, 0x2026: 0x85, 0x2020: 0x86, 0x2021: 0x87, 0x02C6: 0x88, 0x2030: 0x89,
  0x0160: 0x8A, 0x2039: 0x8B, 0x0152: 0x8C, 0x017D: 0x8E, 0x2018: 0x91, 0x2019: 0x92, 0x201C: 0x93, 0x201D: 0x94, 0x2022: 0x95, 0x2013: 0x96,
  0x2014: 0x97, 0x02DC: 0x98, 0x2122: 0x99, 0x0161: 0x9A, 0x203A: 0x9B, 0x0153: 0x9C, 0x017E: 0x9E, 0x0178: 0x9F };
// a lead byte (Ã Â Ä Å Æ Ç â ã ä å æ ç é ...) followed by a continuation byte shown as a Latin-1 / Windows-1252 symbol
const MOJI = /[Â-ô][-¿ŒœŠšŸŽžƒˆ˜–-›€™]/g;
export const looksGarbled = (s) => (String(s || '').match(MOJI) || []).length >= 2;

/** The text with a Windows-1252 misreading of UTF-8 undone; unchanged when it is not garbled or cannot be repaired. */
export function fixMojibake(s) {
  const t = String(s || '');
  if (!looksGarbled(t)) return t;
  const bytes = [];
  for (const ch of t) {
    const c = ch.codePointAt(0);
    if (c < 0x100) bytes.push(c);
    else if (CP1252[c] != null) bytes.push(CP1252[c]);
    else return t;                                   // a character that no Windows-1252 byte produces: not this kind of damage
  }
  try { return new TextDecoder('utf-8', { fatal: true }).decode(Uint8Array.from(bytes)); } catch { return t; }
}

