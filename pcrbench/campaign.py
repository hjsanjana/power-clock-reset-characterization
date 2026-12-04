"""Corner campaign: temperature x VIN x repeats, then the margining shmoo."""
from __future__ import annotations

import csv
import json
import logging
import math
import time
from pathlib import Path

import numpy as np
import yaml

from . import measure as m
from . import procedures as p

log = logging.getLogger("pcrbench")


def load_yaml(path: str | Path) -> dict:
    return yaml.safe_load(Path(path).read_text())


def run_campaign(bench: p.Bench, campaign: dict, quick: bool = False, progress=print) -> p.Results:
    res = p.Results()
    temps, vins = campaign["temperatures_c"], campaign["vin_v"]
    reps_up, reps_ld = campaign["power_up_repeats"], campaign["load_step_repeats"]
    if quick:
        vins = [vins[len(vins) // 2]]
        reps_up, reps_ld = 2, 1
    nominal_vin = vins[len(vins) // 2]
    t0 = time.time()
    for tc in temps:
        actual = bench.chamber.soak(tc)
        progress(f"chamber stable at {actual:+.1f} C")
        for vin in vins:
            c = p.Corner(tc, vin)
            nominal = math.isclose(vin, nominal_vin)
            for rep in range(reps_up):
                p.power_up(bench, c, res, rep, keep_wave=(rep == 0 and nominal and tc == 25))
            p.reset_clock(bench, c, res, keep_wave=(nominal and tc == 25))
            p.ripple(bench, c, res, compare_bw=(nominal and tc == 25))
            for rep in range(reps_ld):
                p.load_transient(bench, c, res, rep, keep_wave=(rep == 0 and nominal))
            p.regulation(bench, c, res)
            p.brownout(bench, c, res, keep_wave=(nominal and tc == 25))
            fails = sum(r["status"] == "FAIL" for r in res.records if r["corner"] == c.label)
            progress(f"  corner {c.label}: {fails} failing measurements ({time.time() - t0:.0f} s)")
    sh = campaign["shmoo"]
    p.margin_shmoo(bench, res, temps, sh["margins_pct"], sh["rail"], sh["vin_v"])
    progress(f"margining shmoo done ({time.time() - t0:.0f} s)")
    bench.psu.output(False)
    bench.chamber.soak(25.0)
    return res


def summarize(records: list[dict]) -> list[dict]:
    """One row per (test, item): spread over all corners/repeats, worst corner, Cpk."""
    groups: dict[tuple, list[dict]] = {}
    for r in records:
        groups.setdefault((r["test"], r["item"]), []).append(r)
    rows = []
    for (test, item), rs in groups.items():
        vals = [r["value"] for r in rs if not (isinstance(r["value"], float) and math.isnan(r["value"]))]
        lo, hi = rs[0]["lo"], rs[0]["hi"]
        fails = [r for r in rs if r["status"] == "FAIL"]
        worst = None
        if vals:
            if hi is not None and lo is None:
                worst = max(rs, key=lambda r: r["value"])
            elif lo is not None and hi is None:
                worst = min(rs, key=lambda r: r["value"])
            elif lo is not None and hi is not None:
                mid = 0.5 * (lo + hi)
                worst = max(rs, key=lambda r: abs(r["value"] - mid))
        # Cpk only means something for continuous values with a limit and some spread
        continuous = rs[0]["unit"] not in ("bool", "count") and test != "margin"
        cpk = m.cpk(vals, lo, hi) if continuous and len(vals) >= 3 and (lo is not None or hi is not None) \
            else math.nan
        rows.append({
            "test": test, "item": item, "unit": rs[0]["unit"], "n": len(rs),
            "min": min(vals) if vals else math.nan, "mean": float(np.mean(vals)) if vals else math.nan,
            "max": max(vals) if vals else math.nan, "lo": lo, "hi": hi,
            "worst_corner": worst["corner"] if worst else "-", "cpk": cpk,
            "fails": len(fails), "fail_corners": sorted({r["corner"] for r in fails}),
            "status": "FAIL" if fails else "PASS",
        })
    return rows


def save(res: p.Results, out: Path, meta: dict) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "measurements.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(res.records[0].keys()))
        w.writeheader()
        w.writerows(res.records)
    rows = summarize(res.records)
    summary = {"meta": meta, "items": rows,
               "pass": all(r["status"] == "PASS" for r in rows),
               "shmoo": {f"{t}|{mg}": v for (t, mg), v in res.shmoo.get("grid", {}).items()}}
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    return summary
