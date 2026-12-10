"""Deterministic validators. Return a list of error strings (empty list = valid)."""
import collections
import re
import unicodedata


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'").replace("…", "...")
    s = re.sub(r"\[s\d+\]", " ", s)          # unit tags copied from the prompt are not part of the source text
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^(\.\.\.|\s)+", "", s)        # leading ellipsis marking a cut sentence
    return s.rstrip(".… ")


def quote_in_text(quote: str, text: str, min_len: int = 12) -> bool:
    q = norm(quote)
    return len(q) >= min_len and q in norm(text)


def _open_quote(text: str) -> bool:
    return text.count("“") != text.count("”") or text.count('"') % 2 == 1


def validate_segmentation(seg, units: list[dict]) -> list[str]:
    errs, n = [], len(units)
    rows = sorted(seg.items, key=lambda r: (r.start_unit, r.end_unit))
    expect = 1
    for r in rows:
        if r.start_unit > r.end_unit:
            errs.append(f"item {r.item_id}: start_unit {r.start_unit} > end_unit {r.end_unit}")
            continue
        if r.end_unit > n:
            errs.append(f"item {r.item_id}: end_unit {r.end_unit} > number of units {n}")
            continue
        if r.start_unit != expect:
            kind = "gap" if r.start_unit > expect else "overlap"
            errs.append(f"{kind} before unit {r.start_unit} (expected {expect})")
        expect = max(expect, r.end_unit + 1)
        # boundary must not fall inside a quotation
        last = units[r.end_unit - 1]["text"]
        # a quotation may legitimately stay open across a PARAGRAPH break; only a cut inside a paragraph is a real mid-quote cut
        if r.end_unit < n and _open_quote(last) and units[r.end_unit - 1]["line"] == units[r.end_unit]["line"]:
            errs.append(f"boundary after unit {r.end_unit} is inside an open quotation")
    if expect != n + 1:
        errs.append(f"ranges do not cover all units (covered up to {expect - 1} of {n})")
    news_ids = {r.item_id for r in seg.items if r.kind == "news"}
    if seg.n_news_items != len(news_ids):
        errs.append(f"n_news_items={seg.n_news_items} but {len(news_ids)} distinct news item_ids")
    kinds = {}
    for r in seg.items:
        if kinds.setdefault(r.item_id, r.kind) != r.kind:
            errs.append(f"item_id {r.item_id} has mixed kinds")
    return errs


def validate_domain(d, item_text: str, valid_domains: set, valid_topics: set) -> list[str]:
    errs = []
    if d.primary_domain not in valid_domains:
        errs.append(f"unknown primary_domain {d.primary_domain}")
    seen = set()
    for o in d.other_domains:
        if o.domain not in valid_domains:
            errs.append(f"unknown other domain {o.domain}")
        elif o.domain == d.primary_domain:
            errs.append("other_domains must not repeat primary_domain")
        elif o.domain in seen:
            errs.append(f"other_domains repeats {o.domain}")
        elif o.topic_id not in valid_topics or not o.topic_id.startswith(o.domain + "."):
            errs.append(f"other domain {o.domain}: topic {o.topic_id} does not belong to it")
        seen.add(o.domain)
    if len(d.other_domains) > 2:
        errs.append("at most 2 other_domains")
    if d.topic_id not in valid_topics:
        errs.append(f"unknown topic_id {d.topic_id}")
    elif not d.topic_id.startswith(d.primary_domain + "."):
        errs.append(f"topic {d.topic_id} does not belong to {d.primary_domain}")
    if not quote_in_text(d.evidence_quote, item_text):
        errs.append("evidence_quote is not a verbatim substring of the item")
    return errs


def validate_extraction(x, item_text: str, allowed_types: set, item_start: int, item_end: int) -> list[str]:
    errs = []
    for i, e in enumerate(x.entities):
        if e.type not in allowed_types:
            errs.append(f"entity {i}: type {e.type} not allowed")
        if norm(e.text) not in norm(item_text):
            errs.append(f"entity {i}: text '{e.text}' not found in item")
        if not quote_in_text(e.evidence, item_text, min_len=8):
            errs.append(f"entity {i}: evidence not verbatim in item")
    for i, ev in enumerate(x.events):
        if not (item_start <= ev.start_unit <= ev.end_unit <= item_end):
            errs.append(f"event {i}: units {ev.start_unit}-{ev.end_unit} outside item {item_start}-{item_end}")
        if norm(ev.trigger) not in norm(item_text):
            errs.append(f"event {i}: trigger '{ev.trigger}' not found in item")
    return errs


