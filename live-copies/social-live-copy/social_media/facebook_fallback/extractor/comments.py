"""Comment collection: in-page JavaScript + normalisation into the unified schema.

Facebook shows comments to logged-in sessions only, so a saved session
(save_session.py) is required for this part. Everything not displayed stays null.
"""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import parse_qs, urlparse

from extractor.parser import (
    _RE_REACT_LABEL, _is_http, clean_profile_url, clean_text, parse_count, profile_id_from_url,
)
from datetime import datetime

from extractor.dedupe import canonical_media_key, collapse_repeated_text, is_ui_asset
from extractor.timeparse import parse_fb_time
from extractor.schema import new_comment, new_media_item, new_user

# --------------------------------------------------------------- page scripts
SORT_OPEN_JS = r"""
() => {
  const textOf = x => [x.innerText || '', x.getAttribute('aria-label') || '', x.getAttribute('title') || '']
    .join(' ').replace(/\s+/g, ' ').trim();
  const b = Array.from(document.querySelectorAll('*')).find(x =>
    /^(most relevant|top comments|newest)$/i.test(textOf(x)) &&
    !Array.from(x.children).some(c => /^(most relevant|top comments|newest)$/i.test(textOf(c))));
  if (!b) return false;
  b.click(); return true;
}
"""

SORT_ALL_JS = r"""
() => {
  const textOf = x => [x.innerText || '', x.getAttribute('aria-label') || '', x.getAttribute('title') || '']
    .join(' ').replace(/\s+/g, ' ').trim();
  const it = Array.from(document.querySelectorAll('*')).find(x =>
    /^(all comments|newest)$/i.test(textOf(x)) &&
    !Array.from(x.children).some(c => /^(all comments|newest)$/i.test(textOf(c))));
  if (!it) return false;
  it.click(); return true;
}
"""

EXPAND_COMMENTS_JS = r"""
() => {
  const patterns = [
    /^view (all |more |previous )?\d*\s*(more |previous )?comments?$/i,
    /^view \d+ more comments?$/i,
    /^view (all )?\d+ (more |previous )?repl(y|ies)$/i,
    /^\d+ repl(y|ies)$/i,
    /^view (more|previous) repl(y|ies)$/i,
    /^(\u2026|\.\.\.)?\s*see more$/i,
  ];
  let n = 0;
  // Facebook sometimes renders the comment controls outside role="main"
  // after the sort menu opens. Search the full visible document.
  const scope = document.body;
  scope.querySelectorAll('*').forEach(b => {
    if (b.dataset.fbmClicked) return;
    const t = [b.innerText || '', b.getAttribute('aria-label') || '', b.getAttribute('title') || '']
      .join(' ').replace(/\s+/g, ' ').trim();
    if (!t || t.length > 60 || t.indexOf('\n') !== -1) return;
    if (Array.from(b.children).some(c =>
        [c.innerText || '', c.getAttribute('aria-label') || '', c.getAttribute('title') || '']
          .join(' ').replace(/\s+/g, ' ').trim() === t)) return;
    if (patterns.some(p => p.test(t))) {
      try { b.click(); b.dataset.fbmClicked = '1'; n++; } catch (e) {}
    }
  });
  // buttons are re-rendered after expanding, so allow another pass over "View more" style buttons
  scope.querySelectorAll('[data-fbm-clicked]').forEach(b => {
    if (!document.body.contains(b)) return;
    const t = (b.innerText || '').trim();
    if (/^view .*(comments?|repl(y|ies))$/i.test(t)) delete b.dataset.fbmClicked;
  });
  return n;
}
"""

SCROLL_COMMENTS_JS = r"""
() => {
  const arts = Array.from(document.querySelectorAll('[role="article"][aria-label]'))
    .filter(a => /^(comment|reply) by /i.test(a.getAttribute('aria-label') || ''));
  if (!arts.length) return false;
  let node = arts[arts.length - 1];
  while (node && node !== document.body) {
    if (node.scrollHeight > node.clientHeight + 120) {
      node.scrollTop = node.scrollHeight;
      return true;
    }
    node = node.parentElement;
  }
  window.scrollTo(0, document.body.scrollHeight);
  return true;
}
"""

