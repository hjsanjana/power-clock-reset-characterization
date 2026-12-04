"""Self-contained HTML report: summary table, failing items, figures, shmoo."""
from __future__ import annotations

import base64
import html
import io
import math

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# Reference categorical order (validated: adjacent CVD separation, light surface)
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
GOOD, CRITICAL = "#0aac23", "#dc3c3d"
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"

plt.rcParams.update({
    "font.size": 9, "axes.edgecolor": GRID, "axes.labelcolor": TEXT2, "xtick.color": TEXT2,
    "ytick.color": TEXT2, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
    "axes.spines.top": False, "axes.spines.right": False, "lines.linewidth": 1.6,
    "figure.facecolor": "white", "axes.facecolor": "white", "legend.frameon": False,
})


def _png(fig) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


def _fmt(x) -> str:
    if x is None:
        return ""
    if isinstance(x, float):
        if math.isnan(x):
            return "n/a"
        if math.isinf(x):
            return "inf"
        return f"{x:.4g}"
    return str(x)


def fig_power_up(waves: dict, label: str) -> str:
    rails = [k for k in waves if k not in ("RESET_N", "PLL_LOCK", "VIN")]
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8.2, 4.6), sharex=True, height_ratios=[3, 1.2])
    for i, r in enumerate(rails):
        t, v = waves[r]
        a1.plot(t * 1e3, v, color=SERIES[i])
        a1.annotate(r, (t[-1] * 1e3, v[-1]), xytext=(4, 0), textcoords="offset points",
                    va="center", fontsize=8, color=TEXT)
    a1.set_ylabel("V")
    a1.set_title(f"Power-up sequence ({label})", loc="left", color=TEXT, fontsize=10)
    for name, ls in (("RESET_N", "-"), ("PLL_LOCK", "--")):
        t, v = waves[name]
        a2.plot(t * 1e3, v, color=TEXT2 if name == "RESET_N" else SERIES[6], linestyle=ls, label=name)
    a2.legend(loc="upper left", fontsize=8)
    a2.set_xlabel("time from VIN edge (ms)")
    a2.set_ylabel("V")
    return _png(fig)


def fig_reset_clock(waves: dict, label: str) -> str:
    fig, ax = plt.subplots(figsize=(8.2, 2.6))
    t, v = waves["REFCLK"]
    ax.plot(t * 1e9, v, color=SERIES[0], linewidth=1.0, label="REFCLK")
    t, v = waves["RESET_N"]
    ax.plot(t * 1e9, v, color=TEXT2, label="RESET_N")
    ax.axvline(0, color=TEXT2, linewidth=0.8, linestyle=":")
    ax.legend(loc="upper left", fontsize=8)
    ax.set_xlabel("time from RESET_N release (ns)")
    ax.set_ylabel("V")
    ax.set_title(f"Reference clock running before reset release ({label})", loc="left", color=TEXT, fontsize=10)
    return _png(fig)


def fig_ripple(waves: dict, label: str) -> str:
    fig, ax = plt.subplots(figsize=(8.2, 2.8))
    for i, (name, (t, v)) in enumerate(waves.items()):
        ax.plot(t * 1e6, v * 1e3, color=SERIES[i], linewidth=1.0 if i else 1.4, label=name,
                alpha=1.0 if i == 0 else 0.75)
    ax.legend(loc="upper right", fontsize=8)
    ax.set_xlabel("time (us)")
    ax.set_ylabel("mV (AC coupled)")
    ax.set_title(f"0V9_CORE ripple: bandwidth limit vs full bandwidth ({label})", loc="left", color=TEXT, fontsize=10)
    return _png(fig)


def fig_load_steps(waves: dict) -> str:
    items = sorted(waves.items(), key=lambda kv: float(kv[0].split()[1].split("C")[0]))
    fig, ax = plt.subplots(figsize=(8.2, 3.0))
    for i, (name, d) in enumerate(items):
        (t, v), = d.values()
        lab = name.split()[1]
        ax.plot(t * 1e6, v * 1e3, color=SERIES[i], label=lab)
    ax.axvline(0, color=TEXT2, linewidth=0.8, linestyle=":")
    ax.legend(loc="lower right", fontsize=8, title="corner")
    ax.set_xlabel("time from load step (us)")
    ax.set_ylabel("mV (AC coupled)")
    ax.set_title("0V9_CORE response to a 1 A -> 6 A load step, by temperature", loc="left", color=TEXT, fontsize=10)
    return _png(fig)


