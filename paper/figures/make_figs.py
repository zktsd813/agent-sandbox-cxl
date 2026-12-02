#!/usr/bin/env python3
"""Paper figures from the result exports in ~/agent-sandbox-cxl-latest/docs/results (2026-11-29).

Each figure names its source. Run: python3 make_figs.py  (writes PDFs next to this file).
Colors: one fixed color per sandbox kind (Okabe-Ito, color-blind safe), markers as a second encoding.
"""
import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

for _f in Path("/usr/share/fonts/opentype/urw-base35").glob("NimbusRoman-*.otf"):
    font_manager.fontManager.addfont(str(_f))  # Times metrics, as the template uses

HERE = Path(__file__).resolve().parent
RES = Path.home() / "agent-sandbox-cxl-latest/docs/results"

plt.rcParams.update({
    "font.family": "serif", "font.serif": ["Nimbus Roman", "Times New Roman", "DejaVu Serif"],
    "font.size": 8, "axes.titlesize": 8, "axes.labelsize": 8, "legend.fontsize": 7,
    "xtick.labelsize": 7, "ytick.labelsize": 7, "pdf.fonttype": 42, "ps.fonttype": 42,
    "axes.spines.top": False, "axes.spines.right": False, "axes.linewidth": 0.6,
    "xtick.major.width": 0.6, "ytick.major.width": 0.6, "lines.linewidth": 1.2,
    "axes.edgecolor": "#444444", "xtick.color": "#444444", "ytick.color": "#444444",
    "axes.labelcolor": "#222222", "text.color": "#222222", "legend.frameon": False,
})
COL_W = 3.33  # one column of the USENIX template, inches
KINDS = [  # (key in the CSVs, label, color, marker)
    ("chain", "Long coding", "#0072B2", "o"),
    ("swe4x4", "RL group", "#56B4E9", "s"),
    ("desk-slow", "Desktop", "#E69F00", "^"),
    ("web", "Browser", "#009E73", "D"),
    ("tb2rec", "Terminal-Bench", "#CC79A7", "v"),
    ("android", "Android", "#D55E00", "P"),
]
STAGE = ["#BBBBBB", "#56B4E9", "#0072B2"]  # DRAM only, + pool, + cross-node context switch: one hue, light to dark


def top_legend(fig, top=0.86, **kw):
    """Legend in a band above the axes (matplotlib 3.6 has no 'outside' location)."""
    fig.get_layout_engine().set(rect=(0, 0, 1, top))
    fig.legend(loc="upper center", bbox_to_anchor=(0.5, 1.0), **kw)


def rows(path):
    with open(path) as f:
        return list(csv.DictReader(f))


def stages():
    """Four-step scenario on the mix of six kinds [calc 11-27], workload-bundle-20261127 section 0.2, table
    "노드 크기별 단계": mean CPU to which 16 nodes can be filled with overflowing CPU under 1% of demand, at 6 GiB
    of DRAM per core. 90% is the cap of the calculation."""
    nodes = ["32", "64", "96", "192"]
    vals = {"DRAM only": [25, 25, 26, 27], "+ shared pool": [30, 65, 73, 80], "+ cross-node context switch": [90, 90, 90, 90]}
    fig, ax = plt.subplots(figsize=(COL_W, 1.55), layout="constrained")
    w = 0.26
    for i, ((name, v), c) in enumerate(zip(vals.items(), STAGE)):
        xs = [j + (i - 1) * w for j in range(len(nodes))]
        ax.bar(xs, v, w * 0.92, color=c, label=name, edgecolor="white", linewidth=0.4)
        for x, y in zip(xs, v):
            ax.text(x, y + 1.5, f"{y}", ha="center", va="bottom", fontsize=6, color="#333333")
    ax.set_xticks(range(len(nodes)), [f"{n} cores" for n in nodes])
    ax.set_ylabel("CPU busy when full (%)")
    ax.set_ylim(0, 105)
    ax.yaxis.grid(True, color="#E5E5E5", linewidth=0.5)
    ax.set_axisbelow(True)
    top_legend(fig, ncol=3, handlelength=1.0, columnspacing=1.0)
    fig.savefig(HERE / "fig-stages.pdf")
    plt.close(fig)


