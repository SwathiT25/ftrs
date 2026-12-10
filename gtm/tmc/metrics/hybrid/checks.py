"""Post-build validation: does the hybrid output actually hold together?

Each check returns PASS / WARN / FAIL with the measured numbers, and the suite exits
non-zero only on FAIL. WARN exists because several of these are properties of the data
rather than of the code -- a corpus where no location clears the tone z-score minimum is
worth reporting, but it is not a bug.

The two checks that matter most:

  * SQL vs Python severity. w(e) is written twice, once as SQL for the build and once as
    Python for the tests. This check recomputes the Python form on real rows sampled from
    hybrid_event_metrics and asserts they agree, so the two definitions cannot drift.

  * Severity band distribution. The 0.34/0.67 cut points were calibrated against SET 1's
    v1.2 w(e), which this project does not use. The actual v1.3 split is REPORTED rather
    than assumed -- if it has moved far from the ~66/21/13 that the cuts were chosen for,
    that is a finding about the thresholds, not a failure.
"""

import math

from tmc.metrics.hybrid.metric_weights import (
    MIN_EVENTS_ACCEL, MIN_TIER_A, TIER_RED, TIER_YELLOW,
)
from tmc.metrics.hybrid.hsettings import HYBRID_SCHEMA, SET1_SCHEMA, get_logger, qualified
from tmc.metrics.hybrid.hconn import fetch, fetch_one, table_exists
from tmc.metrics.hybrid import severity

log = get_logger("validate")

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


def _result(name, status, detail):
    return {"check": name, "status": status, "detail": detail}


def check_tables_populated(dsn):
    out = []
    for key in ("story_base", "geo_hour", "event_metrics", "geo_metrics", "situation"):
        row = fetch_one(dsn, f"SELECT count(*) AS n FROM {qualified(key)}")
        n = row["n"] if row else 0
        out.append(_result(f"{key} populated", PASS if n else FAIL, f"{n:,} rows"))
    return out


def check_severity_sql_matches_python(dsn, sample=500):
    """The SQL w(e) and the Python w(e) must agree on real rows."""
    rows = fetch(dsn, f"""
        SELECT b.goldsteinscale, b.quadclass,
               b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect,
               em.w_pre_dedup, em.w_type_floor, em.severity_tier, em.severity_band
          FROM {qualified('event_metrics')} em
          JOIN {qualified('story_base')} b USING (globaleventid)
         WHERE em.w_pre_dedup IS NOT NULL
         ORDER BY em.globaleventid
         LIMIT %s
    """, (sample,))
    if not rows:
        return [_result("severity SQL == Python", WARN, "no rows to compare")]

    worst, bad = 0.0, 0
    for r in rows:
        expect = severity.harm_weight(
            r["goldsteinscale"], r["quadclass"],
            r["cas_kill"], r["cas_wound"], r["cas_arrest"], r["cas_affect"])
        diff = abs(expect - float(r["w_pre_dedup"]))
        worst = max(worst, diff)
        # REAL is single precision: agreement to ~1e-6 is exact for this purpose.
        if diff > 1e-5:
            bad += 1
        exp_tier = severity.severity_tier(
            r["cas_kill"], r["cas_wound"], r["cas_arrest"], r["cas_affect"])
        if exp_tier != r["severity_tier"]:
            bad += 1

    status = PASS if bad == 0 else FAIL
    return [_result("severity SQL == Python", status,
                    f"{len(rows)} rows, {bad} mismatches, max |diff| {worst:.2e}")]