def best_sentence(quote: str, sentences: list[str]) -> str | None:
    """Sentence from the item with the highest token overlap with `quote` (used to re-anchor a paraphrased quote)."""
    qt = set(re.findall(r"\w+", norm(quote)))
    best, bs = None, 0.0
    for sent in sentences:
        st = set(re.findall(r"\w+", norm(sent)))
        if not qt or not st:
            continue
        sc = len(qt & st) / len(qt)
        if sc > bs:
            best, bs = sent, sc
    return best if bs >= 0.5 else None


def filter_extraction(x, item_text: str, allowed_types: set, item_start: int, item_end: int, sentences=None):
    """Drop ungrounded rows; re-anchor non-verbatim evidence to the exact unit containing the entity text.
    Returns (clean Extraction, dropped descriptions, number of re-anchored evidences)."""
    from schemas import Extraction
    dropped, ents, evs, reanchored = [], [], [], 0
    for e in x.entities:
        why = None
        if e.type not in allowed_types:
            why = "type not allowed"
        elif norm(e.text) not in norm(item_text):
            why = "text not in item"
        elif not quote_in_text(e.evidence, item_text, min_len=8):
            host = next((sn for sn in (sentences or []) if norm(e.text) in norm(sn)), None)
            if host:
                e = e.model_copy(update={"evidence": host}); reanchored += 1
            else:
                why = "evidence not verbatim"
        (dropped.append(f"entity {e.type}:{e.text[:40]} ({why})") if why else ents.append(e))
    for ev in x.events:
        why = None
        if not (item_start <= ev.start_unit <= ev.end_unit <= item_end):
            why = "units outside item"
        elif norm(ev.trigger) not in norm(item_text):
            why = "trigger not in item"
        (dropped.append(f"event {ev.trigger[:40]} ({why})") if why else evs.append(ev))
    return Extraction(events=evs, entities=ents), dropped, reanchored


# ---------------- actor frame ----------------
from demonyms import location_supported  # noqa: E402
_NONE_TEXT = {"", "null", "none", "n/a", "na", "nil", "not mentioned", "not stated", "unknown", "-"}


def _empty(t) -> bool:
    return t is None or norm(str(t)) in _NONE_TEXT


def validate_actor_frame(f, item_text: str) -> list[str]:
    """Structural + grounding errors. Paraphrased evidence is NOT an error here (ground_actor_frame re-anchors it)."""
    errs = []
    nt = norm(item_text)
    for role in ("initiators", "targets"):
        for i, a in enumerate(getattr(f, role)):
            if not a.name.strip():
                errs.append(f"{role}[{i}]: empty name")
            elif norm(a.name) not in nt:
                errs.append(f"{role}[{i}]: name '{a.name}' is not written in the item")
            if not _empty(a.location) and not location_supported(a.location, item_text)[0]:
                errs.append(f"{role}[{i}]: location '{a.location}' is not written in the item (use null if not stated)")
    if f.date is not None and not _empty(f.date.text) and norm(f.date.text) not in nt:
        errs.append(f"date '{f.date.text}' is not written in the item (use null if no date is mentioned)")
    ini = {norm(a.name) for a in f.initiators}
    both = [a.name for a in f.targets if norm(a.name) in ini]
    if both:
        errs.append(f"actor(s) listed as both initiator and target: {both}")
    return errs