def fig_brownout(waves: dict, label: str) -> str:
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8.2, 4.0), sharex=True, height_ratios=[3, 1.2])
    rails = [k for k in waves if k not in ("RESET_N", "VIN")]
    t, v = waves["VIN"]
    a1.plot(t * 1e3, v, color=TEXT2, linewidth=1.0, label="VIN")
    for i, r in enumerate(rails):
        t, v = waves[r]
        a1.plot(t * 1e3, v, color=SERIES[i], label=r)
    a1.legend(loc="upper right", fontsize=8, ncol=5)
    a1.set_ylabel("V")
    a1.set_title(f"Brown-out: VIN dip to 3.0 V for 4 ms ({label})", loc="left", color=TEXT, fontsize=10)
    t, v = waves["RESET_N"]
    a2.plot(t * 1e3, v, color=TEXT2)
    a2.set_ylabel("RESET_N")
    a2.set_xlabel("time from VIN falling edge (ms)")
    return _png(fig)


def fig_shmoo(shmoo: dict) -> str:
    temps, margins, grid = shmoo["temps"], shmoo["margins"], shmoo["grid"]
    fig, ax = plt.subplots(figsize=(8.2, 0.55 * len(temps) + 1.2))
    for yi, tc in enumerate(temps):
        for xi, mg in enumerate(margins):
            g = grid[(tc, mg)]
            ok = g["status"] == "PASS"
            ax.add_patch(plt.Rectangle((xi - 0.47, yi - 0.42), 0.94, 0.84,
                                       color=GOOD if ok else CRITICAL, alpha=0.85 if ok else 0.9))
            ax.text(xi, yi, f"{'P' if ok else 'F'}\n{g['volts']:.3f}", ha="center", va="center",
                    fontsize=7, color="white")
    ax.set_xticks(range(len(margins)), [f"{m:+g}%" for m in margins])
    ax.set_yticks(range(len(temps)), [f"{t:+g} C" for t in temps])
    ax.set_xlim(-0.6, len(margins) - 0.4)
    ax.set_ylim(-0.6, len(temps) - 0.4)
    ax.grid(False)
    ax.set_xlabel(f"{shmoo['rail']} voltage margin (cell: P/F and DMM reading in V)")
    ax.set_title("Voltage-margining shmoo: does the SoC boot?", loc="left", color=TEXT, fontsize=10)
    return _png(fig)


def fig_ramp_vs_temp(records: list[dict]) -> str:
    rails = []
    for r in records:
        if r["test"] == "power_up" and r["item"].endswith("ramp 10-90%"):
            name = r["item"].split()[0]
            if name not in rails:
                rails.append(name)
    fig, ax = plt.subplots(figsize=(8.2, 2.8))
    for i, rail in enumerate(rails):
        pts = [(r["temp_c"], r["value"]) for r in records
               if r["test"] == "power_up" and r["item"] == f"{rail} ramp 10-90%"]
        temps = sorted({t for t, _ in pts})
        means = [sum(v for t, v in pts if t == tc) / max(1, sum(1 for t, _ in pts if t == tc)) for tc in temps]
        ax.plot(temps, means, color=SERIES[i], marker="o", markersize=5)
        ax.annotate(rail, (temps[-1], means[-1]), xytext=(6, 0), textcoords="offset points",
                    va="center", fontsize=8, color=TEXT)
    ax.set_xlabel("temperature (C)")
    ax.set_ylabel("ramp 10-90% (ms)")
    ax.set_title("Soft-start ramp time vs temperature (mean over VIN corners and repeats)",
                 loc="left", color=TEXT, fontsize=10)
    return _png(fig)


CSS = """
body{margin:0;background:#fafaf9;color:#191919;font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1080px;margin:0 auto;padding:24px 16px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
.banner{background:#fff4d6;border:1px solid #f2c94c;border-radius:8px;padding:10px 14px;margin:14px 0}
.kpis{display:flex;gap:12px;flex-wrap:wrap;margin:14px 0}
.kpi{background:#fff;border:1px solid #e6e6e6;border-radius:8px;padding:10px 14px;min-width:150px}
.kpi b{display:block;font-size:20px}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid #e6e6e6;font-size:13px}
th,td{padding:5px 8px;border-bottom:1px solid #eee;text-align:left;vertical-align:top}
th{color:#666;font-weight:600;font-size:12px}td.n{text-align:right;font-variant-numeric:tabular-nums}
.pass{color:#006c10;font-weight:600}.fail{color:#b42324;font-weight:600}
img{max-width:100%;background:#fff;border:1px solid #e6e6e6;border-radius:6px;margin:6px 0}
.mut{color:#666}
"""


