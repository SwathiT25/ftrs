import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from preprocess import split_units, render_units
from schemas import Segmentation, ItemRange, DomainResult, Extraction, EntityOut, EventOut
from validators import validate_segmentation, validate_domain, validate_extraction, norm, quote_in_text

TEXT = ('Trump said: "I reject their proposal. I rejected their deal." Iran asked the UN on Friday.\n'
        'Dr. J. Smith of the U.S. State Dept. met Gen. Khan on Jan. 5. Talks resumed.\n'
        '* * *\n'
        'Read more on our site.')


def test_offsets_roundtrip_and_quote_safety():
    u = split_units(TEXT)
    for x in u:
        assert TEXT[x["start"]:x["end"]] == x["text"]
    assert any('I reject their proposal. I rejected their deal."' in x["text"] for x in u)  # no cut inside quote
    assert [x["id"] for x in u] == list(range(1, len(u) + 1))


def test_abbreviations_not_split():
    u = split_units(TEXT)
    joined = " | ".join(x["text"] for x in u)
    assert "Dr. J. Smith of the U.S. State Dept. met Gen. Khan on Jan. 5." in joined
    assert any(x["text"] == "Talks resumed." for x in u)


def test_separator_and_boilerplate_flags():
    u = split_units(TEXT)
    assert any(x["is_separator"] for x in u)
    assert u[-1]["boilerplate_hint"]
    assert "{separator}" in render_units(u)


def seg(rows, n):
    return Segmentation(reasoning="r", items=[ItemRange(item_id=i, start_unit=s, end_unit=e, kind=k, headline="h", event_summary="s")
                                              for i, s, e, k in rows], n_news_items=n)


def test_segmentation_valid_and_errors():
    u = split_units("A one. A two.\nB one. B two.\nFooter.")
    assert len(u) == 5
    assert validate_segmentation(seg([(1, 1, 2, "news"), (2, 3, 4, "news"), (3, 5, 5, "non_news")], 2), u) == []
    assert any("gap" in e for e in validate_segmentation(seg([(1, 1, 2, "news"), (2, 4, 5, "news")], 2), u))
    assert any("overlap" in e for e in validate_segmentation(seg([(1, 1, 3, "news"), (2, 3, 5, "news")], 2), u))
    assert any("cover" in e for e in validate_segmentation(seg([(1, 1, 4, "news")], 1), u))
    assert any("n_news_items" in e for e in validate_segmentation(seg([(1, 1, 5, "news")], 3), u))
    assert any("> number of units" in e for e in validate_segmentation(seg([(1, 1, 9, "news")], 1), u))


def test_boundary_inside_quote_rejected():
    # same paragraph (line 0): a cut inside an open quotation is a real error
    units = [{"id": 1, "text": 'He said \u201cgo', "line": 0}, {"id": 2, "text": "now\u201d and left.", "line": 0}]
    assert any("open quotation" in e for e in validate_segmentation(seg([(1, 1, 1, "news"), (2, 2, 2, "news")], 2), units))
    # different paragraphs: allowed (multi-paragraph quotations)
    units[1]["line"] = 1
    assert not any("open quotation" in e for e in validate_segmentation(seg([(1, 1, 1, "news"), (2, 2, 2, "news")], 2), units))


def test_quote_and_entity_checks():
    item = 'Police arrested Ravi Kumar in Delhi on Monday. "We acted on a tip-off," the chief said.'
    assert quote_in_text("police arrested ravi kumar in delhi on monday.", item)
    assert not quote_in_text("Police arrested Ravi Kumar in Mumbai", item)
    d = DomainResult(reasoning="r", primary_domain="D09", topic_id="D09.T01", other_domains=[], confidence=.9,
                     evidence_quote="Police arrested Ravi Kumar in Delhi on Monday.")
    assert validate_domain(d, item, {"D09"}, {"D09.T01"}) == []
    assert validate_domain(d, item, {"D01"}, {"D09.T01"})
    x = Extraction(events=[EventOut(trigger="arrested", event_type="arrest", start_unit=1, end_unit=1, summary="s")],
                   entities=[EntityOut(type="ACT_TARGET", text="Ravi Kumar", canonical="Ravi Kumar", role="target",
                                       evidence="Police arrested Ravi Kumar in Delhi on Monday.")])
    assert validate_extraction(x, item, {"ACT_TARGET"}, 1, 2) == []
    x.entities[0].text = "Amit Shah"
    assert validate_extraction(x, item, {"ACT_TARGET"}, 1, 2)
    assert norm("“Hi”…") == '"hi"'


def test_unit_tags_and_leading_ellipsis_ignored():
    item = "Unity among ASEAN members is crucial. Gen. Brawner said talks will continue."
    assert quote_in_text("[S4] Unity among ASEAN members is crucial.", item)
    assert quote_in_text("...Gen. Brawner said talks will continue.", item)
    assert not quote_in_text("[S4] Unity among NATO members is crucial.", item)


