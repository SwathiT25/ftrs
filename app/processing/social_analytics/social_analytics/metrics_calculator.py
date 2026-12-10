"""
Real Statistical Metrics Calculator (Direct PostgreSQL -> metrics_daily, alert_candidates, burst_episodes).

Replaces placeholder constants with the full ``stats_v2`` engine computed per
``(topic, subtopic, platform)`` daily time series from ``public.post_enrichment``:
  - ``v``, ``v_rate`` (exposure-normalized rate against platform daily total)
  - ``growth`` (causal Savitzky-Golay 1st derivative of log rate)
  - ``growth_7d`` (trailing 7d vs prior 7d % growth)
  - ``accel`` (causal Savitzky-Golay 2nd derivative of log rate)
  - ``momentum`` (EMA(7) - EMA(21) of daily change in log rate)
  - ``surprise_q`` (trailing 28d Negative Binomial exceedance p + Benjamini-Hochberg FDR)
  - ``alert_flag`` (``surprise_q < 0.05`` with support gate)
  - ``burst_state``, ``burst_intensity`` (Kleinberg 2-state / Poisson CUSUM)
  - ``emergence_score``, ``emergence_flag`` (rank-combined surprise + acceleration)
  - ``alert_candidates`` & ``burst_episodes`` (onset slope, decay lambda, half-life)
"""
from __future__ import annotations

import hashlib
import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import psycopg2.extras
from sqlalchemy import text

from social_analytics.db import engine
from social_analytics.stats_v2 import (
    bh_qvalues,
    causal_savgol_deriv,
    detect_bursts,
    exceedance_p,
    extract_episodes,
    fit_exp_decay,
    fit_logistic_onset,
    surprise_from_p,
    trailing_baseline_fits,
)

logger = logging.getLogger(__name__)


def _ema(x: np.ndarray, span: int) -> np.ndarray:
    out = np.empty_like(x, dtype=float)
    alpha = 2.0 / (span + 1.0)
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = alpha * x[i] + (1.0 - alpha) * out[i - 1]
    return out


def _safe_float(v: Any, ndigits: int = 4) -> Optional[float]:
    if v is None:
        return None
    try:
        fv = float(v)
        if math.isnan(fv) or math.isinf(fv):
            return None
        return round(fv, ndigits)
    except Exception:
        return None


