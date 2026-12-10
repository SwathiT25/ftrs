"""Is an event's death figure a running total rather than the deaths of the event itself?

The casualty parser keeps one figure, `killed`. When the article reports it as a total ("taking the total death toll from measles to 1,352", "so far 120 have died")
the figure covers a whole outbreak / period, and the UI should say so ("1,352 deaths (total)") instead of presenting it as what happened in one incident.
A sentence counts as a total statement when it holds the figure, a death word, and a totalling word (total, cumulative, so far, to date, overall, altogether, in all).
"""
from __future__ import annotations

import re

_DEATH = re.compile(r"\b(toll|deaths?|died|dead|dies|killed|fatalit\w+|lives|casualt\w+)\b", re.I)
_TOTAL = re.compile(r"\b(total|totall?ing|cumulative|so far|to date|overall|altogether|in all|all told)\b", re.I)
_SENT = re.compile(r"(?<=[.!?\n])\s+")


def _forms(n: float) -> list[re.Pattern]:
    i = int(round(n))
    return [re.compile(rf"(?<![\d,.]){re.escape(s)}(?!\d|,\d|\.\d)") for s in {str(i), f"{i:,}"}]


def is_total(killed, texts) -> bool:
    """killed: the event's death figure; texts: headline / summary / lead text of its items."""
    if not killed or float(killed) < 1:
        return False
    forms = _forms(float(killed))
    for text in texts:
        for sent in _SENT.split(text or ""):
            if _DEATH.search(sent) and _TOTAL.search(sent) and any(f.search(sent) for f in forms):
                return True
    return False
