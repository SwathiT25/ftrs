"""Deterministic guardrail: the assistant answers about satellite imagery, change detection, the monitored places and GIS / remote-sensing /
general knowledge. It does not write code, solve homework or do other hard tasks, however politely it is asked.

This runs before any model call, so the refusal is the same every time and cannot be talked around. The model's own scope rule is a second layer.
"""
from __future__ import annotations

import re
from typing import Optional

_LANG = (r"python|java(?:script)?|typescript|c\+\+|c#|golang|rust|php|ruby|kotlin|swift|bash|shell|powershell|html|css|react|angular|vue|node(?:\.js)?|"
         r"pyqgis|arcpy|gdal|leaflet|openlayers|maplibre|sql|regex|dockerfile|yaml|json schema|api|rest api|flask|django|fastapi")
_ACT = r"write|generate|create|give|make|build|develop|implement|code|program|debug|fix|refactor|optimi[sz]e|convert|translate|rewrite|complete|show"
_THING = r"code|script|program|function|class|snippet|module|algorithm|app|application|website|web page|bot|query|regex|macro|plugin|notebook|test cases?|unit tests?"

_CODE_PATTERNS = [
    re.compile(r"```"),
    re.compile(r"^\s*(?:def |class |import |from \S+ import |#include|function \w+\(|public (?:static )?\w+ |const \w+ =)", re.M),
    re.compile(rf"\b(?:{_ACT})\b[^.?!\n]{{0,40}}\b(?:{_THING})\b", re.I),
    re.compile(rf"\b(?:{_ACT})\b[^.?!\n]{{0,40}}\b(?:in|using|with|for)\s+(?:{_LANG})(?![\w+#])", re.I),
    re.compile(rf"\b(?:{_LANG})\s+(?:code|script|program|function|snippet|example)\b", re.I),
    re.compile(r"\b(?:implement|write|code)\b[^.?!\n]{0,30}\b(?:binary search|sorting|sort(?:ed)?|linked list|recursion|fibonacci|palindrome|prime numbers?|hash ?map|queue|stack|bfs|dfs|dijkstra)\b", re.I),
    re.compile(r"\b(?:leetcode|hackerrank|codeforces|data structures?|dynamic programming|time complexity|big[- ]o|compile error|stack ?trace|syntax error|traceback)\b", re.I),
]
_HARD_PATTERNS = [
    re.compile(r"\b(?:solve|evaluate|simplify|integrate|differentiate|prove|derive)\b[^.?!\n]{0,40}\b(?:equation|integral|derivative|theorem|inequality|expression|problem|homework|assignment)\b", re.I),
    re.compile(r"\b(?:homework|assignment|exam question|interview question)\b", re.I),
    re.compile(rf"\bwrite\b[^.?!\n]{{0,25}}\b(?:poem|essay|story|email|e-mail|letter|song|joke|speech|resume|cv|cover letter|blog|article|report on|script for|lyrics)\b", re.I),
]

REPLY = ("I'm GeoInt. I can answer questions about satellite imagery, change detection, your monitored places and GIS or remote-sensing "
         "knowledge, but I don't write code or handle other hard tasks. Try, for example: “What changed in Asaphila between April and July 2026?” "
         "or “What does NDVI measure?”")


def blocked_task_reply(query: str) -> Optional[str]:
    """The fixed refusal when the question asks for code or another off-topic hard task; ``None`` when it is fine to answer."""
    text = (query or "").strip()
    if not text:
        return None
    if any(p.search(text) for p in _CODE_PATTERNS) or any(p.search(text) for p in _HARD_PATTERNS):
        return REPLY
    return None
