"""Context-aware casualty counting (replaces the plain regex scan in extract.counts for severity).

Problem it fixes: the old scan took the largest number next to a 'killed/dead/died' word anywhere in the text, so background totals
("more than 74,000 killed in Gaza since Israel began ...", "1994 bombing ... 85 killed", "Cyclone Sidr killed 409", "KP recorded 475 deaths, 61 per cent of the national total",
"nine bullet injuries and died") became the event's casualties and pushed severity to L5.

A candidate count (number + casualty word) is kept as CURRENT only when none of these context tests hits:
  hist   the sentence names an earlier year / a month >= 2 months back / 'years ago', 'anniversary', 'yrs after' ...
  cumul  'since <war|year|actor>', 'so far this year', 'in recent years', 'during the war', 'national total' ...
  stat   percentages / shares / rates ('61 per cent', 'accounting for')
  backref  the number comes after 'after|following|since|worst since|in the wake of ... <attack|bombing|quake ...>' (a past named event)
  sense  'aged 26-30 have died', 'nine bullet injuries and died', a conjunction / other number between the number and the verb
Beyond the headline a count must also be corroborated by an incident cue in the headline/summary (killed, attack, blast, crash, toll, quake ...), otherwise the story is about
something else (a ruling, a summit, a policy) and the number is background.
`item_counts` returns lead counts (headline + summary + first sentences of text: used for hard floors) and all-text counts (discounted by the caller), plus the dropped candidates with reasons."""
import re, datetime, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from severity import extract as X

