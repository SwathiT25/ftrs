"""Shared span utilities: GLiNER-compatible word tokenisation (regex identical to gliner's whitespace splitter) and name->span search."""
import re

WORD = re.compile(r"\w+(?:[-_]\w+)*|\S")
LABELS = ["initiator", "target", "location", "date"]


def tokenize(text):
    return [(m.group(), m.start(), m.end()) for m in WORD.finditer(text)]


def find_all(low, name_low):
    """all (start, end_inclusive) token index ranges where token list `name_low` occurs in `low`"""
    n = len(name_low)
    if not n:
        return []
    out = []
    for i in range(len(low) - n + 1):
        if low[i:i + n] == name_low:
            out.append((i, i + n - 1))
    return out


def find_name(tokens, name):
    """exact (case-insensitive) occurrences of `name` in tokenised text"""
    low = [t[0].lower() for t in tokens]
    nl = [t[0].lower() for t in tokenize(name)]
    return find_all(low, nl)


def char_to_tok(tokens, cs, ce):
    idx = [i for i, (_, s, e) in enumerate(tokens) if s >= cs and e <= ce]
    return (idx[0], idx[-1]) if idx else None
