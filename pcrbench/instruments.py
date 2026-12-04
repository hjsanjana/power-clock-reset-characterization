"""Instrument drivers: SCPI over PyVISA.

The same classes drive real instruments (USB/LAN/GPIB resource strings) and
the simulated bench (TCPIP SOCKET resources from pcrbench.sim). Every
configuration sequence ends with an error-queue check, so a typo or an
out-of-range setting fails loudly instead of producing a silently wrong
measurement.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import numpy as np
import pyvisa

log = logging.getLogger("pcrbench.scpi")


class InstrumentError(RuntimeError):
    pass


class Instrument:
    def __init__(self, rm: pyvisa.ResourceManager, resource: str, timeout_ms: int = 20000):
        self.resource = resource
        self.res = rm.open_resource(resource)
        self.res.timeout = timeout_ms
        if resource.upper().endswith("SOCKET"):
            self.res.read_termination = "\n"
            self.res.write_termination = "\n"
        self.idn = self.query("*IDN?")
        self.write("*CLS")
        log.info("connected %s: %s", resource, self.idn)

    def write(self, cmd: str) -> None:
        log.debug("> %s", cmd)
        self.res.write(cmd)

    def query(self, cmd: str) -> str:
        r = self.res.query(cmd).strip()
        log.debug("> %s  < %s", cmd, r[:80])
        return r

    def check_errors(self, context: str = "") -> None:
        errs = []
        for _ in range(32):
            e = self.query("SYST:ERR?")
            if e.startswith(("+0", "0,")):
                break
            errs.append(e)
        if errs:
            raise InstrumentError(f"{self.idn.split(',')[1]} {context}: {'; '.join(errs)}")

    def opc(self) -> None:
        self.query("*OPC?")

    def close(self) -> None:
        self.res.close()


class PowerSupply(Instrument):
    def configure(self, volts: float, amps: float, channel: int = 1) -> None:
        self.write(f"INST:NSEL {channel}")
        self.write(f"VOLT {volts:.4f}")
        self.write(f"CURR {amps:.4f}")
        self.check_errors("configure")

    def output(self, on: bool) -> None:
        self.write(f"OUTP {'ON' if on else 'OFF'}")
        self.opc()

    def set_voltage(self, volts: float) -> None:
        self.write(f"VOLT {volts:.4f}")
        self.check_errors("set_voltage")

    def measure(self) -> tuple[float, float]:
        return float(self.query("MEAS:VOLT?")), float(self.query("MEAS:CURR?"))

    def dip(self, v_dip: float, duration_s: float, v_restore: float) -> None:
        """Brown-out stimulus with the supply's list mode, bus-triggered."""
        self.write(f"LIST:VOLT {v_dip:.3f},{v_restore:.3f}")
        self.write(f"LIST:DWEL {duration_s:.6f},0.1")
        self.write("TRIG:SOUR BUS")
        self.write("INIT")
        self.check_errors("list setup")
        self.write("*TRG")
        self.check_errors("list trigger")


class ElectronicLoad(Instrument):
    def constant_current(self, amps: float) -> None:
        self.write("FUNC CURR")
        self.write(f"CURR {amps:.4f}")
        self.check_errors("cc")

    def enable(self, on: bool) -> None:
        self.write(f"INP {'ON' if on else 'OFF'}")

    def step(self, to_amps: float) -> None:
        self.write(f"CURR:TRIG {to_amps:.4f}")
        self.write("TRIG:SOUR BUS")
        self.write("*TRG")
        self.check_errors("step")


class DAQ(Instrument):
    """DMM with a relay multiplexer: precise DC levels of every rail."""

    def scan(self, channels: list[int], nplc: float = 10.0) -> list[float]:
        ch = ",".join(str(c) for c in channels)
        self.write(f"CONF:VOLT:DC AUTO,DEF,(@{ch})")
        self.write(f"SENS:VOLT:DC:NPLC {nplc},(@{ch})")
        self.write(f"ROUT:SCAN (@{ch})")
        self.check_errors("scan setup")
        return [float(x) for x in self.query("READ?").split(",")]


