"""ensure_nas_storage must tolerate docker bind mounts (outputs/pngs_raw is a mount point, not a symlink)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import build_raw_dnb_layers as brl  # noqa: E402


def test_mount_point_is_left_alone(tmp_path, monkeypatch):
    nas = tmp_path / "nas"
    nas.mkdir()
    root = tmp_path / "proj"
    for name in ("pngs_raw", "pngs_raw_full"):
        (root / "outputs" / name).mkdir(parents=True)
        (root / "outputs" / name / "2026-12-01.png").write_bytes(b"png")

    monkeypatch.setattr(brl, "is_mount_point", lambda p: Path(p).parent == root / "outputs")

    actions = brl.ensure_nas_storage(root, nas)

    assert len(actions) == 2 and all("mount point" in a for a in actions)
    for name in ("pngs_raw", "pngs_raw_full"):
        d = root / "outputs" / name
        assert d.is_dir() and not d.is_symlink()          # not rmdir'ed / replaced
        assert (d / "2026-12-01.png").exists()            # nothing moved


def test_plain_dir_still_migrated_to_nas(tmp_path):
    nas = tmp_path / "nas"
    nas.mkdir()
    root = tmp_path / "proj"
    (root / "outputs" / "pngs_raw").mkdir(parents=True)
    (root / "outputs" / "pngs_raw" / "a.png").write_bytes(b"x")

    brl.ensure_nas_storage(root, nas, names=("pngs_raw",))

    assert (root / "outputs" / "pngs_raw").is_symlink()
    assert (nas / "pngs_raw" / "a.png").exists()


def test_is_mount_point_reads_mountinfo(tmp_path, monkeypatch):
    """A bind mount from the same filesystem is invisible to os.path.ismount; mountinfo must catch it."""
    import builtins
    d = tmp_path / "bind"
    d.mkdir()
    real_open = builtins.open
    info = f"2791 2576 0:54 /x {d} rw,relatime - cifs //h/s rw\n"

    def fake_open(path, *a, **k):
        if path == "/proc/self/mountinfo":
            import io
            return io.StringIO(info)
        return real_open(path, *a, **k)

    monkeypatch.setattr(builtins, "open", fake_open)
    assert not os.path.ismount(d)
    assert brl.is_mount_point(d)
    assert not brl.is_mount_point(tmp_path / "other")