COMMENT_EXTRACT_JS = r"""
() => {
  const out = [];

  const BLOCK = new Set(['DIV','P','LI','UL','OL','H1','H2','H3','H4','BLOCKQUOTE','SECTION','ARTICLE','PRE','TABLE','TR']);
  const nodeText = root => {          // innerText that ALSO keeps emoji (<img alt="x">) and skips hidden nodes
    let out = '';
    const nl = () => { if (out && !out.endsWith('\n')) out += '\n'; };
    const walk = n => {
      if (n.nodeType === 3) { out += n.nodeValue; return; }
      if (n.nodeType !== 1) return;
      const tag = n.tagName;
      if (tag === 'SCRIPT' || tag === 'STYLE') return;
      if (tag === 'IMG') { out += n.getAttribute('alt') || ''; return; }
      if (tag === 'BR') { out += '\n'; return; }
      let hidden = false;
      try { const cs = getComputedStyle(n); hidden = cs.display === 'none' || cs.visibility === 'hidden'; } catch (e) {}
      if (hidden) return;
      const block = BLOCK.has(tag);
      if (block) nl();
      n.childNodes.forEach(walk);
      if (block) nl();
    };
    walk(root);
    return out.replace(/[ \t\u00a0]+\n/g, '\n').replace(/\n[ \t\u00a0]+/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
  };
  const arts = Array.from(document.querySelectorAll('[role="article"][aria-label]'))
    .filter(a => /^(comment|reply) by /i.test(a.getAttribute('aria-label') || ''));
  for (const a of arts) {
    const label = a.getAttribute('aria-label') || '';
    let nameA = null;
    for (const l of a.querySelectorAll('a[href]')) {
      const t = (l.innerText || '').trim();
      if (t && !/comment_id=/.test(l.href)) { nameA = l; break; }
    }
    const authorName = nameA ? (nameA.innerText || '').trim().split('\n')[0] : null;

    const av = a.querySelector('svg image, img');
    let avatar = null;
    if (av) avatar = av.getAttributeNS('http://www.w3.org/1999/xlink', 'href') || av.getAttribute('href') || av.src || null;

    let timeA = null;
    for (const l of a.querySelectorAll('a[href*="comment_id="]')) {
      const t = (l.innerText || '').trim();
      if (t && t.length <= 30) { timeA = l; break; }
      if (!timeA) timeA = l;
    }

    const blocks = [];
    for (const d of a.querySelectorAll('div[dir="auto"]')) {
      if (d.querySelector('div[dir="auto"]')) continue;
      if (nameA && nameA.contains(d)) continue;
      if (d.closest('[role="button"]')) continue;
      const t = nodeText(d);
      if (t && t !== authorName) blocks.push(t);
    }

    const mentions = [];
    for (const d of a.querySelectorAll('div[dir="auto"] a[href]')) {
      if (/comment_id=/.test(d.href)) continue;
      const t = (d.innerText || '').trim();
      if (t && t !== authorName) mentions.push({ href: d.href, text: t });
    }

    const emoji = [];
    for (const i of a.querySelectorAll('img[src*="emoji.php"]')) emoji.push({ url: i.src, alt: i.alt || '' });
    const media = [];
    for (const i of a.querySelectorAll('img')) {
      const w = Math.max(i.naturalWidth || 0, i.width || 0);
      if (/^https?:/.test(i.src) && w >= 80 && !i.closest('[role="button"]'))
        media.push({ kind: 'image', url: i.src, alt: i.alt || '', w: w });
    }
    for (const v of a.querySelectorAll('video'))
      media.push({ kind: 'video', url: /^https?:/.test(v.src || '') ? v.src : null, poster: v.poster || null });
    for (const l of a.querySelectorAll('a[href]'))
      if (/\/(videos|reel|watch)\b/.test(l.href) && !/comment_id=/.test(l.href))
        media.push({ kind: 'video', url: l.href });

    out.push({
      label: label,
      isReply: /^reply by /i.test(label),
      authorName: authorName,
      authorHref: nameA ? nameA.href : null,
      avatar: avatar,
      verified: !!a.querySelector('[aria-label="Verified account"]'),
      textBlocks: blocks,
      mentions: mentions,
      timeText: timeA ? (timeA.innerText || '').trim() : null,
      timeHref: timeA ? timeA.href : null,
      media: media,
      emoji: emoji,
      ariaLabels: Array.from(a.querySelectorAll('[aria-label]')).map(e => e.getAttribute('aria-label')).slice(0, 40),
      lines: (a.innerText || '').split('\n').map(s => s.trim()).filter(Boolean).slice(0, 80)
    });
  }
  return out;
}
"""