def check_severity_bounds(dsn):
    row = fetch_one(dsn, f"""
        SELECT min(w_pre_dedup) AS lo, max(w_pre_dedup) AS hi,
               count(*) FILTER (WHERE w_pre_dedup < 0 OR w_pre_dedup > 1) AS out_of_range,
               count(*) FILTER (WHERE w_pre_dedup < w_type_floor - 1e-6) AS below_floor
          FROM {qualified('event_metrics')} WHERE w_pre_dedup IS NOT NULL
    """)
    checks = [_result("w(e) within [0,1]",
                      PASS if row["out_of_range"] == 0 else FAIL,
                      f"range {row['lo']:.4f}..{row['hi']:.4f}, "
                      f"{row['out_of_range']} out of range")]
    # The v1.3 blend guarantees w >= w_B always. This is the property v1.2 lacked.
    checks.append(_result("w(e) never below its type floor (monotone in casualties)",
                          PASS if row["below_floor"] == 0 else FAIL,
                          f"{row['below_floor']} events scored below w_B"))
    return checks


def check_severity_band_distribution(dsn):
    row = fetch_one(dsn, f"""
        SELECT count(*) FILTER (WHERE severity_band = 'green')  AS green,
               count(*) FILTER (WHERE severity_band = 'yellow') AS yellow,
               count(*) FILTER (WHERE severity_band = 'red')    AS red,
               count(*) AS total
          FROM {qualified('event_metrics')} WHERE severity_band IS NOT NULL
    """)
    if not row or not row["total"]:
        return [_result("severity band distribution", WARN, "no banded events")]
    t = row["total"]
    pct = (100 * row["green"] / t, 100 * row["yellow"] / t, 100 * row["red"] / t)
    detail = (f"cuts {TIER_YELLOW}/{TIER_RED} on v1.3 w(e) give "
              f"{pct[0]:.1f}% green / {pct[1]:.1f}% yellow / {pct[2]:.1f}% red")
    # Reported, not asserted: these cuts were calibrated on v1.2 and this build is v1.3.
    status = PASS if pct[2] < 50 else WARN
    return [_result("severity band distribution", status, detail)]


def check_story_collapse(dsn):
    """Story dedup must actually collapse rows, and never invent them."""
    out = []
    for grain, flag in (("country", "story_ok_country"),
                        ("adm1", "story_ok_adm1"), ("loc", "story_ok_loc")):
        row = fetch_one(dsn, f"""
            SELECT count(*) AS n_events, count(*) FILTER (WHERE {flag}) AS n_stories
              FROM {qualified('story_base')}
        """)
        if not row["n_stories"]:
            out.append(_result(f"story collapse [{grain}]", WARN, "no stories flagged"))
            continue
        ratio = row["n_events"] / row["n_stories"]
        status = PASS if ratio >= 1.0 else FAIL
        out.append(_result(f"story collapse [{grain}]", status,
                           f"{row['n_events']:,} events -> {row['n_stories']:,} stories "
                           f"({ratio:.2f}x)"))
    return out


def check_null_discipline(dsn):
    """A metric below its minimum sample must be NULL, never 0."""
    out = []
    row = fetch_one(dsn, f"""
        SELECT count(*) AS violations FROM {qualified('geo_metrics')}
         WHERE n_tier_a < {MIN_TIER_A} AND harm_score IS NOT NULL
    """)
    out.append(_result(f"harm_score NULL below {MIN_TIER_A} tier-A events",
                       PASS if row["violations"] == 0 else FAIL,
                       f"{row['violations']} keys violate"))

    row = fetch_one(dsn, f"""
        SELECT count(*) AS violations FROM {qualified('geo_metrics')}
         WHERE n_events < {MIN_EVENTS_ACCEL} AND acceleration_peak IS NOT NULL
    """)
    out.append(_result(f"acceleration NULL below {MIN_EVENTS_ACCEL} events",
                       PASS if row["violations"] == 0 else FAIL,
                       f"{row['violations']} keys violate"))
    return out