def ground_actor_frame(f, item_text: str, sentences: list[str]):
    """Keep only what is written in the item. Ungrounded actor -> dropped; ungrounded location -> null;
    ungrounded date -> null; paraphrased evidence -> re-anchored to the unit containing the mention.
    Returns (clean ActorFrame, notes list)."""
    from schemas import ActorFrame, ActorRef, DateRef
    nt = norm(item_text)
    notes = []

    def anchor(mention: str, evidence: str):
        if quote_in_text(evidence, item_text, min_len=8):
            return evidence, False
        host = next((sn for sn in sentences if norm(mention) in norm(sn)), None)
        if host:
            return host, True
        return None, False

    def clean_actors(lst, role):
        out, seen = [], set()
        for a in lst:
            if not a.name.strip() or norm(a.name) not in nt:
                notes.append(f"dropped {role} '{a.name[:40]}' (not in item)"); continue
            if norm(a.name) in seen:
                continue
            seen.add(norm(a.name))
            loc = a.location if (not _empty(a.location) and location_supported(a.location, item_text)[0]) else None
            if not _empty(a.location) and loc is None:
                notes.append(f"{role} '{a.name[:30]}': location '{a.location[:30]}' not in item -> null")
            ev, re_ = anchor(a.name, a.evidence)
            if ev is None:
                ev = ""
            if re_:
                notes.append(f"{role} '{a.name[:30]}': evidence re-anchored")
            out.append(ActorRef(name=a.name, location=loc, evidence=ev))
        return out

    ini = clean_actors(f.initiators, "initiator")
    tgt = clean_actors(f.targets, "target")
    ini_names = {norm(a.name) for a in ini}
    dup = [a for a in tgt if norm(a.name) in ini_names]
    if dup:
        notes.append(f"removed from targets (also initiator): {[a.name for a in dup]}")
        tgt = [a for a in tgt if norm(a.name) not in ini_names]
    date = None
    if f.date is not None and not _empty(f.date.text):
        if norm(f.date.text) in nt:
            ev, re_ = anchor(f.date.text, f.date.evidence)
            date = DateRef(text=f.date.text, evidence=ev or "")
            if re_:
                notes.append("date evidence re-anchored")
        else:
            notes.append(f"date '{f.date.text[:30]}' not in item -> null")
    return ActorFrame(reasoning=f.reasoning, date=date, initiators=ini, targets=tgt), notes



def _tok(s: str) -> set:
    return set(re.findall(r"\w+", norm(s))) - {"the", "of", "and", "a", "an", "in", "for"}


def same_name(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na in nb or nb in na:
        return True
    ta, tb = _tok(a), _tok(b)
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) >= 0.6


def vote_frames(frames: list):
    """Self-consistency over grounded ActorFrames (frames[0] = temperature-0 sample).
    Actor kept if it appears in >= 2 samples (or always when only 1-2 frames); location = most common non-null; date = majority."""
    from schemas import ActorFrame, ActorRef, DateRef
    n = len(frames)
    need = 2 if n >= 3 else 1

    def vote_actors(role):
        clusters = []                         # each: list of (sample_idx, ActorRef)
        for si, f in enumerate(frames):
            for a in getattr(f, role):
                for cl in clusters:
                    if any(same_name(a.name, b.name) for _, b in cl):
                        cl.append((si, a)); break
                else:
                    clusters.append([(si, a)])
        out = []
        for cl in clusters:
            if len({si for si, _ in cl}) < need:
                continue
            names = collections.Counter(norm(a.name) for _, a in cl)
            rep = max(cl, key=lambda t: (names[norm(t[1].name)], -len(t[1].name), -t[0]))[1]
            locs = collections.Counter(a.location for _, a in cl if not _empty(a.location))
            loc = locs.most_common(1)[0][0] if locs else None
            out.append(ActorRef(name=rep.name, location=loc, evidence=rep.evidence))
        return out

    ini, tgt = vote_actors("initiators"), vote_actors("targets")
    ini_names = [a.name for a in ini]
    tgt = [a for a in tgt if not any(same_name(a.name, i) for i in ini_names)]
    dates = [f.date for f in frames if f.date is not None and not _empty(f.date.text)]
    date = None
    if dates:
        groups = []
        for d in dates:
            for g in groups:
                if same_text_simple(d.text, g[0].text):
                    g.append(d); break
            else:
                groups.append([d])
        best = max(groups, key=lambda g: (len(g), -len(g[0].text)))
        if len(best) >= need:
            date = DateRef(text=collections.Counter(d.text for d in best).most_common(1)[0][0], evidence=best[0].evidence)
    return ActorFrame(reasoning=frames[0].reasoning, date=date, initiators=ini, targets=tgt)


def same_text_simple(a: str, b: str) -> bool:
    return same_name(a, b)
