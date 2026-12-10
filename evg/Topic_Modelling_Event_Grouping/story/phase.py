"""Story phase from the daily item-volume series: ruptures PELT change points + simple, explainable rules.
phases: onset | escalation | peak | de-escalation | dormant"""
import datetime as dt
import numpy as np
import ruptures as rpt


def daily_series(dates, as_of, span_start=None):
    """dates: list of datetime.date (one per item mention) -> (days list, counts array) from the first mention to `as_of` (zero-filled)."""
    d0 = span_start or min(dates)
    n = (max(as_of, max(dates)) - d0).days + 1
    arr = np.zeros(n)
    for d in dates:
        arr[(d - d0).days] += 1
    return [d0 + dt.timedelta(days=i) for i in range(n)], arr


def phase_for(dates, as_of, dormant_days=5):
    """-> (phase, info dict)"""
    days, arr = daily_series(dates, as_of)
    last_active = max(dates); since = (as_of - last_active).days
    info = {"n_days": len(arr), "days_since_last": since, "peak_day": None, "change_points": []}
    if since >= dormant_days:
        return "dormant", info
    if len(arr) <= 2:
        return "onset", info
    cps = []
    if len(arr) >= 6:
        pen = max(0.5, 1.5 * float(np.var(arr)) * np.log(len(arr)))
        try:
            cps = [c for c in rpt.Pelt(model="l2", min_size=2, jump=1).fit(arr.reshape(-1, 1)).predict(pen=pen) if c < len(arr)]
        except Exception:  # noqa: BLE001
            cps = []
    info["change_points"] = [days[c].isoformat() for c in cps]
    bounds = [0] + cps + [len(arr)]
    seg = [arr[a:b].mean() for a, b in zip(bounds[:-1], bounds[1:])]
    info["peak_day"] = days[int(np.argmax(arr))].isoformat()
    last_m, peak_m = seg[-1], max(seg)
    if len(seg) == 1:
        recent, earlier = arr[-2:].mean(), arr[:-2].mean() if len(arr) > 2 else 0
        if len(arr) <= 3:
            return "onset", info
        if recent > 1.5 * max(earlier, 1e-9):
            return "escalation", info
        if recent < 0.6 * earlier:
            return "de-escalation", info
        return "peak", info
    if seg[-1] == peak_m:
        return ("escalation" if (seg[-1] > 1.3 * seg[-2] and (as_of - days[int(np.argmax(arr))]).days <= 2) else "peak"), info
    return ("de-escalation" if last_m < 0.6 * peak_m else "peak"), info