def reuse():
    """Where the pages of a step come from [meas 11-28], step-locality-20261128/locality.csv (4 KiB rows)."""
    data = {r["workload"]: r for r in rows(RES / "step-locality-20261128/locality.csv") if r["unit_kib"] == "4"}
    parts = [("New to the VM", lambda r: float(r["first_mean"]) + float(r["present_unseen_mean"]), "#E69F00"),
             ("Previous step", lambda r: float(r["previous_mean"]), "#56B4E9"),
             ("Older steps only", lambda r: float(r["older_only_mean"]), "#0072B2")]
    fig, ax = plt.subplots(figsize=(COL_W, 1.75), layout="constrained")
    labels = [k[1] for k in KINDS][::-1]
    keys = [k[0] for k in KINDS][::-1]
    left = [0.0] * len(keys)
    for name, f, c in parts:
        v = [100 * f(data[k]) for k in keys]
        ax.barh(range(len(keys)), v, left=left, color=c, label=name, edgecolor="white", linewidth=0.5, height=0.7)
        for i, (l, x) in enumerate(zip(left, v)):
            if x >= 9:
                ax.text(l + x / 2, i, f"{x:.0f}", ha="center", va="center", fontsize=6,
                        color="white" if c == "#0072B2" else "#222222")
        left = [a + b for a, b in zip(left, v)]
    ax.set_yticks(range(len(keys)), labels)
    ax.set_xlim(0, 100)
    ax.set_xlabel("Share of the pages a step touches (%)")
    top_legend(fig, ncol=3, handlelength=1.0, columnspacing=0.8)
    fig.savefig(HERE / "fig-reuse.pdf")
    plt.close(fig)


def period():
    """Emptying the DRAM node every N steps and bringing back the last step's pages [sim 11-28],
    step-locality-20261128/periodic-demotion.csv (keep = 1). x: mean DRAM relative to a DRAM node that is never
    emptied; y: added step time with tau = 0.3 (an upper bound)."""
    data = rows(RES / "step-locality-20261128/periodic-demotion.csv")
    order = ["1", "2", "4", "8", "16", "32", "inf"]
    fig, ax = plt.subplots(figsize=(COL_W, 2.0), layout="constrained")
    for key, label, c, m in KINDS:
        pts = {r["period"]: r for r in data if r["workload"] == key and r["keep"] in ("1", "0")
               and (r["keep"] == "1" or r["period"] == "inf")}
        never = float(pts["inf"]["slowdown_tau0.3"])
        xs = [100 * float(pts[n]["dram_vs_never"]) for n in order]
        ys = [100 * (float(pts[n]["slowdown_tau0.3"]) - never) for n in order]
        ax.plot(xs, ys, color=c, marker=m, markersize=3.2, label=label, markeredgewidth=0)
        ax.annotate("N=1", (xs[0], ys[0]), xytext=(3, 0), textcoords="offset points", fontsize=5.5,
                    color="#555555", va="center") if key == "android" else None
        if key == "chain":
            ax.annotate("N=4", (xs[2], ys[2]), xytext=(4, 2), textcoords="offset points", fontsize=5.5,
                        color="#555555")
    ax.set_xlabel("Mean DRAM, % of a never-emptied DRAM node")
    ax.set_ylabel("Added step time (points)")
    ax.set_xlim(0, 103)
    ax.set_ylim(-0.5, 25)
    ax.grid(True, color="#E5E5E5", linewidth=0.5)
    ax.set_axisbelow(True)
    ax.legend(ncol=2, loc="upper right", handlelength=1.5, columnspacing=0.8)
    fig.savefig(HERE / "fig-period.pdf")
    plt.close(fig)


