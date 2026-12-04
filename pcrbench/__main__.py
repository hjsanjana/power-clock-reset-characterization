"""pcrbench command line.

  python -m pcrbench run [--sim] [--quick] [--bench config/bench.yaml]
                         [--limits config/limits.yaml] [--campaign config/campaign.yaml]
                         [--out results/<timestamp>]
  python -m pcrbench sim-bench [--base-port 5025]     (serve the simulated instruments)
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from . import campaign as camp
from . import report
from .procedures import Bench


def cmd_run(a) -> int:
    cfg = camp.load_yaml(a.bench)
    limits = camp.load_yaml(a.limits)
    campaign = camp.load_yaml(a.campaign)
    sim = None
    resources = cfg["resources"]
    if a.sim:
        from .sim.board import Board
        from .sim.server import SimBench
        wiring = {c["channel"]: name for name, c in cfg["scope_channels"].items()}
        sim = SimBench(Board(seed=a.seed), wiring=wiring)   # scope wired per the probe plan
        resources = sim.resources()
        print("simulated bench:", ", ".join(f"{k}={v}" for k, v in resources.items()))
    out = Path(a.out or f"results/{time.strftime('%Y%m%d-%H%M%S')}")
    bench = Bench(cfg, limits, resources)
    for i in bench.instruments():
        print(f"  {i.idn}")
    try:
        res = camp.run_campaign(bench, campaign, quick=a.quick)
    finally:
        bench.close()
        if sim:
            sim.close()
    meta = {"board": cfg.get("board", "DUT"), "started": time.strftime("%Y-%m-%d %H:%M"),
            "temperatures": campaign["temperatures_c"], "vins": campaign["vin_v"],
            "simulated": bool(a.sim), "quick": a.quick}
    summary = camp.save(res, out, meta)
    report.write_html(out / "report.html", summary, res, simulated=bool(a.sim))
    fails = [r for r in summary["items"] if r["status"] == "FAIL"]
    print(f"\n{len(summary['items']) - len(fails)}/{len(summary['items'])} items pass "
          f"({len(res.records)} measurements)")
    for r in fails:
        print(f"  FAIL {r['item']}: {r['min']:.4g} .. {r['max']:.4g} {r['unit']} "
              f"(limit {r['lo']} .. {r['hi']}) at {', '.join(r['fail_corners'])}")
    print(f"report: {out / 'report.html'}")
    return 0 if not fails else 1


def cmd_sim_bench(a) -> int:
    from .sim.server import SimBench
    sim = SimBench(base_port=a.base_port)
    for k, v in sim.resources().items():
        print(f"{k:9s} {v}")
    print("serving simulated instruments - Ctrl-C to stop")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        sim.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pcrbench", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    root = Path(__file__).resolve().parent.parent
    r.add_argument("--bench", default=root / "config" / "bench.yaml")
    r.add_argument("--limits", default=root / "config" / "limits.yaml")
    r.add_argument("--campaign", default=root / "config" / "campaign.yaml")
    r.add_argument("--sim", action="store_true", help="use the simulated bench on localhost")
    r.add_argument("--seed", type=int, default=1)
    r.add_argument("--quick", action="store_true", help="nominal VIN only, fewer repeats")
    r.add_argument("--out")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("sim-bench")
    s.add_argument("--base-port", type=int, default=5025)
    s.set_defaults(fn=cmd_sim_bench)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.WARNING,
                        format="%(name)s %(message)s")
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