def check_share_bounds(dsn):
    """Every share must lie in [0,1] -- a share above 1 means the ratio counts two populations."""
    out = []
    targets = [
        ("geo_metrics", ["conflict_share", "material_conflict_share",
                         "cur_conflict_share", "cur_material_conflict_share",
                         "cur_sev_red_share"]),
        ("situation", ["pie_subloc", "kill_doc_share", "cas_doc_share", "viol_share",
                       "viol18_share", "echo_share", "independent_story_share",
                       "kill_doc_share_gated", "viol_share_gated"]),
    ]
    for table_key, cols in targets:
        conds = " OR ".join(f"({c} < 0 OR {c} > 1)" for c in cols)
        row = fetch_one(dsn, f"SELECT count(*) AS n FROM {qualified(table_key)} WHERE {conds}")
        out.append(_result(f"{table_key} shares within [0,1]",
                           PASS if row["n"] == 0 else FAIL,
                           f"{row['n']} rows out of range across {len(cols)} columns"))
    return out


def check_quad_identity(dsn):
    """quad_score, conflict_share and the n1..n4 counts must be mutually consistent."""
    row = fetch_one(dsn, f"""
        SELECT count(*) AS n FROM {qualified('geo_metrics')}
         WHERE n1 + n2 + n3 + n4 > 0
           AND abs(conflict_share - (n3 + n4)::real / (n1 + n2 + n3 + n4)) > 1e-5
    """)
    return [_result("conflict_share == (n3+n4)/total",
                    PASS if row["n"] == 0 else FAIL, f"{row['n']} inconsistent keys")]


def check_current_window(dsn):
    """The operational block must never exceed the whole-window totals it is a subset of."""
    row = fetch_one(dsn, f"""
        SELECT count(*) AS n FROM {qualified('geo_metrics')}
         WHERE cur_n_events > n_events OR cur_n_stories > n_stories
    """)
    checks = [_result("current window is a subset of the build window",
                      PASS if row["n"] == 0 else FAIL,
                      f"{row['n']} keys where cur_* exceeds the total")]

    row = fetch_one(dsn, f"""
        SELECT count(*) FILTER (WHERE cur_n_events > 0) AS active, count(*) AS total
          FROM {qualified('geo_metrics')}
    """)
    share = 100 * row["active"] / row["total"] if row["total"] else 0
    checks.append(_result("keys active in the current window", PASS,
                          f"{row['active']:,} of {row['total']:,} ({share:.1f}%)"))
    return checks


# Metrics Set 2 explicitly designed to be volume-orthogonal (selected by measuring exactly
# this correlation and keeping only what came back clean -- see docs/METHODOLOGY.md).
# A |rho| >= 0.5 here means one of them has stopped doing its job on this corpus.
ORTHOGONAL_METRICS = {
    "harm_k_score":              "r_harmk",
    "phase (growth_slope_rel)":  "r_growth",
    "diffusion (pie_subloc)":    "r_pie",
    "violence_share":            "r_viol",
    "independent_coverage":      "r_indep",
    "kill_doc_share":            "r_kill",
}

# Metrics that are EXPECTED to correlate with volume by construction -- reported for
# visibility (this is what item 5 of the brief asks to see), never judged against the
# orthogonality threshold. velocity_mean is literally n_events divided by a shared
# denominator (Set 2 itself measured this at rho ~= +1.000); acceleration is a difference
# of that same series (Set 2 measured ~+0.889); harm_score is a p95 over Tier-A events, and
# a place with more events has more chances to have produced one severe one, so some
# positive coupling is expected even though it targets the SEVERE TAIL, not the volume.
VOLUME_COUPLED_METRICS = {
    "harm_score":    "r_harm",
    "velocity_mean": "r_vel",
    "acceleration_peak": "r_acc",
}