def density():
    """Filling one node (60 cores, 120 logical CPUs, 113-114 GiB for sandboxes) with single-vCPU microVMs until
    memory runs out [meas 11-19]. Per-second node.csv of experiments/footprint/.local/queue/20261118T2014/
    {1-rl-hi,1-swe-hi,1-ci}: memory = cgroup current / budget; CPU = busy jiffies / total jiffies over 30 s."""
    import json
    q = Path.home() / "agent-sandbox-cxl-latest/experiments/footprint/.local/queue/20261118T2014"
    runs = [("1-rl-hi", "RL rollouts"), ("1-swe-hi", "SWE tasks"), ("1-ci", "Code interpreter")]
    fig, axes = plt.subplots(1, 3, figsize=(COL_W, 1.45), layout="constrained", sharey=True)
    for ax, (run, title) in zip(axes, runs):
        steps = json.loads((RES / f"sandbox-footprint-20261118/summary/{run}-steps.json").read_text())
        budget = steps["budget_gib"] * 2**30
        r = rows(q / run / "node.csv")
        live = [int(x["live"]) for x in r]
        mem = [100 * int(x["cg_current"]) / budget for x in r]
        busy = [int(x["busy_jiffies"]) for x in r]
        tot = [int(x["total_jiffies"]) for x in r]
        w = 30
        cpu = [100 * (busy[i] - busy[i - w]) / max(1, tot[i] - tot[i - w]) if i >= w else float("nan")
               for i in range(len(r))]
        ax.plot(live, mem, color="#0072B2", lw=1.0, label="Memory")
        ax.plot(live, cpu, color="#E69F00", lw=0.8, label="CPU")
        ax.set_title(title, pad=2)
        ax.set_ylim(0, 105)
        ax.set_xlim(0, None)
        ax.grid(True, color="#E5E5E5", linewidth=0.5)
        ax.set_axisbelow(True)
        ax.tick_params(axis="x", labelsize=6)
    axes[0].set_ylabel("% of the node")
    fig.supxlabel("Sandboxes running", fontsize=8)
    top_legend(fig, top=0.84, handles=axes[0].get_lines(), labels=["Memory in use", "CPU busy"], ncol=2,
               handlelength=1.4)
    fig.savefig(HERE / "fig-density.pdf")
    plt.close(fig)


def node0():
    """Heavy-command slowdown against the memory the command put on node 0 in the all-DRAM run divided by the
    size of node 0 [meas 11-24], tier-ratio-20261124/commands.csv, same filter as experiments/tier-ratio/plot.py
    fit(): heavy, numa_balancing=2, compared, ref_spread <= 1.2, no n1dram or turn-end conditions."""
    import math
    import statistics
    r = rows(RES / "tier-ratio-20261124/commands.csv")
    num = lambda v: float(v) if v not in ("", "nan", None) else math.nan
    peak = {}
    for x in r:
        if x["condition"] == "dram":
            peak.setdefault((x["workload"], x["idx"]), []).append(num(x["n0_used_peak_mib"]))
    pts = {}
    for x in r:
        if x["class"] != "heavy" or x["condition"] == "dram" or x["mode"] != "2" or "n1dram" in x["condition"] \
                or "-te" in x["condition"] or x["compared"] != "True" or num(x.get("ref_spread", 1)) > 1.2:
            continue
        pts.setdefault((x["workload"], x["condition"], x["idx"], int(x["node0_mib"])), []).append(num(x["slowdown"]))
    xs, ys = [], []
    for (wl, _, idx, n0), v in pts.items():
        p = [a for a in peak.get((wl, idx), []) if not math.isnan(a)]
        v = [a for a in v if not math.isnan(a)]
        if p and v:
            xs.append(statistics.median(p) / n0)
            ys.append(100 * (statistics.median(v) - 1))
    fig, ax = plt.subplots(figsize=(COL_W, 1.7), layout="constrained")
    ax.scatter(xs, ys, s=6, color="#0072B2", alpha=0.35, linewidths=0, label="Heavy command")
    edges = [2 ** (k / 2) for k in range(-8, 9)]
    bx, by = [], []
    for lo, hi in zip(edges, edges[1:]):
        sel = [y for x, y in zip(xs, ys) if lo <= x < hi]
        if len(sel) >= 5:
            bx.append(math.sqrt(lo * hi))
            by.append(statistics.median(sel))
    ax.plot(bx, by, color="#D55E00", lw=1.4, label="Median")
    ax.set_xscale("log", base=2)
    ax.axvline(1, color="#888888", lw=0.6, ls="--")
    ax.axhline(0, color="#888888", lw=0.5)
    ax.set_ylim(-10, max(ys) + 5)
    ax.set_xlabel("Memory the command uses on the DRAM node / its size")
    ax.set_ylabel("Slowdown (%)")
    ax.grid(True, color="#E5E5E5", linewidth=0.5)
    ax.set_axisbelow(True)
    ax.legend(loc="upper left", handlelength=1.2)
    fig.savefig(HERE / "fig-node0.pdf")
    plt.close(fig)
    print(f"node0: {len(xs)} points")


