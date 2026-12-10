"""
language_detector.py
====================
Standalone fastText-based language detector for the translation pipeline.

Key feature: strict English detection.
  - Pure English  (e.g. "The stock market fell sharply") -> "en"
  - Romanized Hindi (e.g. "yeh bahut achha hai")         -> NOT "en"  (returned as "hi" / low-conf)
  - Mixed script   (e.g. "Hello yaar kya haal hai")      -> NOT "en"  (returned as None / low-conf)

Run standalone:
    python language_detector.py                   # smoke test
    python language_detector.py --table reddit_posts --limit 100  # DB scan
"""

import os
import sys
import re
import urllib.request
import unicodedata
import logging
import argparse
import psycopg2
import psycopg2.extras
from psycopg2 import sql

# ---------------------------------------------------------------------------
# NumPy 2.0+ compatibility fix for fastText C-extension bindings:
# fasttext internally calls np.array(obj, copy=False) which throws ValueError
# in numpy>=2.0. Monkeypatching np.array safe-guards fasttext against crashes.
# ---------------------------------------------------------------------------
try:
    import numpy as _np
    _orig_np_array = _np.array
    def _safe_np_array(object, dtype=None, copy=None, **kwargs):
        if copy is False:
            return _np.asarray(object, dtype=dtype)
        return _orig_np_array(object, dtype=dtype, copy=copy, **kwargs)
    _np.array = _safe_np_array
except Exception:
    pass

# Ensure current pipeline directory is in sys.path to import config
_current_dir = os.path.dirname(os.path.abspath(__file__))
if _current_dir not in sys.path:
    sys.path.insert(0, _current_dir)

try:
    from config import DB_CONFIG, TARGET_TABLES, CANDIDATE_TEXT_FIELDS, CANDIDATE_ID_FIELDS
except ImportError:
    DB_CONFIG = {
        "host": os.getenv("DB_HOST", "10.10.116.215"),
        "port": int(os.getenv("DB_PORT", "13366") or "13366"),
        "database": os.getenv("DB_NAME", "shaktidb_social"),
        "user": os.getenv("DB_USER", "REDACTED"),
        "password": os.getenv("DB_PASSWORD", ""),
    }
    TARGET_TABLES = []
    CANDIDATE_TEXT_FIELDS = [
        "text", "caption", "captions", "main_text", "title", "description",
        "message", "message_rich", "content", "content_text", "body", "comment_text",
        "video_title", "video_description", "post_text", "full_text", "tweet_text", "tweet",
        "desc", "text_plain", "spoiler_text"
    ]
    CANDIDATE_ID_FIELDS = [
        "tweet_id", "comment_id", "post_id", "video_id", "message_id",
        "channel_id", "guid", "uuid", "id"
    ]

# Regex pattern matching Unicode emojis, symbols, pictographs, and dingbats
EMOJI_PATTERN = re.compile(
    r"[\U00010000-\U0010ffff"  # Supplemental Multilingual Plane (Emojis, Symbols, etc.)
    r"\u2600-\u27bf"           # Miscellaneous Symbols and Dingbats
    r"\u2300-\u23ff"           # Miscellaneous Technical
    r"\u2b50-\u2b55"           # Stars and miscellaneous
    r"\u200d\ufe0f]+",         # Zero-width joiner & variation selectors
    flags=re.UNICODE
)

# Regex to strip URLs (http/https/ftp) from text before language detection
URL_PATTERN = re.compile(
    r"https?://[^\s]+|ftp://[^\s]+|www\.[^\s]+",
    flags=re.IGNORECASE
)

logger = logging.getLogger("translation_pipeline.language_detector")

# ---------------------------------------------------------------------------
# ISO 639-3  ->  ISO 639-1 normalisation map
# ---------------------------------------------------------------------------
ISO_639_3_TO_1 = {
    "hin": "hi", "ben": "bn", "tam": "ta", "tel": "te", "mar": "mr",
    "guj": "gu", "pan": "pa", "urd": "ur", "nep": "ne", "npi": "ne",
    "sin": "si", "mya": "my", "bur": "my", "bod": "bo", "tib": "bo",
    "dzo": "dz", "eng": "en", "kan": "kn", "mal": "ml", "ori": "or",
    "ory": "or", "asm": "as", "san": "sa", "snd": "sd", "kas": "ks",
    "zho": "zh", "chi": "zh", "jpn": "ja", "kor": "ko", "ara": "ar",
    "fra": "fr", "fre": "fr", "spa": "es", "por": "pt", "rus": "ru",
    "ind": "id", "msa": "ms", "may": "ms", "tha": "th", "vie": "vi",
    "khm": "km", "lao": "lo", "fas": "fa", "per": "fa", "pes": "fa",
    "deu": "de", "ger": "de", "ita": "it", "nld": "nl", "dut": "nl",
    "tur": "tr", "amh": "am", "som": "so", "swa": "sw",
    "pus": "ps", "pbt": "ps",
    "div": "dv",
    "brx": "brx", "sat": "sat", "mni": "mni", "mai": "mai",
    "doi": "doi", "kok": "kok", "bal": "bal",
    # Full-name fallbacks
    "pashto": "ps", "divehi": "dv", "baluchi": "bal",
    "urdu": "ur", "arabic": "ar", "assamese": "as", "punjabi": "pa",
    "tamil": "ta", "telugu": "te", "kannada": "kn", "nepali": "ne",
    "manipuri": "mni",
    # Burmese / Myanmar
    "burmese": "my", "myanmar": "my",
}

_model = None  # singleton fastText model

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def normalize_lang(code):
    """Reduce any model label to a lowercase ISO 639-1 (or 639-3) code."""
    if code is None:
        return None
    code = str(code).strip()
    if code == "" or code.lower() in ("und", "other", "unknown", "nan", "none"):
        return None
    code = code.replace("__label__", "")
    code = code.lower()
    code = code.split("_")[0]
    code = code.split("-")[0]
    return ISO_639_3_TO_1.get(code, code)


UNICODE_PUNCT_MAP = str.maketrans({
    "\u2013": "-",   # En dash (–)
    "\u2014": "-",   # Em dash (—)
    "\u2018": "'",   # Left single quote (‘)
    "\u2019": "'",   # Right single quote (’)
    "\u201c": '"',   # Left double quote (“)
    "\u201d": '"',   # Right double quote (”)
    "\u2026": "...", # Ellipsis (…)
    "\u2022": " ",   # Bullet (•)
})


def clean_text(text):
    """Strip URLs, emojis, normalize typography punctuation, and collapse whitespaces."""
    if not text:
        return ""
    # Normalize typography punctuation so non-standard dashes don't trigger wrong languages
    text = text.translate(UNICODE_PUNCT_MAP)
    # Strip URLs so "Original post: https://..." bodies don't confuse the model
    text = URL_PATTERN.sub(" ", text)
    # Strip common "link-only" body prefixes that carry no language signal
    text = re.sub(
        r"^\s*(original\s+post|source|via|link|read\s+more|full\s+post)\s*[:\-]?\s*",
        " ", text, flags=re.IGNORECASE
    )
    # Strip emojis and pictographs so they don't corrupt language n-grams
    text = EMOJI_PATTERN.sub(" ", text)
    return " ".join(text.split())


# Regex to strip @handles and #hashtags from text (but keep the word part for context)
_HANDLE_RE = re.compile(r'@\w+', re.UNICODE)
_HASHTAG_RE = re.compile(r'#(\w+)', re.UNICODE)

def clean_text_deep(text):
    """
    Extended clean: additionally strips @handles and #hashtags (keeping hashtag words),
    URLs, and emojis. Used to expose the core readable text for English detection
    when a post is heavily decorated with handles/hashtags/emojis.

    Example:
        "#CycloneArnab hits coast @ANI @NDTV 😮" -> "CycloneArnab hits coast"
        "@user1 @user2 😂😂😂"                  -> ""   (empty => only noise)
    """
    if not text:
        return ""
    text = text.translate(UNICODE_PUNCT_MAP)
    # Strip URLs
    text = URL_PATTERN.sub(" ", text)
    # Strip @handles entirely
    text = _HANDLE_RE.sub(" ", text)
    # Strip # but keep the hashtag word (e.g. #BreakingNews -> BreakingNews)
    text = _HASHTAG_RE.sub(r'\1 ', text)
    # Strip emojis
    text = EMOJI_PATTERN.sub(" ", text)
    return " ".join(text.split())


