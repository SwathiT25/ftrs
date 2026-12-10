"""Minimal local stand-in for the real Gdelt project's build_metrics.py.

S2_Grid/app.py imports ALPHA, BETA, GAMMA, CAS_LOG_DENOM from here for the frozen severity
spec v1.2 (see S2_Grid/SEVERITY_SCORE_REFERENCE.md). Values copied from that reference.
"""

import math

ALPHA, BETA, GAMMA = 0.3, 0.2, 0.5
CAS_LOG_CEIL = 1001
CAS_LOG_DENOM = math.log(CAS_LOG_CEIL)
