"""Behavioural model of the board under test - SIMULATION ONLY.

A 4-rail power tree with a PMIC-style sequencer, a POR/reset supervisor and a
PLL reference clock. Every waveform is an analytic function of time so the
simulated oscilloscope can sample it at any timebase. The model exists so the
automation, the measurement algorithms and the reporting can be developed and
regression-tested without a lab; none of its numbers are measurements.

Power tree (input VIN from the bench supply):

    VIN ─► 3V3_AUX ─PG─► 1V8_IO ─PG─► 0V9_CORE ─PG─► 1V2_DDR ─PG─► POR timer ─► RESET_N
                              └─PG─► PLL enable ─lock─► REFCLK 25 MHz, PLL_LOCK

Temperature and input voltage change soft-start time, overshoot damping,
output-capacitor ESR (cold => higher ESR => larger ripple and load-step droop),
regulation (temperature coefficient) and the core's minimum operating voltage
(used for the voltage-margining shmoo).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

UVLO_RISE = 4.20          # VIN rising threshold that starts the sequence (V)
UVLO_FALL = 3.90          # VIN falling threshold that shuts everything down (V)
PG_FRACTION = 0.90        # power-good at 90 % of the set point
RESET_TH = 0.88           # supervisor asserts reset when any rail < 88 %
POR_DELAY = 5.0e-3        # reset release after the last power-good (s)
RESET_ASSERT_DELAY = 8e-6 # supervisor response time (s)
PLL_LOCK_TIME = 180e-6    # after 1V8_IO power-good
CLK_FREQ = 25.0e6
CLK_PPM_PER_C = 0.35      # crystal frequency drift vs temperature (ppm/°C from 25 °C)


@dataclass
class Rail:
    name: str
    vnom: float
    soft_start: float      # 0 -> 100 % ramp time at 25 °C (s)
    delay_after_prev: float  # from previous rail power-good to enable (s)
    zeta25: float          # damping of the start-up overshoot
    fn: float              # natural frequency of the output filter (Hz)
    esr25: float           # output-capacitor ESR at 25 °C (ohm)
    ripple_l: float        # ripple scale (A of inductor ripple)
    fsw: float             # switching frequency (Hz)
    load: float            # static load (A)
    load_line: float       # static load regulation (ohm)
    tempco: float          # ppm/°C
    discharge_tau: float   # output discharge when disabled (s)
    margin_pct: float = 0.0


def default_rails() -> list[Rail]:
    return [
        Rail("3V3_AUX", 3.30, 1.00e-3, 0.0, 0.60, 9e3, 0.008, 1.2, 1.0e6, 0.8, 0.002, 40, 2.0e-3),
        Rail("1V8_IO", 1.80, 0.80e-3, 0.40e-3, 0.55, 12e3, 0.006, 1.0, 1.2e6, 1.0, 0.002, 30, 1.5e-3),
        Rail("0V9_CORE", 0.90, 1.20e-3, 0.40e-3, 0.42, 15e3, 0.0016, 3.0, 0.8e6, 4.0, 0.0006, 60, 1.0e-3),
        Rail("1V2_DDR", 1.20, 0.60e-3, 0.30e-3, 0.50, 14e3, 0.004, 1.5, 1.0e6, 1.5, 0.0015, 35, 1.2e-3),
    ]


@dataclass
class Board:
    """Shared state, driven by the simulated instruments."""
    rails: list[Rail] = field(default_factory=default_rails)
    vin: float = 0.0            # bench supply output
    vin_set: float = 5.0
    temp_c: float = 25.0
    core_load_a: float = 4.0    # electronic load on 0V9_CORE
    seed: int = 1

    # ------------------------------------------------------------ parameter models
    def esr(self, r: Rail) -> float:
        # Polymer/ceramic output caps: ESR rises at cold, falls slightly when hot
        k = 1.0 + 0.010 * (25.0 - self.temp_c) if self.temp_c < 25 else 1.0 - 0.002 * (self.temp_c - 25)
        return r.esr25 * k

    def zeta(self, r: Rail) -> float:
        # Higher VIN -> faster loop -> less damping; cold -> less damping
        return max(0.15, r.zeta25 - 0.02 * (self.vin_set - 5.0) - 0.0012 * (25.0 - self.temp_c))

    def soft_start(self, r: Rail) -> float:
        return r.soft_start * (1.0 + 0.0012 * (self.temp_c - 25.0))

    def vout(self, r: Rail, load: float | None = None) -> float:
        """DC output in regulation (tempco, load line, margining)."""
        i = r.load if load is None else load
        return (r.vnom * (1 + r.margin_pct / 100.0) * (1 + r.tempco * 1e-6 * (self.temp_c - 25.0))
                - r.load_line * (i - r.load))

    def core_vmin(self) -> float:
        """Minimum core voltage at which the SoC boots (cold needs more)."""
        return 0.838 + 0.00045 * (25.0 - self.temp_c)

    def core_vmax(self) -> float:
        return 0.990

    def clock_freq(self) -> float:
        return CLK_FREQ * (1 + CLK_PPM_PER_C * 1e-6 * (self.temp_c - 25.0) ** 2 / 25.0)

    # ------------------------------------------------------------ waveform primitives
    def _ramp(self, r: Rail, t: np.ndarray, t_en: float) -> np.ndarray:
        """Soft-start ramp + second-order overshoot, normalised to the set point."""
        ss = self.soft_start(r)
        z = self.zeta(r)
        wn = 2 * math.pi * r.fn
        tau = np.clip((t - t_en) / ss, 0.0, None)
        lin = np.clip(tau, 0.0, 1.0)
        # Second-order response of the output filter to the end of the ramp
        te = np.clip(t - t_en - ss, 0.0, None)
        wd = wn * math.sqrt(1 - z * z)
        osc = np.exp(-z * wn * te) * (np.cos(wd * te) + z / math.sqrt(1 - z * z) * np.sin(wd * te))
        # Overshoot energy is proportional to dV/dt at the end of the ramp
        k = min(1.0, 0.7e-4 / ss)
        resp = lin + np.where(te > 0, k * (1 - osc) - k * (1 - np.exp(-wn * te)), 0.0)
        return resp

    def _ripple(self, r: Rail, t: np.ndarray, bw_limit: bool, rng: np.random.Generator) -> np.ndarray:
        """Triangle ripple + switching-edge ringing + noise (volts, zero mean)."""
        tri = 2 * np.abs(((t * r.fsw) % 1.0) - 0.5) - 0.5          # -0.5 .. 0.5
        amp = r.ripple_l * self.esr(r) * (0.7 + 0.3 * r.load / 4.0)  # V p-p
        v = amp * tri
        noise = rng.normal(0.0, amp * 0.06, t.shape)
        if not bw_limit:
            # 150 MHz ringing after every switching edge: what a probe without a
            # bandwidth limit and with a long ground lead picks up
            ph = (t * r.fsw) % 1.0
            dt_edge = ph / r.fsw
            ring = 0.9 * amp * np.exp(-dt_edge / 6e-9) * np.sin(2 * math.pi * 150e6 * dt_edge)
            v = v + ring + rng.normal(0.0, amp * 0.25, t.shape)
        return v + noise

    # ------------------------------------------------------------ scenarios
    def sequence_times(self, t_vin_on: float = 0.0) -> dict:
        """Enable and power-good times of every rail after VIN crosses UVLO."""
        t_en, times = t_vin_on, {}
        for r in self.rails:
            t_en = t_en + r.delay_after_prev
            # power-good when the linear part of the ramp reaches 90 %
            t_pg = t_en + PG_FRACTION * self.soft_start(r)
            times[r.name] = (t_en, t_pg)
            t_en = t_pg
        last_pg = max(pg for _, pg in times.values())
        times["RESET_N"] = last_pg + POR_DELAY
        times["PLL_LOCK"] = times["1V8_IO"][1] + PLL_LOCK_TIME
        return times

    def boots(self) -> bool:
        core = next(r for r in self.rails if r.name == "0V9_CORE")
        v = self.vout(core)
        return self.vin_set >= UVLO_RISE and self.core_vmin() <= v <= self.core_vmax()

    def signals(self, scenario: str, t: np.ndarray, bw_limit: dict[str, bool] | None = None,
                params: dict | None = None) -> dict[str, np.ndarray]:
        """All board signals for a scenario, sampled at times t (s; t=0 = event)."""
        bw_limit = bw_limit or {}
        params = params or {}
        rng = np.random.default_rng(self.seed + int(abs(self.temp_c) * 10) + int(self.vin_set * 100))
        out: dict[str, np.ndarray] = {}

        if scenario == "power_on":
            # VIN rises with the supply's own slew (2 V/ms); sequence starts at UVLO
            slew = 2.0e3
            vin = np.clip(t * slew, 0.0, self.vin_set)
            vin = np.where(t < 0, 0.0, vin)
            t_uvlo = UVLO_RISE / slew
            seq = self.sequence_times(t_uvlo)
            out["VIN"] = vin
            for r in self.rails:
                t_en, _ = seq[r.name]
                v = self.vout(r) * self._ramp(r, t, t_en)
                ripple = self._ripple(r, t, bw_limit.get(r.name, True), rng)
                out[r.name] = v + np.where(t > t_en + self.soft_start(r), ripple, 0.0)
            out["RESET_N"] = np.where(t >= seq["RESET_N"], 3.3, 0.0) if self.boots() else np.zeros_like(t)
            out["PLL_LOCK"] = np.where(t >= seq["PLL_LOCK"], 1.8, 0.0)
            f = self.clock_freq()
            clk_on = t >= seq["1V8_IO"][1] + 20e-6
            ph = (t * f) % 1.0
            out["REFCLK"] = np.where(clk_on, np.where(ph < 0.5, 1.8, 0.0), 0.0)
            self.vin = self.vin_set
            return out

        if scenario == "steady":
            out["VIN"] = np.full_like(t, self.vin_set)
            for r in self.rails:
                out[r.name] = self.vout(r) + self._ripple(r, t, bw_limit.get(r.name, True), rng)
            out["RESET_N"] = np.full_like(t, 3.3 if self.boots() else 0.0)
            out["PLL_LOCK"] = np.full_like(t, 1.8)
            ph = (t * self.clock_freq()) % 1.0
            out["REFCLK"] = np.where(ph < 0.5, 1.8, 0.0)
            return out

        if scenario == "load_step":
            # Core load steps from i0 to i1 at t=0
            i0, i1 = params.get("i0", 1.0), params.get("i1", 6.0)
            core = next(r for r in self.rails if r.name == "0V9_CORE")
            di = i1 - i0
            z = min(0.6, self.zeta(core) + 0.1)
            wr = 2 * math.pi * 12e3
            tp = np.clip(t, 0.0, None)
            # ESR step + capacitive droop that the loop recovers with damping z
            zpk = self.esr(core) * 1.4 + 0.0022
            dev = di * zpk * np.exp(-z * wr * tp) * np.cos(wr * math.sqrt(1 - z * z) * tp)
            v_before = self.vout(core, i0)
            v_after = self.vout(core, i1)
            v = np.where(t < 0, v_before, v_after - dev)
            out["0V9_CORE"] = v + self._ripple(core, t, True, rng)
            out["LOAD_I"] = np.where(t < 0, i0, i1)
            out["VIN"] = np.full_like(t, self.vin_set)
            return out

        if scenario == "brownout":
            # VIN dips to v_dip for 'dur' seconds at t=0, then recovers
            v_dip, dur = params.get("v_dip", 3.0), params.get("dur", 4e-3)
            vin = np.where((t >= 0) & (t < dur), v_dip, self.vin_set)
            out["VIN"] = vin
            # The 3V3 regulator drops out when VIN < 3V3 + headroom; others follow PG
            t_off = 0.0 if v_dip < UVLO_FALL else math.inf
            seq_on = self.sequence_times(dur + 0.1e-3)  # restart after VIN returns
            reset_assert = math.inf
            for idx, r in enumerate(self.rails):
                vdc = self.vout(r)
                if math.isinf(t_off):
                    out[r.name] = np.full_like(t, vdc)
                    continue
                # Shutdown is simultaneous; each output decays with its own tau
                decay = vdc * np.exp(-np.clip(t - t_off, 0, None) / r.discharge_tau)
                t_en = seq_on[r.name][0]
                ramp = vdc * self._ramp(r, t, t_en)
                v = np.where(t < t_off, vdc, np.where(t < t_en, decay, np.maximum(decay, ramp)))
                out[r.name] = v
                # The supervisor watches VIN (UVLO) as well as every rail, so it
                # asserts reset as soon as VIN falls - before the rails decay.
                t_cross = t_off + r.discharge_tau * math.log(1 / RESET_TH)
                reset_assert = min(reset_assert, t_off + RESET_ASSERT_DELAY, t_cross + RESET_ASSERT_DELAY)
            if math.isinf(t_off):
                out["RESET_N"] = np.full_like(t, 3.3)
            else:
                rel = seq_on["RESET_N"]
                out["RESET_N"] = np.where((t < reset_assert) | (t >= rel), 3.3, 0.0)
            return out

        raise ValueError(f"unknown scenario {scenario}")