def is_hashtag_handle_emoji_only(text):
    """
    Returns True if, after stripping URLs, @handles, #markers, emojis, numbers,
    and punctuation, there is NO meaningful alphabetic content left.

    Used to detect posts that are purely decorative noise with no linguistic text.
    Example: "@user 😂😂😂 #wow" -> True
             "Great match! 🔥 #Cricket" -> False  (has real words)
    """
    if not text:
        return True
    stripped = URL_PATTERN.sub(" ", text)
    stripped = _HANDLE_RE.sub(" ", stripped)
    stripped = _HASHTAG_RE.sub(" ", stripped)   # strip # AND the word itself
    stripped = EMOJI_PATTERN.sub(" ", stripped)
    # Remove numbers and punctuation
    stripped = re.sub(r'[\d\W_]+', ' ', stripped)
    return not stripped.strip()


def ascii_letter_ratio(text):
    """
    Fraction of alphabetic characters that are plain ASCII (a-z, A-Z).

    Pure English text  -> ratio near 1.0  (all letters are ASCII)
    Romanized Indic    -> ratio ~1.0 too  BUT fastText will return low confidence or non-en label
    Non-Latin scripts  -> ratio ~0.0  (Arabic, Devanagari, CJK etc.)
    Mixed              -> somewhere in between
    """
    letters = [c for c in text if unicodedata.category(c).startswith("L")]
    if not letters:
        return 1.0  # no letters at all - let fastText decide
    ascii_letters = [c for c in letters if ord(c) < 128]
    return len(ascii_letters) / len(letters)


def contains_non_latin_script(text):
    """
    Returns True if the text contains alphabetic characters from non-Latin scripts
    (e.g., CJK ideographs, Hanzi, Kanji, Hangul, Devanagari, Arabic, Cyrillic, Thai, Greek, etc.).
    """
    for char in text:
        if unicodedata.category(char).startswith("L"):
            if ord(char) > 0x024F:
                name = unicodedata.name(char, "")
                if "LATIN" not in name:
                    return True
    return False


# Languages that use non-Latin scripts — if fastText returns one of these
# but the text is mostly ASCII, it's almost certainly a misclassification.
NON_LATIN_SCRIPT_LANGS = {
    "ja", "ko", "zh",           # CJK
    "ar", "fa", "ur", "ps",    # Arabic-script
    "hi", "mr", "ne", "ks",    # Devanagari
    "bn", "as",                 # Bengali
    "ta", "te", "kn", "ml",    # Dravidian
    "gu", "pa", "or", "sa",    # Other Indic
    "si", "my", "th", "km",    # SE Asian
    "lo", "bo", "am", "dv",    # Others
    "mni", "brx", "sat",        # Indic minority
}


# ---------------------------------------------------------------------------
# Model loading
# ---------------------------------------------------------------------------

def load_model(model_path="lid.176.bin"):
    """Load fastText lid.176, downloading the binary if not present."""
    global _model
    if _model is not None:
        return _model

    import fasttext
    fasttext.FastText.eprint = lambda *a, **k: None  # suppress C++ warnings

    abs_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), model_path)
    if not os.path.exists(abs_path):
        url = "https://dl.fbaipublicfiles.com/fasttext/supervised-models/lid.176.bin"
        logger.info(f"Downloading fastText lid.176 to {abs_path} ...")
        print(f"Downloading fastText lid.176 to {abs_path} ...")
        urllib.request.urlretrieve(url, abs_path)
        logger.info("Model downloaded successfully.")
        print("Model downloaded.")

    _model = fasttext.load_model(abs_path)
    return _model


# ---------------------------------------------------------------------------
# Core detection
# ---------------------------------------------------------------------------

def fallback_detect_language(text):
    """Fallback detector using langdetect if fastText fails or is unavailable."""
    try:
        import langdetect
        langdetect.DetectorFactory.seed = 0
        code = langdetect.detect(text)
        return normalize_lang(code), 0.70
    except Exception:
        return None, 0.0


# ---------------------------------------------------------------------------
# Unicode Script Block ranges & Disambiguation Helpers
# ---------------------------------------------------------------------------
UNICODE_SCRIPT_RANGES = {
    "ta": range(0x0B80, 0x0BFF + 1),  # Tamil
    "te": range(0x0C00, 0x0C7F + 1),  # Telugu
    "kn": range(0x0C80, 0x0CFF + 1),  # Kannada
    "ml": range(0x0D00, 0x0D7F + 1),  # Malayalam
    "gu": range(0x0A80, 0x0AFF + 1),  # Gujarati
    "pa": range(0x0A00, 0x0A7F + 1),  # Gurmukhi (Punjabi)
    "bn": range(0x0980, 0x09FF + 1),  # Bengali / Assamese
    "or": range(0x0B00, 0x0B7F + 1),  # Odia
    "hi": range(0x0900, 0x097F + 1),  # Devanagari (Hindi/Marathi/Nepali/Sanskrit/Bodo)
    "mni": range(0xABC0, 0xABFF + 1), # Meitei Mayek (Manipuri)
    "sat": range(0x1C50, 0x1C7F + 1), # Ol Chiki (Santali)
    "bo": range(0x0F00, 0x0FFF + 1),  # Tibetan / Dzongkha
    "si": range(0x0D80, 0x0DFF + 1),  # Sinhala
    "my": range(0x1000, 0x109F + 1),  # Myanmar / Burmese
    "th": range(0x0E00, 0x0E7F + 1),  # Thai
    "ar": range(0x0600, 0x06FF + 1),  # Arabic / Urdu / Persian / Pashto
    "ru": range(0x0400, 0x04FF + 1),  # Cyrillic (Russian/Ukrainian/Bulgarian)
    "zh": range(0x4E00, 0x9FFF + 1),  # CJK Unified Ideographs (Chinese)
    "ja": range(0x3040, 0x30FF + 1),  # Hiragana/Katakana (Japanese)
    "ko": range(0xAC00, 0xD7AF + 1),  # Hangul (Korean)
    "el": range(0x0370, 0x03FF + 1),  # Greek
    "he": range(0x0590, 0x05FF + 1),  # Hebrew
}

URDU_CHARACTER_MARKERS = set("ےٹڈڑںٹہ")
URDU_VOCAB_MARKERS = {"کے", "کی", "کو", "نے", "تھا", "تھی", "تھے", "ہیں", "ہوں", "ہے", "اور", "سے", "پر", "ہم", "آپ"}
ASSAMESE_CHARACTER_MARKERS = set("ৰৱ")
ASSAMESE_VOCAB_MARKERS = {"হ’ল", "আজি", "বাবে", "নহয়", "হব", "পৰা", "অসম", "অসমীয়া"}

def get_unicode_script_language(text):
    """Identifies language directly from non-Latin Unicode script ranges."""
    counts = {lang: 0 for lang in UNICODE_SCRIPT_RANGES}
    total_chars = 0
    for char in text:
        cp = ord(char)
        for lang, r in UNICODE_SCRIPT_RANGES.items():
            if cp in r:
                counts[lang] += 1
                total_chars += 1
                break
    if total_chars == 0:
        return None
    best_lang, best_count = max(counts.items(), key=lambda x: x[1])
    if best_count >= 2:
        return best_lang
    return None

def refine_script_disambiguation(lang, text):
    """
    Refines ambiguous script assignments (e.g. Urdu vs Arabic, Assamese vs Bengali, Meitei Mayek).
    """
    script_lang = get_unicode_script_language(text)
    if script_lang in ("mni", "sat", "bo"):
        return script_lang

    if lang in ("ar", "fa", "ps"):
        if any(c in URDU_CHARACTER_MARKERS for c in text):
            return "ur"
        words = text.split()
        if any(w in URDU_VOCAB_MARKERS for w in words):
            return "ur"

    if lang == "bn":
        if any(c in ASSAMESE_CHARACTER_MARKERS for c in text):
            return "as"
        words = text.split()
        if any(w in ASSAMESE_VOCAB_MARKERS for w in words):
            return "as"

    return lang


