"""Simulated LAN instruments (SCPI over raw TCP sockets) - SIMULATION ONLY.

Each instrument listens on its own localhost port, exactly like a real
instrument's port-5025 "raw socket" SCPI interface, so the automation reaches
them with ordinary PyVISA resource strings:

    TCPIP0::127.0.0.1::<port>::SOCKET

Command sets follow common bench instruments closely enough that the drivers
in pcrbench.instruments use real-world syntax (Keysight-style power supply,
InfiniiVision-style oscilloscope, DAQ970A-style DMM/mux, EL30000-style load).
Instruments share one Board model: the supply powers it, the chamber heats or
cools it, the load draws from it and the scope samples its signals.
"""
from __future__ import annotations

import math
import re
import socketserver
import threading
from dataclasses import dataclass, field

import numpy as np

from .board import Board, UVLO_RISE

NO_ERROR = '+0,"No error"'


class SCPIError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(f'{code},"{msg}"')


@dataclass
class SimInstrument:
    board: Board
    idn: str = "SIM,Instrument,0,1.0"
    errors: list[str] = field(default_factory=list)

    def handle(self, cmd: str):
        """Return None (command), str (query reply) or bytes (binary block)."""
        head, _, arg = cmd.strip().partition(" ")
        h = head.upper()
        if h == "*IDN?":
            return self.idn
        if h in ("*RST", "*CLS"):
            if h == "*RST":
                self.reset()
            self.errors.clear()
            return None
        if h == "*OPC?":
            return "1"
        if h in ("SYST:ERR?", ":SYST:ERR?", "SYSTEM:ERROR?"):
            return self.errors.pop(0) if self.errors else NO_ERROR
        try:
            return self.dispatch(h.lstrip(":"), arg.strip())
        except SCPIError as e:
            self.errors.append(str(e))
            return None

    def reset(self) -> None:
        pass

    def dispatch(self, h: str, arg: str):
        raise SCPIError(-113, "Undefined header")


def _f(arg: str) -> float:
    try:
        return float(arg)
    except ValueError:
        raise SCPIError(-104, "Data type error") from None


def _onoff(arg: str) -> bool:
    a = arg.upper()
    if a in ("1", "ON"):
        return True
    if a in ("0", "OFF"):
        return False
    raise SCPIError(-104, "Data type error")


# ----------------------------------------------------------------------------- events
class EventBus:
    """Delivers board events (power-on, load step, brown-out) to armed scopes."""

    def __init__(self):
        self.listeners = []

    def fire(self, scenario: str, params: dict | None = None) -> None:
        for fn in self.listeners:
            fn(scenario, params or {})


# ----------------------------------------------------------------------------- power supply
@dataclass
class SimPSU(SimInstrument):
    bus: EventBus = None
    idn: str = "SIM-KEYSIGHT,E36312A,SIM0001,2.1.0"
    volt: float = 5.0
    curr: float = 3.0
    output: bool = False
    list_volt: list = field(default_factory=list)
    list_dwell: list = field(default_factory=list)
    trig_source: str = "IMM"
    initiated: bool = False

    def reset(self):
        self.volt, self.curr, self.output = 5.0, 3.0, False
        self.board.vin = 0.0

    def dispatch(self, h, arg):
        if h in ("INST:NSEL", "INSTRUMENT:NSELECT"):
            if int(_f(arg)) != 1:
                raise SCPIError(-222, "Data out of range")
            return None
        if h in ("VOLT", "SOUR:VOLT"):
            v = _f(arg)
            if not 0 <= v <= 6.0:
                raise SCPIError(-222, "Data out of range")
            self.volt = v
            self.board.vin_set = v
            if self.output:
                self.board.vin = v
            return None
        if h in ("VOLT?", "SOUR:VOLT?"):
            return f"{self.volt:.4f}"
        if h in ("CURR", "SOUR:CURR"):
            self.curr = _f(arg)
            return None
        if h in ("OUTP", "OUTPUT"):
            on = _onoff(arg)
            if on and not self.output:
                self.output = True
                self.board.vin_set = self.volt
                self.board.vin = self.volt
                self.bus.fire("power_on")
            elif not on:
                self.output = False
                self.board.vin = 0.0
            return None
        if h in ("OUTP?", "OUTPUT?"):
            return "1" if self.output else "0"
        if h == "MEAS:VOLT?":
            return f"{(self.volt if self.output else 0.0):.5f}"
        if h == "MEAS:CURR?":
            if not self.output or self.volt < UVLO_RISE:
                return "0.00000"
            p_out = sum(self.board.vout(r) * (self.board.core_load_a if r.name == "0V9_CORE" else r.load)
                        for r in self.board.rails)
            return f"{p_out / (0.86 * self.volt):.5f}"
        if h == "LIST:VOLT":
            self.list_volt = [_f(x) for x in arg.split(",")]
            return None
        if h == "LIST:DWEL":
            self.list_dwell = [_f(x) for x in arg.split(",")]
            return None
        if h == "TRIG:SOUR":
            self.trig_source = arg.upper()
            return None
        if h in ("INIT", "INIT:TRAN"):
            self.initiated = True
            return None
        if h == "*TRG":
            if not (self.initiated and self.output and self.list_volt):
                raise SCPIError(-211, "Trigger ignored")
            self.initiated = False
            # A two-step list (dip, recover) is the brown-out stimulus
            self.bus.fire("brownout", {"v_dip": self.list_volt[0], "dur": self.list_dwell[0]})
            return None
        raise SCPIError(-113, "Undefined header")