def check_volume_orthogonality(dsn, grain="adm1"):
    """Spearman correlation against event volume for every metric item 5 of the brief asks
    about: harm_score, harm_k_score, velocity, acceleration, phase, diffusion,
    violence_share, kill_doc_share, independent_coverage.

    Reported, not enforced, for the metrics that are volume-coupled BY DESIGN (velocity,
    acceleration, harm_score) -- flagging those would be flagging the metric for doing what
    it is defined to do. Enforced (WARN at |rho| >= 0.5) only for the family Set 2 built
    specifically to be volume-independent (harm_k_score and the situation metrics).

    This function measures; it does not adjust any metric to chase a better number here,
    per the instruction not to modify metrics to improve correlation statistics.
    """
    row = fetch_one(dsn, f"""
        WITH r AS (
            SELECT rank() OVER (ORDER BY gm.n_events)              AS r_ev,
                   rank() OVER (ORDER BY gm.harm_score)             AS r_harm,
                   rank() OVER (ORDER BY s.harm_k_score)            AS r_harmk,
                   rank() OVER (ORDER BY gm.velocity_mean)          AS r_vel,
                   rank() OVER (ORDER BY gm.acceleration_peak)      AS r_acc,
                   rank() OVER (ORDER BY s.growth_slope_rel)        AS r_growth,
                   rank() OVER (ORDER BY s.pie_subloc)              AS r_pie,
                   rank() OVER (ORDER BY s.viol_share)              AS r_viol,
                   rank() OVER (ORDER BY s.kill_doc_share)          AS r_kill,
                   rank() OVER (ORDER BY s.independent_story_share) AS r_indep
              FROM {qualified('geo_metrics')} gm
              JOIN {qualified('situation')} s USING (grain, geo_key)
             WHERE gm.grain = %s AND gm.n_stories >= 20
        )
        SELECT count(*) AS n,
               corr(r_ev, r_harm)   AS rho_r_harm,
               corr(r_ev, r_harmk)  AS rho_r_harmk,
               corr(r_ev, r_vel)    AS rho_r_vel,
               corr(r_ev, r_acc)    AS rho_r_acc,
               corr(r_ev, r_growth) AS rho_r_growth,
               corr(r_ev, r_pie)    AS rho_r_pie,
               corr(r_ev, r_viol)   AS rho_r_viol,
               corr(r_ev, r_kill)   AS rho_r_kill,
               corr(r_ev, r_indep)  AS rho_r_indep
          FROM r
    """, (grain,))
    if not row or not row["n"] or row["n"] < 30:
        return [_result(f"volume-orthogonality [{grain}]", WARN,
                        f"only {row['n'] if row else 0} keys above the sample floor")]

    out = []
    ortho_parts, worst = [], 0.0
    for label, col in ORTHOGONAL_METRICS.items():
        rho = row[f"rho_{col}"]
        if rho is None:
            ortho_parts.append(f"{label}=n/a")
            continue
        ortho_parts.append(f"{label}={rho:+.3f}")
        worst = max(worst, abs(rho))
    status = PASS if worst < 0.5 else WARN
    out.append(_result(
        f"volume-orthogonality, designed-orthogonal family [{grain}]", status,
        f"n={row['n']:,} Spearman vs n_events: " + ", ".join(ortho_parts)))

    coupled_parts = []
    for label, col in VOLUME_COUPLED_METRICS.items():
        rho = row[f"rho_{col}"]
        coupled_parts.append(f"{label}={'n/a' if rho is None else f'{rho:+.3f}'}")
    out.append(_result(
        f"volume relationship, coupled-by-design metrics [{grain}] (informational)", PASS,
        f"n={row['n']:,} Spearman vs n_events: " + ", ".join(coupled_parts)
        + " -- high correlation here is expected, not a defect (see docstring)"))
    return out


