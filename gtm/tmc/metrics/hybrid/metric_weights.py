"""Every tunable constant the hybrid metrics use, in one place.

Provenance is recorded per constant because this project deliberately adopts SET 2
(Gdelt-metrics-critique, spec v1.3) as the authoritative methodology and SET 1
(Gdelt, spec v1.2) only for the operational current-window view. Where the two
disagree, SET 2 wins and the SET 1 value is not present at all -- there is exactly
one definition of harm, velocity and acceleration in this codebase.

Nothing here is imported from either parent project; the values are transcribed so
this project runs standalone, and docs/METRIC_SOURCES.md records where each came from.
"""

import math

HYBRID_SPEC_VERSION = "hybrid-1.0"
CORE_METHODOLOGY = "set2-v1.3"       # what the authoritative metrics implement
CURRENT_METHODOLOGY = "set1-window"  # what the cur_* operational block implements

# --- harm weights (SET 2 v1.3, identical values to v1.2; the BLEND differs, not these) ---
ALPHA, BETA, GAMMA = 0.3, 0.2, 0.5

# D-002 plausibility ceilings. A reading above its ceiling is UNKNOWN, never 0 -- applied
# per parsed reading BEFORE the per-document max, so one garbage number cannot erase a
# plausible one in the same document.
CEILINGS = {"KILL": 100_000, "WOUND": 100_000, "ARREST": 100_000, "AFFECT": 10_000_000}

# SET 2 v1.3 fix 2. The denominator must be the ceiling the numerator is actually clipped
# to. SET 1 v1.2 used ln(1001) while clipping at 100_000, so the casualty term saturated at
# 1,000 killed and 22,000 dead scored identically to 1,000 (measured: 10.26% of Tier A
# events pinned at c >= 0.999). NOT a hybrid choice -- SET 2's value, adopted wholesale.
CAS_LOG_DENOM = math.log(1 + CEILINGS["KILL"])   # ln(100001) = 11.5129...

# --- minimum samples. A metric below its floor returns NULL, never 0 (SET 2 convention) ---
MIN_EVENTS_ACCEL = 21        # events at a key before acceleration is emitted
MIN_ACCEL_RUN = 3            # consecutive non-empty smoothed buckets required
ACCEL_SMOOTH_BUCKETS = 3     # trailing moving-average width (SET 2 v1.3: trailing, not centred)
MIN_EVENTS_CORR = 30         # events before corr(tone, harm) is emitted
MIN_TIER_A = 5               # Tier-A events before harm_score (a p95) is emitted
Z_WINDOW = 24                # trailing buckets for the tone z-score, excludes current
SIGMA_FLOOR = 0.5            # stops near-constant-tone keys producing |z| in the hundreds
Z_ANOMALY = 3.0              # |z| at or above this counts as an anomaly bucket
MIN_MENTIONS_BUCKET = 10     # mentions in a bucket before its tone z is trusted
MIN_MENTIONS_DECAY = 10      # mentions on an event before a decay curve is fitted
MIN_OBS_HOURS_DECAY = 24     # observed hours before a decay fit means anything
MIN_BUCKETS_DECAY = 6        # SET 2 v1.3: r2 over 3 points carries no information

# --- situation family (SET 2 v2) ---
GROWTH_BUCKETS = 24          # trailing hours for the growth/phase fit
PHASE_EPS = 0.001            # |slope| below this is 'flat', not growing/decaying
MIN_STORIES_SITUATION = 20   # below this the situation shares are noise, not measurements
MIN_SUBLOC_PIE = 3           # sub-units needed before diffusion means anything
VIOLENCE_ROOTS = ("19", "20")            # CAMEO: fight / unconventional mass violence
VIOLENCE_ROOTS_WIDE = ("18", "19", "20")  # + assault
INDEPENDENT_MIN_OUTLETS = 3  # outlets before a story counts as independently corroborated
GATE_MIN_OUTLETS = 2         # outlets before a story survives the syndication gate

# --- SET 1 contribution: the operational current-window view -------------------------------
# SET 1 contributes the WINDOWING CONCEPT and count-based operational figures only. Every
# severity number computed inside this window still uses SET 2's w(e) (see severity.py), so
# there is never a second definition of harm on the page.
CURRENT_WINDOW_HOURS = 24    # width of the "current" operational window, ending at the horizon

# Severity tier cut points, applied to SET 2 v1.3 w(e). Single source of truth: every
# module that needs a band (severity.py's SQL and Python forms, current_set1.py's in-window
# mix) imports these two constants -- neither is ever hard-coded a second time.
#
# ORIGIN: 0.34/0.67 came from SET 1's S2_Grid viewer, calibrated against v1.2 w(e) to land
# ~66/21/13 pct green/yellow/red. v1.3's blend produces a materially different distribution
# under that same pair (measured on a real 209,283-event build, 2026-08-11..13):
#
#     TIER_YELLOW=0.34, TIER_RED=0.67  ->  green 72.2%  yellow 14.1%  red 13.8%
#
# RECALIBRATION (this project, 2026-08-13): the v1.3 w(e) distribution is discrete and
# heavily lumped at the values Goldstein/quadclass combinations can produce for Tier B
# events (no casualty evidence), so the achievable green/yellow/red splits jump between a
# small set of candidate cut points rather than varying continuously. TIER_RED was left
# alone -- 13.8% measured vs a ~13% target is close enough that the data does not call for
# moving it, per the instruction to keep it stable absent evidence. TIER_YELLOW was swept
# over the actual distribution (validation/calibrate_bands.py) holding TIER_RED at 0.67:
#
#     yellow=0.10  ->  green 64.3%  yellow 21.9%  red 13.8%
#     yellow=0.12  ->  green 65.3%  yellow 21.0%  red 13.8%   <- selected
#     yellow=0.15  ->  green 66.1%  yellow 20.1%  red 13.8%
#     yellow=0.34  ->  green 72.2%  yellow 14.1%  red 13.8%   (previous value)
#
# 0.12 is the closest achievable match to the 66/21/13 target on this corpus (yellow lands
# almost exactly on 21%; green sits 0.7pp low, absorbed by the deliberately-unmoved red
# band). This was NOT derived by touching w(e), the P95 reduction, casualty logic or the
# Tier A/B split -- only where the green/yellow line is drawn on the existing distribution.
# Re-run validation/calibrate_bands.py after any build that changes the event population
# materially (a new date window, a schema change) to confirm the split still holds.
TIER_YELLOW = 0.12
TIER_RED = 0.67

# --- geographic grains ---------------------------------------------------------------------
# SET 2 v1.3 fix 5: `length(adm1code) = 4` alone admits GDELT's country-general codes
# (NL00, EG00, SA00) as if they were real states -- 143 keys / 30,490 events at 6.1%.
ADM1_FILTER = "length(adm1code) = 4 AND right(adm1code, 2) <> '00'"

# grain -> (key expression, row filter, story-dedup flag column, diffusion sub-unit)
GRAINS = {
    "country": ("countrycode", "countrycode <> ''", "story_ok_country", "adm1code"),
    "adm1": ("adm1code", ADM1_FILTER, "story_ok_adm1", "loc_key"),
    "loc": ("loc_key", "featureid <> ''", "story_ok_loc", "NULL::text"),
}
GRAIN_NAMES = tuple(GRAINS)
