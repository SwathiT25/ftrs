"""Brightness classes of a night-light cell (nW/cm2/sr). The numbers are the ones the NightLight project publishes (config: Low < 5, Average < 30, High >= 30; a cell under 0.5 is
treated as no light). Pure, no I/O."""
from __future__ import annotations

VALID_MIN = 0.5      # below this a cell counts as "no light seen" (sensor noise floor), not as a measurement of darkness
LOW_MAX = 5.0
AVERAGE_MAX = 30.0
CLASSES = ("low", "average", "high")


def class_of(radiance: float) -> str | None:
    """'low' | 'average' | 'high', or None when the cell has no usable light (NaN, negative or below the floor)."""
    if radiance != radiance or radiance < VALID_MIN:
        return None
    return "low" if radiance < LOW_MAX else ("average" if radiance < AVERAGE_MAX else "high")
