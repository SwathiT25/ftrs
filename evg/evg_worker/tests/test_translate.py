"""Offline checks for translate.py: which text counts as non-English, and how it is batched (no Gemma, no database)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import translate as T


def test_non_latin_scripts_are_detected():
    assert T.detect("গাজীপুরে শ্রমিক মৃত্যুর গুজবে মহাসড়ক অবরোধ") == "bn"
    assert T.detect("ਸ਼ੇਖ ਹਸੀਨਾ 16 ਦਸੰਬਰ ਨੂੰ ਪਰਤਣਾ ਚਾਹੁੰਦੀ ਹੈ ਬੰਗਲਾਦੇਸ਼") == "pa"
    assert T.detect("默茨：欧洲已做好准备与俄罗斯谈判-新华网") == "zh"
    assert T.detect("عمران خان کا نام اسٹیڈیم سے مٹایا جا رہا ہے") == "ar"
    assert T.detect("Киев: ракетный удар по энергетике") == "ru"


def test_latin_script_languages_are_detected_and_english_is_not():
    assert T.detect("El presidente dijo que los precios de la energía subirán en el país") == "es"
    assert T.detect("Le gouvernement a annoncé de nouvelles mesures pour les entreprises") == "fr"
    assert T.detect("Pemerintah akan menaikkan harga bahan bakar yang tidak dapat") == "id"
    for en in ("Trump Criticizes Newsom's Death Sentence Commutations", "India's economic resilience remains strong, easing inflation",
               "UBS flags resilient commodity investment case despite easing oil supply premium", "Christodoulides: Next EU budget must ‘preserve’ agriculture, cohesion spending"):
        assert not T.needs_translation(en)


def test_short_or_empty_text_is_left_alone():
    assert not T.needs_translation("") and not T.needs_translation(None) and not T.needs_translation("12 killed")
    assert not T.needs_translation("2026-11-25 | 14:48")


def test_batches_respect_the_item_and_size_limits():
    items = [(f"text {i}" * 3, "bn") for i in range(20)]
    parts = list(T._batches(items))
    assert sum(len(p) for p in parts) == 20 and all(len(p) <= T.BATCH_ITEMS for p in parts)
    big = [("x" * 2000, "bn"), ("y" * 2000, "bn"), ("z" * 10, "bn")]
    assert [len(p) for p in T._batches(big)] == [1, 2]


def test_a_long_body_is_cut_at_paragraph_and_sentence_boundaries_and_loses_nothing():
    para = " ".join(f"Sentence number {i} of the paragraph says something." for i in range(80))        # one long paragraph, ~4,400 chars
    body = f"First paragraph.\n\n{para}\n\nLast paragraph."
    chunks = T.split_chunks(body, cap=1500)
    assert all(len(c) <= 1500 for c in chunks) and len(chunks) >= 3
    assert " ".join(chunks).replace("\n\n", " ").split() == body.replace("\n\n", " ").split()          # same words, same order
    assert T.split_chunks("") == [] and T.split_chunks("short") == ["short"]
    assert all(len(c) <= 200 for c in T.split_chunks("x" * 1000, cap=200))                             # no sentence end at all: hard cut


def test_article_references_map_to_their_source_tables():
    assert T._article_ref("raw.scraped_articles_trusted:2712076") == ("scraped_articles_trusted", 2712076)
    assert T._article_ref("raw.satp_incidents:333639") == ("satp_incidents", 333639)
    assert T._article_ref("raw.unknown:1") == (None, None) and T._article_ref("") == (None, None)


def test_a_scraper_garbled_english_page_is_not_a_foreign_article():
    opening = ("Dozens of nations on Sunday objected to the final text meant to guide climate actions presented at the summit, because it did not mention fossil fuels, "
               "primarily the use of coal, oil and gas that drives climate change. It also did not include increased financial commitments to help nations adapt.")
    garbled = opening + "\n\n" + "kAm%92E =62G6D 2 =@E @7 BF6DE:@?D 23@FE H92E 92AA6?D ?6IE 2?5 H92E :E >62?D 7@C @C5:?2CJ 6G6CJ52J A6@A=6 " * 30
    assert T.detect(garbled) != "en"                       # as a whole it reads as another language ...
    assert not T.looks_foreign(garbled)                    # ... but it opens in English: a bad scrape, not a foreign article
    assert T.looks_foreign("গাজীপুরে শ্রমিক মৃত্যুর গুজবে মহাসড়ক অবরোধ " * 6)
    assert not T.looks_foreign("Trump Criticizes Newsom's Death Sentence Commutations in a long statement on Tuesday.")
