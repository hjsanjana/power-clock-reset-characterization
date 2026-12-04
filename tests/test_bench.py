"""SCPI behaviour, waveform transfer and the procedures, on the simulated bench."""
from pathlib import Path

import numpy as np
import pytest
import pyvisa

from pcrbench import campaign as camp
from pcrbench import procedures as p
from pcrbench.instruments import InstrumentError, Oscilloscope, PowerSupply
from pcrbench.sim.board import Board
from pcrbench.sim.server import SimBench

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def cfg():
    return (camp.load_yaml(ROOT / "config" / "bench.yaml"), camp.load_yaml(ROOT / "config" / "limits.yaml"),
            camp.load_yaml(ROOT / "config" / "campaign.yaml"))


@pytest.fixture()
def sim(cfg):
    wiring = {c["channel"]: n for n, c in cfg[0]["scope_channels"].items()}
    s = SimBench(Board(seed=3), wiring=wiring)
    yield s
    s.close()


@pytest.fixture()
def bench(sim, cfg):
    b = p.Bench(cfg[0], cfg[1], sim.resources())
    yield b
    b.close()


def test_idn_and_error_queue(sim):
    rm = pyvisa.ResourceManager("@py")
    psu = PowerSupply(rm, sim.resources()["psu"])
    assert "E36312A" in psu.idn
    psu.write("VOLT:BOGUS 1")
    with pytest.raises(InstrumentError, match="-113"):
        psu.check_errors()
    psu.write("VOLT 99")                       # out of range
    with pytest.raises(InstrumentError, match="-222"):
        psu.check_errors()
    psu.check_errors()                         # queue drained


def test_waveform_block_scaling_and_clipping(sim):
    rm = pyvisa.ResourceManager("@py")
    res = sim.resources()
    psu, scope = PowerSupply(rm, res["psu"]), Oscilloscope(rm, res["scope"])
    psu.configure(5.0, 3.0)
    psu.output(True)
    # Correct scale: 0V9 core rail, DC, 0.125 V/div centred at 0.9 V
    scope.channel(3, 0.125, 0.9)
    scope.timebase(1e-6)
    scope.trigger_edge("CHAN3", 0.0, sweep="AUTO")
    scope.single(5000)
    scope.wait_triggered()
    w = scope.fetch(3)
    assert len(w.v) == 5000 and w.clipped == 0
    assert np.mean(w.v) == pytest.approx(0.902, abs=0.01)
    # Wrong scale: 1 mV/div around 0 V -> everything is off screen and clips
    scope.channel(3, 0.001, 0.0)
    scope.single(5000)
    scope.wait_triggered()
    assert scope.fetch(3).clipped > 0.99


def test_power_up_sequence_nominal(bench, cfg):
    res = p.Results()
    out = p.power_up(bench, p.Corner(25, 5.0), res, 0)
    rails = cfg[1]["sequence"]["order"]
    assert sorted(rails, key=lambda r: out["start"][r]) == rails
    failing = [r for r in res.records if r["status"] == "FAIL"]
    assert not failing, failing


def test_brownout_resets_before_rails_drop(bench):
    res = p.Results()
    p.brownout(bench, p.Corner(25, 5.0), res)
    by = {r["item"]: r for r in res.records}
    assert by["RESET_N assert after VIN < UVLO"]["value"] < 50
    assert by["RESET_N low before any rail < 95%"]["value"] > 0
    assert by["RESET_N transitions (assert + re-release)"]["value"] == 2


def test_cold_load_step_is_worse(bench):
    res = p.Results()
    for tc in (-40, 25):
        bench.chamber.soak(tc)
        p.load_transient(bench, p.Corner(tc, 5.0), res, 0)
    droop = {r["temp_c"]: r["value"] for r in res.records if "droop" in r["item"]}
    assert droop[-40] > droop[25] + 4          # higher ESR at cold


def test_shmoo_finds_cold_margin_boundary(bench):
    res = p.Results()
    p.margin_shmoo(bench, res, [-40, 25], [-7.5, -5, -2.5, 0, 2.5], "0V9_CORE", 5.0)
    g = res.shmoo["grid"]
    assert g[(25, -5)]["status"] == "PASS" and g[(-40, -5)]["status"] == "FAIL"
    assert g[(-40, 0)]["status"] == "PASS"


def test_quick_campaign_writes_reports(tmp_path):
    from pcrbench.__main__ import main
    rc = main(["run", "--sim", "--quick", "--out", str(tmp_path)])
    assert rc in (0, 1)
    assert (tmp_path / "report.html").read_text().count("data:image/png") >= 6
    assert (tmp_path / "measurements.csv").stat().st_size > 1000
    assert "Simulated bench" in (tmp_path / "report.html").read_text()
