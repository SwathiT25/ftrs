"""
Pure text logic - no database, no model. These are the exact rules validated during the
backfill, so live results are identical to the backfilled ones.

  * English post (language == 'en' and >= 90% Latin letters) -> original text
  * non-English / mixed                                      -> translated text
    (falls back to the original text if the translation is empty)
  * URLs removed before the model runs; spans expanded to whole words;
    '#'/'@' prefixes, emoji, trailing punctuation and possessive 's removed;
    entities < 3 chars, mixed-script words and broken characters dropped;
    names lower-cased; repeats merged -> one entity, one label (highest score) + count
  * NO score cutoff - low scores are kept; consumers filter on `score`.
"""
import re
import unicodedata

URL_RE = re.compile(r"(https?://\S+|www\.\S+|\b[\w.-]+\.(?:com|org|net|in|co|gov|edu|io|ly)/\S*)", re.I)
INVISIBLE = "".join(map(chr, (0x200D, 0x200C, 0xFE0F, 0xFE0E)))  # ZWJ, ZWNJ, variation selectors
STRIP_CHARS = ".,;:!?()[]{}\"'“”‘’…-–—|/\\*~`"


def is_word_char(ch):
    return ch == "_" or unicodedata.category(ch)[0] in "LNM"


def latin_share(text):
    letters = [c for c in (text or "") if c.isalpha()]
    return sum(c.isascii() for c in letters) / len(letters) if letters else 0


def pick_source(lang, text, translated):
    """Return (text_to_analyse, 'text'|'translated')."""
    if (lang or "") == "en" and latin_share(text) >= 0.9 and text and text.strip():
        return text, "text"
    if translated and translated.strip():
        return translated, "translated"
    return text, "text"


def should_wait_for_translation(lang, text, translated):
    """True for a post labelled English that is really mixed/non-Latin (< 90% Latin letters) and has
    no translation yet: its translation should be used, so wait for it (until the grace period ends)."""
    return ((lang or "") == "en" and bool(text and text.strip()) and latin_share(text) < 0.9
            and not (translated and translated.strip()))


def prep(src):
    """Remove URLs and collapse runs of spaces/tabs."""
    src = URL_RE.sub(" ", src or "")
    return re.sub(r"[ \t]+", " ", src)


def clean_word(w):
    w = "".join(ch for ch in w if ch not in INVISIBLE)
    w = w.strip().strip(STRIP_CHARS)
    w = w.lstrip("#@").strip()
    w = re.sub(r"[’']s$", "", w)
    return w.strip(".,;:!?-_")


def postprocess(src, results):
    """Model output (aggregation_strategy='simple') -> clean, merged entity list.

    Returns [{"entity", "entity_type", "score", "count"}, ...]
    """
    agg = {}
    for e in results:
        s, t = e["start"], e["end"]
        # spans may start on the preceding space; trim, then grow to whole words
        while s < t and not is_word_char(src[s]) and src[s] not in "#@":
            s += 1
        while t > s and not is_word_char(src[t - 1]):
            t -= 1
        while s > 0 and is_word_char(src[s - 1]):
            s -= 1
        while t < len(src) and is_word_char(src[t]):
            t += 1
        raw = src[s:t]
        w = clean_word(raw.split("@")[-1] if "@" in raw else raw)
        if "/" in w or "�" in w or len(w) < 3 or not any(c.isalpha() for c in w):
            continue
        if any(unicodedata.category(c) == "So" for c in w):
            continue
        if len({unicodedata.name(c, "X").split()[0] for c in w if c.isalpha()}) > 1:
            continue  # mixed scripts, e.g. Devanagari + Latin
        key = w.lower()
        score = round(float(e["score"]), 4)
        if key in agg:
            g = agg[key]
            g["count"] += 1
            if score > g["score"]:
                g["score"], g["entity_type"] = score, e["entity_group"]
        else:
            agg[key] = {"entity": key, "entity_type": e["entity_group"], "score": score, "count": 1}
    return list(agg.values())
