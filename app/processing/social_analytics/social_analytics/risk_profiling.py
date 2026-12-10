"""
Deterministic UN Rabat Threat Scoring & Entity Risk Profiling Stage.

Self-contained port of the deterministic threat rubric (T1-T5 + R1/R2/R3 overrules)
and entity surge velocity tracking, running directly inside ``socialmon_backend``
with zero dependency on external folders.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from social_analytics.db import engine

logger = logging.getLogger(__name__)

THREAT_TAXONOMY: Dict[str, Dict[str, Any]] = {
    "T1_Direct": {
        "id": "T1",
        "name": "Direct Credible Violent Threat",
        "base": 48,
        "default_intent": 3,
        "default_spec": 3,
        "default_imm": 3,
        "default_cap": 2,
    },
    "T2_Incite": {
        "id": "T2",
        "name": "Incitement to Violence & Rioting",
        "base": 40,
        "default_intent": 3,
        "default_spec": 2,
        "default_imm": 2,
        "default_cap": 2,
    },
    "T3_Doxxing": {
        "id": "T3",
        "name": "Operational Doxxing & Transit Reconnaissance",
        "base": 36,
        "default_intent": 2,
        "default_spec": 3,
        "default_imm": 2,
        "default_cap": 1,
    },
    "T4_Coordinated": {
        "id": "T4",
        "name": "Coordinated Narrative Surge",
        "base": 30,
        "default_intent": 2,
        "default_spec": 1,
        "default_imm": 1,
        "default_cap": 2,
    },
    "T5_HostileDisinfo": {
        "id": "T5",
        "name": "Hostile Disinformation / Deepfakes",
        "base": 24,
        "default_intent": 2,
        "default_spec": 1,
        "default_imm": 1,
        "default_cap": 1,
    },
}

_DIRECT_THREAT_RE = re.compile(
    r"\b(kill|assassinate|bomb|blow up|behead|eliminate|shoot|ambush|execute|martyr|suicide attack|ied|sniper)\b",
    re.IGNORECASE,
)
_INCITEMENT_RE = re.compile(
    r"\b(burn|storm|attack|riot|mob|destroy|crush|march against|take up arms|revenge|retaliate)\b",
    re.IGNORECASE,
)
_DOXXING_RE = re.compile(
    r"\b(convoy|coordinates|gps|location leaked|flight manifest|checkpoint schedule|home address|plate number|route)\b",
    re.IGNORECASE,
)
_NEWS_REPORTING_RE = re.compile(
    r"\b(breaking|reported|according to|officials said|press release|statement|ministry|spokesperson|reuters|pti|ani|bbc|cnn)\b",
    re.IGNORECASE,
)


def compute_post_risk(text_val: str, entity_name: str = "") -> Dict[str, Any]:
    """Deterministic UN Rabat rubric evaluation for a single post."""
    t = (text_val or "").strip()
    if not t:
        return {
            "score": 5,
            "severity": "LOW",
            "role": "SUBJECT",
            "threat_class": "NONE",
            "threat_name": "Routine Mention",
            "intent": 0,
            "specificity": 0,
            "imminence": 0,
            "capability": 0,
            "overrule": None,
        }

    is_news = bool(_NEWS_REPORTING_RE.search(t))
    has_direct = bool(_DIRECT_THREAT_RE.search(t))
    has_incite = bool(_INCITEMENT_RE.search(t))
    has_dox = bool(_DOXXING_RE.search(t))

    if has_direct and not is_news:
        tax = THREAT_TAXONOMY["T1_Direct"]
        score = max(80, tax["base"] + (tax["default_intent"] + tax["default_spec"] + tax["default_imm"] + tax["default_cap"]) * 3)
        overrule = "R1_DIRECT_THREAT"
        role = "TARGET"
    elif has_dox and not is_news:
        tax = THREAT_TAXONOMY["T3_Doxxing"]
        score = max(75, tax["base"] + (tax["default_intent"] + tax["default_spec"] + tax["default_imm"] + tax["default_cap"]) * 4)
        overrule = "R2_DOXXING"
        role = "TARGET"
    elif has_incite and not is_news:
        tax = THREAT_TAXONOMY["T2_Incite"]
        score = tax["base"] + (tax["default_intent"] + tax["default_spec"] + tax["default_imm"] + tax["default_cap"]) * 2
        overrule = None
        role = "TARGET"
    elif is_news:
        tax = {"id": "NONE", "name": "News / Analytical Reporting", "default_intent": 0, "default_spec": 0, "default_imm": 0, "default_cap": 0}
        score = min(20, 15 if (has_direct or has_incite) else 8)
        overrule = "R3_NEWS_GATING"
        role = "SUBJECT"
    else:
        tax = {"id": "NONE", "name": "Routine Mention", "default_intent": 0, "default_spec": 0, "default_imm": 0, "default_cap": 0}
        score = 10
        overrule = None
        role = "SUBJECT"

    score = max(0, min(100, int(score)))
    if score >= 80:
        sev = "CRITICAL"
    elif score >= 60:
        sev = "HIGH"
    elif score >= 35:
        sev = "MEDIUM"
    else:
        sev = "LOW"

    return {
        "score": score,
        "severity": sev,
        "role": role,
        "threat_class": tax["id"],
        "threat_name": tax["name"],
        "intent": tax["default_intent"],
        "specificity": tax["default_spec"],
        "imminence": tax["default_imm"],
        "capability": tax["default_cap"],
        "overrule": overrule,
    }


def compute_entity_surges(window_days: int = 7, limit: int = 50) -> List[Dict[str, Any]]:
    """Compute entity mention surge velocity (trailing window vs prior window) from entity_tracking_summary."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                WITH cur AS (
                    SELECT entity_name, category, subcategory, SUM(mention_count) AS cur_m
                    FROM public.entity_tracking_summary
                    WHERE post_date >= CURRENT_DATE - (:w || ' days')::interval
                    GROUP BY 1, 2, 3
                ),
                prev AS (
                    SELECT entity_name, category, subcategory, SUM(mention_count) AS prev_m
                    FROM public.entity_tracking_summary
                    WHERE post_date >= CURRENT_DATE - (:w2 || ' days')::interval
                      AND post_date < CURRENT_DATE - (:w || ' days')::interval
                    GROUP BY 1, 2, 3
                )
                SELECT
                    c.entity_name, c.category, c.subcategory,
                    c.cur_m, COALESCE(p.prev_m, 0) AS prev_m,
                    ROUND(((c.cur_m - COALESCE(p.prev_m, 0))::numeric / GREATEST(1, COALESCE(p.prev_m, 1))) * 100.0, 1) AS surge_pct
                FROM cur c
                LEFT JOIN prev p
                    ON p.entity_name = c.entity_name
                   AND p.category = c.category
                   AND p.subcategory = c.subcategory
                WHERE c.cur_m >= 5
                ORDER BY surge_pct DESC, c.cur_m DESC
                LIMIT :lim
                """
            ),
            {"w": window_days, "w2": window_days * 2, "lim": limit},
        ).fetchall()
    return [
        {
            "entity_name": r[0],
            "category": r[1],
            "subcategory": r[2],
            "current_mentions": int(r[3]),
            "prior_mentions": int(r[4]),
            "surge_pct": float(r[5]),
        }
        for r in rows
    ]


def _fetch_entity_sample_posts(entity_name: str, limit: int = 20) -> List[Dict[str, Any]]:
    """Fetch recent posts mentioning ``entity_name`` from ``public.post_enrichment``."""
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT post_uid, platform, author, text_snippet
                    FROM public.post_enrichment
                    WHERE text_snippet ILIKE :pat
                    ORDER BY created_at DESC NULLS LAST
                    LIMIT :lim
                    """
                ),
                {"pat": f"%{entity_name}%", "lim": limit},
            ).fetchall()
    except Exception:
        return []
    return [
        {
            "post_uid": r[0],
            "platform": r[1],
            "author": r[2] or "",
            "text": r[3] or "",
        }
        for r in rows
    ]


