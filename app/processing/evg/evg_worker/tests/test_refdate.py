"""Offline checks for refdate.py: the date an article refers to, and past events."""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import refdate as R

PUB = dt.date(2026, 11, 24)          # a Tuesday


def fr(text, iso, gran="day"):
    return {"date": {"text": text, "iso_start": iso, "granularity": gran}, "date_norm": {"iso_start": iso, "resolved": True, "granularity": gran}}


def test_explicit_dates_are_used_as_they_are():
    assert R.item_ref(fr("April 10, 2017", "2017-04-10"), PUB) == dt.date(2017, 4, 10)
    assert R.item_ref(fr("26th February 2026", "2026-02-26"), PUB) == dt.date(2026, 2, 26)


def test_a_month_or_a_year_alone_is_not_a_day():
    assert R.item_ref(fr("November 2026", "2026-11-01", "month"), PUB) is None
    assert R.item_ref(fr("two decades", "2006-11-24"), PUB) is None          # not a day and month
    assert R.item_ref(fr("late 1698", "1698-11-24"), PUB) is None
    assert R.item_ref({}, PUB) is None and R.item_ref(None, PUB) is None


def test_a_bare_weekday_that_is_the_publication_weekday_means_today():
    assert R.item_ref(fr("Tuesday", "2026-11-17"), PUB) == PUB                  # published Tuesday, "on Tuesday": today, not last week
    assert R.item_ref(fr("Monday", "2026-11-23"), PUB) == dt.date(2026, 11, 23)  # another weekday: as resolved
    assert R.item_ref(fr("today", "2026-11-24"), PUB) == PUB


def test_a_weekday_date_must_fall_on_that_weekday():
    # "Friday, December 4" read as 2025 (a Thursday); in 2026 it is a Friday
    assert R.item_ref(fr("Friday, December 4", "2025-12-04"), PUB) == dt.date(2026, 12, 4)
    assert R.item_ref(fr("Friday, February 30", "2025-03-02"), PUB) is None
    # "Monday, November 24" in an article of Tuesday 24 Nov 2026 only fits 2025: a year-less date, so it is read as today's, never as a year-old event
    assert R.item_ref(fr("Monday, November 24", "2025-11-24"), PUB) == dt.date(2026, 11, 24)


def test_an_upcoming_date_the_extractor_put_in_the_previous_year_is_this_year():
    assert R.item_ref(fr("December 16", "2025-12-16"), PUB) == dt.date(2026, 12, 16)      # "until December 16"
    assert R.item_ref(fr("Nov. 26", "2025-11-26"), PUB) == dt.date(2026, 11, 26)
    assert R.item_ref(fr("December 16, 2025", "2025-12-16"), PUB) == dt.date(2025, 12, 16)  # an explicit year is believed
    assert R.item_ref(fr("February 26", "2026-02-26"), PUB) == dt.date(2026, 2, 26)        # a past date of this year stays
    assert R.item_ref(fr("January 14", "2026-01-14"), PUB) == dt.date(2027, 1, 14)         # "will be heard on January 14": next January is 51 days ahead


def T(head, body):
    return f"# {head}\n\n{body}"


def test_an_event_is_past_when_half_of_its_items_refer_to_an_old_date():
    old, now = fr("February 26", "2026-02-26"), fr("Tuesday", "2026-11-17")
    t_old = T("PM launches drive", "Ajmer, February 26: the Prime Minister launched a drive.")           # a dateline
    t_now = T("News", "He spoke on Tuesday.")
    assert R.event_ref([(old, PUB, t_old, 'x')]) == (dt.date(2026, 2, 26), True)
    assert R.event_ref([(old, PUB, t_old, 'x'), (now, PUB, t_now, 'x')])[1] is True                       # 1 of 2
    assert R.event_ref([(old, PUB, t_old, 'x'), (now, PUB, t_now, 'x'), (now, PUB, t_now, 'x')])[1] is False   # 1 of 3
    assert R.event_ref([({}, PUB, "x", "x")]) == (None, False)                                       # no date at all: not past
    assert R.event_ref([(fr("Nov. 20", "2026-11-20"), PUB, "Nov. 20: news", "x")])[1] is False        # a few days back is current news


