"""One changeset: metadata, discussion, the osmChange counts and object list, the cut XML, the too-large fallback, the cache."""
import pytest

from ingestion_service.infrastructure.egress import ResponseTooLarge
from ingestion_service.workers import osm_changeset as cs
from ingestion_service.workers.osm_history import BadObject

META = ('<osm><changeset id="77" user="bob" uid="5" created_at="2026-02-01T10:00:00Z" closed_at="2026-02-01T10:05:00Z" open="false" min_lat="28.0" min_lon="77.0" max_lat="28.2" max_lon="77.3" '
        'changes_count="4" comments_count="1"><tag k="comment" v="fix border"/><tag k="created_by" v="iD 2.30"/><tag k="source" v="Bing"/>'
        '<discussion><comment date="2026-02-02T00:00:00Z" user="amy"><text>why?</text></comment></discussion></changeset></osm>')
CHANGE = ('<osmChange><create><node id="1" version="1" lat="28.1" lon="77.1"><tag k="name" v="Post"/></node></create>'
          '<modify><way id="2" version="4"><tag k="boundary" v="administrative"/></way><relation id="3" version="9"/></modify><delete><node id="8" version="2"/></delete></osmChange>')


class Eg:
    def __init__(self, *answers): self.answers, self.calls = list(answers), []
    def get(self, url, **kw):
        self.calls.append((url, kw))
        a = self.answers.pop(0)
        if isinstance(a, Exception): raise a
        return a.encode()


@pytest.fixture(autouse=True)
def fresh():
    cs._cache.clear(); yield; cs._cache.clear()


def test_who_what_and_how_big():
    eg = Eg(META, CHANGE)
    r = cs.changeset(eg, "https://o/api/0.6/", 77)
    assert eg.calls[0][0] == "https://o/api/0.6/changeset/77" and eg.calls[0][1]["params"] == {"include_discussion": "true"} and eg.calls[1][0].endswith("/changeset/77/download")
    assert r["user"] == "bob" and r["editor"] == "iD 2.30" and r["comment"] == "fix border" and r["source"] == "Bing" and r["bbox"] == [28.0, 77.0, 28.2, 77.3] and not r["open"]
    assert r["discussion"] == [{"user": "amy", "date": "2026-02-02T00:00:00Z", "text": "why?"}]
    assert r["counts"] == {"create": {"node": 1, "way": 0, "relation": 0}, "modify": {"node": 0, "way": 1, "relation": 1}, "delete": {"node": 1, "way": 0, "relation": 0}} and r["total"] == 4
    assert [(o["action"], o["type"], o["id"], o["version"]) for o in r["objects"]] == [("create", "node", 1, 1), ("modify", "way", 2, 4), ("modify", "relation", 3, 9), ("delete", "node", 8, 2)]
    assert r["objects"][0]["name"] == "Post" and r["objects"][0]["lat"] == 28.1 and "<osmChange>" in r["xml"] and not r["xml_cut"] and not r["objects_capped"]


def test_a_huge_changeset_is_cut_and_its_list_capped(monkeypatch):
    monkeypatch.setattr(cs, "SHOW_XML_BYTES", 50); monkeypatch.setattr(cs, "MAX_OBJECTS", 2)
    r = cs.changeset(Eg(META, CHANGE), "u", 77)
    assert r["xml_cut"] and "cut: the full file is" in r["xml"] and len(r["objects"]) == 2 and r["objects_capped"] and r["total"] == 4


def test_too_large_to_read_still_answers_the_details():
    r = cs.changeset(Eg(META, ResponseTooLarge("big")), "u", 77)
    assert r["user"] == "bob" and r["objects"] == [] and r["xml"] == "" and "too large" in r["note"]


def test_bad_ids_and_unknown_changesets_and_the_cache():
    for bad in ("x", 0, -3, 10**13):
        with pytest.raises(BadObject): cs.changeset(Eg(), "u", bad)
    with pytest.raises(BadObject): cs.changeset(Eg("<osm/>"), "u", 5)
    eg = Eg(META, CHANGE)
    cs.changeset(eg, "u", 77, now=1.0); cs.changeset(eg, "u", 77, now=2.0)
    assert len(eg.calls) == 2                      # the second one came from the cache