def detect_language(text, model_path="lid.176.bin", ascii_ratio_threshold=0.90):
    """
    Detect the language of *text* using fastText lid.176 (with langdetect fallback).

    Includes a script-mismatch guard: if fastText returns a non-Latin-script
    language (e.g. Japanese, Arabic) but the text is mostly ASCII letters,
    it fetches the top-3 predictions and picks the best Latin-script alternative.
    This prevents short/ambiguous English text being mislabelled as 'ja' or 'ko'.

    Returns:
        (lang_code, confidence)  where lang_code is a normalized ISO 639-1 code,
        or (None, 0.0) if the text is empty or detection fails.
    """
    cleaned = clean_text(text)
    if not cleaned:
        return None, 0.0

    # Direct Unicode script check for unique scripts (Meitei Mayek, Ol Chiki, Tibetan, etc.)
    script_lang = get_unicode_script_language(cleaned)
    if script_lang in ("mni", "sat", "bo"):
        return script_lang, 1.00

    try:
        model = load_model(model_path)
        # Always fetch top-3 so we can fall back if the top pick mismatches the script
        labels, scores = model.predict(cleaned, k=3)
        if labels:
            top_lang = normalize_lang(labels[0])
            top_conf = float(scores[0])

            # Disambiguate script pairs (Urdu vs Arabic, Assamese vs Bengali)
            top_lang = refine_script_disambiguation(top_lang, cleaned)

            # Script-mismatch guard: if top prediction is non-Latin but text is mostly ASCII,
            # scan remaining predictions for a Latin-script language instead.
            if top_lang in NON_LATIN_SCRIPT_LANGS:
                ratio = ascii_letter_ratio(cleaned)
                if ratio >= ascii_ratio_threshold:
                    # Text is mostly ASCII — the non-Latin prediction is almost certainly wrong.
                    # Try the next best predictions for a Latin-script language.
                    for lbl, sc in zip(labels[1:], scores[1:]):
                        alt_lang = normalize_lang(lbl)
                        if alt_lang and alt_lang not in NON_LATIN_SCRIPT_LANGS:
                            logger.debug(
                                f"Script-mismatch override: {top_lang}({top_conf:.2f}) "
                                f"-> {alt_lang}({float(sc):.2f}) for text: {cleaned[:60]!r}"
                            )
                            return alt_lang, float(sc)
                    # No Latin-script alternative found — return unknown
                    return None, top_conf

            return top_lang, top_conf

    except Exception as exc:
        logger.warning(f"fastText detection failed: {exc}, attempting fallback detector...")

    # Fallback to langdetect if fastText model or module fails
    return fallback_detect_language(cleaned)


# ---------------------------------------------------------------------------
# High-frequency English function words — almost never appear in romanized
# Pashto, Urdu, Hindi, Serbo-Croatian, or other non-English scripts.
# Used as a third-layer filter in detect_language_strict_english.
# Note: Single letter tokens 'i' and 'a' are excluded because 'i' means 'and'
# and 'a' means 'and/but' in Slavic languages (Serbian, Croatian, Bosnian, Polish, etc.).
# ---------------------------------------------------------------------------
ENGLISH_FUNCTION_WORDS = {
    # Articles / determiners
    "the", "an", "this", "that", "these", "those",
    # Pronouns
    "you", "he", "she", "it", "we", "they",
    "me", "him", "her", "us", "them",
    "my", "your", "his", "its", "our", "their",
    # Common verbs
    "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did",
    "will", "would", "can", "could", "should",
    "may", "might", "must", "shall",
    # Prepositions / conjunctions
    "of", "in", "to", "for", "with", "on", "at", "by",
    "from", "as", "into", "through", "about", "between",
    "and", "or", "but", "so", "if", "than", "then",
    "not", "no", "nor",
    # Common adverbs / question words
    "what", "which", "who", "when", "where", "how",
    "all", "any", "some", "more", "most", "also",
    "just", "up", "out", "here", "now", "only",
    "after", "before", "over", "well", "back", "even",
}

# Minimum fraction of words that must be English function words
# for texts with >= EN_WORD_CHECK_MIN_WORDS words.
EN_WORD_CHECK_MIN_WORDS = 5
EN_WORD_MIN_RATIO = 0.05
PUNCT_TRIM_CHARS = ".,!?;:'\"-|()[]{}#@/\\" "''"

# Regex to extract individual word tokens from text.
# Using regex instead of str.split() + strip() handles cases like
# "bna....kya??" or "hello-world" where words are joined by non-space
# punctuation — regex correctly splits them into ["bna", "kya"] or
# ["hello", "world"] rather than treating the whole thing as one token.
_WORD_RE = re.compile(r"[\w\u0080-\uFFFF]+", re.UNICODE)


def _normalize_word(w):
    """Normalize elongated words by collapsing 3+ repeated characters (e.g., 'bhaiii' -> 'bhai')."""
    return re.sub(r'(.)\1{2,}', r'\1', w.lower())


def _extract_words(text):
    """Extract all word tokens from text using regex, lowercased.
    
    Handles punctuation-joined words like 'bna....kya??' -> ['bna', 'kya']
    and accented Latin characters in Slavic/European languages.
    """
    return [m.lower() for m in _WORD_RE.findall(text)]


def has_english_function_words(text, min_ratio=EN_WORD_MIN_RATIO, min_words=EN_WORD_CHECK_MIN_WORDS):
    """
    Returns True if the text contains enough English function words to be
    plausibly English.

    Romanized Pashto / Urdu / Hindi / Serbo-Croatian almost never contains 'the', 'is', 'of' etc.
    Pure English text almost always does.
    For short texts (< 5 words), requires AT LEAST ONE English function word.
    """
    words = _extract_words(text)
    if not words:
        return False
    fn_count = sum(1 for w in words if w in ENGLISH_FUNCTION_WORDS)
    if len(words) < min_words:
        return fn_count >= 1
    return (fn_count / len(words)) >= min_ratio


# ---------------------------------------------------------------------------
# High-frequency Romanized Indic / Pashto / Urdu / Serbo-Croatian / Maghrebi markers.
# These words NEVER appear in standard English. If any of these appear as

