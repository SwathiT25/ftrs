import re

# Raw language values in this DB are extremely inconsistent: ISO 639-1 codes (hi, ta),
# ISO 639-2/3 codes (eng, fra, mya), full names (Hindi, Assamese), typos (hidi, hhinglish),
# locale variants (zh-CN, fa-AF), and multi-language tags (hi-ar, en, ar). This maps the
# messy raw value to a clean display name for analysts, and decides "is this pure English"
# for the source-language filter.

_NAME_MAP = {
    "en": "English", "eng": "English", "english": "English",
    "hi": "Hindi", "hindi": "Hindi", "hidi": "Hindi",
    "hinglish": "Hinglish", "hhinglish": "Hinglish",
    "ar": "Arabic", "arabic": "Arabic",
    "zh": "Chinese", "zho": "Chinese", "chinese": "Chinese",
    "zh-cn": "Chinese", "zh-hans": "Chinese",
    "zh-tw": "Chinese", "zh-hant": "Chinese",
    "cantonese": "Cantonese",
    "ur": "Urdu", "urdu": "Urdu",
    "ta": "Tamil", "tamil": "Tamil",
    "te": "Telugu", "telugu": "Telugu",
    "kn": "Kannada", "kannada": "Kannada",
    "ml": "Malayalam", "malayalam": "Malayalam",
    "mr": "Marathi", "marathi": "Marathi",
    "gu": "Gujarati", "gujarati": "Gujarati",
    "pa": "Punjabi", "punjabi": "Punjabi",
    "bn": "Bengali", "bengali": "Bengali",
    "as": "Assamese", "assamese": "Assamese",
    "or": "Odia", "odia": "Odia",
    "sa": "Sanskrit", "sanskrit": "Sanskrit",
    "sd": "Sindhi", "sindhi": "Sindhi",
    "si": "Sinhala", "sinhala": "Sinhala",
    "ne": "Nepali", "nepali": "Nepali",
    "new": "Newari",
    "gom": "Konkani (Goan)",
    "mni": "Manipuri", "manipuri": "Manipuri",
    "mizo": "Mizo",
    "kac": "Kachin", "kachin": "Kachin", "kachene": "Kachin",
    "shan": "Shan",
    "kha": "Khasi",
    "my": "Burmese", "mya": "Burmese", "burmese": "Burmese",
    "tib": "Tibetan", "bo": "Tibetan", "tibetan": "Tibetan",
    "dv": "Dhivehi", "mv": "Dhivehi", "dh": "Dhivehi", "dhiv": "Dhivehi",
    "dhivehi": "Dhivehi", "dhivethi": "Dhivehi", "divehi": "Dhivehi", "div": "Dhivehi",
    "maldivian": "Dhivehi",
    "fa": "Persian", "fa-af": "Persian (Dari)", "persian": "Persian",
    "pashto": "Pashto", "ps": "Pashto",
    "fr": "French", "fra": "French", "french": "French",
    "es": "Spanish", "spanish": "Spanish",
    "pt": "Portuguese", "portuguese": "Portuguese",
    "de": "German", "german": "German",
    "it": "Italian", "italian": "Italian",
    "nl": "Dutch", "dutch": "Dutch",
    "ru": "Russian", "rus": "Russian", "russian": "Russian",
    "uk": "Ukrainian", "ukrainian": "Ukrainian",
    "pl": "Polish", "polish": "Polish",
    "cs": "Czech", "sk": "Slovak", "slovak": "Slovak",
    "ro": "Romanian", "hu": "Hungarian", "bg": "Bulgarian",
    "sr": "Serbian", "hr": "Croatian", "sl": "Slovenian",
    "sq": "Albanian", "el": "Greek", "he": "Hebrew",
    "tr": "Turkish", "az": "Azerbaijani", "be": "Belarusian",
    "ca": "Catalan", "eu": "Basque", "la": "Latin", "lb": "Luxembourgish",
    "lt": "Lithuanian", "no": "Norwegian", "sv": "Swedish",
    "wa": "Walloon", "mhr": "Eastern Mari", "sga": "Old Irish",
    "id": "Indonesian", "in": "Indonesian", "indonesian": "Indonesian",  # "in" = deprecated ISO 639-1 code, superseded by "id"
    "ms": "Malay", "vi": "Vietnamese", "th": "Thai", "lo": "Lao",
    "km": "Khmer", "my2": "Burmese",
    "ja": "Japanese", "jp": "Japanese",
    "ko": "Korean",
    "tl": "Tagalog", "fil": "Filipino", "tagalog": "Tagalog",
    "cebuano": "Cebuano", "ceb": "Cebuano",
    "mn": "Mongolian",
    "da": "Danish", "et": "Estonian", "fi": "Finnish", "mk": "Macedonian",
    "als": "Albanian",  # ISO 639-3 Tosk Albanian; "sq" (ISO 639-1) already maps the same way
    "mi": "Maori", "mri": "Maori",
    "am": "Amharic", "sw": "Swahili", "swahili": "Swahili",
    "xh": "Xhosa", "zu": "Zulu", "za": "Zhuang",
    "sepedi": "Sepedi", "northern sotho": "Sepedi", "nigerian pidgin": "Nigerian Pidgin",
    # "und" is ISO 639-2's own "Undetermined" code — it covers BOTH genuinely
    # empty content (hashtags/URLs/emoji only) AND real text the detector failed
    # on (e.g. code-mixed, non-Latin scripts) - confirmed by a real Tamil+Sinhala
    # post tagged 'und' with translated_text still NULL. Never assume "und" means
    # nothing is there - always show it and let an analyst check.
    "und": "Unknown", "unknown": "Unknown", "unk": "Unknown", "un": "Unknown",  # "un" = TikTok's own undetermined code
    "qme": "Unknown", "qht": "Unknown", "qam": "Unknown", "qst": "Unknown",  # private-use codes, exact meaning undocumented
    "zxx": "N/A",  # official ISO 639-2 reserved meaning: no linguistic content
    "art": "Emoji / Symbols",  # ISO 639-2 code for Artificial/Emoji/Symbol content (e.g. 🎯)
    "mixed": "Mixed languages", "multi": "Mixed languages",
    "multilingual": "Mixed languages", "mix": "Mixed languages",
    # ISO 639-1/2/3 codes found in Social Media's detected_language data
    # (get_social_languages' "All platforms" distinct-value sweep) that
    # weren't covered above -- same reasoning as the News-side additions.
    "bal": "Balochi", "so": "Somali", "bs": "Bosnian", "eo": "Esperanto",
    "ht": "Haitian Creole", "haitian creole": "Haitian Creole",
    "ka": "Georgian", "af": "Afrikaans",
    "sh": "Serbo-Croatian", "uz": "Uzbek", "ha": "Hausa", "jbo": "Lojban",
    "kk": "Kazakh", "jv": "Javanese", "lao": "Lao", "lv": "Latvian",
    "tk": "Turkmen", "war": "Waray", "cy": "Welsh", "gl": "Galician",
    "mis": "Unknown",  # ISO 639-2 reserved: "uncoded languages"
    "ckb": "Kurdish (Sorani)", "kmr": "Kurdish (Kurmanji)", "ku": "Kurdish",
    "su": "Sundanese", "ba": "Bashkir", "br": "Breton", "hy": "Armenian",
    "lg": "Ganda", "nds": "Low German", "ia": "Interlingua", "is": "Icelandic",
    "oc": "Occitan", "ti": "Tigrinya", "yo": "Yoruba", "fy": "Western Frisian",
    "io": "Ido", "ky": "Kyrgyz", "wuu": "Wu Chinese", "mt": "Maltese",
    "nn": "Norwegian", "nb": "Norwegian", "om": "Oromo", "sat": "Santali",
    "tg": "Tajik", "ts": "Tsonga", "yue": "Cantonese", "bar": "Bavarian",
    "bpy": "Bishnupriya", "ee": "Ewe", "ga": "Irish", "ilo": "Ilocano",
    "lu": "Luba-Katanga", "mg": "Malagasy", "nap": "Neapolitan",
    "non": "Old Norse", "ny": "Nyanja", "rw": "Kinyarwanda", "sah": "Yakut",
    "sco": "Scots", "tgl": "Tagalog", "vo": "Volapuk",
}

