import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tmc.classify import input_identity as ii

spec = importlib.util.spec_from_file_location("stage2_qa", Path(__file__).resolve().parent.parent / "analysis" / "stage2_qa.py")
qa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qa)

T = datetime(2026, 10, 9, 12, 0, 0, 123456, tzinfo=timezone.utc)


def row(aid, ingested=T, h="h1", cat=0.6, sub=0.5, **lab):
    base = dict(source_table="t", article_id=aid, os_ingested_at=ingested, content_hash=h, category_confidence=cat, subtopic_confidence=sub,
                domain_id="D01", topic_id="D01.T01", category_id="D01.T01.C01", subtopic_id="D01.T01.C01.S01")
    base.update(lab)
    return base


def doc(ingested=T, h="h1"):
    return dict(ingested_at=ingested.isoformat(), content_hash=h)


def test_pinning_finds_the_exact_classified_document_among_copies():
    old, new = doc(T), doc(T + timedelta(hours=2))
    got = {("t", 1): [new, old]}                                         # the classified copy is the OLDER one, a newer copy exists
    exact, replaced, missing = qa.pin_copies([row(1)], got)
    assert exact == [(row(1), old)] and not replaced and not missing     # the old QA picked `new` here and reported a false mismatch


def test_replaced_source_is_detected_by_timestamp_or_content_hash():
    got = {("t", 1): [doc(T + timedelta(hours=2))], ("t", 2): [doc(T, h="other")]}
    exact, replaced, missing = qa.pin_copies([row(1), row(2)], got)
    assert not exact and not missing and [r["article_id"] for r, _ in replaced] == [1, 2]
    got = {("t", 3): [doc(T - timedelta(days=1)), doc(T + timedelta(days=1))]}
    assert qa.pin_copies([row(3)], got)[1][0][1]["ingested_at"] == (T + timedelta(days=1)).isoformat()   # compared against the NEWEST copy


def test_missing_key_and_string_vs_datetime_timestamps():
    exact, replaced, missing = qa.pin_copies([row(9)], {})
    assert missing == [("t", 9)] and not exact and not replaced
    got = {("t", 1): [dict(ingested_at=T.isoformat().replace("+00:00", "+00:00"), content_hash="h1")]}
    assert len(qa.pin_copies([row(1)], got)[0]) == 1                      # ISO string with offset equals the stored datetime
    assert not qa.pin_copies([row(1, ingested=None)], got)[0]             # an unknown stored identity can never be 'exact'


def test_drift_counts_label_changes_and_confidence_delta():
    rows = [row(1), row(2), row(3)]
    preds = [dict(domain_id="D01", topic_id="D01.T01", category_id="D01.T01.C01", subtopic_id="D01.T01.C01.S01", category_confidence=0.6, subtopic_confidence=0.5),
             dict(domain_id="D01", topic_id="D01.T01", category_id="D01.T01.C02", subtopic_id="D01.T01.C01.S01", category_confidence=0.55, subtopic_confidence=0.5),   # label moved
             dict(domain_id="D01", topic_id="D01.T01", category_id="D01.T01.C01", subtopic_id="D01.T01.C01.S01", category_confidence=0.6, subtopic_confidence=0.43)]    # sub-topic conf moved 0.07
    labels, mx = qa.drift(rows, preds)
    assert labels == 1 and mx == pytest.approx(0.07)