def write_html(path, summary: dict, res, simulated: bool) -> None:
    e = html.escape
    rows = summary["items"]
    fails = [r for r in rows if r["status"] == "FAIL"]
    meta = summary["meta"]
    n_meas = len(res.records)
    o = [f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
         f"<title>Power, clock and reset characterisation</title><style>{CSS}</style></head><body><main>",
         "<h1>Power, clock &amp; reset characterisation</h1>",
         f"<div class=mut>{e(meta['board'])} &middot; {e(meta['started'])} &middot; "
         f"{len(meta['temperatures'])} temperatures x {len(meta['vins'])} VIN corners &middot; {n_meas} measurements</div>"]
    if simulated:
        o.append("<div class=banner><b>Simulated bench.</b> These numbers come from <code>pcrbench.sim</code>, a "
                 "behavioural board model behind simulated SCPI instruments. They demonstrate the automation, "
                 "measurement and reporting flow; they are not hardware measurements.</div>")
    o.append("<div class=kpis>")
    o.append(f"<div class=kpi><span class=mut>Items</span><b>{len(rows) - len(fails)}/{len(rows)} pass</b></div>")
    o.append(f"<div class=kpi><span class=mut>Measurements</span><b>{n_meas}</b></div>")
    o.append(f"<div class=kpi><span class=mut>Failing items</span><b class={'fail' if fails else 'pass'}>"
             f"{len(fails)}</b></div></div>")

    if fails:
        o.append("<h2>Limit violations</h2><table><tr><th>Item</th><th>Limit</th><th>Range seen</th>"
                 "<th>Failing corners</th></tr>")
        for r in fails:
            lim = f"{_fmt(r['lo'])} .. {_fmt(r['hi'])} {e(r['unit'])}"
            o.append(f"<tr><td>{e(r['item'])}</td><td>{lim}</td><td>{_fmt(r['min'])} .. {_fmt(r['max'])}</td>"
                     f"<td>{e(', '.join(r['fail_corners']))}</td></tr>")
        o.append("</table>")

    figs = []
    for name, w in res.waves.items():
        if name.startswith("power_up"):
            figs.append(fig_power_up(w, name.split(" ", 1)[1]))
    for name, w in res.waves.items():
        if name.startswith("reset_clock"):
            figs.append(fig_reset_clock(w, name.split(" ", 1)[1]))
    figs.append(fig_ramp_vs_temp(res.records))
    for name, w in res.waves.items():
        if name.startswith("ripple"):
            figs.append(fig_ripple(w, name.split(" ", 2)[2]))
    loads = {k: v for k, v in res.waves.items() if k.startswith("load_step")}
    if loads:
        figs.append(fig_load_steps(loads))
    for name, w in res.waves.items():
        if name.startswith("brownout"):
            figs.append(fig_brownout(w, name.split(" ", 1)[1]))
    if res.shmoo:
        figs.append(fig_shmoo(res.shmoo))
    o.append("<h2>Waveforms and trends</h2>")
    o.extend(f"<img alt='figure' src='data:image/png;base64,{f}'>" for f in figs)

    o.append("<h2>All items</h2><table><tr><th>Test</th><th>Item</th><th>n</th><th>min</th><th>mean</th>"
             "<th>max</th><th>limit</th><th>worst corner</th><th>Cpk</th><th>Result</th></tr>")
    for r in rows:
        lim = f"{_fmt(r['lo'])} .. {_fmt(r['hi'])}" if (r["lo"] is not None or r["hi"] is not None) else "-"
        o.append(f"<tr><td>{e(r['test'])}</td><td>{e(r['item'])}</td><td class=n>{r['n']}</td>"
                 f"<td class=n>{_fmt(r['min'])}</td><td class=n>{_fmt(r['mean'])}</td><td class=n>{_fmt(r['max'])}</td>"
                 f"<td>{lim} {e(r['unit'])}</td><td>{e(r['worst_corner'])}</td><td class=n>{_fmt(r['cpk'])}</td>"
                 f"<td class={'pass' if r['status'] == 'PASS' else 'fail'}>{r['status']}</td></tr>")
    o.append("</table><p class=mut>Cpk is computed over every corner and repeat against the limit; values "
             "below 1.33 indicate little margin even where every sample passed.</p></main></body></html>")
    with open(path, "w") as f:
        f.write("".join(o))
