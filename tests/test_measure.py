"""Measurement algorithms against waveforms whose answers are known analytically."""
import math

import numpy as np
import pytest

from pcrbench import measure as m


def test_crossing_interpolates_between_samples():
    t = np.array([0.0, 1.0, 2.0])
    v = np.array([0.0, 1.0, 2.0])
    assert m.crossing(t, v, 0.25) == pytest.approx(0.25)
    assert math.isnan(m.crossing(t, v, 5.0))
    assert m.crossing(t, v[::-1].copy(), 0.5, rising=False) == pytest.approx(1.5)


def test_rise_time_of_linear_ramp_is_exact():
    t = np.linspace(0, 10e-3, 10001)
    v = np.clip((t - 2e-3) / 4e-3, 0, 1) * 1.8          # 4 ms ramp to 1.8 V
    assert m.rise_time(t, v, 1.8) == pytest.approx(0.8 * 4e-3, rel=1e-3)


def test_overshoot_matches_second_order_formula():
    zeta, wn = 0.4, 2 * math.pi * 10e3
    t = np.linspace(0, 2e-3, 200001)
    wd = wn * math.sqrt(1 - zeta ** 2)
    v = 1 - np.exp(-zeta * wn * t) * (np.cos(wd * t) + zeta / math.sqrt(1 - zeta ** 2) * np.sin(wd * t))
    expected = 100 * math.exp(-zeta * math.pi / math.sqrt(1 - zeta ** 2))
    assert m.overshoot_pct(v, 1.0) == pytest.approx(expected, rel=1e-3)


def test_settling_time_and_never_settled():
    t = np.linspace(0, 1, 1001)
    v = 1 + np.where(t < 0.3, 0.5, 0.0)
    assert m.settling_time(t, v, 1.0, 2.0, 0.0) == pytest.approx(0.3, abs=2e-3)
    assert math.isnan(m.settling_time(t, 1 + 0.1 * np.ones_like(t), 1.0, 2.0, 0.0))


def test_monotonicity_detects_a_dip():
    t = np.linspace(0, 1, 1001)
    v = t.copy()
    assert m.max_dip_during_ramp(t, v, 1.0) == pytest.approx(0.0)
    v[500:510] -= 0.05                                     # 50 mV dip in the middle of the ramp
    assert m.max_dip_during_ramp(t, v, 1.0) == pytest.approx(0.05, abs=2e-3)


def test_clock_stats_frequency_duty_jitter():
    f, duty = 25e6, 0.40
    t = np.arange(0, 4e-6, 0.05e-9)
    v = np.where((t * f) % 1.0 < duty, 1.8, 0.0)
    s = m.clock_stats(t, v, 0.9)
    assert s["freq_hz"] == pytest.approx(f, rel=1e-4)
    assert s["duty_pct"] == pytest.approx(40, abs=0.3)
    assert s["cycles"] >= 99
    assert s["jitter_rms_ps"] < 50


def test_digital_transitions_count_glitches():
    v = np.array([0, 0, 3.3, 3.3, 0, 3.3, 3.3])
    assert m.digital_transitions(v, 1.65) == 3


def test_load_step_on_ac_coupled_record():
    t = np.linspace(-50e-6, 200e-6, 25001)
    dev = np.where(t < 0, 0.0, -0.025 * np.exp(-t / 10e-6) - 0.003)    # 28 mV droop, 3 mV shift
    r = m.load_step(t, dev, 0.0, band_v=0.009)
    assert r["droop_v"] == pytest.approx(0.028, abs=2e-4)
    assert r["static_shift_v"] == pytest.approx(0.003, abs=2e-4)
    assert r["recovery_s"] == pytest.approx(10e-6 * math.log(0.025 / 0.009), rel=0.02)


def test_cpk():
    x = [1.0, 1.1, 0.9, 1.0, 1.05, 0.95]
    sd = np.std(x, ddof=1)
    assert m.cpk(x, 0.7, 1.3) == pytest.approx(0.3 / (3 * sd))
    assert m.cpk(x, None, 1.6) == pytest.approx(0.6 / (3 * sd))