def test_other_domains_rules_and_enum_schema():
    from schemas import extraction_schema, DomainTag
    item = "Police arrested Ravi Kumar in Delhi on Monday."
    V, T = {"D09", "D03", "D07"}, {"D09.T01", "D03.T01", "D07.T01"}
    mk = lambda others: DomainResult(reasoning="r", primary_domain="D09", topic_id="D09.T01", other_domains=others, confidence=.9,
                                     evidence_quote="Police arrested Ravi Kumar in Delhi on Monday.")
    assert validate_domain(mk([DomainTag(domain="D03", topic_id="D03.T01"), DomainTag(domain="D07", topic_id="D07.T01")]), item, V, T) == []   # two extra domains are valid
    assert any("repeat" in e for e in validate_domain(mk([DomainTag(domain="D09", topic_id="D09.T01")]), item, V, T))
    assert any("does not belong" in e for e in validate_domain(mk([DomainTag(domain="D03", topic_id="D07.T01")]), item, V, T))
    assert any("at most 2" in e for e in validate_domain(mk([DomainTag(domain="D03", topic_id="D03.T01"), DomainTag(domain="D07", topic_id="D07.T01"), DomainTag(domain="D01", topic_id="D01.T01")]), item, V | {"D01"}, T | {"D01.T01"}))
    sc = extraction_schema({"ACT_TARGET", "LOC_POINT"})
    assert sc["$defs"]["EntityOut"]["properties"]["type"]["enum"] == ["ACT_TARGET", "LOC_POINT"]



def test_glued_sentences_split_but_abbreviations_kept():
    from preprocess import prepare
    t, u = prepare("The court agreed to hear the case today.Earlier on Tuesday a similar plea was made.Don't drag court into this. Dr. Smith of the U.S.Army met Gen. Khan.")
    texts = [x["text"] for x in u]
    assert any(x.startswith("Earlier on Tuesday") for x in texts)
    assert any(x.startswith("Don't drag court") for x in texts)
    assert any("U.S.Army met Gen. Khan" in x for x in texts)
    for x in u:
        assert t[x["start"]:x["end"]] == x["text"]


def test_filter_extraction_drops_only_ungrounded():
    from validators import filter_extraction
    item = "Police arrested Ravi Kumar in Delhi on Monday. The chief spoke."
    x = Extraction(events=[EventOut(trigger="arrested", event_type="e", start_unit=1, end_unit=1, summary="s"),
                           EventOut(trigger="shot dead", event_type="e", start_unit=1, end_unit=1, summary="s")],
                   entities=[EntityOut(type="ACT_TARGET", text="Ravi Kumar", canonical="R", role="t", evidence="Police arrested Ravi Kumar in Delhi on Monday."),
                             EntityOut(type="ACT_TARGET", text="Amit Shah", canonical="A", role="t", evidence="Police arrested Ravi Kumar in Delhi on Monday."),
                             EntityOut(type="ACT_TARGET", text="Delhi", canonical="D", role="l", evidence="Police arrested someone else in Mumbai.")])
    clean, dropped, re_ = filter_extraction(x, item, {"ACT_TARGET"}, 1, 2, sentences=["Police arrested Ravi Kumar in Delhi on Monday.", "The chief spoke."])
    assert [e.text for e in clean.entities] == ["Ravi Kumar", "Delhi"] and [e.trigger for e in clean.events] == ["arrested"]
    assert len(dropped) == 2 and re_ == 1 and clean.entities[1].evidence == "Police arrested Ravi Kumar in Delhi on Monday."


def test_stray_dot_artifacts():
    from preprocess import prepare
    t, u = prepare("They were detained. .[Read Live Coverage]")
    assert [x["text"] for x in u] == ["They were detained.", "[Read Live Coverage]"]


def test_duplicate_and_headline_list_hints():
    from preprocess import prepare
    body = ("Lithuania issued an air danger warning after a suspected drone crossed from Belarus on Monday.\n"
            "Officials urged residents to stay indoors until the all-clear was given by the army.\n"
            "Lithuania issued an air danger warning after a suspected drone crossed from Belarus on Monday.\n"
            "Related story one\nRelated story two\nRelated story three\nRelated story four")
    t, u = prepare(body)
    assert u[2]["duplicate_hint"] and not u[0]["duplicate_hint"]
    assert all(x["headline_list_hint"] for x in u[3:]) and not u[0]["headline_list_hint"]
    from preprocess import render_units
    assert "{duplicate of earlier unit}" in render_units(u)


def test_best_sentence_reanchor():
    from validators import best_sentence
    sents = ["Police arrested Ravi Kumar in Delhi on Monday.", "The chief spoke at length."]
    assert best_sentence("police arrested someone named Ravi Kumar in Delhi", sents) == sents[0]
    assert best_sentence("Completely unrelated text here", sents) is None


def _frame(init=(), tgt=(), date=None):
    from schemas import ActorFrame, ActorRef, DateRef
    mk = lambda lst: [ActorRef(name=n, location=l, evidence=e) for n, l, e in lst]
    return ActorFrame(reasoning="r", date=DateRef(text=date[0], evidence=date[1]) if date else None, initiators=mk(init), targets=mk(tgt))


