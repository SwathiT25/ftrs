"""The overlapped review band must give the same frames and entities, for the same items, as running the stages one after the other. Fakes stand in for the models and for the
review-band subprocess; run with the worker's venv python (it needs pandas): see the bottom of the file."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd

import stages as S


class FakeProc:
    def __init__(self, rc=0): self.rc = rc; self.killed = False
    def wait(self, timeout=None): return self.rc
    def kill(self): self.killed = True


def _frames(O, out, use_hybrid, timing):
    D = O[O.zone.isin(["in_scope", "review"])]
    return pd.DataFrame({"item_uid": list(D.item_uid), "frame": ["{}"] * len(D), "n_initiators": 0, "n_targets": 0, "conf": 1.0})


def _entities(O, out):
    L = O[O.zone != "auto_d00"]
    return pd.DataFrame({"item_uid": list(L.item_uid), "entities": ["[]"] * len(L)})


def _setup(tmp_path, monkeypatch, rc=0):
    first = pd.DataFrame({"item_uid": [f"i{k}" for k in range(7)], "zone": ["in_scope", "in_scope", "auto_d00", "review", "review", "review", "in_scope"]})
    final = first.copy()
    final["zone"] = ["in_scope", "in_scope", "auto_d00", "in_scope", "gemma_d00", "review", "in_scope"]      # the vote moved one in, one out, left one unresolved
    final.to_parquet(tmp_path / "items_cls.parquet", index=False)
    started = []
    monkeypatch.setattr(S.subprocess, "Popen", lambda *a, **k: started.append(a) or FakeProc(rc))
    monkeypatch.setattr(S, "frames_stage", _frames)
    monkeypatch.setattr(S, "entities_stage", _entities)
    monkeypatch.setattr(S, "free_gpu", lambda *a, **k: None)
    return first, final, started


def test_overlapped_frames_and_entities_equal_the_sequential_result(tmp_path, monkeypatch):
    first, final, started = _setup(tmp_path, monkeypatch)
    timing, notes = {}, []
    O2, F, E = S._review_overlapped(first, tmp_path, True, timing, notes, 3)
    assert len(started) == 1 and list(O2.zone) == list(final.zone)
    want_f, want_e = _frames(final, tmp_path, True, {}), _entities(final, tmp_path)
    assert sorted(F.item_uid) == sorted(want_f.item_uid) and F.item_uid.is_unique
    assert sorted(E.item_uid) == sorted(want_e.item_uid) and E.item_uid.is_unique
    assert timing["frames"]["items_in"] == 5 and timing["entities"]["items_in"] == 6 and timing["review_band"]["rc"] == 0 and not notes
    assert (tmp_path / "frames.parquet").exists() and (tmp_path / "entities.parquet").exists()


def test_a_failed_review_band_is_noted_and_the_items_keep_their_zone(tmp_path, monkeypatch):
    first, final, _ = _setup(tmp_path, monkeypatch, rc=1)
    (tmp_path / "review_band.log").write_text("boom")
    pd.DataFrame({"item_uid": list(first.item_uid), "zone": list(first.zone)}).to_parquet(tmp_path / "items_cls.parquet", index=False)   # the band wrote nothing
    O2, F, E = S._review_overlapped(first, tmp_path, True, {}, notes := [], 3)
    assert notes and notes[0].startswith("review band failed")
    assert sorted(F.item_uid) == sorted(first[first.zone.isin(["in_scope", "review"])].item_uid)       # unresolved items still get frames, as before


class _Boom(Exception):
    pass


def test_the_review_band_is_stopped_when_a_gpu_stage_fails(tmp_path, monkeypatch):
    first, _final, _ = _setup(tmp_path, monkeypatch)
    procs = []
    monkeypatch.setattr(S.subprocess, "Popen", lambda *a, **k: procs.append(FakeProc()) or procs[-1])

    def boom(*a, **k):
        raise _Boom()
    monkeypatch.setattr(S, "frames_stage", boom)
    try:
        S._review_overlapped(first, tmp_path, True, {}, [], 3)
    except _Boom:
        pass
    assert procs and procs[0].killed


if __name__ == "__main__":      # python tests/test_overlap.py  (no pytest in the worker venv)
    import tempfile, types
    class MP:
        def __init__(self): self.undo = []
        def setattr(self, obj, name, val): self.undo.append((obj, name, getattr(obj, name))); setattr(obj, name, val)
    bad = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            mp = MP()
            try:
                fn(Path(tempfile.mkdtemp()), mp); print("ok  ", name)
            except Exception as e:  # noqa: BLE001
                bad += 1; print("FAIL", name, repr(e))
            finally:
                for obj, n, v in reversed(mp.undo): setattr(obj, n, v)
    raise SystemExit(bad)