# ----------------------------------------------------------------------------- electronic load
@dataclass
class SimLoad(SimInstrument):
    bus: EventBus = None
    idn: str = "SIM-KEYSIGHT,EL34143A,SIM0002,1.0.4"
    curr: float = 1.0
    curr_trig: float = 1.0
    enabled: bool = False

    def dispatch(self, h, arg):
        if h in ("FUNC", "FUNCTION"):
            if arg.upper() not in ("CURR", "CURRENT"):
                raise SCPIError(-224, "Illegal parameter value")
            return None
        if h in ("CURR", "SOUR:CURR"):
            self.curr = _f(arg)
            self.board.core_load_a = self.curr if self.enabled else 0.0
            return None
        if h == "CURR:TRIG":
            self.curr_trig = _f(arg)
            return None
        if h in ("INP", "INPUT"):
            self.enabled = _onoff(arg)
            self.board.core_load_a = self.curr if self.enabled else 0.0
            return None
        if h in ("TRIG:SOUR", "INIT"):
            return None
        if h == "*TRG":
            if not self.enabled:
                raise SCPIError(-211, "Trigger ignored")
            self.bus.fire("load_step", {"i0": self.curr, "i1": self.curr_trig})
            self.curr = self.curr_trig
            self.board.core_load_a = self.curr
            return None
        if h == "MEAS:CURR?":
            return f"{self.board.core_load_a:.4f}"
        raise SCPIError(-113, "Undefined header")


# ----------------------------------------------------------------------------- DMM + multiplexer
@dataclass
class SimDAQ(SimInstrument):
    idn: str = "SIM-KEYSIGHT,DAQ970A,SIM0003,A.03.02"
    channels: dict = field(default_factory=lambda: {101: "3V3_AUX", 102: "1V8_IO", 103: "0V9_CORE",
                                                     104: "1V2_DDR", 105: "VIN"})
    scan: list = field(default_factory=list)
    nplc: float = 1.0
    rng: np.random.Generator = field(default_factory=lambda: np.random.default_rng(7))

    @staticmethod
    def parse_list(arg: str) -> list[int]:
        m = re.search(r"\(@([0-9:,]+)\)", arg)
        if not m:
            raise SCPIError(-104, "Data type error")
        out = []
        for part in m.group(1).split(","):
            if ":" in part:
                a, b = part.split(":")
                out.extend(range(int(a), int(b) + 1))
            else:
                out.append(int(part))
        return out

    def value(self, ch: int) -> float:
        b = self.board
        if ch not in self.channels:
            raise SCPIError(-221, "Settings conflict")
        name = self.channels[ch]
        if b.vin <= 0 or b.vin_set < UVLO_RISE:
            v = 0.0
        elif name == "VIN":
            v = b.vin_set
        else:
            r = next(x for x in b.rails if x.name == name)
            v = b.vout(r, b.core_load_a if name == "0V9_CORE" else None)
        return v + self.rng.normal(0, 40e-6 / math.sqrt(self.nplc))

    def dispatch(self, h, arg):
        if h in ("CONF:VOLT:DC", "CONFIGURE:VOLTAGE:DC"):
            self.scan = self.parse_list(arg)
            return None
        if h in ("ROUT:SCAN", "ROUTE:SCAN"):
            self.scan = self.parse_list(arg)
            return None
        if h in ("SENS:VOLT:DC:NPLC", "VOLT:DC:NPLC"):
            self.nplc = _f(arg.split(",")[0])
            return None
        if h == "READ?":
            if not self.scan:
                raise SCPIError(-221, "Settings conflict")
            return ",".join(f"{self.value(c):+.9E}" for c in self.scan)
        raise SCPIError(-113, "Undefined header")


