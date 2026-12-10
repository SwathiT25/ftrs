"""The cooperative GPU throttle: pause at the guard's own pre-flight temperature, resume 2 C lower, never change a limit, fail loudly if it never cools."""

import pytest

from tmc import gpu_guard as g


def seq(temps):
    it = iter(temps)
    return lambda: dict(free_mib=20000.0, used_mib=1.0, total_mib=1.0, temp_c=float(next(it)), util=98.0)


def test_below_the_pause_temperature_there_is_no_wait():
    slept = []
    assert g.cool_down(sleep=slept.append, state=seq([85])) == 0.0 and slept == []


def test_it_pauses_at_88_and_resumes_when_the_gpu_is_at_86_or_lower():
    slept = []
    waited = g.cool_down(sleep=slept.append, poll_s=5, state=seq([88, 89, 88, 87, 86]))
    assert slept == [5, 5, 5, 5] and waited >= 0                          # four polls: 89, 88, 87 still too hot, 86 resumes


def test_a_gpu_that_never_cools_fails_loudly_instead_of_running_hot():
    t = {"n": 0}

    def hot():
        t["n"] += 1
        return dict(free_mib=1.0, used_mib=1.0, total_mib=1.0, temp_c=89.0, util=99.0)
    clock = iter(range(0, 10_000, 600))
    import time as _t
    real = _t.time
    _t.time = lambda: float(next(clock))
    try:
        with pytest.raises(RuntimeError, match="did not cool down"):
            g.cool_down(max_wait_s=1800, sleep=lambda s: None, state=hot)
    finally:
        _t.time = real


def test_no_gpu_reading_means_no_wait_and_the_guard_limits_are_untouched():
    assert g.cool_down(sleep=lambda s: None, state=lambda: None) == 0.0
    assert g.LIMITS["gpu_temp_preflight_c"] == 88 and g.LIMITS["gpu_temp_abort_c"] == 90
