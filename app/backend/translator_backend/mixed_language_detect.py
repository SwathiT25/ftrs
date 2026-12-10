import re
import langid

try:
    from langdetect import detect, detect_langs, DetectorFactory
    DetectorFactory.seed = 0  # deterministic results
    _LANGDETECT_OK = True
except ImportError:
    _LANGDETECT_OK = False

# langdetect is falsely OVERCONFIDENT on short fragments - e.g. "Jun 28" scores
# 99.99% Indonesian, "Principal Somanna :" scores 99.99% Italian. Genuine short
# text mixed with a proper noun (e.g. "Eduard Baltykov political prisoner")
# actually scores lower (~0.71), so confidence alone can't filter garbage -
# a minimum word count catches what confidence misses.
_MIN_LATIN_WORDS = 5
_MIN_LATIN_CONFIDENCE = 0.85

from .language_utils import _NAME_MAP

# Only used as a FALLBACK when the pipeline's own language field is
# undetermined/mixed - never overrides a language the pipeline was
# confident about. @mentions, #hashtags and URLs are stripped before
# detection since they're not reliable evidence of the post's language
# (an English hashtag on a Tamil post would otherwise skew the guess).

_URL_RE = re.compile(r"https?://\S+")
_MENTION_RE = re.compile(r"@\w+")
_HASHTAG_RE = re.compile(r"#\S+")
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF]+"
)


def clean_text(text: str) -> str:
    text = _URL_RE.sub(" ", text)
    text = _MENTION_RE.sub(" ", text)
    text = _HASHTAG_RE.sub(" ", text)
    text = _EMOJI_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()

# Scripts that map to exactly one modern language in this dataset's region -
# detecting these by Unicode block is more reliable than a statistical
# detector, and covers scripts langdetect doesn't model at all (Sinhala,
# Dhivehi, Burmese, Khmer, Lao, Tibetan, Amharic).
_UNAMBIGUOUS_BLOCKS = [
    (0x0780, 0x07BF, "Dhivehi"),
    (0x0590, 0x05FF, "Hebrew"),
    (0x0370, 0x03FF, "Greek"),
    (0x0530, 0x058F, "Armenian"),
    (0x10A0, 0x10FF, "Georgian"),
    (0x0A00, 0x0A7F, "Punjabi"),
    (0x0A80, 0x0AFF, "Gujarati"),
    (0x0B00, 0x0B7F, "Odia"),
    (0x0B80, 0x0BFF, "Tamil"),
    (0x0C00, 0x0C7F, "Telugu"),
    (0x0C80, 0x0CFF, "Kannada"),
    (0x0D00, 0x0D7F, "Malayalam"),
    (0x0D80, 0x0DFF, "Sinhala"),
    (0x0E00, 0x0E7F, "Thai"),
    (0x0E80, 0x0EFF, "Lao"),
    (0x0F00, 0x0FFF, "Tibetan"),
    (0x1000, 0x109F, "Burmese"),
    (0x1200, 0x137F, "Amharic"),
    (0x1780, 0x17FF, "Khmer"),
    (0x3040, 0x309F, "Japanese"),  # Hiragana
    (0x30A0, 0x30FF, "Japanese"),  # Katakana
    (0xAC00, 0xD7A3, "Korean"),
    (0x1100, 0x11FF, "Korean"),
]

# Scripts shared by several languages - resolved with langdetect (or a
# sane default when langdetect isn't confident / doesn't cover the option).
_AMBIGUOUS_BLOCKS = [
    (0x0600, 0x06FF, "arabic_script"),
    (0x0750, 0x077F, "arabic_script"),
    (0x08A0, 0x08FF, "arabic_script"),
    (0x0900, 0x097F, "devanagari"),
    (0x0980, 0x09FF, "bengali_script"),
    (0x4E00, 0x9FFF, "han"),
]

_AMBIGUOUS_CANDIDATES = {
    "arabic_script": (["ar", "ur", "fa", "ps", "sd"], "Arabic"),
    "devanagari": (["hi", "mr", "ne", "sa"], "Hindi"),
    "bengali_script": (["bn"], "Bengali"),
    "han": (["zh-cn", "zh-tw"], "Chinese"),
}


def _script_scan(segment: str):
    counts, amb_counts = {}, {}
    for ch in segment:
        cp = ord(ch)
        if cp < 0x0370:
            continue  # ASCII / basic Latin - handled separately
        matched = False
        for start, end, name in _UNAMBIGUOUS_BLOCKS:
            if start <= cp <= end:
                counts[name] = counts.get(name, 0) + 1
                matched = True
                break
        if matched:
            continue
        for start, end, group in _AMBIGUOUS_BLOCKS:
            if start <= cp <= end:
                amb_counts[group] = amb_counts.get(group, 0) + 1
                break

    if counts:
        best = max(counts, key=counts.get)
        if counts[best] >= 2:
            return best, None
    if amb_counts:
        best = max(amb_counts, key=amb_counts.get)
        if amb_counts[best] >= 2:
            return None, best
    return None, None


def _safe_detect(segment: str):
    if not _LANGDETECT_OK:
        return None
    try:
        return detect(segment)
    except Exception:
        return None


def _resolve_ambiguous(group: str, segment: str) -> str:
    if group == "bengali_script":
        # Assamese-only letters (RA / VA) that don't exist in standard Bengali.
        if "ৰ" in segment or "ৱ" in segment:
            return "Assamese"
        return "Bengali"

    candidates, default = _AMBIGUOUS_CANDIDATES[group]
    guess = _safe_detect(segment)
    if guess in candidates:
        return _NAME_MAP.get(guess, default)
    return default


def _latin_segment_language(segment: str):
    if len(re.findall(r"[A-Za-z]{2,}", segment)) < _MIN_LATIN_WORDS:
        return None

    english_is_candidate = not _LANGDETECT_OK
    if _LANGDETECT_OK:
        try:
            results = detect_langs(segment)
        except Exception:
            results = []
        if results and results[0].prob >= _MIN_LATIN_CONFIDENCE:
            return _NAME_MAP.get(results[0].lang.lower())
        english_is_candidate = any(result.lang == "en" for result in results)

    try:
        fallback_language, _ = langid.classify(segment)
    except Exception:
        return None
    if fallback_language == "en" and english_is_candidate:
        return "English"
    return None


def detect_mixed_languages(raw_text: str, max_languages: int = 4):
    """Best-effort list of distinct languages actually present in raw_text.
    Fallback only - used when the pipeline's own language field is
    undetermined/mixed. Returns [] when nothing usable is found."""
    if not raw_text:
        return []
    cleaned = clean_text(raw_text)
    if not cleaned:
        return []

    segments = re.split(r"[\n.!?।]+", cleaned)[:10]
    found = []
    for seg in segments:
        seg = seg.strip()
        if len(seg) < 4:
            continue

        script_lang, ambiguous_group = _script_scan(seg)
        lang_name = None
        if script_lang:
            lang_name = script_lang
        elif ambiguous_group:
            lang_name = _resolve_ambiguous(ambiguous_group, seg)
        elif len(seg) >= 12 and re.search(r"[A-Za-z]{4,}", seg):
            lang_name = _latin_segment_language(seg)

        if lang_name and lang_name not in found:
            found.append(lang_name)
        if len(found) >= max_languages:
            break

    return found