# isolated tokens in a text, it is guaranteed to be non-English text.
# ---------------------------------------------------------------------------
ROMANIZED_MARKERS = {
    # Hindi / Urdu / Hinglish markers
    "kya", "hai", "hain", "yeh", "woh", "woh", "vo", "aur", "bhai", "bhaiya", "bhaiyo", "bhaiyon", "kar", "kare",
    "karo", "karna", "karne", "raha", "rahi", "rahe", "mein", "nahin", "nahi", "nhi", "nhii",
    "kuch", "kuchh", "kch", "aap", "hum", "tum", "mera", "meri", "mere", "tera", "teri", "tere", "mra", "mri", "mre",
    "tra", "tri", "tre", "apna", "apne", "apni", "apn", "apko", "aapko", "koi", "kisi", "kisiko", "kisine", "kisinne",
    "sabko", "sabka", "sabki", "sabke", "sbko", "sbka", "sbki", "sbke", "wale", "wali", "wala", "waala", "waali", "waale",
    "uska", "uski", "uske", "usne", "usse", "usse", "iska", "iski", "iske", "isne", "isse",
    "usko", "usko", "isko", "unka", "unki", "unke", "inhe", "unhe",
    "hn", "hna", "haii", "haiii",
    "hota", "hoti", "hote", "hoga", "hogi", "hoge", "gaya", "gaye", "gayi", "gayaa", "liye", "baat", "kaam",
    "aaj", "kal", "sirf", "bohot", "bahut", "accha", "achha", "achhi", "aisa", "aise", "kaisi",
    "kaise", "kaisa", "kyun", "kyu", "shukriya", "dost", "doston", "dosto", "yaar", "yr", "yrr", "yrrr", "sabse",
    "sbse", "jab", "tab", "kab", "agar", "magar", "lekin", "bhi", "toh", "mujhe", "tujhe",
    "unhe", "inhe", "unka", "inka", "unki", "inki", "unke", "inke", "dekho", "dekha", "bolo", "batao",
    "suno", "samjho", "chahiye", "chahie", "chahiyea", "chahiyen", "hona", "wala", "ghar", "jaoge", "aoge", "boliye", "dekhiye",
    "sharm", "duniya", "zindagi", "naya", "nayi", "naye", "samachar", "bharat", "kitna", "kitne", "kitni",
    "kisse", "kisko", "kisne", "kisi", "kahan", "jahan", "wahan", "yahan", "sab", "sabhi", "sbhi",
    "sath", "saath", "sth", "pata", "patta", "pta", "samajh", "samjho", "samjha", "samjhe", "smjh", "smjha", "smjhe", "smjho", "smjhna", "smjhne", "dekh", "dekhe",
    "dekhna", "dekhne", "mouka", "mauka", "shyd", "shayad", "lag", "laga", "lagi", "lage", "lagta",
    "lagti", "lagte", "chal", "chalo", "chali", "chala", "chalega", "chale", "banao", "bana", "bna",
    "banaye", "banaya", "banayege", "banayenge", "karun", "karon", "karoon", "karenge", "karega", "karegi",
    "karo", "kr", "krr", "kro", "kra", "kri", "kre", "krna", "krne", "krta", "krti", "krte", "kardiya", "kardo", "krdo", "krdia", "krdiyo",
    "rha", "rhi", "rhe", "rhna", "rhne", "bata", "bataya", "bol", "bola", "boli", "bole", "bhabhi", "dada", "didi",
    "saab", "sahib", "ji", "shri", "kaka", "chacha", "mama", "babu", "beta", "beti", "soch", "socho",
    "socha", "phir", "pehle", "pehlay", "baad", "bade", "bada", "badi", "chota", "choti", "chote",
    "kam", "zyada", "jyada", "rahega", "rahegi", "rahenge", "paas", "andar", "bahar", "aage",
    "peeche", "piche", "sahi", "galat", "jhoot", "sach", "pagal", "chutiya", "gandu", "bc", "mc",
    "bhosdike", "behenchod", "bakwas", "ganda", "gandi", "bakchod", "bakchodi", "chutiye", "bilkul",
    "zaroor", "jaroor", "waha", "yaha", "kaha", "idhar", "udhar", "kidhar", "idhr", "udhr", "kidhr",
    "isliye", "usliye", "kisliye", "taki", "jabki", "dhyan", "kripya", "dhanyawad", "namaste", "namastey", "namasthe", "namaskar", "namskar", "namaskaram", "namaskara", "namskara", "pranam", "pranaam", "ramram",
    "adab", "satsriakal", "khuda", "hafiz", "khudahafiz", "bataiye", "dekhuye", "karaye", "karein",
    "kijiye", "kijiyega", "rakho", "rakha", "rakhi", "rakhe", "dikho", "dikha", "dikhe", "dikhao",
    "bhejo", "bheja", "bheji", "bheje", "bhejdo", "bhejdia", "bhejdiyo", "bhj", "bhjo", "bhjna", "laao", "laaya", "laayi", "laaye", "aaya", "aayi", "aaye",
    "aana", "aane", "aao", "jao", "jaana", "jaane", "gaye", "gayi", "hmara", "hmari", "hmare", "hamara",
    "hamari", "hamare", "tumhara", "tumhari", "tumhare", "kisme", "kismein", "isme", "ismein", "usme",
    "usmein", "jisme", "jismein", "ka", "ki", "ke", "ko", "lekr", "lekar", "leke", "leker", "hogyi", "hogya", "hogaye", "mtt", "mth",
    "aman", "asha", "shanti", "desh", "rashtra", "sarkar", "sarkaar", "neta", "dharma", "dharm",
    "jai", "jay", "jaihind", "jaiho", "vande", "mataram", "namo", "har", "mahadev", "baba", "bhagwan", "prabhu", "shree", "sitaram", "radhe",

    # Pashto markers
    "che", "chi", "ao", "aw", "mung", "mungo", "tasu", "staso", "dwi", "hagha",
    "watan", "khpal", "sara", "bande", "yem", "yam", "kawi", "kawal", "laral",
    "pakhair", "manana", "dera", "sakht", "wroor", "khudai", "zama", "dasi",
    "hasi", "tsanga", "yast", "kawom", "kawel", "kho", "tolwakht", "zmaka", "zma",
    "dase", "hase", "sang", "sanga", "wroora", "wrora", "ghwari", "ghwaro",
    "kawelo", "kolo", "rokts", "plar", "mor", "khor", "wror", "kor", "sta", "zmo",
    "zmoong", "zmong", "tasoo", "khabara", "khabari", "khabare", "zyaat",
    "zyat", "pakhtoon", "pashtun", "pakhtun", "pukhtun",

    # Bengali markers
    "ami", "tumi", "apni", "kemon", "acho", "achen", "korcho", "bhalo", "hobe",
    "hoyeche", "amar", "tomar", "ekta", "korte", "korbo", "khobor", "shob",

    # Punjabi markers
    "assi", "tussi", "kiddan", "changa", "hoya", "karda", "kardi", "veere",
    "paaji", "ithe", "uthe", "tuhanu", "saanu",

    # Nepali markers
    "dimag", "navako", "nepali", "dharma", "naam", "boula", "bhaag", "halka",
    "garne", "garda", "bhayeko", "timi", "timro", "mero", "haami", "tapai",
    "tapaiko", "cha", "chhan", "theyo", "thiyo", "sanga", "kura", "hoin", "hoina", "chha",

    # Romanized Kannada markers
    "hogbeku", "madbeku", "agbeku", "irbeku", "barbeku", "kodbeku", "nodbeku", "helbeku",
    "todagbeku", "ilbeku", "agaku", "agalla", "sigalla", "madalla", "bartilla", "hogtilla",
    "maadtilla", "gottilla", "gottila", "bodtilla", "tiliyalla", "enda", "indha", "inda",
    "gee", "ige", "alli", "alliye", "ante", "anthe", "kooda", "kuda", "nalli",
    "nallii", "andre", "aandre", "sikka", "patte", "sikkapatte", "adru", "aadru", "edella",
    "idella", "ella", "yella", "yaavag", "yaavaga", "yaak", "yaake", "yake", "enu", "yenu",
    "yen", "elli", "yelli", "hege", "heege", "heng", "henge", "nod", "nodi", "nodo", "hel",
    "heli", "hego", "agutte", "aaguthe", "aagutha", "gothu", "gottu", "gothilla", "ilve",
    "alva", "alvaa", "howto", "houthu", "houdu", "haudu", "matte", "mathe", "ivaga", "eevaaga",
    "eega", "iga", "nam", "namma", "nim", "nimma", "nange", "nimge", "navu", "naavu", "neevu",
    "nivuu", "avaru", "aavaru", "avru", "ivru", "yaaru", "yaru", "bekilla", "ilva", "alla",
    "allva", "madi", "maadi", "madoke", "madaka", "mado", "maado", "madbedi", "madaku",

    # Romanized Tamil markers
    "panna", "pannu", "panrom", "panranga", "irukku", "iruku", "illai", "illaiye", "illa",
    "illama", "varum", "vara", "varanga", "theriyum", "theriyala", "teriyum", "mudiyum",
    "mudiyala", "sollu", "solla", "solranga", "machi", "machan", "mame", "yenna", "enna",
    "ethu", "ithu", "edhu", "idhukku", "edhukku", "enga", "enge", "epdi", "eppadi", "eppdi",
    "appo", "ippo", "aana", "aanaa", "aaama", "ama",

    # Romanized Telugu markers
    "kavali", "kaavali", "ledu", "ledhu", "chala", "chaala", "cheya", "cheyali", "cheyandi",
    "chesa", "chesaru", "chestharu", "estaru", "undi", "undhi", "unnaru", "unaru", "eppudu",
    "yappudu", "yeppudu", "evaru", "yevaru", "ekada", "ekkada", "yekkada", "ela", "yela",
    "enti", "yenti", "yem", "enduku", "yenduku", "mastaaru", "sare", "alage", "alaage",
    "manchi", "pedda", "chinna", "roju", "avunu", "kadu", "kaadu", "kadhu",

    # Romanized Malayalam markers
    "undo", "und", "illallo", "nokku", "nokki", "noku", "parayu", "parayuga",
    "nalla", "valiya", "chiriya", "cheyyan", "cheyydhu", "cheythu", "cheyyaa", "njan",
    "njanu", "ningal", "ningalkku", "enikku", "enkku", "eppol", "ippol",
    "aarnu", "aayirunnu", "aano", "alle", "athe", "aane",

    # Romanized Arabic / Maghrebi (Algerian, Moroccan, Tunisian) markers
    "habibi", "habibti", "wallah", "wallahi", "walla", "inshallah", "mashallah",
    "bismillah", "alhamdulillah", "subhanallah", "yallah", "yalla", "haram",
    "halal", "madrasa", "masjid", "eid", "ramadan", "sadaqa", "zakat",
    "khalas", "mafi", "tamam", "tayeb", "tayib", "wesh", "kifesh", "kifak",
    "chkoun", "wach", "bghit", "nta", "nti", "ntuma", "rani", "kayn",
    "makaynch", "wakha", "safi", "mezyan", "zwina", "zwine", "khoya", "khti",
    "oukhti", "akhi", "hamdullah", "baraka", "nshallah", "bzaf", "bzzaf",
    "chaf", "darel", "khawa", "khawna", "moul", "moula", "darou", "daruh", "zahi",
    "sahbi", "3lech", "3lesh", "nchallah", "inchallah", "elhamdullah", "bghith",
    "bghiti", "daba", "hdaya", "flous", "flouss", "choufi", "chouf", "gali",
    "galtli", "galtha",

    # Serbo-Croatian / Bosnian / Serbian / Croatian markers (Latin script)
    "smo", "ste", "nisam", "nisi", "nije", "nismo", "niste", "nisu",
    "kako", "zasto", "zašto", "tako", "ovaj", "onaj", "moj", "tvoj", "dobro",
    "malo", "puno", "zato", "prema", "koji", "koja", "koje", "kojim", "kojih",
    "nista", "ništa", "treba", "moze", "može", "mislim", "ljudi", "cesto", "često",
    "istina", "smatram", "drugoj", "strani", "saznalo", "namerno", "ispred",
    "njegovog", "stana", "snimak", "odnosno", "svaki", "svaka", "svako", "svega",
    "toga", "tome", "takođe", "takode", "inace", "inače", "uglavnom",
    "mozda", "možda", "valjda", "nekog", "neke", "neki", "nekih", "jeste",
    "uopste", "uopšte", "zajedno", "opet", "jedan", "jedna", "jedno", "ovog",
    "ovom", "onom", "onog", "onoj", "ovoj", "sama", "samo", "sva", "svi",
}


