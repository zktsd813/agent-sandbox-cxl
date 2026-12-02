#!/usr/bin/env python3
"""Figures for the pilot (docs/results/workload-char-20261112).

  python3 wlplot.py RUN_ROOT REPORT_DIR --out FIGDIR [--mix CMDMIX.json]

timeline-<trace>.png  one DRAM run over time: CPU, memory, untouched memory, LLC occupancy, bandwidth, memory-bound
aligned.png           DRAM test/build steps aligned at their start: CPU, bandwidth, LLC occupancy, by trace
cold.png              share of the sandbox's memory untouched for >= 10 s and >= 30 s, over all checkpoints
tax.png               per step CXL tax against the DRAM L3-miss stall share; DRAM vs CXL cycles, memory-bound part
mix.png               command kinds: share of calls and of CPU (264 traces)
"""
import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

import wlreport  # noqa: E402

BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#e4e3df"
KIND_COLOR = {"test": BLUE, "build": ORANGE}
TRACE_COLORS = [BLUE, ORANGE, AQUA]

plt.rcParams.update({"font.size": 9, "axes.edgecolor": MUTED, "axes.labelcolor": INK, "xtick.color": MUTED,
                     "ytick.color": MUTED, "axes.grid": True, "grid.color": GRID, "grid.linewidth": .6,
                     "axes.spines.top": False, "axes.spines.right": False, "lines.linewidth": 1.2,
                     "legend.frameon": False, "figure.dpi": 150})


def short(trace):
    return trace.split("__")[1]


def rows(path):
    return list(csv.DictReader(open(path)))


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return np.nan


