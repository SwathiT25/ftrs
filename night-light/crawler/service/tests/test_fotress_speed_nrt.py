"""Two changes to the Fotress downloader that make the hourly cloud-mask check cheap and fill the cloud-mask gap:
1. folder listings are read once (and remembered) instead of several NAS stat() calls per granule; the pass-folder lookup gives the same folders as before;
2. NOAA-20's near-real-time cloud mask stands in for slots without a standard mask, and is deleted as soon as the standard mask of that slot is on disk."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from jpss_live.fotress_store import downloader as d
from jpss_live.fotress_store import naming as nl

NIGHT = "2026-11-29"
T = datetime(2026, 11, 29, 14, 12, tzinfo=timezone.utc)


def touch(p: Path, n: int = 5) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * n)
    return p


def test_have_lists_a_folder_once_and_ignores_empty_files(tmp_path, monkeypatch):
    touch(tmp_path / "a.nc")
    touch(tmp_path / "empty.nc", 0)
    d._DIRSIZES.clear()
    calls = []
    real = d.os.scandir
    monkeypatch.setattr(d.os, "scandir", lambda p: (calls.append(p), real(p))[1])
    assert d._have(tmp_path / "a.nc") and not d._have(tmp_path / "empty.nc") and not d._have(tmp_path / "missing.nc")
    assert len(calls) == 1                                     # three questions, one listing
    touch(tmp_path / "late.nc")
    assert not d._have(tmp_path / "late.nc")                   # remembered ...
    d._forget(tmp_path)
    assert d._have(tmp_path / "late.nc")                       # ... until the folder is forgotten (after a download)


def _old_stable(pbase, pno, pstart, t, sat):                   # the previous implementation, kept here as the reference
    sat_l, t_ist = sat.lower(), t.astimezone(nl.IST)
    if pbase.is_dir():
        prefix = f"{sat_l}_{t_ist:%Y-%m-%d}_{t_ist:%H%M}IST_"
        for pd_item in sorted(pbase.iterdir()):
            if pd_item.is_dir() and any(pd_item.glob(f"{prefix}*.nc")):
                return pd_item
        best, best_gap = None, timedelta(minutes=nl.PASS_GAP_MINUTES + 1)
        for pd_item in sorted(pbase.iterdir()):
            pm = nl.PASS_DIR_RE.match(pd_item.name) if pd_item.is_dir() else None
            if not pm or pm.group(3).lower() != sat_l:
                continue
            ps = datetime.strptime(f"{pm.group(1)} {pm.group(2)}", "%Y-%m-%d %H%M").replace(tzinfo=nl.IST)
            gap = abs(t_ist - ps)
            if gap <= timedelta(minutes=nl.PASS_GAP_MINUTES) and gap < best_gap:
                best, best_gap = pd_item, gap
        if best is not None:
            return best
    return pbase / nl.pass_folder_name(pno, pstart, sat)


def test_pass_folder_lookup_gives_the_same_folders_as_before(tmp_path):
    pbase = nl.passes_dir(tmp_path, NIGHT)
    times = [T + timedelta(minutes=6 * k) for k in range(5)] + [T + timedelta(hours=3, minutes=6 * k) for k in range(4)]
    pmap = nl.assign_pass_groups(times)
    for t in times[:5] + times[5:7]:                           # some granules already on disk, some not
        pno, ps = pmap[t]
        touch(pbase / nl.pass_folder_name(pno, ps, "NOAA20") / nl.granule_filename("NOAA20", t, "dnb"))
    d._PASSIDX.clear()
    for t in times:
        pno, ps = pmap[t]
        assert d._stable_pass_dir(pbase, pno, ps, t, "NOAA20") == _old_stable(pbase, pno, ps, t, "NOAA20")


class _D(d.Downloader):
    def __init__(self, root):                                  # only what the clean-up uses
        self.data_dir, self.said = root, []

    def say(self, msg, pct):
        self.said.append(msg)


def test_nrt_cloud_mask_is_dropped_only_when_the_standard_one_is_there(tmp_path):
    dl, out = _D(tmp_path), d.Outcome()
    raw = tmp_path / "raw" / "cloud" / "NOAA20" / NIGHT
    nrt_a = touch(raw / "CLDMSK_L2_VIIRS_NOAA20.A2026333.1412.001.nrt.nc")
    std_a = touch(raw / "CLDMSK_L2_VIIRS_NOAA20.A2026333.1412.002.2026334021929.nc")      # slot 1412: standard arrived
    nrt_b = touch(raw / "CLDMSK_L2_VIIRS_NOAA20.A2026333.1418.001.nrt.nc")                 # slot 1418: only NRT so far
    pdir = nl.passes_dir(tmp_path, NIGHT) / "pass_01_2026-11-29_1942IST_noaa20"
    p_nrt_a = touch(pdir / "noaa20_2026-11-29_1942IST_cloud_nrt.nc")
    touch(pdir / "noaa20_2026-11-29_1942IST_cloud.nc")
    p_nrt_b = touch(pdir / "noaa20_2026-11-29_1948IST_cloud_nrt.nc")
    dl._drop_superseded_nrt("NOAA20", NIGHT, out)
    assert not nrt_a.exists() and std_a.exists() and nrt_b.exists()                        # raw/ copy
    assert not p_nrt_a.exists() and p_nrt_b.exists()                                       # pass-folder copy
    assert any("replaced by the standard product" in s for s in out.summary)


def test_is_nrt_only_matches_nrt_names():
    assert d._is_nrt("CLDMSK_L2_VIIRS_NOAA20.A2026333.1412.001.nrt.nc")
    assert not d._is_nrt("CLDMSK_L2_VIIRS_NOAA20.A2026333.1412.002.2026334021929.nc")
    assert d.CLOUD_NRT_SHORT == {"CLDMSK_L2_VIIRS_NOAA20": "CLDMSK_L2_VIIRS_NOAA20_NRT"}   # NOAA-21 has no NRT cloud mask