ROMANIZED_SUFFIXES = ("beku", "tilla", "galla", "kudhu", "undhi")


def contains_romanized_markers(text):
    """Checks if any distinct word token (raw, elongated-normalized, or suffix-matched) belongs to ROMANIZED_MARKERS.
    
    Uses regex-based word extraction so punctuation-joined tokens like
    'bna....kya??' are correctly split into ['bna', 'kya'] — allowing 'kya'
    to be detected as a romanized Hindi marker even when glued to another word.
    """
    if not text:
        return False
    words = _extract_words(text)
    for w in words:
        norm = _normalize_word(w)
        if w in ROMANIZED_MARKERS or norm in ROMANIZED_MARKERS:
            return True
        if len(w) > 4 and any(w.endswith(sfx) for sfx in ROMANIZED_SUFFIXES):
            return True
    return False


ENGLISH_COMMON_VOCABULARY = {
    *ENGLISH_FUNCTION_WORDS,
    "police", "arrest", "arrested", "suspect", "suspects", "breaking", "news", "today",
    "yesterday", "tomorrow", "update", "updates", "live", "game", "games", "gaming", "play",
    "player", "players", "best", "better", "good", "great", "bad", "worst", "new", "old",
    "first", "last", "top", "world", "state", "year", "years", "time", "day", "days", "week",
    "month", "life", "people", "man", "woman", "child", "children", "question", "help", "guide",
    "watch", "read", "share", "like", "follow", "car", "cars", "phone", "apple", "google", "meta", "facebook", "instagram", "whatsapp", "twitter", "youtube", "tiktok", "snapchat", "openai", "chatgpt", "reel", "reels", "shorts", "code",
    "data", "system", "app", "pro", "max", "screen", "chip", "ram", "ssd", "mini", "air", "laser",
    "sale", "promo", "price", "discount", "buy", "sell", "order", "units", "store", "shop",
    "service", "business", "market", "stock", "trade", "money", "cargo", "aircraft", "flight",
    "pilot", "plane", "travel", "city", "hotel", "scroll", "answer", "concise", "relic", "panther",
    "black", "white", "red", "blue", "green", "color", "tank", "ink", "replace", "avoided", "honest",
    "anime", "starts", "season", "episode", "character", "story", "chapter", "missing", "example",
    "using", "done", "minutes", "hours", "found", "lost", "killed", "died", "born", "won", "win",
    "lose", "war", "peace", "fight", "love", "hate", "happy", "sad", "annoyed", "thoughts", "think",
    "know", "error", "exception", "thread", "pointer", "null", "core", "processor", "desktop",
    "threads", "cores", "cache", "turbo", "action", "required", "server", "status", "release",
    "download", "install", "account", "device", "version", "fixes", "bugs", "crashes", "build",
    "project", "working", "intel", "amd", "nvidia", "hardware", "software", "network", "client",
    "morning", "night", "evening", "afternoon", "birthday", "congratulations", "welcome", "thanks",
    "thank", "please", "sorry", "hello", "hi", "hey", "sir", "president", "minister", "government",
    "ok", "okay", "okey", "yes", "yeah", "yep", "yea", "nah", "no", "nope", "bye", "goodbye",
    "pls", "thx", "ty", "tq", "omg", "lol", "rofl", "lmao", "wtf", "bro", "dude", "guy", "guys",
    "mate", "wow", "nice", "super", "cool", "awesome", "perfect", "ew", "eww", "amen", "hallelujah",
    "god", "lord", "jesus", "christ", "holy", "bless", "blessed", "blessings", "pray", "prayers",
    "praying", "yuck", "gross", "meh", "yikes", "oops", "yay", "cringe", "epic", "legend", "vibes",
    "mood", "lit", "slay",
    "hospital", "doctor", "school", "college", "university", "student", "teacher", "job", "work",
    "office", "company", "bank", "rupee", "dollar", "card", "tax", "cost", "street", "road",
    "house", "home", "family", "father", "mother", "brother", "sister", "friend", "team", "match",
    "winner", "loss", "movie", "film", "music", "song", "photo", "image", "picture", "camera",
    "media", "show", "star", "actor", "actress", "book", "paper", "article", "interview", "press",
    "channel", "tv", "web", "site", "internet", "social", "comment", "subscribe", "profile",
    "viral", "trending", "explore", "explorepage", "fyp", "foryou", "foryoupage", "reel", "reels",
    "reelsinstagram", "post", "posts", "feed", "creator", "content", "daily", "instadaily", "instagood",
    "picoftheday", "photooftheday", "fitness", "gym", "workout", "motivation", "lifestyle", "travel",
    "fashion", "beauty", "nature", "style", "art", "artist", "design", "dance", "comedy", "funny",
    "meme", "memes", "challenge", "vlog", "shorts", "vibes", "follow", "follower", "followers",
    "password", "email", "mobile", "application", "database", "power", "energy", "oil", "gas",
    "bus", "train", "ship", "boat", "driver", "trip", "tour", "food", "water", "drink", "restaurant",
    "eat", "cook", "kitchen", "room", "door", "window", "building", "land", "earth", "space",
    "astronaut", "astronauts", "cosmonaut", "rocket", "satellite", "spacecraft", "nasa", "isro", "spacex", "orbit", "planet",
    "sky", "sun", "moon", "rain", "storm", "wind", "snow", "weather", "temp", "temperature",
    "fire", "cold", "ice", "ocean", "sea", "river", "mountain", "tree", "plant", "animal", "dog",
    "cat", "bird", "fish", "nature", "science", "tech", "technology", "ai", "cpu", "gpu", "usb",
    "wifi", "windows", "linux", "mac", "android", "ios", "coding", "developer", "dev", "bug",
    "fix", "issue", "warning", "fail", "failed", "failure", "success", "successful", "pass",
    "passed", "start", "stop", "close", "open", "create", "delete", "remove", "add", "change",
    "save", "load", "upload", "patch", "api", "url", "http", "https", "json", "xml", "html",
    "css", "js", "sql", "db", "admin", "login", "logout", "auth", "key", "id", "name", "type",
    "value", "list", "array", "string", "int", "bool", "true", "false", "crash"
}