# ----------------------------------------------------------------------------- chamber
@dataclass
class SimChamber(SimInstrument):
    idn: str = "SIM-THERMAL,TS-760,SIM0004,4.2"
    setpoint: float = 25.0
    temp: float = 25.0
    stable_count: int = 0

    def dispatch(self, h, arg):
        if h == "TEMP:SETP":
            t = _f(arg)
            if not -75 <= t <= 150:
                raise SCPIError(-222, "Data out of range")
            self.setpoint = t
            self.stable_count = 0
            return None
        if h == "TEMP:SETP?":
            return f"{self.setpoint:.1f}"
        if h == "TEMP:MEAS?":
            # first-order approach to the setpoint per poll (simulated time)
            self.temp += 0.45 * (self.setpoint - self.temp)
            self.board.temp_c = self.temp
            return f"{self.temp:.2f}"
        if h == "TEMP:STAT?":
            near = abs(self.temp - self.setpoint) < 0.5
            self.stable_count = self.stable_count + 1 if near else 0
            if near:
                self.board.temp_c = self.setpoint
            return "STABLE" if self.stable_count >= 3 else "SOAKING"
        raise SCPIError(-113, "Undefined header")


# ----------------------------------------------------------------------------- board controller
@dataclass
class SimBoardCtl(SimInstrument):
    idn: str = "SIM-DUT,BMC-UART-BRIDGE,SIM0005,0.9"

    def dispatch(self, h, arg):
        if h == "MARG:RAIL":
            name, pct = [x.strip() for x in arg.split(",")]
            rail = next((r for r in self.board.rails if r.name == name.upper()), None)
            if rail is None:
                raise SCPIError(-224, "Illegal parameter value")
            p = _f(pct)
            if abs(p) > 15:
                raise SCPIError(-222, "Data out of range")
            rail.margin_pct = p
            return None
        if h == "MARG:RAIL?":
            rail = next((r for r in self.board.rails if r.name == arg.upper()), None)
            if rail is None:
                raise SCPIError(-224, "Illegal parameter value")
            return f"{rail.margin_pct:+.2f}"
        if h == "BOOT:STAT?":
            if self.board.vin <= 0:
                return "NO_POWER"
            return "PASS" if self.board.boots() else "FAIL"
        raise SCPIError(-113, "Undefined header")


# ----------------------------------------------------------------------------- oscilloscope
@dataclass
class ScopeChannel:
    signal: str
    scale: float = 1.0        # V/div
    offset: float = 0.0       # V at screen center
    coupling: str = "DC"
    bwl: bool = False
    probe: float = 10.0
    display: bool = True