def test_an_old_date_deep_in_the_text_is_background_not_the_articles_date():
    old = fr("February 1, 2021", "2021-02-01")
    background = T("NLD calls on ASEAN", "Burma's ousted party, which governed until the military coup on February 1, 2021, called on ASEAN.")
    dateline = T("Update", "Naypyitaw, February 1, 2021: the party called on ASEAN.")
    assert R.event_ref([(old, PUB, background, 'NLD calls on ASEAN')])[1] is False
    assert R.event_ref([(old, PUB, dateline, 'Update')])[1] is True
    assert R.event_ref([(old, PUB, T("The coup of February 1, 2021", "Details."), "The coup of February 1, 2021")])[1] is True      # in the headline


def test_a_date_in_a_photo_caption_is_not_the_stories():
    cap = fr("Thursday Sept. 17, 2026", "2026-09-17")
    assert R.event_ref([(cap, PUB, T("FILE - Nvidia chief records an interview on Thursday Sept. 17, 2026", "Body."), "FILE - Nvidia chief records an interview on Thursday Sept. 17, 2026")])[1] is False
    assert R.event_ref([(cap, PUB, T("News", "FILE - Chief records an interview on Thursday Sept. 17, 2026"), "News")])[1] is False


def test_a_later_segment_is_judged_by_its_headline_not_by_where_its_text_starts():
    old = fr("16 February 2026", "2026-02-16")
    citation = "Andrew S. Erickson, “Tracking China’s Little Blue Men,” China Analysis, 16 February 2026.\n\nMore text."    # starts mid-article, no '# headline'
    assert R.event_ref([(old, PUB, citation, "Statements—U.S. government")])[1] is False
    assert R.event_ref([(old, PUB, citation, "Report of 16 February 2026")])[1] is True


def test_event_date_priority_content_date_first_publish_date_as_fallback():
    head = "Hasina can only return"
    body_today = T(head, "Dhaka: The minister spoke on Tuesday.")
    # a recent day named in the text wins
    d, b = R.item_event_date(fr("Monday", "2026-11-23"), PUB, T("News", "Talks were held on Monday."), "News")
    assert (d, b) == (dt.date(2026, 11, 23), "text")
    # no date in the content: the publish date
    assert R.item_event_date({}, PUB, body_today, head) == (PUB, "published")
    # an upcoming date: the report itself is today's event
    assert R.item_event_date(fr("December 16", "2025-12-16"), PUB, body_today, head) == (PUB, "published")
    # an old date counts only when it is the article's own (dateline), not background
    assert R.item_event_date(fr("February 28", "2026-02-28"), PUB, T("Drive", "Ajmer, February 28: Modi launched it."), "Drive") == (dt.date(2026, 2, 28), "text")
    assert R.item_event_date(fr("February 1, 2021", "2021-02-01"), PUB, T("NLD", "Burma's ousted party, which governed the country until the military coup on February 1, 2021, called on ASEAN."), "NLD") == (PUB, "published")


def test_an_events_date_is_the_median_of_its_items_dates():
    a = (fr("Monday", "2026-11-23"), PUB, T("News", "Held on Monday."), "News")       # text, 23 Nov
    b = ({}, PUB, T("News", "No date."), "News")                                      # published, 24 Nov
    c = ({}, PUB, T("News", "No date."), "News")
    assert R.event_date([a, b, c]) == (PUB, "published")                              # 1 of 3 from the text
    assert R.event_date([a, b]) == (dt.date(2026, 11, 23), "text")                    # 1 of 2: median_low, basis text
    assert R.event_date([]) == (None, None)
