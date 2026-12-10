"""Spatial & swath-edge pixel filters for VIIRS DNB radiance arrays.

Shared across intensity statistics/tiers, zonal trend extraction, RGB compositing,
and maritime boat detection so swath-edge noise handling stays consistent everywhere.
"""
from __future__ import annotations

import warnings
from typing import Any

import numpy as np

from ..domain import VALID_MIN


def nan_median_filter(arr: np.ndarray, size: int = 3, min_val: float = VALID_MIN) -> np.ndarray:
    """NaN-safe spatial median filter over valid cells (`>= min_val`).

    Never invents light in empty (NaN) cells; smooths isolated single-cell spikes
    and swath-edge speckles using neighboring finite valid values.
    """
    a = np.asarray(arr, dtype="float64")
    if a.ndim != 2 or a.size == 0 or size < 3:
        return a
    k = int(size)
    if k % 2 == 0:
        k += 1
    pad = k // 2
    ok = np.isfinite(a) & (a >= min_val)
    if not np.any(ok):
        return a
    vals = np.where(ok, a, np.nan)
    padded = np.pad(vals, ((pad, pad), (pad, pad)), mode="constant", constant_values=np.nan)
    h, w = a.shape
    stack = np.empty((k * k, h, w), dtype="float64")
    idx = 0
    for dr in range(k):
        for dc in range(k):
            stack[idx] = padded[dr:dr + h, dc:dc + w]
            idx += 1
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        med = np.nanmedian(stack, axis=0)
    return np.where(ok & np.isfinite(med), med, np.nan)


def swath_edge_filter(arr: np.ndarray, min_neighbors: int = 1, size: int = 3, min_val: float = VALID_MIN) -> np.ndarray:
    """Prune isolated swath-edge cells that have fewer than `min_neighbors` valid cells in a `size x size` neighborhood."""
    a = np.asarray(arr, dtype="float64")
    if a.ndim != 2 or a.size == 0 or min_neighbors <= 1:
        return a
    k = int(size)
    if k % 2 == 0:
        k += 1
    pad = k // 2
    ok = np.isfinite(a) & (a >= min_val)
    if not np.any(ok):
        return a
    padded = np.pad(ok.astype(np.int16), ((pad, pad), (pad, pad)), mode="constant", constant_values=0)
    h, w = a.shape
    counts = np.zeros((h, w), dtype=np.int16)
    for dr in range(k):
        for dc in range(k):
            counts += padded[dr:dr + h, dc:dc + w]
    return np.where(ok & (counts >= int(min_neighbors)), a, np.nan)


def apply_clean_filters(
    arr: Any,
    *,
    median_filter: bool = False,
    min_neighbors: int = 1,
    kernel: int = 3,
    min_val: float = VALID_MIN,
) -> np.ndarray:
    """Apply swath-edge neighbor pruning followed by optional NaN-safe median filtering."""
    out = np.asarray(arr, dtype="float64")
    if int(min_neighbors) > 1:
        out = swath_edge_filter(out, min_neighbors=int(min_neighbors), size=int(kernel), min_val=min_val)
    if median_filter:
        out = nan_median_filter(out, size=int(kernel), min_val=min_val)
    return out