def timeline(run, report, out):
    t0 = run.steps[0]["t0"]
    cpu, mem, perf = run.cpu, run.mem, run.perf
    x_cpu = (cpu["t_ns"][1:] - t0) / 1e9
    cores = np.diff(cpu["usage_usec"]) / (np.diff(cpu["t_ns"]) / 1e3)
    x_mem = (mem["t_ns"] - t0) / 1e9
    x_mid = (mem["t_ns"][1:] - t0) / 1e9
    bw = np.diff(mem["mbm_total_bytes"]) / (np.diff(mem["t_ns"]) / 1e9) / 1e9
    x_perf = ((perf["t0"] + perf["t1"]) / 2 - t0) / 1e9
    busy = perf["cycles"] > 0.05 * 2.5e9 * (perf["t1"] - perf["t0"]) / 1e9   # at least 5% of one core
    mb = np.where(busy, perf["topdown-mem-bound"] / np.maximum(perf["slots"], 1), np.nan)
    cold = [r for r in rows(report / "cold.csv") if r["trace"] == run.trace and int(r["node"]) == run.node
            and int(r["rep"]) == run.rep]
    fig, axes = plt.subplots(6, 1, figsize=(9, 9.5), sharex=True)
    panels = [("CPU (cores)", [(x_cpu, cores, BLUE, None)]),
              ("Memory (MB)", [(x_mem, mem["anon"] / 2**20, BLUE, "anon"), (x_mem, mem["file"] / 2**20, ORANGE, "file")]),
              ("Untouched (%)", [([f(r["t_s"]) for r in cold], [100 * f(r["cold_10s"]) for r in cold], BLUE, ">= 10 s"),
                                            ([f(r["t_s"]) for r in cold], [100 * f(r["cold_30s"]) for r in cold], ORANGE, ">= 30 s")]),
              ("LLC (MB)", [(x_mem, mem["llc_occupancy"] / 2**20, BLUE, None)]),
              ("Bandwidth (GB/s)", [(x_mid, bw, BLUE, None)]),
              ("Mem-bound share", [(x_perf, mb, BLUE, None)])]
    for ax, (label, series) in zip(axes, panels):
        for x, y, color, name in series:
            ax.plot(x, y, color=color, label=name, lw=1.0 if len(x) > 500 else 1.4)
        ax.set_ylabel(label, fontsize=8)
        if any(s[3] for s in series):
            ax.legend(loc="upper left", fontsize=7, ncol=2)
        for s in run.steps:
            k = wlreport.cmdkind.kind(s["command"])
            if k in KIND_COLOR:
                ax.axvspan((s["t0"] - t0) / 1e9, (s["t1"] - t0) / 1e9, color=KIND_COLOR[k], alpha=.12, lw=0)
    for s in run.steps:
        axes[-1].plot([(s["t0"] - t0) / 1e9] * 2, [0, .03], color=MUTED, lw=.6, transform=axes[-1].get_xaxis_transform())
    axes[-1].set_xlabel("Time since the first command (s). Shaded: test (blue), build (orange); ticks: command starts")
    fig.suptitle(f"{run.trace}, DRAM, repetition {run.rep}", fontsize=10, x=.01, ha="left")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def aligned(runs, out):
    """DRAM test/build steps of at least 1 s, aligned at their start; one color per trace, thick line = median."""
    fig, axes = plt.subplots(1, 3, figsize=(10, 3.2))
    grid = np.arange(0, 15.01, .1)
    traces = sorted({r.trace for r in runs})
    for ax, (label, getter) in zip(axes, [("CPU (cores)", "cpu"), ("Memory bandwidth (GB/s)", "bw"), ("LLC occupancy (MB)", "llc")]):
        for color, trace in zip(TRACE_COLORS, traces):
            ys = []
            for run in runs:
                if run.node != 0 or run.trace != trace:
                    continue
                cpu, mem = run.cpu, run.mem
                for s in run.steps:
                    if s["timed_out"]:
                        break   # the timed-out command keeps running in the container (mini semantics)
                    wall = (s["t1"] - s["t0"]) / 1e9
                    if wlreport.cmdkind.kind(s["command"]) not in ("test", "build") or wall < 1:
                        continue
                    t = s["t0"] + grid * 1e9
                    if getter == "cpu":
                        y = np.diff(np.interp(np.append(t, t[-1] + 1e8), cpu["t_ns"], cpu["usage_usec"])) / 1e5
                    elif getter == "bw":
                        y = np.diff(np.interp(np.append(t, t[-1] + 1e8), mem["t_ns"], mem["mbm_total_bytes"])) / 1e8
                    else:
                        y = np.interp(t, mem["t_ns"], mem["llc_occupancy"]) / 2**20
                    y[grid > wall] = np.nan
                    ys.append(y)
                    ax.plot(grid, y, color=color, alpha=.15, lw=.6)
            if ys:
                with np.errstate(all="ignore"):
                    ax.plot(grid, np.nanmedian(np.array(ys), axis=0), color=color, lw=2,
                            label=f"{short(trace)} (n={len(ys)})")
        ax.set_title(label, fontsize=9, loc="left")
        ax.set_xlabel("Time since step start (s)")
    axes[0].legend(fontsize=7, loc="upper right", title="DRAM test/build steps >= 1 s\nbefore any timeout; median",
                   title_fontsize=7)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def cold(report, out):
    fig, ax = plt.subplots(figsize=(5.5, 3.4))
    data = rows(report / "cold.csv")
    colors = [BLUE, ORANGE, AQUA]
    for color, trace in zip(colors, sorted({r["trace"] for r in data})):
        for col, style in (("cold_10s", "-"), ("cold_30s", "--")):
            v = np.sort([100 * f(r[col]) for r in data if r["trace"] == trace and r["node"] == "0" and r["label"] == "wait"])
            v = v[~np.isnan(v)]
            if len(v):
                ax.plot(v, np.arange(1, len(v) + 1) / len(v), style, color=color,
                        label=f"{short(trace)}, {col[5:]}")
    ax.set_xlabel("Share of tracked memory untouched for >= 10 s (solid) / >= 30 s (dashed), %")
    ax.set_ylabel("Fraction of wait checkpoints")
    ax.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def tax(report, out):
    """Left: per-step CXL tax against the DRAM run's L3-miss stall share. Right: cycles of each step, memory-bound part, DRAM vs CXL."""
    data = [r for r in rows(report / "tax.csv") if r["clean"] == "True" and f(r["dram_wall_s"]) >= .3]
    traces = sorted({r["trace"] for r in rows(report / "tax.csv")})
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.6), gridspec_kw={"width_ratios": [1, 1.2]})
    ax = axes[0]
    for color, trace in zip(TRACE_COLORS, traces):
        for k, marker in (("test", "o"), ("build", "s")):
            sel = [r for r in data if r["trace"] == trace and r["kind"] == k]
            if sel:
                ax.scatter([f(r["dram_l3_stall"]) for r in sel], [100 * f(r["wall_tax"]) for r in sel], marker=marker,
                           s=[16 + 4 * min(f(r["dram_wall_s"]), 20) for r in sel], color=color, edgecolor="white",
                           lw=.6, label=f"{short(trace)} {k}")
    ax.set_xlim(left=0)
    ax.set_ylim(bottom=0)
    ax.set_xlabel("Cycles stalled on L3 misses in the DRAM run (share)")
    ax.set_ylabel("CXL time / DRAM time - 1 (%)")
    ax.legend(fontsize=7, title="size = DRAM time", title_fontsize=7, loc="lower right")
    ax = axes[1]
    data.sort(key=lambda r: (r["trace"], int(r["batch"])))
    y = np.arange(len(data))
    for dy, node, label in ((-.19, "dram", "DRAM"), (.19, "cxl", "CXL")):
        scale = np.array([1 + f(r["cycle_tax"]) if node == "cxl" else 1 for r in data]) * 100
        mem = scale * np.array([f(r[f"{node}_mem_bound"]) for r in data])
        ax.barh(y + dy, mem, .36, color=BLUE if node == "dram" else ORANGE, edgecolor="white", lw=.5,
                label=f"{label}: memory-bound")
        ax.barh(y + dy, scale - mem, .36, left=mem, color=GRID, edgecolor="white", lw=.5,
                label="other top-down categories" if node == "cxl" else None)
    ax.set_yticks(y, [f"{short(r['trace'])} #{r['batch']} {r['program']}" for r in data], fontsize=7)
    ax.invert_yaxis()
    ax.set_xlabel("CPU cycles of the step (DRAM run = 100)")
    ax.legend(fontsize=7, loc="lower right")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def mix(path, out):
    data = json.load(open(path))
    kinds = ["test", "build", "install", "run", "edit", "git", "explore", "submit", "other"]
    n, cpu = len(data), sum(r["cpu"] for r in data)
    calls = [100 * sum(1 for r in data if r["kind"] == k) / n for k in kinds]
    cpus = [100 * sum(r["cpu"] for r in data if r["kind"] == k) / cpu for k in kinds]
    fig, ax = plt.subplots(figsize=(6, 3.4))
    y = np.arange(len(kinds))
    ax.barh(y - .2, calls, .38, color=BLUE, label="share of commands")
    ax.barh(y + .2, cpus, .38, color=ORANGE, label="share of CPU time")
    for i, (a, b) in enumerate(zip(calls, cpus)):
        ax.text(a + .5, i - .2, f"{a:.1f}", va="center", fontsize=7, color=MUTED)
        ax.text(b + .5, i + .2, f"{b:.1f}", va="center", fontsize=7, color=MUTED)
    ax.set_yticks(y, kinds)
    ax.invert_yaxis()
    ax.set_xlabel(f"% of {n} commands / of {cpu / 3600:.1f} CPU core-hours (264 SWE traces, DRAM replay)")
    ax.legend(fontsize=7, loc="lower right")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mix", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    runs = [wlreport.Run(d) for d in sorted(args.root.glob("*/n*-r*")) if (d / "idle.npz").exists()]
    for run in runs:
        if run.node == 0 and run.rep == min(r.rep for r in runs if r.trace == run.trace and r.node == 0):
            timeline(run, args.report, args.out / f"timeline-{run.trace.split('__')[1]}.png")
    aligned(runs, args.out / "aligned.png")
    cold(args.report, args.out / "cold.png")
    if (args.report / "tax.csv").exists():
        tax(args.report, args.out / "tax.png")
    if args.mix:
        mix(args.mix, args.out / "mix.png")


if __name__ == "__main__":
    main()