def run_metrics_calculation(lookback_days: int = 180) -> Dict[str, Any]:
    """Compute real stats_v2 daily metrics, alerts, and burst episodes directly in PostgreSQL."""
    t0 = time.time()
    cutoff = date.today() - timedelta(days=lookback_days)

    with engine.begin() as conn:
        # 1. Platform daily totals (exposure)
        exp_rows = conn.execute(
            text(
                """
                SELECT CAST(posted_at AS DATE) AS day, platform, COUNT(*) AS total_v
                FROM public.post_enrichment
                WHERE posted_at IS NOT NULL
                  AND CAST(posted_at AS DATE) >= :cutoff
                  AND CAST(posted_at AS DATE) <= CURRENT_DATE
                GROUP BY 1, 2
                """
            ),
            {"cutoff": cutoff},
        ).fetchall()
        exposure_map: Dict[Tuple[date, str], int] = {(r[0], r[1]): int(r[2]) for r in exp_rows}

        # 2. Daily series rows per (topic, subtopic, platform)
        raw_rows = conn.execute(
            text(
                """
                SELECT
                    CAST(posted_at AS DATE) AS day,
                    COALESCE(NULLIF(TRIM(topic), ''), 'Not Relevant') AS topic,
                    COALESCE(TRIM(subtopic), '') AS subtopic,
                    platform,
                    COUNT(*) AS v,
                    AVG(CASE WHEN tone_valid THEN tone_score END) AS tone_mean,
                    AVG(CASE WHEN hate_valid THEN hate_score END) AS hate_mean,
                    AVG(readability_score) AS readability_mean,
                    AVG(LN(1.0 + GREATEST(0, COALESCE(viewless_engagement, 0)))) AS eng_proxy
                FROM public.post_enrichment
                WHERE posted_at IS NOT NULL
                  AND CAST(posted_at AS DATE) >= :cutoff
                  AND CAST(posted_at AS DATE) <= CURRENT_DATE
                GROUP BY 1, 2, 3, 4
                ORDER BY 2, 3, 4, 1
                """
            ),
            {"cutoff": cutoff},
        ).fetchall()

        if not raw_rows:
            return {"rows_affected": 0, "alerts": 0, "burst_episodes": 0, "duration_sec": round(time.time() - t0, 2)}

        # Group by series key (topic, subtopic, platform)
        series_map: Dict[Tuple[str, str, str], List[tuple]] = {}
        for r in raw_rows:
            series_map.setdefault((r[1], r[2], r[3]), []).append(r)

        # Compute per-series statistics and collect p-values per day for BH FDR
        records: List[Dict[str, Any]] = []
        pvals_by_day: Dict[date, List[Tuple[int, float]]] = {}
        burst_episode_rows: List[tuple] = []
        now_utc = datetime.now(timezone.utc)

        for (topic, subtopic, plat), s_rows in series_map.items():
            days = [r[0] for r in s_rows]
            counts = np.array([float(r[4]) for r in s_rows], dtype=float)
            exposures = np.array([float(max(1, exposure_map.get((d, plat), int(c)))) for d, c in zip(days, counts)], dtype=float)
            rates = counts / exposures
            log_rates = np.log(rates + 1e-6)
            n = len(counts)

            # Growth (1st deriv) & Acceleration (2nd deriv) via causal Savitzky-Golay
            if n >= 5:
                growth_arr = causal_savgol_deriv(log_rates, window=min(7, n if n % 2 == 1 else n - 1), order=2, deriv=1)
                accel_arr = causal_savgol_deriv(log_rates, window=min(7, n if n % 2 == 1 else n - 1), order=2, deriv=2)
            else:
                growth_arr = np.gradient(log_rates) if n >= 2 else np.zeros(n)
                accel_arr = np.zeros(n)

            # Momentum: EMA(7) - EMA(21) of daily diff in log rate
            d_log = np.diff(log_rates, prepend=log_rates[0])
            momentum_arr = _ema(d_log, 7) - _ema(d_log, 21)

            # 7-day rolling growth
            growth_7d_arr = np.full(n, np.nan, dtype=float)
            for i in range(n):
                cur_7 = counts[max(0, i - 6): i + 1].sum()
                prev_7 = counts[max(0, i - 13): max(0, i - 6)].sum()
                if prev_7 > 0:
                    growth_7d_arr[i] = (cur_7 - prev_7) / prev_7

            # Trailing 28-day Negative Binomial baseline -> exceedance p
            fits = trailing_baseline_fits(counts, window=28, min_days=7, min_mean=0.5)
            p_arr = np.full(n, np.nan, dtype=float)
            for i in range(n):
                fit = fits[i]
                if fit is not None and counts[i] >= 3:
                    p_arr[i] = exceedance_p(counts[i], fit, midp=True)

            # Burst detection (Kleinberg 2-state with Poisson CUSUM fallback)
            if n >= 7 and counts.sum() >= 15:
                burst_res = detect_bursts(counts)
                burst_state = np.asarray(burst_res.state, dtype=int)
                burst_intensity = np.asarray(burst_res.intensity, dtype=float)
                episodes = burst_res.episodes if burst_res.episodes else extract_episodes(burst_state, counts, burst_intensity)
                for ep in episodes:
                    s_idx = int(ep.get("start_idx", ep.get("start", 0)))
                    p_idx = int(ep.get("peak_idx", ep.get("peak", s_idx)))
                    e_idx = int(ep.get("end_idx", ep.get("end", s_idx)))
                    ep_counts = counts[s_idx: e_idx + 1]
                    onset = fit_logistic_onset(ep_counts) if len(ep_counts) >= 3 else {}
                    decay = fit_exp_decay(counts[p_idx: e_idx + 1]) if (e_idx - p_idx + 1) >= 4 else {}
                    ep_key = hashlib.sha1(f"{topic}|{subtopic}|{plat}|{days[s_idx]}".encode()).hexdigest()[:24]
                    burst_episode_rows.append((
                        ep_key, topic, plat,
                        days[s_idx], days[p_idx], days[e_idx],
                        int(counts[p_idx]), int(ep_counts.sum()), int(e_idx - s_idx + 1),
                        _safe_float(onset.get("onset_slope", onset.get("r"))),
                        _safe_float(decay.get("decay_lambda", decay.get("lam"))),
                        _safe_float(decay.get("half_life_days", decay.get("half_life"))),
                        _safe_float(decay.get("r2")),
                        now_utc,
                    ))
            else:
                burst_state = np.zeros(n, dtype=int)
                burst_intensity = np.zeros(n, dtype=float)

            for i, r in enumerate(s_rows):
                rec_idx = len(records)
                d = r[0]
                if not np.isnan(p_arr[i]):
                    pvals_by_day.setdefault(d, []).append((rec_idx, float(p_arr[i])))
                records.append({
                    "day": d,
                    "topic": topic,
                    "subtopic": subtopic,
                    "platform": plat,
                    "v": int(r[4]),
                    "v_rate": _safe_float(rates[i], 6) or 0.0,
                    "effort": int(exposures[i]),
                    "growth": _safe_float(growth_arr[i], 4),
                    "growth_7d": _safe_float(growth_7d_arr[i], 4),
                    "momentum": _safe_float(momentum_arr[i], 4),
                    "accel": _safe_float(accel_arr[i], 4),
                    "p_val": None if np.isnan(p_arr[i]) else float(p_arr[i]),
                    "surprise_q": None,
                    "alert_flag": False,
                    "emergence_score": None,
                    "emergence_flag": False,
                    "burst_state": int(burst_state[i]),
                    "burst_intensity": _safe_float(burst_intensity[i], 4),
                    "tone_mean": _safe_float(r[5], 4),
                    "hate_mean": _safe_float(r[6], 4),
                    "readability_mean": _safe_float(r[7], 2),
                    "engagement_proxy": _safe_float(r[8], 4) or 0.0,
                })

        # Benjamini-Hochberg FDR across all tested series on each day + rank-combined emergence
        alert_rows: List[tuple] = []
        for d, day_entries in pvals_by_day.items():
            idxs = [e[0] for e in day_entries]
            pvals = np.array([e[1] for e in day_entries], dtype=float)
            qvals = bh_qvalues(pvals, method="bh")
            surprises = surprise_from_p(pvals)
            accels = np.array([records[idx]["accel"] or 0.0 for idx in idxs], dtype=float)

            # Percentile rank combination: 0.615 * surprise_rank + 0.385 * accel_rank (0.40/0.25 renormalized)
            m = len(idxs)
            s_rank = (np.argsort(np.argsort(surprises)) + 1) / max(1, m)
            a_rank = (np.argsort(np.argsort(accels)) + 1) / max(1, m)
            em_scores = 0.6154 * s_rank + 0.3846 * a_rank
            top_thresh = float(np.quantile(em_scores, 0.90)) if m >= 5 else 0.85

            for k, rec_idx in enumerate(idxs):
                rec = records[rec_idx]
                q = round(float(qvals[k]), 5)
                em = round(float(em_scores[k]), 4)
                is_alert = bool(q < 0.05 and rec["v"] >= 3)
                is_emerg = bool(em >= top_thresh and q < 0.05)
                rec["surprise_q"] = q
                rec["alert_flag"] = is_alert
                rec["emergence_score"] = em
                rec["emergence_flag"] = is_emerg
                if is_alert and d >= (date.today() - timedelta(days=30)):
                    sev = "high" if q < 0.005 else ("medium" if q < 0.02 else "low")
                    alert_rows.append((
                        d, rec["topic"], rec["platform"], "surprise_q",
                        float(rec["v"]), q, sev,
                        f"Volume {rec['v']} exceeded trailing 28d NB baseline (q={q:.4f}, momentum={rec['momentum']})",
                        rec["v"], now_utc,
                    ))

        # Upsert metrics_daily
        md_tuples = [
            (
                rec["day"], rec["topic"], rec["subtopic"], rec["platform"],
                rec["v"], rec["v_rate"], rec["effort"],
                rec["growth"], rec["growth_7d"], rec["momentum"], rec["accel"],
                rec["surprise_q"], rec["alert_flag"],
                rec["emergence_score"], rec["emergence_flag"],
                rec["burst_state"], rec["burst_intensity"],
                rec["tone_mean"], rec["hate_mean"], rec["readability_mean"],
                0, 0, rec["engagement_proxy"], now_utc,
            )
            for rec in records
        ]

        raw_conn = conn.connection
        with raw_conn.cursor() as cur:
            psycopg2.extras.execute_values(
                cur,
                """
                INSERT INTO public.metrics_daily (
                    day, topic, subtopic, platform,
                    v, v_rate, effort,
                    growth, growth_7d, momentum, accel,
                    surprise_q, alert_flag,
                    emergence_score, emergence_flag,
                    burst_state, burst_intensity,
                    tone_mean, hate_mean, readability_mean,
                    n_authors, observed_views, engagement_proxy, updated_at
                ) VALUES %s
                ON CONFLICT (day, topic, subtopic, platform) DO UPDATE SET
                    v = EXCLUDED.v,
                    v_rate = EXCLUDED.v_rate,
                    effort = EXCLUDED.effort,
                    growth = EXCLUDED.growth,
                    growth_7d = EXCLUDED.growth_7d,
                    momentum = EXCLUDED.momentum,
                    accel = EXCLUDED.accel,
                    surprise_q = EXCLUDED.surprise_q,
                    alert_flag = EXCLUDED.alert_flag,
                    emergence_score = EXCLUDED.emergence_score,
                    emergence_flag = EXCLUDED.emergence_flag,
                    burst_state = EXCLUDED.burst_state,
                    burst_intensity = EXCLUDED.burst_intensity,
                    tone_mean = EXCLUDED.tone_mean,
                    hate_mean = EXCLUDED.hate_mean,
                    readability_mean = EXCLUDED.readability_mean,
                    engagement_proxy = EXCLUDED.engagement_proxy,
                    updated_at = EXCLUDED.updated_at
                """,
                md_tuples,
                page_size=2000,
            )

            # Refresh recent 30-day alerts
            cur.execute("DELETE FROM public.alert_candidates WHERE day >= CURRENT_DATE - INTERVAL '30 days'")
            if alert_rows:
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO public.alert_candidates (
                        day, topic, platform, metric_key, value,
                        surprise_q, severity, rationale, support_n, created_at
                    ) VALUES %s
                    """,
                    alert_rows,
                    page_size=1000,
                )

            if burst_episode_rows:
                dedup_ep: Dict[str, tuple] = {}
                for row_ep in burst_episode_rows:
                    prev_ep = dedup_ep.get(row_ep[0])
                    if prev_ep is None or row_ep[6] > prev_ep[6]:
                        dedup_ep[row_ep[0]] = row_ep
                burst_episode_rows = list(dedup_ep.values())
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO public.burst_episodes (
                        episode_id, topic, platform, start_day, peak_day, end_day,
                        peak_v, total_v, n_days, onset_slope, decay_lambda, half_life_days, r2, created_at
                    ) VALUES %s
                    ON CONFLICT (episode_id) DO UPDATE SET
                        peak_day = EXCLUDED.peak_day,
                        end_day = EXCLUDED.end_day,
                        peak_v = EXCLUDED.peak_v,
                        total_v = EXCLUDED.total_v,
                        n_days = EXCLUDED.n_days,
                        onset_slope = EXCLUDED.onset_slope,
                        decay_lambda = EXCLUDED.decay_lambda,
                        half_life_days = EXCLUDED.half_life_days,
                        r2 = EXCLUDED.r2
                    """,
                    burst_episode_rows,
                    page_size=1000,
                )

    elapsed = round(time.time() - t0, 2)
    logger.info(
        "metrics_calculator completed: %d metrics_daily rows, %d alerts, %d burst episodes in %.2fs",
        len(md_tuples), len(alert_rows), len(burst_episode_rows), elapsed,
    )
    return {
        "rows_affected": len(md_tuples),
        "alerts": len(alert_rows),
        "burst_episodes": len(burst_episode_rows),
        "duration_sec": elapsed,
    }
