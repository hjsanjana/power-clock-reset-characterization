"""Characterisation procedures. Each returns measurement records + waveforms.

A record is one number with its limits:
    {"test", "item", "value", "unit", "lo", "hi", "status", "corner", "repeat"}
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pyvisa

from . import measure as m
from .instruments import (DAQ, BoardController, ElectronicLoad, Oscilloscope, PowerSupply,
                          ThermalChamber, Waveform)


@dataclass
class Corner:
    temp_c: float
    vin: float

    @property
    def label(self) -> str:
        return f"{self.temp_c:+.0f}C/{self.vin:.2f}V"


@dataclass
class Results:
    records: list[dict] = field(default_factory=list)
    waves: dict[str, dict] = field(default_factory=dict)   # plot name -> {signal: (t, v)}
    shmoo: dict = field(default_factory=dict)

    def add(self, corner: Corner | None, test: str, item: str, value: float, unit: str,
            lo: float | None = None, hi: float | None = None, repeat: int = 0) -> None:
        ok = not (isinstance(value, float) and math.isnan(value))
        if ok and lo is not None and value < lo:
            ok = False
        if ok and hi is not None and value > hi:
            ok = False
        self.records.append({"corner": corner.label if corner else "-",
                             "temp_c": corner.temp_c if corner else None,
                             "vin": corner.vin if corner else None,
                             "test": test, "item": item, "value": value, "unit": unit,
                             "lo": lo, "hi": hi, "status": "PASS" if ok else "FAIL",
                             "repeat": repeat})


class Bench:
    def __init__(self, cfg: dict, limits: dict, resources: dict[str, str]):
        self.cfg, self.lim = cfg, limits
        rm = pyvisa.ResourceManager("@py") if all(r.endswith("SOCKET") for r in resources.values()) \
            else pyvisa.ResourceManager()
        self.psu = PowerSupply(rm, resources["psu"])
        self.load = ElectronicLoad(rm, resources["load"])
        self.daq = DAQ(rm, resources["daq"])
        self.chamber = ThermalChamber(rm, resources["chamber"])
        self.ctl = BoardController(rm, resources["boardctl"])
        self.scope = Oscilloscope(rm, resources["scope"])
        self.ch = {name: c["channel"] for name, c in cfg["scope_channels"].items()}

    def instruments(self):
        return [self.psu, self.load, self.daq, self.chamber, self.ctl, self.scope]

    def close(self):
        for i in self.instruments():
            i.close()

    # ------------------------------------------------------------ helpers
    def setup_channels(self, names: list[str]) -> None:
        for name in names:
            c = self.cfg["scope_channels"][name]
            self.scope.channel(c["channel"], c["scale"], c["offset"], "DC", False, c["probe"])

    def capture(self, names: list[str], arm_then) -> dict[str, Waveform]:
        """Arm a single acquisition, apply the stimulus, fetch the named channels."""
        self.scope.single(20000)
        arm_then()
        self.scope.wait_triggered()
        out = {}
        for n in names:
            w = self.scope.fetch(self.ch[n], n)
            if w.clipped > 0.001:
                raise RuntimeError(f"{n}: {w.clipped:.1%} of samples clipped - fix the vertical scale")
            out[n] = w
        return out

    def power_cycle(self, vin: float) -> None:
        self.psu.output(False)
        self.psu.configure(vin, self.cfg["vin_current_limit_a"])


# ----------------------------------------------------------------------------- power-up
def power_up(b: Bench, c: Corner, res: Results, rep: int, keep_wave: bool = False) -> dict:
    rails = b.lim["sequence"]["order"]
    sig = rails + ["RESET_N", "PLL_LOCK", "VIN"]
    b.power_cycle(c.vin)
    b.setup_channels(sig)
    b.scope.timebase(1.5e-3, 0.0, "LEFT")            # 15 ms record from the VIN edge
    b.scope.trigger_edge(f"CHAN{b.ch['VIN']}", 1.0, "POS", "NORM")
    w = b.capture(sig, lambda: b.psu.output(True))

    start, pg = {}, {}
    for r in rails:
        lim = b.lim["rails"][r]
        t, v = w[r].t, w[r].v
        vs = m.smooth(v, 25)                         # average out switching ripple
        vf = m.final_value(vs)
        start[r] = m.crossing(t, vs, 0.10 * vf)
        pg[r] = m.crossing(t, vs, 0.90 * vf)
        rise = m.rise_time(t, vs, vf) * 1e3
        res.add(c, "power_up", f"{r} ramp 10-90%", rise, "ms", *lim["ramp_ms"], repeat=rep)
        res.add(c, "power_up", f"{r} overshoot", m.overshoot_pct(vs, vf), "%", None,
                lim["overshoot_pct"], repeat=rep)
        settle = m.settling_time(t, vs, vf, 2.0, pg[r]) * 1e3
        res.add(c, "power_up", f"{r} settling (+/-2%)", settle, "ms", None, lim["settle_ms"], repeat=rep)
        res.add(c, "power_up", f"{r} monotonic dip", m.max_dip_during_ramp(t, vs, vf) * 1e3, "mV",
                None, lim["monotonic_mv"], repeat=rep)

    # Sequencing: order and gaps
    order_ok = sorted(rails, key=lambda r: start[r]) == rails
    res.add(c, "sequence", "rail order", 1.0 if order_ok else 0.0, "bool", 1.0, None, repeat=rep)
    for a, bb in zip(rails, rails[1:]):
        gap = (start[bb] - pg[a]) * 1e3
        res.add(c, "sequence", f"{a} PG -> {bb} start", gap, "ms",
                b.lim["sequence"]["min_gap_ms"], None, repeat=rep)

    # Reset and PLL lock relative to the power-good of the last rail
    last_pg = max(pg.values())
    t_rst = m.crossing(w["RESET_N"].t, w["RESET_N"].v, 1.65)
    t_lock = m.crossing(w["PLL_LOCK"].t, w["PLL_LOCK"].v, 0.9)
    res.add(c, "reset", "RESET_N release after last PG", (t_rst - last_pg) * 1e3, "ms",
            *b.lim["reset"]["release_after_last_pg_ms"], repeat=rep)
    res.add(c, "reset", "RESET_N transitions during power-up",
            float(m.digital_transitions(w["RESET_N"].v, 1.65)), "count", 1.0, 1.0, repeat=rep)
    res.add(c, "clock", "PLL lock before reset release", (t_rst - t_lock) * 1e6, "us",
            b.lim["clock"]["stable_before_reset_us"], None, repeat=rep)
    if keep_wave:
        res.waves[f"power_up {c.label}"] = {n: (w[n].t, w[n].v) for n in sig}
    return {"start": start, "pg": pg, "reset": t_rst}


# ----------------------------------------------------------------------------- reset vs clock
def reset_clock(b: Bench, c: Corner, res: Results, keep_wave: bool = False) -> None:
    lim = b.lim["clock"]
    b.power_cycle(c.vin)
    b.setup_channels(["RESET_N", "REFCLK"])
    b.scope.timebase(0.4e-6, -1.6e-6, "CENT")       # 4 us around the reset edge, mostly before it
    b.scope.trigger_edge(f"CHAN{b.ch['RESET_N']}", 1.65, "POS", "NORM")
    w = b.capture(["RESET_N", "REFCLK"], lambda: b.psu.output(True))
    t, v = w["REFCLK"].t, w["REFCLK"].v
    pre = t < 0
    st = m.clock_stats(t[pre], v[pre], 0.9)
    ppm = (st["freq_hz"] / lim["freq_hz"] - 1) * 1e6
    res.add(c, "clock", "REFCLK frequency error", ppm, "ppm", -lim["ppm"], lim["ppm"])
    res.add(c, "clock", "REFCLK duty cycle", st["duty_pct"], "%", *lim["duty_pct"])
    res.add(c, "clock", "REFCLK cycles in window before reset", float(st["cycles"]), "count",
            lim["min_cycles_before_reset"], None)
    res.add(c, "clock", "REFCLK period jitter (rms)", st["jitter_rms_ps"], "ps", None, None)
    if keep_wave:
        res.waves[f"reset_clock {c.label}"] = {n: (w[n].t, w[n].v) for n in w}


# ----------------------------------------------------------------------------- ripple
def ripple(b: Bench, c: Corner, res: Results, compare_bw: bool = False) -> None:
    rc = b.cfg["ripple"]
    for rail in b.lim["sequence"]["order"]:
        n = b.ch[rail]
        records = {}
        for bwl in ([True, False] if compare_bw else [True]):
            b.scope.channel(n, rc["scale"], 0.0, rc["coupling"], bwl and rc["bw_limit"],
                            b.cfg["scope_channels"][rail]["probe"])
            b.scope.timebase(rc["timebase"], 0.0, "CENT")
            b.scope.trigger_edge(f"CHAN{n}", 0.0, "POS", "AUTO")
            w = b.capture([rail], lambda: None)[rail]
            records[bwl] = w
        w = records[True]
        res.add(c, "ripple", f"{rail} ripple p-p (20 MHz BWL)", m.ripple_pp(w.v) * 1e3, "mV",
                None, b.lim["rails"][rail]["ripple_mvpp"])
        res.add(c, "ripple", f"{rail} ripple rms", m.ripple_rms(w.v) * 1e3, "mV", None, None)
        if compare_bw:
            res.add(c, "ripple", f"{rail} ripple p-p, full bandwidth (method check)",
                    m.ripple_pp(records[False].v) * 1e3, "mV", None, None)
            if rail == "0V9_CORE":
                res.waves[f"ripple {rail} {c.label}"] = {
                    "20 MHz BW limit": (w.t, w.v), "full bandwidth": (records[False].t, records[False].v)}
    b.setup_channels(b.lim["sequence"]["order"])


# ----------------------------------------------------------------------------- load step
def load_transient(b: Bench, c: Corner, res: Results, rep: int, keep_wave: bool = False) -> None:
    lt, lim = b.cfg["load_transient"], b.lim["load_step"]
    rail = lt["rail"]
    n = b.ch[rail]
    b.load.constant_current(lim["i0_a"])
    b.load.enable(True)
    b.scope.channel(n, lt["scale"], 0.0, "AC", True, b.cfg["scope_channels"][rail]["probe"])
    b.scope.timebase(lt["timebase"], 3 * lt["timebase"], "CENT")   # -2 .. +8 divisions
    b.scope.trigger_edge("EXT", 0.5 * (lim["i0_a"] + lim["i1_a"]), "POS", "NORM")
    w = b.capture([rail], lambda: b.load.step(lim["i1_a"]))[rail]
    r = m.load_step(w.t, w.v, 0.0, band_v=0.01 * b.lim["rails"][rail]["nominal"])
    res.add(c, "load_step", f"{rail} droop {lim['i0_a']:g}->{lim['i1_a']:g} A", r["droop_v"] * 1e3, "mV",
            None, lim["droop_mv"], repeat=rep)
    res.add(c, "load_step", f"{rail} recovery to +/-1%", r["recovery_s"] * 1e6, "us",
            None, lim["recovery_us"], repeat=rep)
    res.add(c, "load_step", f"{rail} static load-line shift", r["static_shift_v"] * 1e3, "mV",
            None, None, repeat=rep)
    b.load.constant_current(lim["i0_a"])
    b.load.enable(False)
    if keep_wave:
        res.waves[f"load_step {c.label}"] = {rail: (w.t, w.v)}
    b.setup_channels([rail])


# ----------------------------------------------------------------------------- DC regulation
def regulation(b: Bench, c: Corner, res: Results) -> None:
    chans = b.cfg["daq_channels"]
    names = list(chans)
    reads = np.array([b.daq.scan([chans[n] for n in names]) for _ in range(5)])
    for i, n in enumerate(names):
        if n == "VIN":
            res.add(c, "regulation", "VIN at the board", float(reads[:, i].mean()), "V", None, None)
            continue
        lim = b.lim["rails"][n]
        err = (reads[:, i].mean() / lim["nominal"] - 1) * 100
        res.add(c, "regulation", f"{n} DC error", float(err), "%", -lim["regulation_pct"], lim["regulation_pct"])


# ----------------------------------------------------------------------------- brown-out
def brownout(b: Bench, c: Corner, res: Results, keep_wave: bool = False,
             v_dip: float = 3.0, dur: float = 4e-3) -> None:
    lim = b.lim["reset"]
    rails = b.lim["sequence"]["order"]
    sig = rails + ["RESET_N", "VIN"]
    b.power_cycle(c.vin)
    b.psu.output(True)
    b.setup_channels(sig)
    b.scope.timebase(2.2e-3, -1.0e-3, "LEFT")         # 1 ms of pre-trigger history
    b.scope.trigger_edge(f"CHAN{b.ch['VIN']}", 4.0, "NEG", "NORM")
    w = b.capture(sig, lambda: b.psu.dip(v_dip, dur, c.vin))
    t_vin = m.crossing(w["VIN"].t, w["VIN"].v, 3.9, rising=False)
    t_rst = m.crossing(w["RESET_N"].t, w["RESET_N"].v, 1.65, rising=False)
    res.add(c, "brownout", "RESET_N assert after VIN < UVLO", (t_rst - t_vin) * 1e6, "us",
            None, lim["brownout_assert_us"])
    first_out = math.inf
    for r in rails:
        vn = b.lim["rails"][r]["nominal"]
        tr = m.crossing(w[r].t, m.smooth(w[r].v, 5), vn * lim["assert_before_rail_pct"] / 100, rising=False)
        first_out = min(first_out, tr)
    res.add(c, "brownout", f"RESET_N low before any rail < {lim['assert_before_rail_pct']}%",
            (first_out - t_rst) * 1e6, "us", 0.0, None)
    res.add(c, "brownout", "RESET_N transitions (assert + re-release)",
            float(m.digital_transitions(w["RESET_N"].v, 1.65)), "count", 2.0, 2.0)
    if keep_wave:
        res.waves[f"brownout {c.label}"] = {n: (w[n].t, w[n].v) for n in sig}


# ----------------------------------------------------------------------------- margining shmoo
def margin_shmoo(b: Bench, res: Results, temps: list[float], margins: list[float],
                 rail: str, vin: float) -> None:
    grid = {}
    for tc in temps:
        b.chamber.soak(tc)
        for p in margins:
            b.ctl.margin(rail, p)
            b.power_cycle(vin)
            b.psu.output(True)
            status = b.ctl.boot_status()
            volts = b.daq.scan([b.cfg["daq_channels"][rail]])[0]
            grid[(tc, p)] = {"status": status, "volts": volts}
        b.ctl.margin(rail, 0.0)
    res.shmoo = {"rail": rail, "temps": temps, "margins": margins, "grid": grid}
    # Walk outwards from 0 % in each direction; the last passing step before
    # the first failure is the operating margin at that temperature.
    for tc in temps:
        def walk(steps):
            last = math.nan
            for p_ in steps:
                if grid[(tc, p_)]["status"] != "PASS":
                    break
                last = p_
            return last
        lo_pass = walk(sorted([x for x in margins if x <= 0], reverse=True))
        hi_pass = walk(sorted([x for x in margins if x >= 0]))
        corner = Corner(tc, vin)
        res.add(corner, "margin", f"{rail} lowest passing margin", lo_pass, "%", None, -5.0)
        res.add(corner, "margin", f"{rail} highest passing margin", hi_pass, "%", 5.0, None)
