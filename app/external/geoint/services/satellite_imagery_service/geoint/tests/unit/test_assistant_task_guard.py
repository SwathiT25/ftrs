"""The assistant refuses code and other hard tasks before any model call, and still answers real GIS / imagery questions."""
import pytest

from geoint.modules.assistant.domain.guardrails import REPLY, blocked_task_reply

REFUSED = [
    "write a python script to compute NDVI",
    "Can you write me a function in JavaScript that sorts an array?",
    "```python\nprint('hi')\n``` fix this",
    "generate PyQGIS code to buffer a layer",
    "give me an sql query to join two tables",
    "debug my code, I get a traceback",
    "solve this equation x^2 + 3x = 10",
    "write me a poem about mountains",
    "write an email to my manager",
    "do my homework: integrate x^2",
    "implement a binary search in C++",
    "leetcode two sum solution",
]
ALLOWED = [
    "What changed in Asaphila between April and July 2026?",
    "What does NDVI measure?",
    "top 5 locations by change in 2024",
    "how many acquisitions does Mugu have",
    "explain the difference between Sentinel-2 and Landsat",
    "convert 12 km to miles",
    "what is a cloud mask in remote sensing",
    "show the timeline for Khurnak_1",
    "hello",
]


@pytest.mark.parametrize("q", REFUSED)
def test_code_and_hard_tasks_are_refused(q):
    assert blocked_task_reply(q) == REPLY


@pytest.mark.parametrize("q", ALLOWED)
def test_gis_and_imagery_questions_are_not_blocked(q):
    assert blocked_task_reply(q) is None