def has_english_vocabulary(text, min_matches=1, min_ratio=0.15):
    """Checks whether the text contains recognized English words.
    
    Uses regex-based word extraction so punctuation-joined tokens like
    'bna....kya??' are split correctly before vocabulary matching.
    For short texts (< 5 words), requires AT LEAST ONE recognized English word.
    """
    words = [w for w in _extract_words(text) if len(w) >= 2 and not w.isdigit()]
    if not words:
        return False
    matched = sum(1 for w in words if w in ENGLISH_COMMON_VOCABULARY or _normalize_word(w) in ENGLISH_COMMON_VOCABULARY)
    if len(words) < 5:
        return matched >= 1
    return matched >= min_matches and (matched / len(words)) >= min_ratio


def detect_language_strict_english(
    text,
    model_path="lid.176.bin",
    en_min_confidence=0.85,
    ascii_min_ratio=0.90,
    general_min_confidence=0.60,
):
    """
    Watertight language detection that prevents romanized scripts and Serbo-Croatian/Slavic
    texts from being falsely classified as English, while accurately identifying pure
    English posts, tech specs, error logs, and titles.

    Layers:
      1. Explicit Romanized / foreign word blacklist (instant rejection of non-English text)
      2. Model detection via fastText (with langdetect fallback)
      3. For English ('en'):
         - ASCII letter ratio >= ascii_min_ratio (0.90)
         - Must not contain non-Latin script characters (Devanagari, Arabic, CJK, etc.)
         - Must pass English function word check OR English vocabulary check
      4. For other languages:
         - Confidence >= general_min_confidence (0.60)
         - Low-confidence guesses on Latin text are rejected to avoid
           assigning Portuguese or Serbian to unknown romanized text.

    Returns:
        (lang_code, confidence, is_strict_english)
    """
    cleaned = clean_text(text)

    # ---------------------------------------------------------------------------
    # NEW: Hashtag / Handle / Emoji smart resolution
    # ---------------------------------------------------------------------------
    # Many posts are readable English but get flagged as 'unknown' because heavy
    # use of @handles, #hashtags, and emojis dilutes fastText's English confidence.
    # Strategy:
    #   1. If the original text contains NO non-Latin script characters (Devanagari,
    #      Arabic, CJK, etc.) AND no Romanized non-English markers, produce a
    #      "deep cleaned" version with handles and hashtags stripped.
    #   2. Run detection on that stripped text — if it has English vocabulary /
    #      function words, return "en" immediately.
    #   3. If NOTHING is left after stripping (pure emoji / handle / link post with
    #      no Latin words at all), and there is no non-Latin script, classify "en"
    #      (run.py will fast-path copy it without wasting a translation API call).
    # ---------------------------------------------------------------------------
    raw_text = text or ""
    if not contains_non_latin_script(raw_text):
        deep_cleaned = clean_text_deep(raw_text)

        # Case A: post is ONLY noise (emojis, handles, links, hashtag symbols) —
        # no meaningful words at all in any script.
        if is_hashtag_handle_emoji_only(raw_text):
            return "en", 1.0, True

        # Case B: deep-cleaned text has readable English words
        # Note: romanized marker check runs on deep_cleaned (after stripping handles/hashtags)
        # so a hashtag like #EktaDiwas or handle like @Rashtriya doesn't falsely block English.
        if deep_cleaned and not contains_non_latin_script(deep_cleaned) and not contains_romanized_markers(deep_cleaned):
            deep_real_words = [w for w in deep_cleaned.split() if any(c.isalpha() for c in w)]
            if deep_real_words:
                # Try fastText on the stripped text
                deep_lang, deep_conf = detect_language(deep_cleaned, model_path)
                if deep_lang == "en":
                    return "en", deep_conf, True
                # English vocabulary / function words are a reliable signal even at low fastText conf
                if has_english_vocabulary(deep_cleaned) or has_english_function_words(deep_cleaned):
                    return "en", max(deep_conf or 0.0, 0.70), True

    # ---------------------------------------------------------------------------
    # Original detection path (unchanged)
    # ---------------------------------------------------------------------------
    if not cleaned:
        return None, 0.0, False

    # Guard: reject text that has no real alphabetic words (e.g. title = "..." or "---")
    # FastText will happily assign a language to pure punctuation — we must skip these.
    real_words = [w for w in cleaned.split() if any(c.isalpha() for c in w)]
    if not real_words:
        return None, 0.0, False

    # Layer 1: Check for explicit romanized words / foreign markers (instant reject)
    if contains_romanized_markers(cleaned):
        return None, 0.0, False

    lang, conf = detect_language(cleaned, model_path)

    if not lang:
        return None, conf, False

    if lang == "en":
        # Layer 2a: ASCII ratio check (must be Latin script)
        ratio = ascii_letter_ratio(cleaned)
        if ratio < ascii_min_ratio:
            return None, conf, False

        # Guard: Reject text containing non-Latin scripts (e.g. CJK Hanzi/Kanji, Devanagari, Arabic, Cyrillic)
        # to ensure mixed-language posts with untranslated foreign script characters are saved as 'unknown' for translation.
        if contains_non_latin_script(cleaned):
            return None, conf, False

        # Layer 2b: High confidence pick -> trust fastText prediction
        if conf >= en_min_confidence:
            return "en", conf, True

        # Layer 2c: Lower confidence verified by recognized English function words or vocabulary
        if has_english_function_words(cleaned) or has_english_vocabulary(cleaned):
            return "en", conf, True

        # Layer 2d: Unseen short English titles / technical phrases (< 6 words)
        # If fastText predicted 'en' and text is pure ASCII with no Romanized markers, classify as 'en'.
        if len(real_words) < 6 and conf >= 0.30:
            return "en", conf, True

        return None, conf, False
    else:
        # Layer 3a: Non-English predictions on ASCII text (e.g., 'es', 'it', 'pt', 'fr')
        ratio = ascii_letter_ratio(cleaned)
        is_ascii = ratio >= ascii_min_ratio

        if is_ascii and not contains_romanized_markers(cleaned):
            # If text has verified English vocabulary (e.g. "Ok", "Okay", "Yes", "Hello bro"),
            # override fastText model misprediction (e.g. 'it' or 'es') and classify as 'en'.
            if has_english_vocabulary(cleaned):
                return "en", conf, True

            # Discard low-confidence predictions (< general_min_confidence e.g. 0.70) on ASCII text
            # (e.g. 'ARSA' -> 'es' 0.56, single short names/acronyms). Return None (unknown).
            if conf < general_min_confidence:
                return None, conf, False

        # Layer 3b: High-confidence non-English → trust the model
        if conf >= general_min_confidence:
            return lang, conf, False

        return None, conf, False


# ---------------------------------------------------------------------------
# Database utilities
# ---------------------------------------------------------------------------

def get_db_connection(host, port, dbname, user, password):
    """Open and return a psycopg2 connection."""
    import psycopg2
    return psycopg2.connect(
        host=host, port=int(port), dbname=dbname, user=user, password=password
    )