def check_harm_saturation(dsn, grain="adm1"):
    """How many keys are pinned at harm_score = 100 — i.e. where harm has stopped ranking.

    `w(e)`'s type floor reaches 1.0 for any event whose CAMEO code carries goldstein = -10
    AND quadclass = 4 (codes 190/193/194/195, "use military force" / "fight with ..."),
    BEFORE casualty evidence is considered — goldstein is derived from the same event-code
    table quadclass comes from, not measured independently. A key with a handful of such
    events has a p95 of exactly 100 and becomes indistinguishable from every other such key.

    This worsens sharply on short build windows: fewer events per key means the p95 lands on
    a smaller sample and is likelier to sit on a saturated event. Reported as a WARN because
    it is a property of the corpus and the window, not a code defect — and because the
    remedy already exists in the build: `harm_k_score` in hybrid_situation_metrics is
    document-frequency based and cannot saturate this way.
    """
    row = fetch_one(dsn, f"""
        SELECT count(*) FILTER (WHERE harm_score IS NOT NULL)   AS scored,
               count(*) FILTER (WHERE harm_score >= 99.999)     AS pinned
          FROM {qualified('geo_metrics')} WHERE grain = %s
    """, (grain,))
    if not row or not row["scored"]:
        return [_result(f"harm_score saturation [{grain}]", WARN, "no scored keys")]

    share = 100 * row["pinned"] / row["scored"]
    alt = fetch_one(dsn, f"""
        SELECT count(*) FILTER (WHERE harm_k_score IS NOT NULL) AS scored,
               count(*) FILTER (WHERE harm_k_score >= 99.999)   AS pinned
          FROM {qualified('situation')} WHERE grain = %s
    """, (grain,))

    detail = (f"{row['pinned']:,} of {row['scored']:,} keys pinned at 100 ({share:.1f}%); "
              f"harm_k_score pinned {alt['pinned']:,}/{alt['scored']:,}"
              if alt and alt["scored"] else
              f"{row['pinned']:,} of {row['scored']:,} pinned at 100 ({share:.1f}%)")
    if share >= 20:
        detail += " -- prefer harm_k_score for ranking at this window size"
    return [_result(f"harm_score saturation [{grain}]",
                    PASS if share < 20 else WARN, detail)]