ITEM = "Pakistan Army troops on Sunday shelled Taliban positions in Afghanistan's Khost province. The Taliban government said three civilians died."


def test_actor_frame_validation():
    from validators import validate_actor_frame
    ok = _frame([("Pakistan Army", "Pakistan", ITEM)], [("Taliban", "Afghanistan", ITEM)], ("Sunday", ITEM))
    assert validate_actor_frame(ok, ITEM) == []
    bad = _frame([("Indian Army", "India", ITEM)], [("Taliban", "Kabul", ITEM)], ("Monday", ITEM))
    errs = validate_actor_frame(bad, ITEM)
    assert any("Indian Army" in e for e in errs) and any("Kabul" in e for e in errs) and any("Monday" in e for e in errs)
    both = _frame([("Taliban", None, ITEM)], [("Taliban", None, ITEM)])
    assert any("both initiator and target" in e for e in validate_actor_frame(both, ITEM))
    assert validate_actor_frame(_frame(), ITEM) == []          # nothing mentioned is a valid answer


def test_ground_actor_frame_nulls_and_reanchors():
    from validators import ground_actor_frame
    sents = ["Pakistan Army troops on Sunday shelled Taliban positions in Afghanistan's Khost province.", "The Taliban government said three civilians died."]
    f = _frame([("Pakistan Army", "Islamabad", "the army attacked")], [("Taliban", "Afghanistan", sents[1]), ("Ghost Group", None, "x")], ("Sunday", "paraphrase"))
    clean, notes = ground_actor_frame(f, ITEM, sents)
    assert clean.initiators[0].location is None                      # 'Islamabad' not written -> null, actor kept
    assert clean.initiators[0].evidence == sents[0]                  # paraphrase -> re-anchored to the unit with the name
    assert [a.name for a in clean.targets] == ["Taliban"]            # ungrounded actor dropped
    assert clean.date.text == "Sunday" and clean.date.evidence == sents[0]
    assert any("Ghost Group" in n for n in notes)


def test_ground_actor_frame_empty():
    from validators import ground_actor_frame
    clean, notes = ground_actor_frame(_frame(), ITEM, [ITEM])
    assert clean.initiators == [] and clean.targets == [] and clean.date is None


def test_null_like_strings_are_empty():
    from validators import validate_actor_frame, ground_actor_frame
    f = _frame([("Pakistan Army", "null", ITEM)], [("Taliban", "None", ITEM)], ("null", ITEM))
    assert validate_actor_frame(f, ITEM) == []
    clean, _ = ground_actor_frame(f, ITEM, [ITEM])
    assert clean.date is None and clean.initiators[0].location is None and clean.targets[0].location is None


def test_demonym_locations_and_voting():
    from demonyms import location_supported
    from validators import validate_actor_frame, vote_frames
    assert location_supported("Georgia", "Georgian State Electrosystem said power was restored.") == (True, "demonym")
    assert location_supported("US", "US President Donald Trump rejected it.") == (True, "stated")
    assert location_supported("Georgia", "State Electrosystem said power was restored.") == (False, None)
    item = "Georgian State Electrosystem said on Tuesday that it restored power. Residents were relieved."
    ok = _frame([("Georgian State Electrosystem", "Georgia", item)], [("Residents", None, item)], ("Tuesday", item))
    assert validate_actor_frame(ok, item) == []
    a = _frame([("Pakistan Army", "Pakistan", ITEM)], [("Taliban", None, ITEM)], ("Sunday", ITEM))
    b = _frame([("Pakistan Army troops", None, ITEM)], [("Taliban positions", "Afghanistan", ITEM), ("Ghost", None, ITEM)], ("Sunday", ITEM))
    c = _frame([("Pakistan Army", "Pakistan", ITEM)], [("Taliban", "Afghanistan", ITEM)], None)
    v = vote_frames([a, b, c])
    assert [x.name for x in v.initiators] == ["Pakistan Army"] and v.initiators[0].location == "Pakistan"
    assert len(v.targets) == 1 and v.targets[0].location == "Afghanistan"      # 'Ghost' appears once -> dropped; location = most common non-null
    assert v.date is not None and v.date.text == "Sunday"                       # date in 2 of 3 samples
    assert vote_frames([a]).initiators[0].name == "Pakistan Army"              # a single frame is kept as is


def test_open_quote_across_paragraph_break_is_allowed():
    t = 'He said \u201cwe will go.\nThen we leave\u201d and left.'
    u = split_units(t)
    idx = next(i for i, x in enumerate(u, 1) if x["text"].count("\u201c") != x["text"].count("\u201d"))
    assert idx < len(u) and u[idx - 1]["line"] != u[idx]["line"]
    s = seg([(1, 1, idx, "news"), (2, idx + 1, len(u), "news")], 2)
    assert not any("open quotation" in e for e in validate_segmentation(s, u))