def switch():
    """Cross-node context switch of a 2 GiB VM writing 64 MiB between switches [meas 11-24]. data/switch-medians.csv
    is exported from ~/agent-sandbox-cxl-wt/30e/implementation/virtual_machine/.local/metal/20261124-numa/
    numa-comparison.json (suite numa-time-02, steady cohort: all switches but the first of each trial). One row per
    DRAM-node size, EPT arm, direction, and write target. Bars: mean of those medians; whiskers: their range."""
    import statistics
    data = rows(HERE / "data/switch-medians.csv")
    sizes = [("0", "0"), ("256", "256 MiB"), ("1024", "1 GiB")]
    arms = [("reused", "EPT reused", "#0072B2"), ("empty", "Empty EPT", "#BBBBBB")]
    panels = [("stop_ms", "VM stop (ms)", False), ("reply_ms", "Until guest replies (ms)", False),
              ("ept_faults", "EPT faults afterwards", True)]
    fig, axes = plt.subplots(1, 3, figsize=(COL_W, 1.6), layout="constrained")
    w = 0.4
    for ax, (metric, label, log) in zip(axes, panels):
        for k, (arm, name, color) in enumerate(arms):
            for j, (size, _) in enumerate(sizes):
                vals = [float(r["median"]) for r in data
                        if r["metric"] == metric and r["arm"] == arm and r["node0_mib"] == size]
                mid, lo, hi = statistics.mean(vals), min(vals), max(vals)
                x = j + (k - 0.5) * w
                ax.bar(x, mid, w * 0.92, color=color, edgecolor="white", linewidth=0.4,
                       label=name if j == 0 else None)
                if hi - lo > 0:
                    ax.plot([x, x], [lo, hi], color="#333333", lw=0.6)
                txt = (f"{mid / 1000:.1f}K" if mid >= 1000 else f"{mid:.0f}") if metric != "stop_ms" else f"{mid:.1f}"
                ax.text(x, hi * (1.25 if log else 1.0) + (0 if log else 0.02 * ax.get_ylim()[1]), txt,
                        ha="center", va="bottom", fontsize=5.2, color="#333333")
        ax.set_xticks(range(len(sizes)), [s for _, s in sizes])
        ax.set_title(label, fontsize=6.5, pad=2)
        if log:
            ax.set_yscale("log")
            ax.set_ylim(0.3, 3e5)
        else:
            ax.set_ylim(0, ax.get_ylim()[1] * 1.12)
        ax.yaxis.grid(True, color="#E5E5E5", linewidth=0.5)
        ax.set_axisbelow(True)
        ax.tick_params(axis="x", length=0, labelsize=6)
        ax.tick_params(axis="y", labelsize=6)
    fig.supxlabel("DRAM node size", fontsize=7)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.get_layout_engine().set(rect=(0, 0, 1, 0.88))
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 1.0), ncol=2, handlelength=1.0,
               columnspacing=1.2)
    fig.savefig(HERE / "fig-switch.pdf")
    plt.close(fig)


# ---------------------------------------------------------------------------------------------------------------
# Template figures (11-30): the experiments of paper-plan-20261130 sections 3-5 are not run yet. Each template has
# its axes, conditions, legend, and the one sentence it must show. No data is drawn. Replace each with real data.
# ---------------------------------------------------------------------------------------------------------------
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

COND = {  # one color per condition, kept across all evaluation templates
    "DRAM only": "#BBBBBB", "Fixed ratio": "#56B4E9", "Fixed ratio + switch": "#009E73", "Sys": "#0072B2",
    "Step-driven, no switch": "#0072B2", "Host-side tiering": "#CC79A7", "No move": "#BBBBBB",
    "Switch": "#0072B2", "Snapshot move": "#E69F00", "Copy over 100 GbE (sim.)": "#D55E00",
    "EPT reuse": "#0072B2", "Empty EPT": "#E69F00", "Pre-faulted EPT": "#CC79A7",
}


def _panel(ax, title, xlabel, ylabel, xcats=None, xlim=None, ylim=None, logy=False, logx=False, message=""):
    if xcats:
        ax.set_xticks(range(len(xcats)))
        tilt = len(xcats) > 4 or max(len(c) for c in xcats) > 7
        ax.set_xticklabels(xcats, rotation=30 if tilt else 0, ha="right" if tilt else "center")
        ax.set_xlim(-0.6, len(xcats) - 0.4)
    elif xlim:
        ax.set_xlim(*xlim)
    if logx:
        ax.set_xscale("log")
    if logy:
        ax.set_yscale("log")
    if ylim:
        ax.set_ylim(*ylim)
    elif not logy:
        ax.set_yticks([])  # scale unknown until measured
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    if title:
        ax.set_title(title, loc="left", fontsize=7)
    ax.text(0.5, 0.62, "TEMPLATE", transform=ax.transAxes, ha="center", va="center", fontsize=9,
            color="#BBBBBB", fontweight="bold")
    ax.text(0.5, 0.42, message, transform=ax.transAxes, ha="center", va="center", fontsize=6.5,
            color="#888888", style="italic", wrap=True)