def check_harm_k_score_validity(dsn, grain="adm1"):
    """harm_k_score's own properties -- the checks item 2 of the brief asks for by name.

    harm_k_score is NOT altered by this function or anywhere in this change: it is Set 2's
    existing mean-of-two-percentile-ranks formula (kill_doc_share, viol_share), unchanged.
    This only verifies it behaves the way that design is supposed to.
    """
    out = []

    # 1: range, NaN, infinity. Postgres float NaN/Infinity are real values a plain
    # `< 0 OR > 100` range check will not catch -- both compare false against everything,
    # including themselves -- so they need an explicit test.
    row = fetch_one(dsn, f"""
        SELECT count(*) FILTER (WHERE harm_k_score IS NOT NULL) AS scored,
               count(*) FILTER (WHERE harm_k_score < 0 OR harm_k_score > 100) AS out_of_range,
               count(*) FILTER (WHERE harm_k_score = 'NaN'::real) AS nan_count,
               count(*) FILTER (WHERE harm_k_score = 'Infinity'::real
                                  OR harm_k_score = '-Infinity'::real) AS inf_count,
               min(harm_k_score) AS lo, max(harm_k_score) AS hi,
               avg(harm_k_score) AS mean, stddev(harm_k_score) AS sd,
               percentile_cont(0.25) WITHIN GROUP (ORDER BY harm_k_score) AS p25,
               percentile_cont(0.50) WITHIN GROUP (ORDER BY harm_k_score) AS p50,
               percentile_cont(0.75) WITHIN GROUP (ORDER BY harm_k_score) AS p75
          FROM {qualified('situation')} WHERE grain = %s
    """, (grain,))
    if not row or not row["scored"]:
        return [_result(f"harm_k_score validity [{grain}]", WARN, "no scored keys")]

    out.append(_result(
        f"harm_k_score in [0,100], no NaN/Infinity [{grain}]",
        PASS if (row["out_of_range"] == 0 and row["nan_count"] == 0
                 and row["inf_count"] == 0) else FAIL,
        f"{row['scored']:,} scored, range {row['lo']:.2f}..{row['hi']:.2f}, "
        f"{row['out_of_range']} out-of-range, {row['nan_count']} NaN, "
        f"{row['inf_count']} infinite"))

    out.append(_result(
        f"harm_k_score distribution [{grain}]", PASS,
        f"mean {row['mean']:.2f}  sd {row['sd']:.2f}  "
        f"P25/P50/P75 = {row['p25']:.2f}/{row['p50']:.2f}/{row['p75']:.2f}"
        + (" -- WARNING: near-zero spread, scores barely differentiate keys"
           if (row["sd"] or 0) < 1.0 else "")))

    # 2: does it actually differentiate locations that harm_score cannot? This is the
    # property the example in the brief (A=82, B=57, C=34, all harm_score=100) describes.
    pinned = fetch(dsn, f"""
        SELECT s.harm_k_score
          FROM {qualified('geo_metrics')} gm
          JOIN {qualified('situation')} s USING (grain, geo_key)
         WHERE gm.grain = %s AND gm.harm_score >= 99.999 AND s.harm_k_score IS NOT NULL
    """, (grain,))
    if len(pinned) < 2:
        out.append(_result(f"harm_k_score differentiates harm_score=100 ties [{grain}]",
                           WARN, f"only {len(pinned)} keys pinned at harm_score=100 -- "
                           f"too few to judge"))
    else:
        vals = sorted((r["harm_k_score"] for r in pinned), reverse=True)
        n_distinct = len(set(vals))
        share_distinct = n_distinct / len(vals)
        status = PASS if share_distinct >= 0.5 else WARN
        out.append(_result(
            f"harm_k_score differentiates harm_score=100 ties [{grain}]", status,
            f"{len(vals)} keys pinned at harm_score=100 resolve to {n_distinct} distinct "
            f"harm_k_score values ({share_distinct*100:.0f}% unique); "
            f"range {vals[-1]:.2f}..{vals[0]:.2f} among them"))

    # 3: not excessively correlated with raw volume (n_events). Threshold matches
    # check_volume_orthogonality's for consistency; computed independently here so this
    # check stands alone.
    corr_row = fetch_one(dsn, f"""
        WITH r AS (
            SELECT rank() OVER (ORDER BY gm.n_events) AS r_ev,
                   rank() OVER (ORDER BY s.harm_k_score) AS r_hk
              FROM {qualified('geo_metrics')} gm JOIN {qualified('situation')} s
                USING (grain, geo_key)
             WHERE gm.grain = %s AND gm.n_stories >= 20
        )
        SELECT count(*) AS n, corr(r_ev, r_hk) AS rho FROM r
    """, (grain,))
    if not corr_row or not corr_row["n"] or corr_row["n"] < 30:
        out.append(_result(f"harm_k_score volume independence [{grain}]", WARN,
                           "too few keys above the sample floor to measure"))
    else:
        rho = corr_row["rho"]
        status = PASS if (rho is None or abs(rho) < 0.5) else WARN
        out.append(_result(
            f"harm_k_score volume independence [{grain}]", status,
            f"n={corr_row['n']:,} Spearman vs n_events = "
            f"{'n/a' if rho is None else f'{rho:+.3f}'}"))

    return out


