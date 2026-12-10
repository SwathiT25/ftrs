export const PLATFORMS = {
  telegram: 'Telegram', twitter: 'X (Twitter)', x: 'X (Twitter)', instagram: 'Instagram', facebook: 'Facebook', reddit: 'Reddit',
  tiktok: 'TikTok', mastodon: 'Mastodon', truthsocial: 'Truth Social', linkedin: 'LinkedIn', snapchat: 'Snapchat',
  pinterest: 'Pinterest', discord: 'Discord', whatsapp: 'WhatsApp', baidu_tieba: 'Baidu Tieba', web: 'Website', pasted: 'Pasted text',
  youtube: 'YouTube', weibo: 'Weibo', baidu_video: 'Baidu Video', chirpwire: 'Chirpwire', kashmirfight: 'Kashmirfight', rocketchat: 'Rocket.Chat',
};
export const platformName = (p) => PLATFORMS[p] || (p ? p[0].toUpperCase() + p.slice(1) : 'Unknown');

let names;
export function langName(code) {
  if (!code) return '';
  try { names = names || new Intl.DisplayNames(['en'], { type: 'language' }); return names.of(code) || code; } catch { return code; }
}

export function timeAgo(iso, now = Date.now()) {
  if (!iso) return '';
  const s = Math.max(0, (now - Date.parse(iso)) / 1000);
  if (Number.isNaN(s)) return '';
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) { const h = Math.floor(s / 3600); return `${h} hour${h > 1 ? 's' : ''} ago`; }
  if (s < 86400 * 30) { const d = Math.floor(s / 86400); return `${d} day${d > 1 ? 's' : ''} ago`; }
  return formatDate(iso);
}

export function formatDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
}

export const compact = (n) => (n == null ? '' : new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(n));
export const num = (n) => (n == null ? '' : new Intl.NumberFormat('en').format(n));

export function dayOffsetText(days) {
  if (days == null) return '';
  if (days === 0) return 'same day as this post';
  const n = Math.abs(days);
  return `${n} day${n > 1 ? 's' : ''} ${days < 0 ? 'before' : 'after'} this post`;
}

export const RATING = {
  FAKE: { label: 'False', icon: '✕', cls: 'r-false' },
  MISLEADING: { label: 'Misleading', icon: '!', cls: 'r-mislead' },
  LEGIT: { label: 'True', icon: '✓', cls: 'r-true' },
  UNRATED: { label: 'Unrated', icon: '?', cls: 'r-unrated' },
};

/** Unicode code-point helpers: review offsets count code points, the browser counts UTF-16 units. */
export const cpLen = (s) => Array.from(s).length;
export const cpSlice = (s, a, b) => Array.from(s).slice(a, b).join('');