def sync_and_calculate_risk_profiles(window_days: int = 7, limit: int = 80) -> int:
    """Self-contained rolling-window UN Rabat risk profile sync into ``public.entity_risk_profiles``."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS public.entity_risk_profiles (
                    id BIGSERIAL PRIMARY KEY,
                    entity_name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'PERSON',
                    subcategory TEXT DEFAULT 'General',
                    severity TEXT NOT NULL DEFAULT 'LOW',
                    risk_score DOUBLE PRECISION DEFAULT 0,
                    confidence DOUBLE PRECISION DEFAULT 75,
                    role TEXT DEFAULT 'SUBJECT',
                    threat_class TEXT DEFAULT 'N0_Neutral',
                    threat_name TEXT DEFAULT 'General',
                    explanation TEXT DEFAULT '',
                    intent INTEGER DEFAULT 0,
                    specificity INTEGER DEFAULT 0,
                    imminence INTEGER DEFAULT 0,
                    capability INTEGER DEFAULT 0,
                    mention_count INTEGER DEFAULT 0,
                    critical_count INTEGER DEFAULT 0,
                    high_count INTEGER DEFAULT 0,
                    window_days INTEGER NOT NULL DEFAULT 7,
                    calculated_at TIMESTAMPTZ DEFAULT NOW(),
                    valid_until TIMESTAMPTZ DEFAULT NOW() + INTERVAL '7 days',
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    UNIQUE (entity_name, category, window_days)
                )
                """
            )
        )
        entities = conn.execute(
            text(
                """
                SELECT entity_name, category, subcategory, SUM(mention_count) AS total_mentions
                FROM public.entity_tracking_summary
                WHERE post_date >= CURRENT_DATE - INTERVAL '30 days'
                GROUP BY entity_name, category, subcategory
                ORDER BY total_mentions DESC
                LIMIT :lim
                """
            ),
            {"lim": limit},
        ).fetchall()

    updated = 0
    with engine.begin() as conn:
        for r in entities:
            ename, cat, subcat, mentions = r[0], (r[1] or "PERSON"), (r[2] or "General"), int(r[3] or 0)
            posts = _fetch_entity_sample_posts(ename, limit=20)
            max_score = 0
            top_eval = None
            crit_cnt = 0
            high_cnt = 0
            for p in posts:
                ev = compute_post_risk(p.get("text") or "", ename)
                sc = ev["score"]
                if sc >= 80:
                    crit_cnt += 1
                elif sc >= 60:
                    high_cnt += 1
                if top_eval is None or sc > max_score:
                    max_score = sc
                    top_eval = ev
            if top_eval is None:
                sev, score, conf, role = "LOW", 0, 50, "SUBJECT"
                t_class, t_name, expl = "N0_Neutral", "Awaiting Ingestion", ""
                rubric = {"intent": 0, "specificity": 0, "imminence": 0, "capability": 0}
            else:
                sev = top_eval["severity"]
                score = top_eval["score"]
                sample_factor = min(len(posts) * 5, 20)
                conf = min(96, max(65, 75 + sample_factor - (5 if sev == "LOW" else 0)))
                role = top_eval["role"]
                t_class = top_eval["threat_class"]
                t_name = top_eval["threat_name"]
                expl = f"Deterministic UN Rabat evaluation ({t_name}, overrule={top_eval.get('overrule') or 'none'})."
                rubric = {
                    "intent": top_eval.get("intent", 0),
                    "specificity": top_eval.get("specificity", 0),
                    "imminence": top_eval.get("imminence", 0),
                    "capability": top_eval.get("capability", 0),
                }

            conn.execute(
                text(
                    """
                    INSERT INTO public.entity_risk_profiles (
                        entity_name, category, subcategory, severity, risk_score, confidence, role,
                        threat_class, threat_name, explanation, intent, specificity, imminence, capability,
                        mention_count, critical_count, high_count, window_days, calculated_at, valid_until
                    ) VALUES (
                        :ename, :cat, :subcat, :sev, :score, :conf, :role,
                        :t_class, :t_name, :expl, :intent, :spec, :imm, :cap,
                        :mentions, :crit_cnt, :high_cnt, :wd, NOW(), NOW() + INTERVAL '7 days'
                    )
                    ON CONFLICT (entity_name, category, window_days) DO UPDATE SET
                        severity = EXCLUDED.severity,
                        risk_score = EXCLUDED.risk_score,
                        confidence = EXCLUDED.confidence,
                        role = EXCLUDED.role,
                        threat_class = EXCLUDED.threat_class,
                        threat_name = EXCLUDED.threat_name,
                        explanation = EXCLUDED.explanation,
                        intent = EXCLUDED.intent,
                        specificity = EXCLUDED.specificity,
                        imminence = EXCLUDED.imminence,
                        capability = EXCLUDED.capability,
                        mention_count = EXCLUDED.mention_count,
                        critical_count = EXCLUDED.critical_count,
                        high_count = EXCLUDED.high_count,
                        calculated_at = NOW(),
                        valid_until = NOW() + INTERVAL '7 days',
                        updated_at = NOW()
                    """
                ),
                {
                    "ename": ename,
                    "cat": cat,
                    "subcat": subcat,
                    "sev": sev,
                    "score": score,
                    "conf": conf,
                    "role": role,
                    "t_class": t_class,
                    "t_name": t_name,
                    "expl": expl,
                    "intent": rubric.get("intent", 0),
                    "spec": rubric.get("specificity", 0),
                    "imm": rubric.get("imminence", 0),
                    "cap": rubric.get("capability", 0),
                    "mentions": mentions,
                    "crit_cnt": crit_cnt,
                    "high_cnt": high_cnt,
                    "wd": window_days,
                },
            )
            updated += 1
    return updated


def run_risk_profiling_sync(window_days: int = 7, limit: int = 80) -> Dict[str, Any]:
    """Sync rolling-window entity risk profiles into ``public.entity_risk_profiles``."""
    t0 = time.time()
    updated = sync_and_calculate_risk_profiles(window_days=window_days, limit=limit)
    surges = compute_entity_surges(window_days=window_days, limit=25)
    elapsed = round(time.time() - t0, 2)
    logger.info("risk_profiling completed: %d profiles synced, %d surging entities in %.2fs", updated, len(surges), elapsed)
    return {
        "rows_affected": int(updated or 0),
        "profiles_synced": int(updated or 0),
        "top_surges": len(surges),
        "duration_sec": elapsed,
    }