def ensure_language_column(conn, table_name, column_name="language"):
    """Add a TEXT column to table_name if it does not already exist."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name=%s AND column_name=%s",
            (table_name, column_name),
        )
        exists = cur.fetchone() is not None
    if not exists:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("ALTER TABLE {} ADD COLUMN {} TEXT").format(
                    sql.Identifier(table_name), sql.Identifier(column_name)
                )
            )
        conn.commit()
        print(f"[INFO] Added column '{column_name}' to table '{table_name}'.")
    else:
        print(f"[INFO] Column '{column_name}' already exists in '{table_name}'.")


def find_id_column(conn, table_name):
    """Dynamically determine primary key or ID column for table_name."""
    with conn.cursor() as cur:
        # Fetch all actual existing columns in this table first
        cur.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name=%s",
            (table_name,),
        )
        existing_cols = {r[0] for r in cur.fetchall()}

        # 1. High-priority domain ID column checks (e.g. 'tweet_id' for Twitter tables)
        if "tweet_id" in existing_cols and ("tweet" in table_name or "twitter" in table_name or "id" not in existing_cols):
            return "tweet_id"

        if "comment_id" in existing_cols and ("comment" in table_name or "id" not in existing_cols):
            return "comment_id"

        if "post_id" in existing_cols and ("post" in table_name or "id" not in existing_cols):
            return "post_id"

        if "video_id" in existing_cols and ("video" in table_name or "id" not in existing_cols):
            return "video_id"

        # 2. Check primary key constraint in PostgreSQL catalog
        cur.execute(
            """
            SELECT kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
            WHERE tc.constraint_type = 'PRIMARY KEY'
              AND tc.table_name = %s
            ORDER BY kcu.ordinal_position
            LIMIT 1;
            """,
            (table_name,),
        )
        row = cur.fetchone()
        if row and row[0] and row[0] in existing_cols:
            return row[0]

        # 3. Check candidate ID column names from config / .env
        clean_tbl = table_name.rstrip('s')
        table_specific = [f"{clean_tbl}_id", f"{table_name}_id"]
        config_candidate_ids = CANDIDATE_ID_FIELDS
        candidate_ids = table_specific + [c for c in config_candidate_ids if c not in table_specific]
        for candidate in candidate_ids:
            if candidate in existing_cols:
                return candidate

        # 4. Fallback to first column
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name=%s ORDER BY ordinal_position LIMIT 1",
            (table_name,),
        )
        row = cur.fetchone()
        if row and row[0]:
            return row[0]

    return "tweet_id" if ("tweet" in table_name or "twitter" in table_name) else "id"


def _flush_updates(conn, table, id_col, col, updates):
    """Batch-write (lang, id) pairs to the database using the target primary key/ID column."""
    query = sql.SQL("UPDATE {} SET {}=%s WHERE {}=%s").format(
        sql.Identifier(table),
        sql.Identifier(col),
        sql.Identifier(id_col)
    )
    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(
            cur,
            query,
            updates,
        )
    conn.commit()


def detect_and_update_table(
    conn,
    table_name,
    text_columns=None,
    lang_column="language",
    limit=None,
    batch_size=500,
    en_min_confidence=0.85,
    ascii_min_ratio=0.95,
):
    """
    Scan rows in table_name where detected_language IS NULL (i.e. the translation
    API has not yet processed the row), detect the language of the text using
    fastText, and write it back to lang_column.

    Using detected_language IS NULL as the gate:
      - detected_language is populated by the translation API after translation runs.
      - NULL means the row is untranslated, regardless of what the scraper stored
        in the language column. This correctly handles wrong scraped languages.
      - Re-running fastText on the same text is safe — detection is deterministic.
      - Falls back to lang_column IS NULL if detected_language column does not exist.

    Reports per-language counts at the end.
    Returns tuple (updated_count, lang_counts_dict).
    """
    if text_columns is None:
        text_columns = CANDIDATE_TEXT_FIELDS

    # 1. Ensure the language column exists
    ensure_language_column(conn, table_name, lang_column)

    # 2. Discover primary key/ID column and text columns in this table
    id_col = find_id_column(conn, table_name)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name=%s AND data_type IN ('text','character varying')",
            (table_name,),
        )
        existing = {r[0] for r in cur.fetchall()}
    active_cols = [c for c in text_columns if c in existing]
    if not active_cols:
        print(f"[ERROR] None of {text_columns} exist in '{table_name}'. Skipping.")
        return 0, {}

    print(f"[INFO] Using ID column '{id_col}' and text columns {active_cols} for '{table_name}'.")

    # 3. Build WHERE clause: target rows where detected_language IS NULL.
    #
    #    detected_language is set by the translation API after translation runs.
    #    NULL means the row has not been translated yet, so language detection
    #    should (re-)run on it. This correctly catches:
    #      - Brand new rows with no language at all
    #      - Rows where the scraper stored a wrong language value
    #    Falls back to lang_column IS NULL if detected_language doesn't exist.

    select_fields = [sql.Identifier(id_col)] + [sql.Identifier(c) for c in active_cols]

    detected_lang_col = "detected_language"
    if detected_lang_col in existing:
        print(f"[INFO] Targeting rows where {detected_lang_col} IS NULL.")
        if limit:
            select_query = sql.SQL(
                "SELECT {} FROM {} WHERE {} IS NULL LIMIT %s"
            ).format(
                sql.SQL(", ").join(select_fields),
                sql.Identifier(table_name),
                sql.Identifier(detected_lang_col),
            )
            params = (limit,)
        else:
            select_query = sql.SQL(
                "SELECT {} FROM {} WHERE {} IS NULL"
            ).format(
                sql.SQL(", ").join(select_fields),
                sql.Identifier(table_name),
                sql.Identifier(detected_lang_col),
            )
            params = ()
    else:
        # Fallback: detected_language column not found — use lang_column IS NULL
        print(
            f"[INFO] '{detected_lang_col}' column not found in '{table_name}'. "
            f"Falling back to '{lang_column} IS NULL' filter."
        )
        if limit:
            select_query = sql.SQL(
                "SELECT {} FROM {} WHERE {} IS NULL LIMIT %s"
            ).format(
                sql.SQL(", ").join(select_fields),
                sql.Identifier(table_name),
                sql.Identifier(lang_column),
            )
            params = (limit,)
        else:
            select_query = sql.SQL(
                "SELECT {} FROM {} WHERE {} IS NULL"
            ).format(
                sql.SQL(", ").join(select_fields),
                sql.Identifier(table_name),
                sql.Identifier(lang_column),
            )
            params = ()

    with conn.cursor() as cur:
        cur.execute(select_query, params)
        rows = cur.fetchall()

    total = len(rows)
    print(f"[INFO] {total} rows to process in '{table_name}'.")
    if total == 0:
        print(f"[INFO] Nothing to process in '{table_name}'.")
        return 0, {}

    # 4. Detect language row-by-row, batch-commit updates
    lang_counts = {}
    updated = 0
    skipped = 0
    updates = []  # (lang_code, row_id)

    for row in rows:
        row_id = row[0]
        col_values = row[1:]

        # Detect each text column independently — do NOT join fields together.
        # Joining title + body can cause a short non-English title to be drowned
        # out by a long English body, producing a false "en" classification.
        field_langs = []   # per-field language labels
        field_confs = []   # per-field confidence scores
        has_content = False

        for val in col_values:
            if not val or not isinstance(val, str) or not val.strip():
                continue
            has_content = True
            f_lang, f_conf, f_strict_en = detect_language_strict_english(
                val.strip(),
                en_min_confidence=en_min_confidence,
                ascii_min_ratio=ascii_min_ratio,
            )
            if f_lang == "en" and not f_strict_en:
                field_langs.append("unknown")
                field_confs.append(f_conf)
            elif f_lang:
                field_langs.append(f_lang)
                field_confs.append(f_conf)
            else:
                field_langs.append("unknown")
                field_confs.append(f_conf)

        if not has_content:
            skipped += 1
            continue

        if not field_langs:
            # All fields were empty or undetectable
            lang_label = "unknown"
        elif len(field_langs) == 1:
            # Only one field had content — use it directly
            lang_label = field_langs[0]
        else:
            # Multiple fields — apply consensus:
            unique_langs = set(field_langs)
            non_en_langs = unique_langs - {"en", "unknown"}

            if len(unique_langs) == 1:
                # All fields agree → use the unanimous language
                lang_label = field_langs[0]
            elif "en" in unique_langs and non_en_langs:
                # Mixed: some fields are English, others are non-English.
                # Treat the whole record as the non-English language
                # (it contains non-English content that needs translation).
                if len(non_en_langs) == 1:
                    lang_label = next(iter(non_en_langs))
                else:
                    # Multiple different non-English languages → unknown for safety
                    lang_label = "unknown"
            elif non_en_langs:
                # All non-English (no "en" fields), possibly multiple languages
                if len(non_en_langs) == 1:
                    lang_label = next(iter(non_en_langs))
                else:
                    # Multiple different non-English languages → unknown
                    lang_label = "unknown"
            else:
                # All fields were "en" or "unknown"
                if "en" in unique_langs:
                    lang_label = "en"
                else:
                    lang_label = "unknown"

        lang_counts[lang_label] = lang_counts.get(lang_label, 0) + 1
        updates.append((lang_label, row_id))
        updated += 1

        # Batch commit
        if len(updates) >= batch_size:
            _flush_updates(conn, table_name, id_col, lang_column, updates)
            print(f"  ... committed {updated}/{total} rows", flush=True)
            updates.clear()

    # Final flush
    if updates:
        _flush_updates(conn, table_name, id_col, lang_column, updates)

    print(f"\n[DONE] Updated {updated} rows in '{table_name}', skipped {skipped} empty rows.")
    print("Language distribution:")
    for lang_label, count in sorted(lang_counts.items(), key=lambda x: -x[1]):
        pct = count / updated * 100 if updated else 0
        print(f"  {lang_label:12s}  {count:6d}  ({pct:.1f}%)")

    return updated, lang_counts


def detect_and_update_tables(
    conn,
    tables=None,
    text_columns=None,
    lang_column="language",
    limit=None,
    batch_size=500,
    en_min_confidence=0.70,
    ascii_min_ratio=0.95,
):
    """
    Process multiple database tables for language detection.

    If tables is None or empty:
      - Uses TARGET_TABLES from config.py / .env if present.
      - Otherwise auto-discovers all base tables in public schema containing candidate text fields.
    """
    if text_columns is None:
        text_columns = CANDIDATE_TEXT_FIELDS

    with conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        )
        all_db_tables = {r[0] for r in cur.fetchall()}

    if not tables:
        if TARGET_TABLES:
            target_list = [t for t in TARGET_TABLES if t in all_db_tables]
            print(f"[INFO] Using TARGET_TABLES from config ({len(target_list)} tables): {target_list}")
            tables = target_list
        else:
            # Auto-discover all tables that have candidate translatable text columns
            tables = []
            for t in sorted(all_db_tables):
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name=%s AND data_type IN ('text','character varying')",
                        (t,),
                    )
                    existing = {r[0] for r in cur.fetchall()}
                if any(c in existing for c in text_columns):
                    tables.append(t)
            print(f"[INFO] Auto-discovered {len(tables)} table(s) with candidate text columns: {tables}")

    if not tables:
        print("[WARNING] No valid tables found to process.")
        return {}

    overall_counts = {}
    total_updated_all = 0

    print("=" * 70)
    print(f"  Starting Multi-Table Language Detection across {len(tables)} table(s)")
    print("=" * 70)

    for i, table_name in enumerate(tables, 1):
        print(f"\n>>> [{i}/{len(tables)}] Table: '{table_name}'")
        res = detect_and_update_table(
            conn,
            table_name=table_name,
            text_columns=text_columns,
            lang_column=lang_column,
            limit=limit,
            batch_size=batch_size,
            en_min_confidence=en_min_confidence,
            ascii_min_ratio=ascii_min_ratio,
        )
        if res:
            updated_count, counts = res
            total_updated_all += updated_count
            for lang, cnt in counts.items():
                overall_counts[lang] = overall_counts.get(lang, 0) + cnt

    print("\n" + "=" * 70)
    print(f"  MULTI-TABLE LANGUAGE DETECTION SUMMARY ({total_updated_all} total rows updated)")
    print("=" * 70)
    for lang_label, count in sorted(overall_counts.items(), key=lambda x: -x[1]):
        pct = count / total_updated_all * 100 if total_updated_all else 0
        print(f"  {lang_label:12s}  {count:6d}  ({pct:.1f}%)")
    print("=" * 70)

    return overall_counts


# ---------------------------------------------------------------------------
# CLI entry-point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)

    parser = argparse.ArgumentParser(description="fastText language detector for single or multiple DB tables")
    parser.add_argument("--table", "--tables", dest="tables", default="",
                        help="DB table(s) to process (comma-separated list, e.g. 'reddit_posts,telegram_posts', or 'all')")
    parser.add_argument("--limit", type=int, default=None, help="Max rows to process per table (default: all)")
    parser.add_argument("--host", default=DB_CONFIG.get("host", "10.10.116.215"))
    parser.add_argument("--port", default=str(DB_CONFIG.get("port", 13366)))
    parser.add_argument("--dbname", default=DB_CONFIG.get("database", "shaktidb_social"))
    parser.add_argument("--user", default=DB_CONFIG.get("user", "REDACTED"))
    parser.add_argument("--password", default=DB_CONFIG.get("password", "REDACTED"))
    parser.add_argument("--en-confidence", type=float, default=0.85,
                        help="Min fastText confidence to accept English (default 0.85)")
    parser.add_argument("--ascii-ratio", type=float, default=0.95,
                        help="Min ASCII letter ratio for strict English (default 0.95)")
    parser.add_argument("--smoke-test", action="store_true", help="Run offline fastText strict English unit tests")
    args = parser.parse_args()

    if args.smoke_test:
        # ---- Smoke test ----
        print("=" * 65)
        print("  Strict English Detection - Smoke Test")
        print("=" * 65)
        test_cases = [
            # (label,                  text,                                              expect_en)
            ("Pure English",          "The stock market fell sharply after the news.",     True),
            ("Pure English 2",        "How to reset your password in three easy steps.",   True),
            ("Pure English 3",        "Police have arrested two suspects in the case.",    True),
            ("Romanized Hindi",       "Yeh bahut achha hai aur mujhe bahut pasand hai.",   False),
            ("Romanized Urdu",        "Kya haal hai bhai aap kaise hain aaj kal",          False),
            ("Romanized Pashto",      "Da zmaka da Allah de ao mung ba hum da khudai",    False),
            ("Romanized Pashto 2",    "Za staso sara yam ao tol wakht staso sara yam",    False),
            ("Mixed Eng+Hindi",       "Hello yaar kya haal chal raha hai aaj",             False),
            ("Hinglish Shorthands",   "Please koi read kr do career ko lekr",              False),
            ("Native Arabic",         "\u0647\u0630\u0647 \u062c\u0645\u0644\u0629 \u0639\u0631\u0628\u064a\u0629 \u0643\u0627\u0645\u0644\u0629",        False),
            ("Native Hindi",          "\u092f\u0939 \u090f\u0915 \u0939\u093f\u0902\u0926\u0940 \u0935\u093e\u0915\u094d\u092f \u0939\u0948",             False),
            ("Mixed Eng+Chinese",     "In My Prime 生逢其时 from iQIYI. Airing on Sep.",  False),
            ("Chinese",               "\u8fd9\u662f\u4e2d\u6587\u6d4b\u8bd5\u53e5\u5b50",                          False),
            ("French",                "C'est une phrase de test en francais.",           False),
        ]

        for label, text, expect_en in test_cases:
            lang, conf, strict_en = detect_language_strict_english(text)
            result = "PASS" if (strict_en == expect_en) else "FAIL"
            print(f"[{result}] {label:25s}  lang={lang!r:6s}  conf={conf:.3f}  strict_en={strict_en}")

        print("=" * 65)

    else:
        # ---- Database multi-table processing ----
        print(f"Connecting to {args.host}:{args.port}/{args.dbname} ...")
        conn = get_db_connection(args.host, args.port, args.dbname, args.user, args.password)
        print("Connected.")

        if args.tables:
            if args.tables.strip().lower() == "all":
                target_tables = None
            else:
                target_tables = [t.strip() for t in args.tables.split(",") if t.strip()]
        else:
            target_tables = None  # Will default to TARGET_TABLES from config / .env

        detect_and_update_tables(
            conn,
            tables=target_tables,
            limit=args.limit,
            en_min_confidence=args.en_confidence,
            ascii_min_ratio=args.ascii_ratio,
        )
        conn.close()
