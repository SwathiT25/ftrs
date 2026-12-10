import logging

from geoint.platform.log_filters import RepeatFilter


def _rec(msg, level=logging.WARNING, exc=False):
    return logging.LogRecord("x", level, __file__, 1, msg, (), (1, 2, 3) if exc else None)


def test_look_alike_messages_are_suppressed_after_the_burst_and_summarised():
    f = RepeatFilter(burst=3, window_seconds=0.2)
    kept = [f.filter(_rec(f"Could not read mosaic {i}: host is down")) for i in range(50)]
    assert sum(kept) == 3
    import time

    time.sleep(0.25)
    r = _rec("Could not read mosaic 999: host is down")
    assert f.filter(r) and "47 similar messages suppressed" in r.getMessage()


def test_different_messages_and_real_errors_are_never_dropped():
    f = RepeatFilter(burst=1, window_seconds=60)
    assert f.filter(_rec("disk full")) and f.filter(_rec("login failed"))
    assert all(f.filter(_rec("boom", logging.ERROR, exc=True)) for _ in range(10))