def check_set1_untouched(dsn):
    """Set 1's `metrics` schema must be byte-for-byte what it was before this project ever
    ran -- confirmed by exact row counts and its build log's timestamp, not just presence.

    Baseline recorded 2026-08-13 directly against the server (D:\\Production\\Gdelt's last
    build): event_base 8,532,459 rows, geo_metrics/geo_dim 105,963 rows each, build_log's
    newest entry dated 2026-08-02 08:45:45 UTC, spec_version '1.2'. If any of these move,
    something wrote to Set 1's schema -- which nothing in this project is permitted to do.
    """
    if not table_exists(dsn, f"{SET1_SCHEMA}.geo_metrics"):
        return [_result("Set 1 schema untouched", WARN,
                        f"{SET1_SCHEMA}.geo_metrics not present on this server -- "
                        f"nothing to verify against")]

    row = fetch_one(dsn, f"""
        SELECT (SELECT count(*) FROM {SET1_SCHEMA}.event_base)  AS event_base,
               (SELECT count(*) FROM {SET1_SCHEMA}.geo_metrics) AS geo_metrics,
               (SELECT count(*) FROM {SET1_SCHEMA}.geo_dim)     AS geo_dim,
               (SELECT max(built_at) FROM {SET1_SCHEMA}.build_log) AS last_build,
               (SELECT spec_version FROM {SET1_SCHEMA}.build_log
                 ORDER BY built_at DESC LIMIT 1)                AS spec_version
    """)
    expect = {
        "event_base": 8_532_459, "geo_metrics": 105_963, "geo_dim": 105_963,
        "last_build": "2026-08-02", "spec_version": "1.2",
    }
    mismatches = []
    for col in ("event_base", "geo_metrics", "geo_dim"):
        if row[col] != expect[col]:
            mismatches.append(f"{col}: expected {expect[col]:,}, found {row[col]:,}")
    if row["last_build"] is None or str(row["last_build"])[:10] != expect["last_build"]:
        mismatches.append(f"build_log latest: expected {expect['last_build']}, "
                          f"found {row['last_build']}")
    if row["spec_version"] != expect["spec_version"]:
        mismatches.append(f"spec_version: expected {expect['spec_version']}, "
                          f"found {row['spec_version']}")

    if mismatches:
        return [_result("Set 1 schema untouched", FAIL, "; ".join(mismatches))]
    return [_result("Set 1 schema untouched", PASS,
                    f"event_base={row['event_base']:,}, geo_metrics={row['geo_metrics']:,}, "
                    f"geo_dim={row['geo_dim']:,}, build v{row['spec_version']} "
                    f"@ {row['last_build']} -- all match the recorded baseline exactly")]


def check_no_source_writes(dsn):
    """Sanity: this project must own nothing outside hybrid_metrics."""
    # The LIKE pattern is passed as a parameter rather than inlined: a literal '%' in the
    # SQL text is read by psycopg as a placeholder marker and raises.
    rows = fetch(dsn, """
        SELECT schemaname, tablename FROM pg_tables
         WHERE tablename LIKE %s AND schemaname <> %s
    """, ("hybrid%", HYBRID_SCHEMA))
    return [_result("no hybrid tables outside hybrid_metrics",
                    PASS if not rows else FAIL,
                    "clean" if not rows
                    else ", ".join(f"{r['schemaname']}.{r['tablename']}" for r in rows))]


ALL_CHECKS = [
    check_tables_populated,
    check_severity_sql_matches_python,
    check_severity_bounds,
    check_severity_band_distribution,
    check_story_collapse,
    check_null_discipline,
    check_share_bounds,
    check_quad_identity,
    check_current_window,
    check_volume_orthogonality,
    check_harm_saturation,
    check_harm_k_score_validity,
    # [tmc port] check_set1_untouched / check_no_source_writes guard the ORIGINAL project's schemas (a fixed 2026-08
    # baseline of `metrics` and hybrid_* tables); they say nothing about this pipeline, which writes only tmc.*.
]


def run_all(dsn):
    """Run every check. Returns (results, ok) where ok is False if anything FAILed."""
    results = []
    for fn in ALL_CHECKS:
        try:
            results.extend(fn(dsn))
        except Exception as exc:                                    # noqa: BLE001
            log.exception("check %s raised", fn.__name__)
            results.append(_result(fn.__name__, FAIL, f"raised {exc!r}"))
    return results, not any(r["status"] == FAIL for r in results)


def render(results):
    """Human-readable report."""
    width = max(len(r["check"]) for r in results) + 2
    lines = ["", "=" * 78, "HYBRID METRICS VALIDATION", "=" * 78]
    for r in results:
        lines.append(f"  [{r['status']:<4}] {r['check']:<{width}} {r['detail']}")
    n_fail = sum(1 for r in results if r["status"] == FAIL)
    n_warn = sum(1 for r in results if r["status"] == WARN)
    lines += ["-" * 78,
              f"  {len(results)} checks: {len(results) - n_fail - n_warn} pass, "
              f"{n_warn} warn, {n_fail} fail", ""]
    return "\n".join(lines)
