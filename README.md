# pcrbench: automated power, clock & reset characterisation

[![ci](https://github.com/hjsanjana/power-clock-reset-characterization/actions/workflows/ci.yml/badge.svg)](https://github.com/hjsanjana/power-clock-reset-characterization/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![interface](https://img.shields.io/badge/instruments-SCPI%20over%20PyVISA-informational)

Python bench automation for board bring-up. It covers rail start-up and
sequencing, ripple, load-step response, DC regulation, brown-out reset
behaviour, reference-clock checks and a voltage-margining shmoo, all swept
across temperature and input-voltage corners. Results go to CSV, JSON and an
HTML report with waveforms, limit checks and Cpk.

> **About the numbers in this repository.** Everything shown here was produced
> against `pcrbench.sim`, a simulated bench: a behavioural model of a 4-rail
> board behind simulated SCPI instruments. The simulator exists so the
> automation, measurement algorithms and reports can be developed and tested
> in CI without a lab. **No number in this repository is a hardware
> measurement.** On a real bench, the same code runs unchanged with real
> resource strings in `config/bench.yaml`.

```
$ python -m pcrbench run --sim
  SIM-KEYSIGHT,E36312A ...  SIM-KEYSIGHT,MSOX6008A ...  (6 instruments)
chamber stable at -39.9 C
  corner -40C/4.75V: 3 failing measurements (5 s)
  ...
  corner +85C/5.25V: 0 failing measurements (50 s)
margining shmoo done (56 s)

49/52 items pass (1306 measurements)
  FAIL 1V2_DDR overshoot: 1.336 .. 3.148 % (limit .. 3.0) at -40C/5.00V, -40C/5.25V
  FAIL 0V9_CORE droop 1->6 A: 25.5 .. 36.39 mV (limit .. 30) at -40C/4.75V, -40C/5.00V, -40C/5.25V
  FAIL 0V9_CORE lowest passing margin: -10 .. -2.5 % (limit .. -5.0) at -40C/5.00V
```

Example output: [`examples/sim-report/report.html`](examples/sim-report/report.html)
(download and open), plus `measurements.csv` and `summary.json`.

## What it measures

| Test | Method | Limits checked |
|---|---|---|
| **Power-up sequence** | VIN-edge trigger, 8 channels, 15 ms record, 5 power cycles per corner | per-rail 10-90 % ramp, overshoot, settling to ±2 %, monotonic ramp (largest dip); rail order; gap from each power-good to the next enable; reset release after the last power-good; reset glitch-free; PLL lock before reset |
| **Reset vs clock** | trigger on RESET_N rising, 4 µs zoom, mostly pre-trigger | REFCLK running before reset release (cycle count), frequency error (ppm), duty cycle, period jitter |
| **Ripple** | AC coupling, **20 MHz bandwidth limit**, ground spring, 10 µs window | peak-to-peak and RMS per rail; at the nominal corner it also measures full bandwidth to show why the setup matters |
| **Load step** | electronic load 1 → 6 A, scope on the load's trigger output (EXT), AC-coupled core rail | droop, recovery to ±1 % of nominal, static load-line shift |
| **DC regulation** | DMM + relay mux, NPLC 10, 5 scans | error vs nominal per rail |
| **Brown-out** | supply list mode: VIN dips to 3.0 V for 4 ms, bus-triggered | reset asserts within 50 µs of VIN < UVLO; reset is low **before** any rail leaves 95 %; exactly one assert and one re-release |
| **Margining shmoo** | board controller margins 0V9_CORE −10 %…+10 %, power cycle, boot status + DMM reading, at every temperature | lowest/highest passing margin (≥ 5 % required both ways) |

Corners: −40 / 25 / 85 °C (chamber soaks until stable) × 4.75 / 5.00 / 5.25 V.

## Findings from the simulated campaign

These are findings *about the simulated board model*. They show what the
flow catches, not facts about real hardware.

* **Cold is the weak corner.** Output-capacitor ESR rises at −40 °C. The core
  rail's load-step droop goes from about 26 mV to 36 mV (limit 30 mV), and the
  1V2 start-up overshoot reaches 3.1 %. The −40 °C shmoo boots only down to
  −2.5 % core margin, against the required 5 %.
* **Statistics catch what pass/fail hides.** Every 0V9_CORE ripple reading
  passed, but its **Cpk is 0.66**: at cold the worst reading is 10.6 mV against
  a 12 mV limit. REFCLK frequency error passes with Cpk 0.74, because
  temperature drift uses most of the ±100 ppm budget at the extremes.
* **Measurement setup changes the verdict.** At 25 °C the core ripple is
  5.6 mV p-p with the 20 MHz limit and 14.6 mV at full bandwidth, which would
  have failed a passing rail. The difference is switching-edge ringing picked
  up by the probe, not ripple on the rail.

## Architecture

```
config/bench.yaml      instruments + probe plan (test point -> channel, probe, scale)
config/limits.yaml     spec limits
config/campaign.yaml   corners, repeats, shmoo
        │
pcrbench/campaign.py   temperature x VIN x repeats, then the shmoo
pcrbench/procedures.py one function per test; returns records with limits
pcrbench/measure.py    pure numpy measurements (crossings, ramp, overshoot,
                       settling, monotonicity, ripple, clock, load step, Cpk)
pcrbench/instruments.py SCPI drivers: PSU, e-load, DMM/mux, chamber, board controller, scope
        │  PyVISA (USB / LAN / GPIB / raw socket)
        ▼
real instruments ── or ── pcrbench/sim: TCP SCPI servers + behavioural board model
```

Practices built into the drivers:

* **Error queue after every configuration block.** `SYST:ERR?` is drained and
  any error raises. A typo or an out-of-range setting stops the run instead of
  producing a quietly wrong number.
* **Arm, then stimulate.** `:SING` is not acknowledged, so the driver polls the
  arm-event register before the supply or load is touched. The first version
  had this race, and the simulator reproduced it.
* **Binary waveform transfer.** 16-bit IEEE-488.2 definite-length blocks are
  scaled with the preamble (`yinc`, `yorg`, `yref`, `xinc`, `xorg`).
* **Clipping is an error, not a measurement.** A capture with off-screen
  samples raises "fix the vertical scale".
* **Thresholds are interpolated** between samples, and edge measurements use
  a moving average that removes switching ripple first.

Probe points are chosen from the schematic and layout, at the test pad nearest
the *load* rather than the regulator, so the measurement includes the plane
drop the load sees. The plan lives in `config/bench.yaml`, so the report can
always say which pad each number came from.

## Running it

```bash
pip install -e .[test]
pytest -q                                  # 16 tests: algorithms vs analytic waveforms, SCPI, procedures
python -m pcrbench run --sim --quick       # ~20 s
python -m pcrbench run --sim               # full campaign, ~60 s
python -m pcrbench sim-bench               # serve the simulated instruments on ports 5025..
python -m pcrbench run --bench my_lab.yaml # real instruments
```

## Adapting to a real bench

1. Put your resource strings in `config/bench.yaml` (`USB0::...::INSTR`,
   `TCPIP0::<ip>::inst0::INSTR`, ...).
2. Check that the drivers in `pcrbench/instruments.py` match your models.
   They use common Keysight-style SCPI, and thermal chambers in particular
   have vendor-specific command sets.
3. Fill the probe plan from your schematic and layout, set `limits.yaml` from
   your power spec, and start with `--quick` at room temperature.

## License

MIT
