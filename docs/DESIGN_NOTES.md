# Design notes and interview walkthrough

## Why a simulated bench?

Bench automation is hard to keep correct. The code only runs when the lab is
free, and a bug often shows up as a plausible but wrong number. With
simulated instruments the whole flow (SCPI, triggering, transfer, scaling,
measurement, limits, report) runs in CI on every change. The real bench then
starts from known-good code. The simulator speaks raw-socket SCPI on TCP, so
the code under test is the same code that talks to real instruments.

## Bugs the simulator caught in the automation itself

* **Arm/stimulus race.** `:SING` followed immediately by the supply's
  `OUTP ON` sometimes missed the power-up edge, because the scope had not
  armed yet. On a real bench this shows up as an occasional "scope did not
  trigger". The fix is to poll `:AER?` before the stimulus.
* **No pre-trigger history.** The brown-out capture started exactly at the
  VIN edge, so the edge itself was not in the record and the assert latency
  came out as NaN. Pre-trigger time is now part of every edge-relative
  measurement.
* **Percent of an AC-coupled signal.** The load-step recovery band was
  computed as 1 % of the final value, but an AC-coupled record has a final
  value near 0 V, so the band was zero and the rail "never settled". Bands
  are now absolute, derived from the rail's nominal voltage.
* **YAML 1.1 floats.** `25.0e6` parses as a *string* in PyYAML (the exponent
  needs a sign); the config now writes `25.0e+6`.

## Measurement choices

* **10-90 % ramp, not 0-100 %.** The start and end of a soft-start ramp are
  dominated by noise and the regulator's own enable delay.
* **Smoothing before edge measurements.** A moving average shorter than the
  ramp but longer than a switching period removes ripple from crossing times
  and overshoot. Ripple itself is measured on the raw AC-coupled record.
* **Monotonicity as "largest dip during the ramp".** This is the running
  maximum minus the signal. It catches a rail that briefly reverses (for
  example when the next rail's inrush loads it), which a rise-time measurement
  would miss.
* **Brown-out: reset before the rails, not just reset eventually.** The
  requirement that matters is that the SoC is held in reset *before* any rail
  leaves its operating window. The test measures that margin directly (about
  40 µs here).
* **Cpk next to pass/fail.** With five repeats per corner, the spread shows
  whether a passing item is comfortably inside its limit or one cold morning
  away from failing.

## Questions to expect

* *Why trigger the load step on the e-load's trigger output?* Triggering on
  the rail itself (AC-coupled, falling edge) works, but its timing depends on
  the droop you are trying to measure. An external trigger puts t=0 exactly
  at the step.
* *How do you pick probe points?* From the schematic: the net and the rail's
  load. From the layout: the pad nearest the load, with a ground close enough
  for a spring tip. Probe at the regulator and you measure the regulator, not
  what the load sees.
* *How would you add a new instrument?* Write a driver class with
  configure/measure methods, check the error queue after configuration, add a
  simulated counterpart with the same SCPI subset, and write a test against
  the simulator first.