# Buckets describe_language() can return that aren't a selectable language in
# their own right -- excluded from per-language dropdowns (news_service.py's
# get_news_languages, posts_service.py's get_social_languages). The static
# non_english/english/all options already cover "some real language" /
# "English" / "everything".
NON_LANGUAGE_LABELS = {"Unknown", "N/A", "Emoji / Symbols"}

_ENGLISH_TOKENS = {"en", "eng", "english"}

_UNKNOWN_TOKENS = {
    "und", "unknown", "unk", "un", "undefined",
    "qme", "qht", "qam", "qst",
    "zxx", "art",
}


def unknown_sql_tokens():
    return sorted(_UNKNOWN_TOKENS)


def is_unknown_language(code) -> bool:
    """Return True if code is an undetermined, unknown, or private-use language tag."""
    if not code:
        return False
    s = str(code).strip().lower()
    if not s:
        return False
    if s in _UNKNOWN_TOKENS:
        return True
    if len(s) == 3 and s.startswith("q") and s.isalpha():
        return True
    return False


def _lookup(token: str) -> str:
    token = token.strip().lower()
    if not token:
        return ""
    if token in _NAME_MAP:
        return _NAME_MAP[token]
    if len(token) == 3 and token.startswith("q") and token.isalpha():
        return "Unknown"
    return token[:1].upper() + token[1:]


def describe_language(raw):
    """Return (display_name, is_pure_english) for a raw language value."""
    if raw is None:
        return None, False
    raw = str(raw).strip()
    if not raw:
        return None, False

    lowered = raw.lower()
    if lowered in _ENGLISH_TOKENS:
        return "English", True
    if lowered in _NAME_MAP:
        return _NAME_MAP[lowered], False

    # multi-language tags: "hi-ar", "en, ar", "hi-my-en"
    tokens = [t for t in re.split(r"[,\-/]", lowered) if t.strip()]
    if len(tokens) > 1:
        names = []
        for t in tokens:
            name = _lookup(t)
            if name and name not in names:
                names.append(name)
        return " + ".join(names) if names else raw, False

    return _lookup(lowered), False


def english_sql_tokens():
    return sorted(_ENGLISH_TOKENS)


# display name (lowercased) -> every raw token that normalizes to it, e.g.
# "tamil" -> ["ta", "tamil"]. Built once from _NAME_MAP so the per-language
# dropdown (news_service.py::get_news_languages) and the SQL filter that
# selects posts for one of those options (news_service.py::get_news_posts)
# agree on exactly which raw DB spellings a language name covers.
_TOKENS_BY_DISPLAY_NAME: dict[str, list[str]] = {}
for _token, _name in _NAME_MAP.items():
    _TOKENS_BY_DISPLAY_NAME.setdefault(_name.lower(), []).append(_token)


def tokens_for_display_name(display_name: str) -> list[str]:
    """Raw DB tokens (e.g. ["ta", "tamil"]) that describe_language() maps to
    the given display name (e.g. "Tamil"), or [] if it names no known
    language -- the caller's signal to fall back to matching the raw value."""
    return list(_TOKENS_BY_DISPLAY_NAME.get((display_name or "").strip().lower(), []))