# ------------------------------------------------------------- normalisation
_BADGE_LINES = re.compile(
    r"^(author|admin|moderator|top fan|top contributor|rising contributor|edited|verified account|"
    r"follow|following|like|reply|share|see translation|hide|·)$", re.I)
_BARE = re.compile(r"\d[\d.,]*\s*[KMBkmb]?")


def comment_ids(time_href: str | None) -> tuple[str | None, str | None]:
    """(comment_id, parent_comment_id) from a comment permalink."""
    if not time_href:
        return None, None
    q = parse_qs(urlparse(time_href).query)
    cid, rid = q.get("comment_id", [None])[0], q.get("reply_comment_id", [None])[0]
    return (rid, cid) if rid else (cid, None)


def comment_key(raw: dict) -> str:
    cid, _ = comment_ids(raw.get("timeHref"))
    if cid:
        return cid
    blob = json.dumps([raw.get("authorName"), raw.get("textBlocks"), raw.get("timeText")], ensure_ascii=False)
    return "c_" + hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def _pseudonym(author: dict) -> dict:
    basis = author.get("url") or author.get("name") or ""
    u = new_user()
    u["id"] = "user_" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:12]
    return u


def _comment_reactions(raw: dict) -> int | None:
    for label in raw.get("ariaLabels") or []:
        if len(label) > 60:
            continue
        m = _RE_REACT_LABEL.search(label)
        if m:
            return parse_count(m.group(1) or m.group(2))
        m = re.search(r"(?:like|love|care|haha|wow|sad|angry):\s*(\d[\d.,]*\s*[KMBkmb]?)\s+(?:people|person)", label, re.I)
        if m:
            return parse_count(m.group(1))
    lines = raw.get("lines") or []
    for i, line in enumerate(lines[:-1]):
        if line.lower() == "reply" and _BARE.fullmatch(lines[i + 1]):
            return parse_count(lines[i + 1])
    return None


def _media_type(kind: str, url: str | None, alt: str) -> str:
    blob = f"{url or ''} {alt or ''}".lower()
    if kind == "video":
        return "video"
    if "sticker" in blob:
        return "sticker"
    if re.search(r"giphy|tenor|\.gif|\bgif\b", blob):
        return "gif"
    return "image"


def normalize_comment(raw: dict, anonymize: bool = False, include_emoji: bool = False,
                      now: datetime | None = None) -> dict | None:
    blocks = []
    for b in raw.get("textBlocks") or []:
        for line in b.splitlines():
            if line.strip() and not _BADGE_LINES.match(line.strip()):
                blocks.append(line.rstrip())
    text = collapse_repeated_text(clean_text("\n".join(dict.fromkeys(blocks)))) or None

    media, seen = [], set()
    for m in raw.get("media") or []:
        url = m.get("url")
        if is_ui_asset(url):
            continue
        key = canonical_media_key(url) or canonical_media_key(m.get("poster"))
        if not key or key in seen:
            continue
        seen.add(key)
        item = new_media_item()
        mtype = _media_type(m.get("kind"), url, m.get("alt"))
        item.update(type=mtype, url=url if _is_http(url) else None,
                    thumbnail_url=m.get("poster") if _is_http(m.get("poster")) else None,
                    alt_text=(m.get("alt") or None))
        if mtype == "video":
            item["video_files"] = {"sd": None, "hd": None}
        media.append(item)
    if include_emoji:                                   # emoji pictures used in the comment (saved once each)
        for e in raw.get("emoji") or []:
            key = canonical_media_key(e.get("url"))
            if not key or key in seen:
                continue
            seen.add(key)
            item = new_media_item()
            item.update(type="sticker", url=e["url"], alt_text=(e.get("alt") or None))
            media.append(item)
    if not text and not media:
        return None

    cid, parent = comment_ids(raw.get("timeHref"))
    is_reply = bool(raw.get("isReply"))
    c = new_comment()
    a_url = clean_profile_url(raw.get("authorHref"))
    author = new_user()
    author.update(id=profile_id_from_url(a_url), name=raw.get("authorName"), url=a_url,
                  profile_picture_url=raw.get("avatar") if _is_http(raw.get("avatar")) else None,
                  is_verified=True if raw.get("verified") else None)
    mentions, mseen = [], set()
    for mm in raw.get("mentions") or []:
        u = clean_profile_url(mm.get("href"))
        if u and u not in mseen:
            mseen.add(u)
            mentions.append({"name": mm["text"], "url": u})

    c.update(
        comment_id=cid or comment_key(raw),
        parent_comment_id=parent if is_reply else None,
        is_reply=is_reply, depth=1 if is_reply else 0,
        comment_url=(raw.get("timeHref") or None),
        text=text,
        published_text=raw.get("timeText") or None,
        published_at=(lambda pt: pt.iso if pt else None)(parse_fb_time(raw.get("timeText"), now)),
        author=_pseudonym(author) if anonymize else author,
        reactions_count=_comment_reactions(raw),
        media=media,
        mentions=[] if anonymize else mentions,
    )
    return c