class ThermalChamber(Instrument):
    def soak(self, celsius: float, timeout_polls: int = 200, poll_s: float = 0.0) -> float:
        """Set the temperature and wait until the controller reports stable."""
        self.write(f"TEMP:SETP {celsius:.1f}")
        self.check_errors("setpoint")
        for _ in range(timeout_polls):
            t = float(self.query("TEMP:MEAS?"))
            if self.query("TEMP:STAT?") == "STABLE":
                return t
            time.sleep(poll_s)
        raise InstrumentError(f"chamber did not stabilise at {celsius} C")


class BoardController(Instrument):
    def margin(self, rail: str, percent: float) -> None:
        self.write(f"MARG:RAIL {rail},{percent:+.2f}")
        self.check_errors("margin")

    def boot_status(self) -> str:
        return self.query("BOOT:STAT?")


@dataclass
class Waveform:
    t: np.ndarray
    v: np.ndarray
    clipped: float          # fraction of samples at the ADC rails
    channel: int
    name: str

    @property
    def dt(self) -> float:
        return float(self.t[1] - self.t[0])


class Oscilloscope(Instrument):
    def channel(self, n: int, scale: float, offset: float = 0.0, coupling: str = "DC",
                bw_limit: bool = False, probe: float = 10.0) -> None:
        self.write(f":CHAN{n}:DISP ON")
        self.write(f":CHAN{n}:PROB {probe:g}")
        self.write(f":CHAN{n}:SCAL {scale:.6g}")
        self.write(f":CHAN{n}:OFFS {offset:.6g}")
        self.write(f":CHAN{n}:COUP {coupling}")
        self.write(f":CHAN{n}:BWL {'ON' if bw_limit else 'OFF'}")

    def timebase(self, scale: float, position: float = 0.0, reference: str = "CENT") -> None:
        self.write(f":TIM:SCAL {scale:.6g}")
        self.write(f":TIM:REF {reference}")
        self.write(f":TIM:POS {position:.6g}")

    def trigger_edge(self, source: str, level: float, slope: str = "POS", sweep: str = "NORM") -> None:
        self.write(f":TRIG:EDGE:SOUR {source}")
        self.write(f":TRIG:EDGE:LEV {level:.6g}")
        self.write(f":TRIG:EDGE:SLOP {slope}")
        self.write(f":TRIG:SWE {sweep}")

    def single(self, points: int = 10000, timeout_s: float = 5.0) -> None:
        """Arm a single acquisition and return only once the scope is armed.

        :SING is not acknowledged, so a stimulus sent straight after it can
        reach the DUT before the scope is ready and the edge is missed. The
        Arm Event Register (:AER?) closes that race.
        """
        self.write(f":WAV:POIN {points}")
        self.check_errors("acquisition setup")
        self.write(":SING")
        end = time.time() + timeout_s
        while self.query(":AER?") != "1":
            if time.time() > end:
                raise InstrumentError("scope did not arm")
            time.sleep(0.005)

    def wait_triggered(self, timeout_s: float = 10.0) -> None:
        end = time.time() + timeout_s
        while time.time() < end:
            if self.query(":TER?") == "1":
                return
            time.sleep(0.01)
        raise InstrumentError("scope did not trigger")

    def fetch(self, n: int, name: str = "") -> Waveform:
        self.write(f":WAV:SOUR CHAN{n}")
        self.write(":WAV:FORM WORD")
        self.write(":WAV:BYT LSBF")
        self.write(":WAV:UNS ON")
        pre = [float(x) for x in self.query(":WAV:PRE?").split(",")]
        _fmt, _typ, points, _cnt, xinc, xorg, xref, yinc, yorg, yref = pre
        codes = self.res.query_binary_values(":WAV:DATA?", datatype="H", is_big_endian=False,
                                             container=np.array)
        self.check_errors(f"fetch CH{n}")
        if len(codes) != int(points):
            raise InstrumentError(f"CH{n}: {len(codes)} samples, preamble says {int(points)}")
        v = (codes.astype(float) - yref) * yinc + yorg
        t = (np.arange(len(codes)) - xref) * xinc + xorg
        clipped = float(np.mean((codes == 0) | (codes == 65535)))
        return Waveform(t, v, clipped, n, name)
