"""Waveform measurements (pure functions on numpy arrays).

All functions take time t (s) and voltage v (V) arrays and return plain
floats. Thresholds are interpolated between samples, so results do not snap
to the sample grid.
"""
from __future__ import annotations

import math

import numpy as np


def crossing(t: np.ndarray, v: np.ndarray, level: float, rising: bool = True,
             after: float = -math.inf) -> float:
    """Time of the first crossing of `level` (linear interpolation), or nan."""
    above = v >= level
    idx = np.flatnonzero((~above[:-1] & above[1:]) if rising else (above[:-1] & ~above[1:]))
    idx = idx[t[idx] >= after]
    if not len(idx):
        return math.nan
    i = idx[0]
    v0, v1 = v[i], v[i + 1]
    frac = 0.0 if v1 == v0 else (level - v0) / (v1 - v0)
    return float(t[i] + frac * (t[i + 1] - t[i]))


def smooth(v: np.ndarray, n: int) -> np.ndarray:
    """Moving average (removes switching ripple before edge measurements)."""
    if n <= 1:
        return v
    k = np.ones(n) / n
    pad = np.concatenate([np.full(n, v[0]), v, np.full(n, v[-1])])
    return np.convolve(pad, k, mode="same")[n:-n]


def final_value(v: np.ndarray, tail: float = 0.1) -> float:
    """Settled level: median of the last `tail` fraction of the record."""
    n = max(1, int(len(v) * tail))
    return float(np.median(v[-n:]))


def rise_time(t, v, vfinal, lo=0.1, hi=0.9) -> float:
    t_lo = crossing(t, v, lo * vfinal)
    t_hi = crossing(t, v, hi * vfinal, after=t_lo)
    return t_hi - t_lo


def overshoot_pct(v, vfinal) -> float:
    return max(0.0, (float(np.max(v)) - vfinal) / vfinal * 100.0)


def settling_time(t, v, vfinal, band_pct: float, start: float) -> float:
    """Time from `start` until v stays inside vfinal +/- band_pct of vfinal."""
    return settling_time_abs(t, v, vfinal, abs(vfinal) * band_pct / 100.0, start)


def settling_time_abs(t, v, target, band_v: float, start: float) -> float:
    """Time from `start` until v stays inside target +/- band_v (volts)."""
    out = np.abs(v - target) > band_v
    idx = np.flatnonzero(out & (t >= start))
    if not len(idx):
        return 0.0
    last = idx[-1]
    if last + 1 >= len(t):
        return math.nan                     # never settled inside the record
    return float(t[last + 1] - start)


def max_dip_during_ramp(t, v, vfinal, lo=0.1, hi=0.9) -> float:
    """Largest voltage decrease between the lo and hi crossings (monotonicity)."""
    t_lo = crossing(t, v, lo * vfinal)
    t_hi = crossing(t, v, hi * vfinal, after=t_lo)
    if math.isnan(t_lo) or math.isnan(t_hi):
        return math.nan
    seg = v[(t >= t_lo) & (t <= t_hi)]
    if len(seg) < 2:
        return 0.0
    running_max = np.maximum.accumulate(seg)
    return float(np.max(running_max - seg))


def ripple_pp(v) -> float:
    return float(np.max(v) - np.min(v))


def ripple_rms(v) -> float:
    return float(np.std(v))


def edges(t, v, threshold: float, rising: bool = True) -> np.ndarray:
    above = v >= threshold
    idx = np.flatnonzero((~above[:-1] & above[1:]) if rising else (above[:-1] & ~above[1:]))
    v0, v1 = v[idx], v[idx + 1]
    frac = np.where(v1 != v0, (threshold - v0) / (v1 - v0), 0.0)
    return t[idx] + frac * (t[idx + 1] - t[idx])


def clock_stats(t, v, threshold: float) -> dict:
    """Frequency, duty cycle and period jitter of a clock record."""
    r = edges(t, v, threshold, True)
    f = edges(t, v, threshold, False)
    if len(r) < 3:
        return {"freq_hz": math.nan, "duty_pct": math.nan, "jitter_rms_ps": math.nan, "cycles": len(r)}
    periods = np.diff(r)
    period = float(np.mean(periods))
    highs = []
    for a in r[:-1]:
        nxt = f[f > a]
        if len(nxt):
            highs.append(nxt[0] - a)
    duty = float(np.mean(highs) / period * 100.0) if highs else math.nan
    return {"freq_hz": 1.0 / period, "duty_pct": duty,
            "jitter_rms_ps": float(np.std(periods) * 1e12), "cycles": len(r)}


def digital_transitions(v, threshold: float) -> int:
    """Number of logic transitions (glitch detection on reset lines)."""
    b = v >= threshold
    return int(np.count_nonzero(b[1:] != b[:-1]))


def load_step(t, v, t_step: float, band_v: float) -> dict:
    """Droop and recovery of a rail after a load step at t_step.

    Works on AC-coupled records: the recovery band is absolute (e.g. 1 % of
    the rail's nominal voltage), never a percentage of the zero-mean signal.
    """
    before = v[t < t_step]
    after_mask = t >= t_step
    vb = float(np.mean(before)) if len(before) else float(v[0])
    va_final = final_value(v[after_mask], 0.2)
    seg = v[after_mask]
    droop = vb - float(np.min(seg))
    rec = settling_time_abs(t, v, va_final, band_v, t_step)
    return {"v_before": vb, "v_after": va_final, "droop_v": droop,
            "static_shift_v": vb - va_final, "recovery_s": rec}


def cpk(values: list[float], lo: float | None, hi: float | None) -> float:
    """Process capability against a one- or two-sided limit."""
    x = np.asarray(values, float)
    if len(x) < 2:
        return math.nan
    mu, sd = float(np.mean(x)), float(np.std(x, ddof=1))
    if sd == 0:
        return math.inf
    c = []
    if hi is not None:
        c.append((hi - mu) / (3 * sd))
    if lo is not None:
        c.append((mu - lo) / (3 * sd))
    return min(c) if c else math.nan