def _legend(fig, items, ncol=4, top=0.84, kind="patch"):
    hs = []
    for lab, col, k in items:
        if k == "line":
            hs.append(Line2D([0], [0], color=col, lw=1.2, label=lab))
        elif k == "dash":
            hs.append(Line2D([0], [0], color=col, lw=1.0, ls="--", label=lab))
        elif k == "band":
            hs.append(Patch(facecolor=col, alpha=0.3, edgecolor="none", label=lab))
        else:
            hs.append(Patch(facecolor=col, edgecolor="none", label=lab))
    fig.get_layout_engine().set(rect=(0, 0, 1, top))
    fig.legend(handles=hs, loc="upper center", bbox_to_anchor=(0.5, 1.0), ncol=ncol, handlelength=1.0,
               columnspacing=1.0)


def _save(fig, name):
    fig.savefig(HERE / name)
    plt.close(fig)


def tmpl_m1():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.55), layout="constrained", width_ratios=[1, 1.2])
    a, b = axes
    _panel(a, "(a) Filling with DRAM only", "Time (min)", "Utilization (%)", xlim=(0, 70), ylim=(0, 100),
           message="memory hits 100%\nwhile CPU stays low")
    a.axvspan(0, 10, color="#EEEEEE", lw=0)
    _panel(b, "(b) Who holds the memory", "", "Share of memory (%)",
           xcats=["Coding", "RL", "TB", "All"], ylim=(0, 100),
           message="idle VMs hold\nmost memory")
    _legend(fig, [("Memory", "#E69F00", "line"), ("CPU", "#0072B2", "line"), ("Working VMs", "#0072B2", "p"),
                  ("Idle > 10 s", "#BBBBBB", "p")], ncol=4)
    _save(fig, "fig-m1-capacity.pdf")


def tmpl_m2():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.6), layout="constrained", width_ratios=[1.15, 1])
    a, b = axes
    _panel(a, "(a) CXL tax by command", "", "Slowdown on CXL (%)",
           xcats=["test", "build", "install", "python", "git", "grep/cat", "edit"],
           message="heavy steps pay;\nlight steps barely")
    _panel(b, "(b) Fixed ratio, kernel tiering", "Time (min)", "Share (%)", xlim=(10, 70), ylim=(0, 100),
           message="idle VMs keep DRAM;\nworking VMs run on CXL")
    _legend(fig, [("DRAM held by idle VMs", "#BBBBBB", "line"), ("Working VMs' memory on CXL", "#D55E00", "line")],
            ncol=2)
    _save(fig, "fig-m2-tiering.pdf")


def tmpl_m3():
    fig, ax = plt.subplots(figsize=(COL_W, 1.45), layout="constrained")
    _panel(ax, "", "Time (s)", "CPU demand (cores)", xlim=(0, 600), ylim=(0, 48),
           message="one host exceeds its 32 cores for seconds\nwhile the other has idle cores")
    ax.axhline(32, color="#222222", lw=0.6, ls="--")
    ax.text(595, 33, "32 cores", ha="right", va="bottom", fontsize=6.5, color="#444444")
    _legend(fig, [("Host A", "#0072B2", "line"), ("Host B", "#E69F00", "line"),
                  ("One-sided overflow", "#D55E00", "band")], ncol=3)
    _save(fig, "fig-m3-overflow.pdf")


def tmpl_m4():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.7), layout="constrained", width_ratios=[1.1, 1])
    a, b = axes
    _panel(a, "(a) Freeing an idle VM", "", "CPU per step (core-ms)",
           xcats=["zswap lz4", "zswap zstd", "Snapshot", "CXL (Sys)"], logy=True, ylim=(0.1, 1e4),
           message="compression and snapshot\npay at step start")
    _panel(b, "(b) Moving a VM", "VM memory (GiB)", "CPU per move (core-ms)", xlim=(1, 16), logx=True,
           logy=True, ylim=(1, 1e5), message="copying grows with size;\nswitch stays small")
    b.set_xticks([1, 4, 16])
    b.set_xticklabels(["1", "4", "16"])
    _legend(fig, [("At step end", "#BBBBBB", "p"), ("At step start", "#D55E00", "p"),
                  ("Copy over 100 GbE", "#D55E00", "line"), ("Snapshot move", "#E69F00", "line"),
                  ("Switch", "#0072B2", "line"), ("Wait recovered per overflow", "#56B4E9", "band")], ncol=3,
            top=0.78)
    _save(fig, "fig-m4-cpu.pdf")


