"""Deterministic preprocessing: split an article body into numbered units with char offsets.

Units never end inside an open quotation and every unit satisfies text[start:end] == unit["text"].
"""
import re
from dataclasses import dataclass, asdict

ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "no", "vs", "etc", "gen", "sen", "rep", "lt", "col",
    "capt", "sgt", "gov", "pres", "hon", "rev", "inc", "ltd", "co", "corp", "u.s", "u.k", "u.n", "e.u",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "mt", "ft",
}
SEPARATOR_RE = re.compile(r"^\s*(\*\s*){3,}\s*$|^\s*[-=_]{3,}\s*$|^\s*(•\s*){3,}$")
BOILERPLATE_RE = re.compile(
    r"(read more|read live coverage|subscribe|sign up for|follow us|copyright|all rights reserved|"
    r"targeted news service|click here|advertisement|newsletter|download the app|privacy policy)", re.I)
OPEN_Q = "“‘«"
CLOSE_Q = "”’»"
SENT_END_RE = re.compile(r"([.!?]+[\"”’')\]]*)(\s+)")


@dataclass
class Unit:
    id: int
    start: int
    end: int
    text: str
    line: int
    is_separator: bool
    boilerplate_hint: bool
    duplicate_hint: bool = False
    headline_list_hint: bool = False


def _quotes_balanced(s: str) -> bool:
    # curly quotes are paired by direction; straight double quotes by parity
    if s.count("“") != s.count("”"):
        return False
    if s.count('"') % 2:
        return False
    return True


def _is_abbrev_end(chunk: str) -> bool:
    m = re.search(r"([A-Za-z][A-Za-z.]*)\.$", chunk.rstrip())
    if not m:
        return False
    tok = m.group(1).lower().rstrip(".")
    return tok in ABBREV or (len(tok) == 1)  # single letter initial: "J. Smith"


def _split_line(line: str, base: int):
    """Yield (start, end) spans (absolute offsets) of sentence-like units within one line."""
    spans, cur_start, pos = [], 0, 0
    for m in SENT_END_RE.finditer(line):
        cut = m.end(1)
        chunk = line[cur_start:cut]
        nxt = line[m.end():m.end() + 1]
        if _is_abbrev_end(chunk) and not chunk.rstrip().endswith(("?", "!")):
            continue
        if nxt and not (nxt.isupper() or nxt.isdigit() or nxt in OPEN_Q + "\"'([-•*"):
            continue
        if not _quotes_balanced(chunk):
            continue  # inside an open quotation: keep going
        spans.append((cur_start, cut))
        cur_start = m.end()
    if cur_start < len(line):
        spans.append((cur_start, len(line)))
    return [(base + a, base + b) for a, b in spans if line[a:b].strip()]


GLUED_RE = re.compile(r"(?<=[a-z0-9])([.!?]+[\"”’')\]]*)(?=[A-Z][a-z])")


def _unglue(text: str) -> str:
    """Insert a space after sentence punctuation glued to the next sentence ('today.Earlier'), except abbreviations/domains.
    Offsets are preserved by working on a copy only for splitting decisions: we return text with spaces inserted at the same
    positions in both the unit text and the span source, so callers must use the returned text as the article text."""
    def fix(m):
        before = text[max(0, m.start() - 6):m.start()]
        tok = re.search(r"([A-Za-z.]+)$", before)
        if tok and (tok.group(1).lower().rstrip(".") in ABBREV or "." in tok.group(1)):
            return m.group(0)
        return m.group(1) + " "
    text2 = GLUED_RE.sub(fix, text)
    # scraper artifact: "sentence. .Next" / "sentence. .[Read more]" -> drop the stray dot
    return re.sub(r"(?<=[.!?])[ \t]+\.(?=[A-Z\[“\"])", " ", text2)


def split_units(text: str) -> list[dict]:
    units, uid, offset = [], 0, 0
    for li, line in enumerate(text.split("\n")):
        if line.strip():
            is_sep = bool(SEPARATOR_RE.match(line))
            spans = [(offset + (len(line) - len(line.lstrip())), offset + len(line.rstrip()))] if is_sep \
                else _split_line(line, offset)
            for a, b in spans:
                t = text[a:b].strip()
                if not t:
                    continue
                a2 = a + (len(text[a:b]) - len(text[a:b].lstrip()))
                uid += 1
                units.append(asdict(Unit(uid, a2, a2 + len(t), t, li, is_sep, bool(BOILERPLATE_RE.search(t)))))
        offset += len(line) + 1
    # merge a unit that starts with a closing quote / lone punctuation into the previous unit (e.g. '. I rejected...')
    merged = []
    for u in units:
        if merged and re.match(r"^[\s\"”’')\].,;:]", u["text"]) and u["line"] == merged[-1]["line"] and not u["is_separator"]:
            p = merged[-1]
            p["end"] = u["end"]
            p["text"] = text[p["start"]:p["end"]]
            continue
        merged.append(u)
    for i, u in enumerate(merged, 1):
        u["id"] = i
    _add_hints(merged)
    return merged


def _norm_dup(t: str) -> str:
    return re.sub(r"\W+", " ", t.lower()).strip()


def _add_hints(units: list[dict]):
    seen = {}
    for u in units:
        k = _norm_dup(u["text"])
        u["duplicate_hint"] = len(k) > 40 and k in seen          # exact repeat of an earlier unit
        seen.setdefault(k, u["id"])
    # headline-list tail: >=3 consecutive short units without terminal punctuation (link lists / related headlines)
    short = [(len(u["text"].split()) <= 14 and not re.search(r"[.!?\"”]$", u["text"].strip()) and not u["is_separator"]) for u in units]
    i = 0
    while i < len(units):
        if short[i]:
            j = i
            while j < len(units) and short[j]:
                j += 1
            if j - i >= 3:
                for k in range(i, j):
                    units[k]["headline_list_hint"] = True
            i = j
        else:
            i += 1


def render_units(units: list[dict]) -> str:
    out = []
    for u in units:
        tag = (" {separator}" if u["is_separator"] else " {duplicate of earlier unit}" if u.get("duplicate_hint")
               else " {boilerplate?}" if u["boilerplate_hint"] else " {headline-list?}" if u.get("headline_list_hint") else "")
        out.append(f"[S{u['id']}]{tag} {u['text']}")
    return "\n".join(out)


def span_text(units: list[dict], start_unit: int, end_unit: int, text: str) -> str:
    return text[units[start_unit - 1]["start"]:units[end_unit - 1]["end"]]


def prepare(text: str):
    """Normalise glued sentences once, then split. Returns (prepared_text, units); use prepared_text for ALL span/evidence work."""
    t = _unglue(text or "")
    return t, split_units(t)