_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
_MON_RX = "|".join(_MONTHS)
_RECENT = (r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|yesterday|morning|dawn|midnight|noon|early|late|last night|tonight|today|the weekend|the (?:blast|attack|explosion|"
           r"incident|crash|clash(?:es)?|quake|earthquake|storm|flood|floods|strike|strikes|collision|fire|shooting|ambush|bombing)|\d{1,2}(?::\d\d)?\s?(?:am|pm|a\.m\.|p\.m\.)|then|friday's|"
           r"thursday's|wednesday's|tuesday's|monday's|saturday's|sunday's)")

_RECENT_WORD = re.compile(rf"\b(?:{_RECENT})\b", re.I)
HIST = re.compile(r"\b(years? ago|decades? ago|a decade|last year|previous year|anniversar\w+|yrs? after|years? after|years? since|decades? after|decades? since|"
                  r"in the past|historic\w*|commemorat\w+|memorial|centuries|in the (?:19|20)(?:\d0s)\b|remembered)\b", re.I)
CUMUL = re.compile(rf"\b(since (?!{_RECENT})\w+|so far this year|so far in (?:19|20)\d\d|this year(?!['’]s)|in recent (?:years|months|weeks)|over the (?:past|last|previous) [\w ]{{1,20}}"
                   r"(?:years?|months?|decades?)|during the (?:war|conflict|pandemic|insurgency|campaign|offensive|crackdown|uprising)|(?:war|conflict|offensive|assault|campaign|insurgency|"
                   r"crackdown|occupation) began|national total|cumulative|annual(?:ly)?|per year|each year|every year|year-on-year|so far (?:in|during) the (?:month|week|war|conflict))\b", re.I)
STAT = re.compile(r"(%|\bper ?cent\b|\bpercent\b|accounting for|\brepresenting\b|\bshare of\b|\bratio\b|\brate of\b|\bper (?:100|1,?000|100,?000)\b|\bper capita\b|\baverage of\b)", re.I)
_EVT = r"(?:attacks?|bombings?|massacres?|blasts?|earthquakes?|quakes?|cyclones?|floods?|crash(?:es)?|disasters?|wars?|tragedy|shootings?|riots?|violence|genocide|operations?|clashes|uprising|ruling|verdict|incident)"
BACKREF_A = re.compile(rf"\b(?:worst since|deadliest (?:since|in)|similar to|reminiscent of|like the|recall\w*|remember\w*|echoes? of|infamous|notorious|earlier|previous|past)\b[^.;]{{0,90}}?\b{_EVT}\b", re.I)
BACKREF_B = re.compile(rf"\b(?:after|following|since|in the wake of|before)\b[^.;]{{0,90}}?\b{_EVT}\b[^.;]{{0,30}}?\b(?:in which|during which|that left|that killed|that claimed|which killed|which left|which claimed|where)\b", re.I)
MON_PAST = re.compile(rf"\b(?:in|on|since|during|of|from|by|between|until|after|before)\s+({_MON_RX})\b(?:\s+\d{{1,2}})?(?:,?\s+((?:19|20)\d\d))?", re.I)
YEAR = re.compile(r"\b((?:19|20)\d\d)\b")
INCIDENT = re.compile(r"\b(kill\w*|dead|death\w*|died|dies|die|slain|massacre\w*|shot|shooting|attack\w*|blast\w*|explo\w*|bomb\w*|crash\w*|collision|collid\w*|toll|quake\w*|earthquake\w*|"
                      r"cyclone|flood\w*|landslide\w*|storm|fire|collaps\w*|clash\w*|ambush\w*|strike\w*|struck|sink\w*|sank|capsiz\w*|drown\w*|lives|casualt\w*|victims?|wounded|injur\w*|"
                      r"airstrike\w*|shell\w*|massacr\w*|stampede|derail\w*|plunge\w*|martyr\w*|murder\w*|lynch\w*|hostage\w*|abduct\w*|kidnap\w*|encounter|operation|detonat\w*|fight\w*|gunfire|fatalit\w*|grenade\w*|ied|raid\w*|assault\w*|offensive)\b", re.I)

RETRO = re.compile(r"\b(years? after|yrs? after|years? since|anniversar\w+|decades? after|years? on\b|remembering|remembers|marks? \d+ years?|commemorat\w+)\b", re.I)
NONINCIDENT = re.compile(r"\b(rules?|ruling|verdict|court|icj|tribunal|summit|talks|negotiat\w*|peace|deal|agreement|treaty|sanction\w*|designat\w*|resolution|urges?|calls? for|appeal\w*|"
                         r"says?|plans?|policy|visit|meets?|elect\w*|vote|bill|law|budget|strategy|links?|study|report|survey)\b", re.I)
_BAD_GAP = re.compile(r"\b(and|or|but|while|including|injur\w*|wound\w*|bullet|stab\w*|hurt)\b|\d", re.I)
_AGE = re.compile(r"(?:aged?|ages?)\s*$|\d\s?[-\u2013]\s?$", re.I)
_STOP_GAP_VERBS = re.compile(r"\b(kill\w*|dead|died|wounded|injur\w*|arrest\w*|detain\w*)\b", re.I)


def _is_year(raw):
    return bool(re.fullmatch(r"(?:19|20)\d\d", raw.strip()))


def _flags(sent, ref):
    """sentence-level context flags -> set of reason strings. ref = datetime.date or None."""
    f = set()
    if HIST.search(sent):
        f.add("hist")
    if CUMUL.search(sent):
        f.add("cumul")
    if STAT.search(sent):
        f.add("stat")
    ry = ref.year if ref else None
    ys = [int(y) for y in YEAR.findall(sent)]
    if ys and ry is not None and min(ys) < ry:
        f.add("hist")
    elif ys and ry is None and len(set(ys)) >= 2:
        f.add("hist")
    if ref is not None:
        for m in MON_PAST.finditer(sent):
            mo = _MONTHS.index(m.group(1).lower()) + 1
            y = int(m.group(2)) if m.group(2) else None
            d = (ref.month - mo) % 12
            if y is not None and y < ref.year:
                f.add("hist")
            elif y is None and 2 <= d <= 10 and m.group(1).lower() != "may":
                f.add("hist")
            elif y is None and m.group(1).lower() == "may" and 2 <= d <= 10 and re.search(r"\b(?:in|since|during|of|from|between)\s+may\b", sent, re.I):
                f.add("hist")
    return f


def _candidates(sent):
    """-> list of (cat, value, start_of_number, gap_text) from one sentence (case-insensitive scan; numbers are not summed)."""
    low = sent.lower()
    out = []
    for cat, verb in X._CATS.items():
        for m in re.finditer(rf"\b({X.NUM})((?:\s+[\w\-']+){{0,3}}?)\s+(?:(?:were|was|have been|has been|had been|been|are|is|being)\s+)?{verb}\b", low):
            v = X.parse_num(m.group(1))
            if v is None or v >= 5e7 or _is_year(m.group(1)):
                continue
            gap = m.group(2) or ""
            if _BAD_GAP.search(gap):
                continue
            if cat == "killed" and re.search(r"\b(injur\w*|wound\w*|bullet|hurt)\b", gap):
                continue
            nxt = low[m.end(1):m.end(1) + 3]
            if re.match(r"\s?-\s?\d", nxt) or _AGE.search(low[max(0, m.start(1) - 10):m.start(1)]) or re.match(r"[- ]?(?:years?|yrs?|months?|days?|hours?)[- ]?old", low[m.end(1):m.end(1) + 12]):
                continue
            out.append((cat, v, m.start(1), gap))
        vb = verb[:-1] + "|killing|kills|leaving)" if cat == "killed" else verb       # "boat sinks killing 35" / "blast leaving 12 dead"
        # not when another casualty word follows the number: "leaving at least 30 people injured" is 30 injured, not 30 killed (a conjunction ends the look-ahead:
        # "killing 35 and injuring 20" still counts 35 killed)
        for m in re.finditer(rf"\b{vb}\s+{X._HEDGE}({X.NUM})\b(?!\s*(?:%|percent|per cent|years?|days?|hours?|am|pm|-))"
                             r"(?!\s+(?:(?!and\b|or\b|but\b|while\b)[\w\-']+\s+){0,2}(?:injured|wounded|hurt|missing|arrested|detained|displaced|homeless|affected)\b)", low):
            v = X.parse_num(m.group(1))
            if v is not None and v < 5e7 and not _is_year(m.group(1)) and not _AGE.search(low[max(0, m.start(1) - 10):m.start(1)]):
                out.append((cat, v, m.start(1), ""))
    for cat in ("killed", "injured", "kidnapped", "arrested"):
        m = re.search(rf"\b(?:a|an|one)\s+(?:[\w\-']+\s+){{0,3}}?(?:was|were|been|is)\s+{X._CATS[cat]}\b", low)
        if m:
            out.append((cat, 1.0, m.start(), ""))
    for m in re.finditer(rf"death toll[^.]{{0,60}}?(?:to|at|of|reached|climbed to|rose to|stands at)\s+{X._HEDGE}({X.NUM})", low):
        v = X.parse_num(m.group(1))
        if v is not None:
            out.append(("killed", v, m.start(1), ""))
    return out


def _to_date(d):
    if d is None:
        return None
    if isinstance(d, datetime.date):
        return d
    try:
        return datetime.date.fromisoformat(str(d)[:10])
    except Exception:
        return None


def item_counts(headline, summary, text, ref_date=None, lead_chars=700):
    """-> dict(lead={cat: n}, all={cat: n}, dropped=[{cat, value, why, sent}]). `lead` = headline + summary + the text sentences that start within the first `lead_chars` characters (same window as the old severity lead)."""
    ref = _to_date(ref_date)
    parts = [("head", X._sentences(headline or "")), ("sum", X._sentences(summary or "")), ("text", X._sentences((text or "")[:8000]))]
    hs = f"{headline or ''}. {summary or ''}"
    first = " ".join(X._sentences(text or "")[:3])
    retro = bool(RETRO.search(hs))
    question = "?" in (headline or "")                      # opinion / explainer headline: body numbers are background
    corroborated = (not question) and (bool(INCIDENT.search(hs)) or (bool(INCIDENT.search(first)) and not NONINCIDENT.search(headline or "")))
    lead = {k: 0.0 for k in X._CATS}; alls = {k: 0.0 for k in X._CATS}; dropped = []
    for part, sents in parts:
        off = 0
        for si, sent in enumerate(sents):
            start, off = off, off + len(sent) + 1
            cands = _candidates(sent)
            if not cands:
                continue
            fl = _flags(sent, ref)
            nb = set()
            if part == "text" and start >= lead_chars and not _RECENT_WORD.search(sent):          # deep in the body, no time word of its own
                for j in (si - 1, si + 1):                                                           # a neighbouring sentence that is clearly about the past
                    if 0 <= j < len(sents):
                        nb |= _flags(sents[j], ref) & {"hist"}
            brs = [m.start() for m in (BACKREF_A.search(sent), BACKREF_B.search(sent)) if m]
            br = min(brs) if brs else None
            for cat, v, pos, gap in cands:
                why = None
                if retro:
                    why = "retrospective"
                elif fl:
                    why = "+".join(sorted(fl))
                elif nb:
                    why = "hist-context"
                elif br is not None and pos > br:
                    why = "backref"
                elif part != "head" and not corroborated:
                    why = "no-incident-cue"
                if why:
                    dropped.append({"cat": cat, "value": v, "why": why, "sent": sent[:200]})
                    continue
                alls[cat] = max(alls[cat], v)
                if part in ("head", "sum") or (part == "text" and start < lead_chars):
                    lead[cat] = max(lead[cat], v)
    return {"lead": lead, "all": alls, "dropped": dropped}


def counts(text, ref_year=None, ref_date=None):
    """drop-in for extract.counts on a single string (first sentence is treated as the headline)."""
    ref = _to_date(ref_date) or (datetime.date(int(ref_year), 12, 31) if ref_year else None)
    s = X._sentences(text or "")
    r = item_counts(s[0] if s else "", "", " ".join(s[1:]), ref)
    return r["all"]


def span_ok(full, span_text, ref_date=None):
    """validate an M2 entity span ('74,000 killed'): True if some sentence containing it passes the context flags"""
    ref = _to_date(ref_date)
    if not span_text:
        return False
    for sent in X._sentences(full):
        if span_text in sent:
            if _flags(sent, ref):
                continue
            brs = [m.start() for m in (BACKREF_A.search(sent), BACKREF_B.search(sent)) if m]
            if brs and sent.find(span_text) > min(brs):
                continue
            return True
    return False