@dataclass
class SimScope(SimInstrument):
    bus: EventBus = None
    idn: str = "SIM-KEYSIGHT,MSOX6008A,SIM0006,07.50"
    wiring: dict = field(default_factory=dict)  # channel number -> board signal
    chans: dict = field(default_factory=dict)
    tscale: float = 1e-3
    tpos: float = 0.0
    tref: str = "CENT"
    trig_src: int | str = 1     # channel number or "EXT" (external input, wired to the load's trigger out)
    ext_signal: str = "LOAD_I"
    trig_level: float = 1.0
    trig_slope: str = "POS"
    sweep: str = "NORM"
    armed: bool = False
    triggered: bool = False
    capture: dict = field(default_factory=dict)
    wav_src: int = 1
    wav_fmt: str = "WORD"
    points: int = 10000

    def __post_init__(self):
        if not self.wiring:
            self.wiring = {1: "3V3_AUX", 2: "1V8_IO", 3: "0V9_CORE", 4: "1V2_DDR",
                           5: "RESET_N", 6: "PLL_LOCK", 7: "VIN", 8: "REFCLK"}
        self.chans = {n: ScopeChannel(s) for n, s in self.wiring.items()}
        self.bus.listeners.append(self.on_event)

    # --------------------------------------------------------- acquisition
    def window(self) -> tuple[float, float]:
        span = 10 * self.tscale
        left = {"LEFT": 0.0, "CENT": 0.5, "RIGH": 1.0}[self.tref] * span
        t0 = -left + self.tpos
        return t0, t0 + span

    def on_event(self, scenario: str, params: dict) -> None:
        if not self.armed or self.sweep != "NORM":
            return
        self._acquire(scenario, params)

    def _trigger_time(self, scenario: str, params: dict) -> float | None:
        sig = self.ext_signal if self.trig_src == "EXT" else self.chans[self.trig_src].signal
        coarse = np.linspace(-2e-3, 60e-3, 400_001)
        v = self.board.signals(scenario, coarse, params=params).get(sig)
        if v is None:
            return None
        above = v > self.trig_level
        edges = np.flatnonzero(np.diff(above.astype(np.int8)) == (1 if self.trig_slope == "POS" else -1))
        edges = edges[coarse[edges + 1] >= 0.0]      # crossing completes at/after the event
        if not len(edges):
            return None
        lo, hi = coarse[edges[0]], coarse[edges[0] + 1]
        for _ in range(40):                     # refine the crossing
            mid = 0.5 * (lo + hi)
            vm = self.board.signals(scenario, np.array([mid]), params=params)[sig][0]
            if (vm > self.trig_level) == (self.trig_slope == "POS"):
                hi = mid
            else:
                lo = mid
        return hi

    def _acquire(self, scenario: str, params: dict) -> None:
        t_trig = 0.0 if scenario == "steady" else self._trigger_time(scenario, params)
        if t_trig is None:
            return                               # trigger condition never met
        t0, t1 = self.window()
        t = np.linspace(t0, t1, self.points, endpoint=False)
        bwl = {c.signal: c.bwl for c in self.chans.values()}
        sigs = self.board.signals(scenario, t + t_trig, bw_limit=bwl, params=params)
        self.capture = {"t0": t0, "dt": (t1 - t0) / self.points, "data": {}}
        for n, ch in self.chans.items():
            v = sigs.get(ch.signal, np.zeros_like(t))
            if ch.coupling == "AC":
                v = v - np.mean(v)
            self.capture["data"][n] = v
        self.armed, self.triggered = False, True

    # --------------------------------------------------------- SCPI
    def _ch(self, h: str) -> tuple[int, str]:
        m = re.match(r"CHAN(?:NEL)?(\d+):(.+)", h)
        if not m or int(m.group(1)) not in self.chans:
            raise SCPIError(-113, "Undefined header")
        return int(m.group(1)), m.group(2)

    def dispatch(self, h, arg):
        if h.startswith("CHAN"):
            n, what = self._ch(h)
            c = self.chans[n]
            if what in ("SCAL", "SCALE"):
                c.scale = _f(arg)
            elif what in ("OFFS", "OFFSET"):
                c.offset = _f(arg)
            elif what in ("COUP", "COUPLING"):
                c.coupling = arg.upper()
            elif what in ("BWL", "BWLIMIT"):
                c.bwl = _onoff(arg)
            elif what in ("PROB", "PROBE"):
                c.probe = _f(arg)
            elif what in ("DISP", "DISPLAY"):
                c.display = _onoff(arg)
            elif what in ("SCAL?",):
                return f"{c.scale:.6E}"
            else:
                raise SCPIError(-113, "Undefined header")
            return None
        if h in ("TIM:SCAL", "TIMEBASE:SCALE"):
            self.tscale = _f(arg)
            return None
        if h in ("TIM:POS", "TIMEBASE:POSITION"):
            self.tpos = _f(arg)
            return None
        if h in ("TIM:REF", "TIMEBASE:REFERENCE"):
            self.tref = arg.upper()[:4]
            return None
        if h in ("TRIG:EDGE:SOUR", "TRIGGER:EDGE:SOURCE"):
            if arg.upper().startswith("EXT"):
                self.trig_src = "EXT"
                return None
            m = re.match(r"CHAN(?:NEL)?(\d+)", arg.upper())
            if not m or int(m.group(1)) not in self.chans:
                raise SCPIError(-224, "Illegal parameter value")
            self.trig_src = int(m.group(1))
            return None
        if h in ("TRIG:EDGE:LEV", "TRIGGER:EDGE:LEVEL"):
            self.trig_level = _f(arg)
            return None
        if h in ("TRIG:EDGE:SLOP", "TRIGGER:EDGE:SLOPE"):
            self.trig_slope = arg.upper()[:3]
            return None
        if h in ("TRIG:SWE", "TRIGGER:SWEEP"):
            self.sweep = arg.upper()[:4]
            return None
        if h in ("SING", "SINGLE"):
            self.armed, self.triggered = True, False
            if self.sweep == "AUTO":
                self._acquire("steady", {})
            return None
        if h == "AER?":
            return "1" if (self.armed or self.triggered) else "0"
        if h == "TER?":
            return "1" if self.triggered else "0"
        if h in ("STOP", "RUN"):
            return None
        if h in ("WAV:SOUR", "WAVEFORM:SOURCE"):
            m = re.match(r"CHAN(?:NEL)?(\d+)", arg.upper())
            if not m:
                raise SCPIError(-224, "Illegal parameter value")
            self.wav_src = int(m.group(1))
            return None
        if h in ("WAV:FORM", "WAVEFORM:FORMAT"):
            self.wav_fmt = arg.upper()
            return None
        if h in ("WAV:POIN", "WAVEFORM:POINTS"):
            self.points = int(_f(arg))
            return None
        if h in ("WAV:BYT", "WAVEFORM:BYTEORDER", "WAV:UNS", "WAVEFORM:UNSIGNED"):
            return None
        if h in ("WAV:PRE?", "WAVEFORM:PREAMBLE?"):
            return ",".join(str(x) for x in self._preamble())
        if h in ("WAV:DATA?", "WAVEFORM:DATA?"):
            return self._block()
        raise SCPIError(-113, "Undefined header")

    def _preamble(self):
        if not self.capture:
            raise SCPIError(-230, "Data corrupt or stale")
        c = self.chans[self.wav_src]
        word = self.wav_fmt == "WORD"
        full = 65536 if word else 256
        yinc = 8 * c.scale / full
        fmt_code = 1 if word else 0
        n = len(self.capture["data"][self.wav_src])
        return [fmt_code, 0, n, 1, self.capture["dt"], self.capture["t0"], 0, yinc, c.offset, full // 2]

    def _block(self) -> bytes:
        pre = self._preamble()
        word = pre[0] == 1
        yinc, yorg, yref = pre[7], pre[8], pre[9]
        v = self.capture["data"][self.wav_src]
        # 10-bit ADC quantisation, then mapped onto the transfer format
        c = self.chans[self.wav_src]
        lsb10 = 8 * c.scale / 1024
        vq = np.round((v - c.offset) / lsb10) * lsb10 + c.offset
        codes = np.round((vq - yorg) / yinc + yref)
        top = (65535 if word else 255)
        codes = np.clip(codes, 0, top)                     # off-screen data clips
        raw = codes.astype("<u2" if word else "u1").tobytes()
        n = str(len(raw))
        return f"#{len(n)}{n}".encode() + raw


# ----------------------------------------------------------------------------- server plumbing
class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        inst: SimInstrument = self.server.instrument
        lock: threading.Lock = self.server.lock
        while True:
            line = self.rfile.readline()
            if not line:
                return
            for cmd in line.decode(errors="replace").strip().split(";"):
                if not cmd.strip():
                    continue
                with lock:
                    reply = inst.handle(cmd)
                if reply is None:
                    continue
                if isinstance(reply, bytes):
                    self.wfile.write(reply + b"\n")
                else:
                    self.wfile.write(reply.encode() + b"\n")
                self.wfile.flush()


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class SimBench:
    """All simulated instruments around one Board, each on its own TCP port."""

    def __init__(self, board: Board | None = None, host: str = "127.0.0.1", base_port: int = 0,
                 wiring: dict[int, str] | None = None):
        self.board = board or Board()
        self.bus = EventBus()
        self.lock = threading.Lock()
        self.instruments = {
            "psu": SimPSU(self.board, bus=self.bus),
            "load": SimLoad(self.board, bus=self.bus),
            "daq": SimDAQ(self.board),
            "chamber": SimChamber(self.board),
            "boardctl": SimBoardCtl(self.board),
            "scope": SimScope(self.board, bus=self.bus, wiring=dict(wiring or {})),
        }
        self.servers, self.ports = {}, {}
        for i, (name, inst) in enumerate(self.instruments.items()):
            port = base_port + i if base_port else 0
            srv = _Server((host, port), _Handler)
            srv.instrument, srv.lock = inst, self.lock
            self.servers[name] = srv
            self.ports[name] = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.host = host

    def resources(self) -> dict[str, str]:
        return {n: f"TCPIP0::{self.host}::{p}::SOCKET" for n, p in self.ports.items()}

    def close(self) -> None:
        for s in self.servers.values():
            s.shutdown()
            s.server_close()