def tmpl_e1():
    fig, ax = plt.subplots(figsize=(COL_W, 1.6), layout="constrained")
    _panel(ax, "", "Bundle", "Sandboxes within bound", xcats=["Main", "Switch"],
           message="Sys fits more sandboxes than\nDRAM only and the fixed-ratio pool")
    conds = ["DRAM only", "Fixed ratio", "Fixed ratio + switch", "Sys"]
    _legend(fig, [(c.replace("Sys", "Sys (ours)"), COND[c], "p") for c in conds], ncol=2, top=0.78)
    _save(fig, "fig-e1-capacity.pdf")


def tmpl_e2():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.6), layout="constrained")
    a, b = axes
    _panel(a, "(a) DRAM held by idle VMs", "Bundle", "GiB", xcats=["Main", "Density"],
           message="near zero with\nstep-driven tiering")
    _panel(b, "(b) Working VMs on CXL", "Bundle", "Share of memory (%)", xcats=["Main", "Density"],
           ylim=(0, 100), message="working VMs get\nthe freed DRAM")
    _legend(fig, [("Fixed ratio", COND["Fixed ratio"], "p"), ("Step-driven", COND["Sys"], "p"),
                  ("Host-side tiering", COND["Host-side tiering"], "p")], ncol=3)
    _save(fig, "fig-e2-tiering.pdf")


def tmpl_e3():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.7), layout="constrained")
    a, b = axes
    _panel(a, "(a) CPU overflow", "Bundle", "Core-seconds", xcats=["Switch", "Main"],
           message="switch removes\nmost of the wait")
    _panel(b, "(b) CPU spent on moves", "Bundle", "Core-seconds", xcats=["Switch", "Main"], logy=True,
           ylim=(0.1, 1e4), message="switch spends far less\nthan it recovers")
    conds = ["No move", "Switch", "Snapshot move", "Copy over 100 GbE (sim.)"]
    _legend(fig, [(c, COND[c], "p") for c in conds], ncol=2, top=0.78)
    _save(fig, "fig-e3-switch.pdf")


def tmpl_e4():
    fig, axes = plt.subplots(1, 3, figsize=(COL_W, 1.55), layout="constrained")
    msgs = ["flat in\nVM size", "a few\ncore-ms", "reuse leaves\nalmost none"]
    ylabs = ["VM stop (ms)", "CPU per switch (core-ms)", "EPT faults after switch"]
    ylims = [(0.1, 1e3), (0.1, 1e4), (1, 1e5)]
    for ax, m, yl, yr in zip(axes, msgs, ylabs, ylims):
        _panel(ax, "", "", yl, xlim=(1, 16), logx=True, logy=True, ylim=yr, message=m)
        ax.set_xticks([1, 4, 16])
        ax.set_xticklabels(["1", "4", "16"])
        ax.yaxis.label.set_size(6.5)
    fig.supxlabel("VM memory (GiB)", fontsize=8)
    _legend(fig, [(c, COND[c], "line") for c in ["EPT reuse", "Empty EPT", "Pre-faulted EPT"]], ncol=3)
    _save(fig, "fig-e4-switch-cost.pdf")


def tmpl_e5():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.75), layout="constrained", width_ratios=[1.4, 1])
    a, b = axes
    _panel(a, "(a) Correctness", "", "Tasks with wrong results",
           xcats=["No move", "Every cmd", "-dest. inval.", "-EPT A/D", "-dirty pages", "-state"],
           message="all steps needed;\nfull protocol correct")
    _panel(b, "(b) Standing cost", "", "Heavy-command time (\u00d7)",
           xcats=["2 MiB", "4 KiB", "4 KiB+PML"], message="small cost of\nstaying movable")
    _save(fig, "fig-e5-correct.pdf")


TEMPLATES = [tmpl_m1, tmpl_m2, tmpl_m3, tmpl_m4, tmpl_e1, tmpl_e2, tmpl_e3, tmpl_e4, tmpl_e5]


if __name__ == "__main__":
    switch()
    stages()
    reuse()
    period()
    density()
    node0()
    for t in TEMPLATES:
        t()
    print("wrote", sorted(p.name for p in HERE.glob("fig-*.pdf")))