# reproducible_ok(n_rows, n_restamped, label_changes, max_conf_delta, n_changed, exact_mismatches, n_missing)
@pytest.mark.parametrize("args,expected", [
    ((29416, 632, 0, 0.00825, 0, {}, 0), True),            # run 81: 2.1% re-stamped, no label change, max delta 0.008
    ((152144, 107568, 25, 0.02503, 0, {}, 0), True),       # run 64 shape: 70.7% re-stamped, 0.023% label change: bounded drift, no share cap
    ((3813, 348, 0, 0.0086, 61, {}, 0), True),             # run 1499 shape: 348 re-stamped (no drift) + 61 content-changed (1.6%)
    ((152144, 0, 0, 0.0, 0, {}, 0), True),                 # nothing replaced
    ((1000, 0, 0, 0.0, 0, {"category_confidence": 1}, 0), False),        # one EXACT-row mismatch is always a failure
    ((1000, 0, 0, 0.0, 0, {}, 1), False),                  # a document vanished from the index
    ((1000, 0, 0, 0.0, 120, {}, 0), False),                # content-changed share 12% > 10%: most of the run cannot be tied to its input
    ((1000, 0, 0, 0.0, 100, {}, 0), True),                 # exactly at the cap is allowed
    ((1000, 500, 1, 0.001, 20, {}, 0), True),              # 1/500 = 0.2%: at the bound
    ((1000, 100, 1, 0.001, 0, {}, 0), False),              # 1% label-change rate inside the re-stamped class: a REAL fault still fails
    ((1000, 100, 0, 0.2, 0, {}, 0), False),                # re-stamped confidence moved by 0.2
    ((1000, 0, 0, 0.9, 0, {}, 0), True),                   # no re-stamped rows -> the drift bound does not apply
    ((1000, 409, 1, 0.066, 0, {}, 0), False),              # the original run-1499 numbers if all 409 were re-stamped with 1 change and 0.066: still a fail
])
def test_verdict(args, expected):
    assert qa.reproducible_ok(*args) is expected


def rep_row(aid, h="h1", fp=None, **lab):
    return dict(row(aid, h=h, **lab), classification_input_hash=fp)


def newest(h="h1", title="T", content="C", ingested=T + timedelta(hours=1)):
    return dict(ingested_at=ingested.isoformat(), content_hash=h, title=title, content=content)


def test_split_same_body_legacy_label_is_a_restamp_and_different_body_is_content_changed():
    rs, ch = qa.split_replaced([(rep_row(1), newest("h1")), (rep_row(2), newest("other"))])
    assert [r["article_id"] for r, _ in rs] == [1] and [r["article_id"] for r, _ in ch] == [2]


def test_split_fingerprinted_label_with_a_title_edit_is_content_changed_even_if_the_body_is_identical():
    fp = ii.classification_input_hash("T", "C")
    ok, edited = newest("h1", "T", "C"), newest("h1", "T edited", "C")
    ok["content_hash"] = edited["content_hash"] = "h1"
    rs, ch = qa.split_replaced([(rep_row(1, fp=fp), ok), (rep_row(2, fp=fp), edited)])
    assert [r["article_id"] for r, _ in rs] == [1] and [r["article_id"] for r, _ in ch] == [2]


def test_split_empty_stored_hash_is_never_a_restamp():
    rs, ch = qa.split_replaced([(rep_row(1, h=""), newest("")), (rep_row(2, h=None), newest(None))])
    assert not rs and len(ch) == 2


def test_split_a_whitespace_only_difference_is_a_restamp_for_fingerprinted_labels():
    fp = ii.classification_input_hash("T", "a b")
    d = newest("h1", "T", "a\u00a0 b")
    rs, ch = qa.split_replaced([(rep_row(1, fp=fp), d)])
    assert len(rs) == 1 and not ch


def test_multiple_copies_pinned_exact_and_replaced_only_when_no_copy_matches():
    old, new = doc(T, "h1"), doc(T + timedelta(hours=2), "h1")
    exact, replaced, _ = qa.pin_copies([row(1)], {("t", 1): [old, new]})
    assert len(exact) == 1 and not replaced                      # the classified copy is among the copies
    exact, replaced, _ = qa.pin_copies([row(1)], {("t", 1): [doc(T + timedelta(hours=2), "h1"), doc(T + timedelta(hours=3), "h1")]})
    assert not exact and replaced[0][1]["ingested_at"] == (T + timedelta(hours=3)).isoformat()
