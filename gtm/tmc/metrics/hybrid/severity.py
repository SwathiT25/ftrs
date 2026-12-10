"""The per-event harm weight w(e) -- THE single severity definition in this project.

Methodology: SET 2 spec v1.3, adopted unchanged. SET 1's v1.2 form is deliberately absent;
see docs/METHODOLOGY.md for the two measured defects that rule it out.

    w_B = (ALPHA*g + BETA*q) / (ALPHA + BETA)          type-severity floor, always defined
    c   = min(1, (ln(1+kill) + 0.50*ln(1+wound)
                + 0.25*ln(1+arrest) + 0.10*ln(1+affect)) / ln(1 + KILL_CEILING))
    w   = w_B + GAMMA * c * (1 - w_B)                   casualty evidence LIFTS the floor

Two properties this shape guarantees, both of which v1.2's `0.3g + 0.2q + 0.5c` lacked:

  * MONOTONE in c. More casualty evidence can never lower an event's score. Under v1.2,
    41,393 Tier A events (32.3%) scored BELOW their own Tier B value -- evidence of a death
    made an event look safer. That was structural, not a rare edge case.

  * w == w_B exactly at c = 0, so Tier A and Tier B sit on ONE scale and the tier becomes an
    evidence marker rather than a different unit. (Aggregates still keep the tiers in
    separate columns -- a p95 over a mixed population would partly measure the mix.)

The casualty denominator is ln(1 + 100000), the ceiling the numerator is actually clipped
to. v1.2 divided by ln(1001) while clipping at 100,000, so c saturated at 1,000 killed and
22,000 dead scored identically to 1,000.

This module exposes the formula twice, in SQL and in Python, from the same constants:
tests/test_severity.py checks the Python form against hand-computed values, and
validation/checks.py cross-checks the SQL form against the Python form on real rows -- so
the two cannot drift apart silently.
"""

import math

from tmc.metrics.hybrid.metric_weights import (
    ALPHA, BETA, CAS_LOG_DENOM, GAMMA, TIER_RED, TIER_YELLOW,
)

# --- SQL form ------------------------------------------------------------------------------
# `alias` is the table alias holding goldsteinscale / quadclass / cas_*.
# `cas_gate` lets the caller substitute the grain-scoped dedup flag: at event grain the gate
# is simply "does this event carry any reading" (pre-dedup); at key grain it is the
# once-per-(key, document) flag, so one casualty report cannot inflate a key many times over.


def goldstein_term_sql(alias="b"):
    """g: conflict intensity, 0..1. Cooperative (positive Goldstein) events clamp to 0."""
    return f"greatest(0, -{alias}.goldsteinscale) / 10.0"


def quad_term_sql(alias="b"):
    """q: CAMEO quad class mapped onto 0..1."""
    return (f"(CASE {alias}.quadclass WHEN 4 THEN 1.0 WHEN 3 THEN 0.6 "
            f"WHEN 2 THEN 0.1 ELSE 0.0 END)")


def type_floor_sql(alias="b"):
    """w_B: the type-severity floor from Goldstein + quad class alone, renormalised to 0..1."""
    return (f"(({ALPHA} * {goldstein_term_sql(alias)} + {BETA} * {quad_term_sql(alias)}) "
            f"/ {ALPHA + BETA})")


def casualty_term_sql(alias="b", gate=None):
    """c: log-scaled casualty blend, capped at 1. NULL when the gate is false (Tier B)."""
    gate = gate or (
        f"({alias}.cas_kill IS NOT NULL OR {alias}.cas_wound IS NOT NULL "
        f"OR {alias}.cas_arrest IS NOT NULL OR {alias}.cas_affect IS NOT NULL)"
    )
    return f"""
        CASE WHEN {gate} THEN least(1.0,
               ( ln(1 + coalesce({alias}.cas_kill,   0))
               + 0.50 * ln(1 + coalesce({alias}.cas_wound,  0))
               + 0.25 * ln(1 + coalesce({alias}.cas_arrest, 0))
               + 0.10 * ln(1 + coalesce({alias}.cas_affect, 0)) ) / {CAS_LOG_DENOM} )
        END"""


def w_sql(alias="b", gate=None):
    """w(e) in full: the type floor, lifted toward 1 by whatever casualty evidence exists."""
    floor = type_floor_sql(alias)
    cas = casualty_term_sql(alias, gate)
    return f"({floor} + {GAMMA} * coalesce({cas}, 0) * (1 - {floor}))"


def w_from_components_sql(floor_col="w_b", cas_col="c"):
    """w(e) rebuilt from already-computed floor/casualty columns, for use inside a CTE chain."""
    return f"({floor_col} + {GAMMA} * coalesce({cas_col}, 0) * (1 - {floor_col}))"


def severity_band_sql(w_expr):
    """green / yellow / red from a w(e) expression, using this project's configured cuts."""
    return (f"CASE WHEN {w_expr} >= {TIER_RED} THEN 'red' "
            f"WHEN {w_expr} >= {TIER_YELLOW} THEN 'yellow' ELSE 'green' END")


# --- Python form (unit-testable, and the reference the SQL is checked against) --------------

def goldstein_term(goldsteinscale):
    if goldsteinscale is None:
        return 0.0
    return max(0.0, -float(goldsteinscale)) / 10.0


def quad_term(quadclass):
    return {4: 1.0, 3: 0.6, 2: 0.1, 1: 0.0}.get(
        int(quadclass) if quadclass is not None else 0, 0.0)


def type_floor(goldsteinscale, quadclass):
    """w_B in [0, 1]: severity implied by the event TYPE alone, before any evidence."""
    return (ALPHA * goldstein_term(goldsteinscale)
            + BETA * quad_term(quadclass)) / (ALPHA + BETA)


def casualty_term(cas_kill=None, cas_wound=None, cas_arrest=None, cas_affect=None):
    """c in [0, 1], or None when the event carries no casualty reading at all."""
    if all(v is None for v in (cas_kill, cas_wound, cas_arrest, cas_affect)):
        return None
    raw = (math.log(1 + (cas_kill or 0))
           + 0.50 * math.log(1 + (cas_wound or 0))
           + 0.25 * math.log(1 + (cas_arrest or 0))
           + 0.10 * math.log(1 + (cas_affect or 0)))
    return min(1.0, raw / CAS_LOG_DENOM)


def harm_weight(goldsteinscale, quadclass,
                cas_kill=None, cas_wound=None, cas_arrest=None, cas_affect=None):
    """w(e) in [0, 1]. Monotone non-decreasing in every casualty count."""
    floor = type_floor(goldsteinscale, quadclass)
    c = casualty_term(cas_kill, cas_wound, cas_arrest, cas_affect) or 0.0
    return floor + GAMMA * c * (1.0 - floor)


def severity_tier(cas_kill=None, cas_wound=None, cas_arrest=None, cas_affect=None):
    """'A' when the event carries casualty evidence, 'B' when it is type severity only."""
    return "B" if all(v is None for v in
                      (cas_kill, cas_wound, cas_arrest, cas_affect)) else "A"


def severity_band(w):
    """green / yellow / red. Bands are configuration, w(e) is not."""
    if w is None:
        return None
    if w >= TIER_RED:
        return "red"
    if w >= TIER_YELLOW:
        return "yellow"
    return "green"
