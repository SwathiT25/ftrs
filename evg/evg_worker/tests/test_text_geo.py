"""Offline checks for text_geo (uses the local GeoNames files, no database). Cases are the ones that went wrong while tuning:
common words that are also place names, namesakes, 'son of X', outlet footers, one stray mention."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import text_geo as T


def best(items):
    return T.vote(T.event_candidates(items))


def item(headline="", summary="", text="", entities=None, frame=None):
    return dict(headline=headline, summary=summary, text=text, entities=entities or [], frame=frame or {})


def test_clean_place_splits_and_strips():
    assert [p for p, _ in T.clean_place("Jhautala area of Sadar Upazila (Sub-District) of Bagerhat District")] == ["Bagerhat", "Sadar", "Jhautala"]
    assert T.clean_place("Khyber Pakhtunkhwa (KP)")[0][0] == "Khyber Pakhtunkhwa"
    assert T.clean_place("KP")[0][0] == "Khyber Pakhtunkhwa"
    assert T.clean_place("Ghor Province") == [("Ghor", True)]


def test_strip_outlet():
    assert T.strip_outlet("Economy experiencing a downturn | Prothom Alo") == "Economy experiencing a downturn"
    assert T.strip_outlet("Tax housekeeping: what to check - BusinessWorld Online") == "Tax housekeeping: what to check"
    assert T.strip_outlet("塞尔维亚一学校发生枪击-新华网") == "塞尔维亚一学校发生枪击"
    assert T.strip_outlet("A long headline - with a long clause that is clearly part of the sentence itself here") .endswith("itself here")


def test_province_is_a_state_not_a_town():
    w = best([item("AUF destroyed a Taliban vehicle in Paktia Province", entities=[dict(type="LOC_ADMIN", text="Paktia Province", score=0.9)])])
    assert w["country"] == "AF" and w["level"] == "admin1"
    w = best([item("AUF kills Taliban fighter in Faryab Province", entities=[dict(type="LOC_ADMIN", text="Faryab Province", score=0.9)])])
    assert w["country"] == "AF"


def test_capital_means_the_capital():
    w = best([item("Over 40 accused granted bail in Islamabad call centre case", entities=[dict(type="LOC_POINT", text="Islamabad", score=0.9)])])
    assert w["country"] == "PK"


def test_son_of_is_not_a_place():
    assert best([item("A terrorist identified as Inam Ji Khel, son of Zubair, was killed")]) is None


def test_single_body_mention_is_not_enough():
    assert best([item("Tax housekeeping before the year ends", text="Please speak to us in Biratnagar about it.")]) is None
    assert best([item("Tax housekeeping before the year ends", text="Offices in Biratnagar and in Biratnagar again.")]) is not None


def test_headline_mention_is_enough():
    w = best([item("Two killed after being hit by train in Trincomalee")])
    assert w["name"].startswith("Trincomalee") and w["level"] == "point"


def test_dateline_and_pair():
    assert best([item("SAGAING—At least eight civilians were killed")])["level"] in ("point", "admin1")
    assert best([item("Raid", summary="Police arrested two men in Gazipur, Bangladesh on Thursday")])["country"] == "BD"


def test_bengali_and_chinese_names():
    w = best([item("গাজীপুরে শ্রমিক মৃত্যুর গুজবে মহাসড়ক অবরোধ")])        # locative suffix on the place name
    assert w["country"] == "BD"
    w = best([item("刚果（金）一反政府武装宣布停止攻势-新华网")])
    assert w["country"] == "CD"


def test_ordinary_bengali_words_and_outlet_names_are_not_places():
    assert best([item("কার্যকর নয়, তবু অভিযোগ জমেছে দেড় হাজারের বেশি | প্রথম আলো", text="প্রথম আলো ডেস্ক আলো")]) is None
    assert best([item("某事发生-新华网", text="新华网北京电")]) is None


def test_demonym_is_not_a_place():
    assert best([item("Chinese chipmaker unveils new product", text="Chinese engineers and Indian partners")]) is None


def test_ambiguous_state_name_does_not_outvote_a_clear_place():
    # "Punjab" is a state of both India and Pakistan; the headline names Islamabad
    w = best([item("Punjab sends 58 prison officials to Islamabad", frame=dict(initiators=[dict(name="Punjab government", location="Punjab")], targets=[]))])
    assert w["country"] == "PK" and w["level"] == "point"


# ---- the shared geocoder (norm/geo.py): name traps found while fixing 'Victoria' -> Hong Kong, 'Islamabad' -> Chattogram
def _g(q, hint=None):
    r = T.geo().geocode(q, hint)
    return r and (r["name"], r["country"], r["level"])


def test_geocoder_alternate_name_traps():
    assert _g("Islamabad")[:2] == ("Islamabad", "PK")                  # was Chattogram (an old name of it)
    assert _g("Dili")[:2] == ("Dili", "TL")                            # was Delhi
    assert _g("Cancun")[1] == "MX"                                     # was Changchun
    assert _g("Puno")[1] == "PE" and _g("Zaragoza")[1] == "ES" and _g("Concordia")[1] == "AR"


def test_geocoder_states_compete_with_cities():
    assert _g("Victoria") == ("Victoria", "AU", "admin1")              # was Hong Kong
    assert _g("California") == ("California", "US", "admin1")          # was a place in Brazil
    assert _g("Florida")[1] == "US" and _g("Arizona")[1] == "US" and _g("Ontario")[1] == "CA"
    assert _g("Goa") == ("Goa", "IN", "admin1")                        # was Genoa
    assert _g("Henan")[1] == "CN" and _g("Bali")[1] == "ID"


def test_geocoder_keeps_what_was_right():
    assert _g("New York")[1:] == ("US", "city") and _g("Washington")[1:] == ("US", "city") and _g("Tokyo")[2] == "city"
    assert _g("Bombay")[:2] == ("Mumbai", "IN") and _g("Calcutta")[0] == "Kolkata" and _g("Saigon")[1] == "VN"   # old names with no rival stay
    assert _g("St. Petersburg")[:2] == ("Saint Petersburg", "RU") and _g("Az Zarqā")[:2] == ("Zarqa", "JO")
    assert _g("Sucre")[1:] == ("BO", "city") and _g("San Jose")[1] == "US" and _g("Paris")[1] == "FR" and _g("Kansas")[2] == "admin1"
    assert _g("Victoria, Canada")[1] == "CA" and _g("Punjab, Pakistan")[1] == "PK" and _g("Punjab, India")[1] == "IN"


def test_geocoder_generic_words_are_not_places():
    for w in ("Centre", "Central", "South", "North", "Eastern"):
        assert _g(w) is None
    assert _g("Central, Ghana")[:2] == ("Central", "GH")               # with a country it is the region


def test_punjab_default_follows_the_news_not_population():
    assert _g("Punjab")[1] == "IN"


# ---- context decides ambiguous names
def test_context_rebinds_an_ambiguous_place():
    c = T.event_candidates([item("Punjab launches new scheme", frame=dict(initiators=[dict(name="Punjab government", location="Punjab")], targets=[]))])
    assert T.vote(c)["country"] == "IN"                                              # no evidence: the default
    assert T.vote(c, T.outlet_ctx(["https://www.dawn.com/news/1"]))["country"] == "PK"           # a Pakistani outlet
    assert T.vote(c, T.outlet_ctx(["https://www.tribuneindia.com/news/x"]))["country"] == "IN"


def test_victoria_election_is_the_australian_state():
    w = best([item("Why young voters are the wildcard in Victoria’s election", frame=dict(initiators=[dict(name="Victorian voters", location="Victoria")], targets=[]))])
    assert w["country"] == "AU" and w["level"] == "admin1"


def test_outlet_country():
    assert T.outlet_country("https://www.thedailystar.net/x") == "BD" and T.outlet_country("https://tribune.com.pk/x") == "PK"
    assert T.outlet_country("https://www.bbc.co.uk/x") == "GB" and T.outlet_country("https://example.com/x") is None


def test_a_bloc_is_not_the_place_of_an_event():
    assert best([item("Shrewsbury MP urges stronger ties with EU")]) is None
    assert best([item("NATO reveals possible response", summary="NATO and the United Nations")]) is None
