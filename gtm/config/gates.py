"""Registry of the scope-gate versions this code accepts (tmc.gate_config rows).

A gate row is immutable once labels are stamped with it: a new threshold is a NEW gate_version, never an edit, so every label
keeps the gate it was classified under (article_label.gate_version_at_run) and event_label rows stay keyed by gate.
classify_articles.py and analysis/stage2_qa.py refuse to run when the ACTIVE gate is not exactly one of these.
"""

G0 = dict(gate_version="g0-uncalibrated", min_confidence=0.0, min_margin=0.0, excluded_domains=["D00"])
# 2026-10-27, owner's instruction: show only high-confidence D01-D09 predictions (D00 stays excluded). 0.8 is the owner's choice;
# it is NOT calibrated against validated labels (none exist yet), so its precision gain is unmeasured.
G1 = dict(gate_version="g1-conf80", min_confidence=0.8, min_margin=0.0, excluded_domains=["D00"])

KNOWN_GATES = {g["gate_version"]: g for g in (G0, G1)}
EXPECTED_ACTIVE = G1["gate_version"]        # the gate scripts/relabel_gate.py activates; the single place to change on a later gate


def normalise(row):
    return dict(gate_version=row["gate_version"], min_confidence=round(float(row["min_confidence"]), 6),
                min_margin=round(float(row["min_margin"]), 6), excluded_domains=list(row["excluded_domains"]))


def is_known(row):
    """True when ROW (a gate_config row or dict) equals a registered gate exactly"""
    g = normalise(row)
    k = KNOWN_GATES.get(g["gate_version"])
    return k is not None and normalise(k) == g


def in_scope(domain_id, category_confidence, category_margin, gate):
    """pure reference of v_article_scoped.in_scope for a gate without the head-D00 rule"""
    return (domain_id not in gate["excluded_domains"] and category_confidence >= gate["min_confidence"]
            and category_margin >= gate["min_margin"])
