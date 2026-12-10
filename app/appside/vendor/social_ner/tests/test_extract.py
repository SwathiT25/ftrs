import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from ner_pipeline.extract import pick_source, prep, postprocess, clean_word
from ner_pipeline.handles import find_handles, add_handles


def span(src, phrase, label, score, occurrence=0, pad=0):
    """Fake a model span for `phrase` (optionally starting on the preceding space like the real model)."""
    i = -1
    for _ in range(occurrence + 1):
        i = src.index(phrase, i + 1)
    return {"start": i - pad, "end": i + len(phrase), "entity_group": label, "score": score}


def test_pick_source_english_uses_original():
    assert pick_source("en", "India and Israel talks", "भारत") == ("India and Israel talks", "text")


def test_pick_source_non_english_uses_translation():
    assert pick_source("hi", "भारत और इज़राइल", "India and Israel") == ("India and Israel", "translated")


def test_pick_source_mixed_script_marked_english_uses_translation():
    assert pick_source("en", "भारत भारत India", "India India")[1] == "translated"


def test_pick_source_falls_back_to_original_when_translation_empty():
    assert pick_source("hi", "भारत", "  ") == ("भारत", "text")
    assert pick_source("hi", "भारत", None) == ("भारत", "text")


def test_prep_removes_urls():
    out = prep("see https://x.com/abc and www.site.in/page now")
    assert "http" not in out and "www" not in out and "now" in out


def test_clean_word():
    assert clean_word("#India,") == "India"
    assert clean_word("@narendramodi") == "narendramodi"
    assert clean_word("Ladakh's") == "Ladakh"
    assert clean_word("Ladakh’s") == "Ladakh"
    assert clean_word("️India") == "India"


def test_postprocess_cleans_lowercases_and_merges():
    src = "Ladakh news: #Ladakh again, and Ladakh's army met @NarendraModi in Delhi."
    res = [span(src, "Ladakh", "geographic_location", 0.80, 0),
           span(src, "#Ladakh", "geographic_location", 0.95, 0),
           span(src, "Ladakh's", "military_branch_coalition", 0.60, 0),
           span(src, "@NarendraModi", "civilian", 0.90),
           span(src, "Delhi", "geographic_location", 0.99, pad=1)]
    out = {e["entity"]: e for e in postprocess(src, res)}
    assert set(out) == {"ladakh", "narendramodi", "delhi"}
    assert out["ladakh"]["count"] == 3                       # merged, case-insensitive
    assert out["ladakh"]["score"] == 0.95                    # highest score wins
    assert out["ladakh"]["entity_type"] == "geographic_location"
    assert out["delhi"]["score"] == 0.99                     # span that started on the space is fixed


def test_postprocess_drops_short_mixed_script_and_emoji():
    src = "UN met \U0001F1EE\U0001F1F3 भारतIndia officials"
    res = [span(src, "UN", "organization", 0.9),
           span(src, "भारतIndia", "geographic_location", 0.9)]
    assert postprocess(src, res) == []     # "UN" < 3 chars; Devanagari+Latin word is dropped


def test_postprocess_expands_partial_word():
    src = "Pakistani Rangers fired"
    out = postprocess(src, [span(src, "Pakista", "country", 0.7)])
    assert [e["entity"] for e in out] == ["pakistani"]


def test_no_score_cutoff():
    src = "Rangers fired"
    out = postprocess(src, [span(src, "Rangers", "military_personnel", 0.12)])
    assert out and out[0]["score"] == 0.12


def test_handles():
    assert find_handles("RT @Shivank_8mishra: hi @Shivank_8mishra and a@b.com https://x.com/@zzz") == {"shivank_8mishra": 2}
    ents = [{"entity": "shivank_8mishra", "entity_type": "civilian", "score": 0.5, "count": 1}]
    out = add_handles(ents, "hello @shivank_8mishra @adgpi")
    assert [e["entity"] for e in out] == ["shivank_8mishra", "adgpi"]   # no duplicate
    assert out[1]["entity_type"] == "account_handle" and out[1]["score"] == 1.0