def normalize_comments(raws: list[dict], anonymize: bool = False, max_comments: int | None = None,
                       include_emoji: bool = False, now: datetime | None = None) -> list[dict]:
    """Raw DOM comments -> ordered, de-duplicated schema comments with reply links."""
    out: list[dict] = []
    by_id: dict[str, dict] = {}
    signatures: set = set()
    last_top: str | None = None
    for raw in raws:
        c = normalize_comment(raw, anonymize, include_emoji, now)
        if not c or c["comment_id"] in by_id:
            continue
        sig = (c["author"].get("url") or c["author"].get("name") or c["author"].get("id"), c["text"],
               tuple(canonical_media_key(m["url"]) for m in c["media"]), c["parent_comment_id"], c["is_reply"])
        if sig in signatures:                  # same comment captured twice under different ids
            continue
        signatures.add(sig)
        if c["is_reply"]:
            c["parent_comment_id"] = c["parent_comment_id"] or last_top
        else:
            last_top = c["comment_id"]
        by_id[c["comment_id"]] = c
        out.append(c)
        if max_comments and len(out) >= max_comments:
            break
    for c in out:
        if c["parent_comment_id"] in by_id:
            parent = by_id[c["parent_comment_id"]]
            parent["replies_count"] = (parent["replies_count"] or 0) + 1
    for c in out:
        if not c["is_reply"] and c["replies_count"] is None:
            c["replies_count"] = 0
    return out


def enrich_from_json(comments: list[dict], json_comments: dict | None, anonymize: bool = False) -> int:
    """Fill gaps and append comments available only in Facebook's page JSON."""
    n = 0
    json_comments = json_comments or {}
    known = {str(c.get("comment_id")): c for c in comments if c.get("comment_id")}
    for c in list(comments):
        j = json_comments.get(str(c.get("comment_id")))
        if not j:
            continue
        c["published_at"] = j.get("created") or c["published_at"]          # exact epoch beats an estimate
        if c["reactions_count"] is None and j.get("reactions") is not None:
            c["reactions_count"] = j["reactions"]
        if not c["text"] and j.get("text"):
            c["text"] = j["text"]
        if not anonymize:
            a = c["author"]
            for field, key in (("id", "author_id"), ("profile_picture_url", "author_picture"),
                               ("is_verified", "author_verified")):
                if a.get(field) is None and j.get(key) is not None:
                    a[field] = j[key]
            if a.get("name") is None and j.get("author_name"):
                a["name"] = j["author_name"]
            if a.get("url") is None and j.get("author_url"):
                a["url"] = j["author_url"]
        n += 1
    # The DOM may expose the comment count but no comment articles (common on
    # photo/reel pages). Facebook's own JSON still contains usable comment
    # bodies and authors; retain those instead of returning an empty list.
    for cid, j in json_comments.items():
        if str(cid) in known or not isinstance(j, dict):
            continue
        text = j.get("text")
        if not text and not j.get("author_name"):
            continue
        c = new_comment()
        c["comment_id"] = str(cid)
        c["text"] = text or None
        c["published_at"] = j.get("created")
        c["published_text"] = j.get("created")
        c["reactions_count"] = j.get("reactions")
        author = new_user()
        author.update(
            id=j.get("author_id"), name=j.get("author_name"),
            url=clean_profile_url(j.get("author_url")),
            profile_picture_url=j.get("author_picture"),
            is_verified=j.get("author_verified"),
        )
        c["author"] = _pseudonym(author) if anonymize else author
        comments.append(c)
        known[str(cid)] = c
        n += 1
    return n
