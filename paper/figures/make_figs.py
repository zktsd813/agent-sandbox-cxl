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
# Template figures (12-02): the experiments of the 12-02 experiment-plan deck are not run yet. Each template has
# its axes, conditions, legend, and the one sentence it must show. No data is drawn. Replace each with real data.
# ---------------------------------------------------------------------------------------------------------------
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

COND = {  # one color per condition, kept across all templates (Okabe-Ito)
    "DRAM only": "#BBBBBB", "Keep-alive snapshot": "#E69F00", "Snapshot every wait": "#D55E00",
    "Compression": "#CC79A7", "Fixed DRAM per VM": "#56B4E9", "Host moves whole VM": "#009E73", "Sys": "#0072B2",
    "CXL split per server": "#56B4E9", "Shared pool": "#0072B2",
    "No moves": "#BBBBBB", "VM migration": "#D55E00", "Shadow copy": "#E69F00", "Rebuilt EPT": "#CC79A7",
    "EPT reuse": "#0072B2", "Empty EPT": "#E69F00", "Pre-faulted EPT": "#CC79A7",
}
WORK = {"RL rollout": "#0072B2", "Auto coding": "#009E73", "Coding + person": "#E69F00", "Terminal-Bench": "#CC79A7"}
STATE = {"Command": "#0072B2", "Model wait": "#56B4E9", "User wait": "#BBBBBB"}
FULL_W = 7.0  # both columns of the USENIX template, inches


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



# ---- Motivation (Section 3), one figure per subsection, panels as in the 12-02 experiment-plan deck ----
def tmpl_m1():
    fig, axes = plt.subplots(1, 3, figsize=(FULL_W, 1.7), layout="constrained", width_ratios=[1.2, 1, 1])
    a, b, c = axes
    _panel(a, "(a) Share of VM lifetime", "", "Share (%)",
           xcats=["Coding + person", "Auto coding", "RL rollout", "Terminal-Bench", "Mix"], ylim=(0, 100),
           message="commands take a small share;\nlong user waits only with a person")
    _panel(b, "(b) Wait lengths", "Wait length (s, log)", "Waits shorter than x (%)", xlim=(0.1, 1e4), logx=True,
           ylim=(0, 100), message="model waits fall below a restore;\na person adds a long tail")
    b.axvline(3, color="#222222", lw=0.6, ls="--")
    b.text(3.4, 96, "snapshot restore", fontsize=6, color="#444444", va="top")
    _panel(c, "(c) Filling one server", "VMs on the server", "Share of server in use (%)", xlim=(0, 1),
           ylim=(0, 100), message="memory hits the limit\nwhile most cores are idle")
    c.set_xticks([])
    _legend(fig, [(k, v, "p") for k, v in STATE.items()] + [(k, v, "line") for k, v in WORK.items()]
            + [("Memory used", "#E69F00", "dash"), ("CPU used", "#0072B2", "dash")], ncol=9, top=0.86)
    _save(fig, "fig-m1-waits.pdf")


def tmpl_m2():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.9), layout="constrained", width_ratios=[1, 1.15])
    a, b = axes
    _panel(a, "(a) Free and bring back", "VM memory (GiB)", "Time (s, log)", xlim=(0.5, 8), logx=True,
           logy=True, ylim=(0.01, 100), message="whole-VM methods grow\nwith size; guest stays low")
    a.axhspan(1, 5, color="#56B4E9", alpha=0.2, lw=0)
    a.set_xticks([0.5, 2, 8])
    a.set_xticklabels(["0.5", "2", "8"])
    _panel(b, "(b) Next command", "", "Time \u00f7 DRAM only",
           xcats=["Lazy restore", "Restore first", "Whole VM", "CXL, light", "CXL, heavy"],
           message="restores pay;\nlight commands from CXL barely slow")
    _legend(fig, [("Snapshot to disk", COND["Snapshot every wait"], "line"),
                  ("Compression", COND["Compression"], "line"),
                  ("Host moves whole VM", COND["Host moves whole VM"], "line"),
                  ("Guest moves unused pages", COND["Sys"], "line"), ("Short waits", "#56B4E9", "band")],
            ncol=3, top=0.76)
    _save(fig, "fig-m2-restore.pdf")


def tmpl_m3():
    fig, axes = plt.subplots(1, 3, figsize=(FULL_W, 1.8), layout="constrained", width_ratios=[1.2, 1, 1])
    a, b, c = axes
    _panel(a, "(a) Pages one command touches", "", "Share (%)",
           xcats=["Coding", "RL rollout", "Terminal-Bench"], ylim=(0, 100),
           message="a small set,\nmostly touched recently")
    _panel(b, "(b) Freeing one waiting VM", "VM memory (GiB)", "Core-seconds (log)", xlim=(0.5, 8),
           logx=True, logy=True, ylim=(0.001, 10), message="host moves cost more\nand grow with size")
    b.set_xticks([0.5, 2, 8])
    b.set_xticklabels(["0.5", "2", "8"])
    _panel(c, "(c) Where DRAM goes", "", "Share (%)",
           xcats=["Running VMs'\nmemory on CXL", "DRAM held by\nwaiting VMs"], ylim=(0, 100),
           message="fixed parts strand DRAM;\nthe shared budget follows running VMs")
    c.set_xticklabels(["Running VMs'\nmemory on CXL", "DRAM held by\nwaiting VMs"], rotation=0, ha="center")
    _legend(fig, [("Of VM memory", "#BBBBBB", "p"), ("Touched in recent commands", "#0072B2", "p"),
                  ("Host moves guest memory", COND["Host moves whole VM"], "line"),
                  ("Guest moves unused pages", COND["Sys"], "line"),
                  ("Fixed DRAM per VM", COND["Fixed DRAM per VM"], "p"), ("Shared budget", COND["Sys"], "p")],
            ncol=6, top=0.84)
    _save(fig, "fig-m3-tiering.pdf")


def tmpl_m4():
    fig, axes = plt.subplots(1, 3, figsize=(FULL_W, 1.55), layout="constrained")
    titles = ["(a) Memory, DRAM only", "(b) CPU, DRAM only", "(c) DRAM, with tiering"]
    ylabs = ["Demand \u00f7 memory", "Demand \u00f7 cores", "Demand \u00f7 DRAM"]
    msgs = ["long stretches over,\none server at a time", "short bursts over,\none server at a time",
            "spikes over the DRAM,\ntaking turns"]
    for ax, t, yl, m in zip(axes, titles, ylabs, msgs):
        _panel(ax, t, "Time", yl, xlim=(0, 1), ylim=(0, 1.6), message=m)
        ax.set_xticks([])
        ax.set_yticks([1.0])
        ax.axhline(1.0, color="#222222", lw=0.6, ls="--")
    _legend(fig, [("Server A", "#0072B2", "line"), ("Server B", "#E69F00", "line"),
                  ("Server capacity", "#222222", "dash")], ncol=3, top=0.84)
    _save(fig, "fig-m4-imbalance.pdf")


# ---- Evaluation (Section 6) ----
ONE_SERVER = ["DRAM only", "Keep-alive snapshot", "Snapshot every wait", "Compression", "Fixed DRAM per VM",
              "Host moves whole VM", "Sys"]


def _lab(c):
    return "Sys (ours)" if c == "Sys" else c


def tmpl_e1():
    fig, ax = plt.subplots(figsize=(COL_W, 1.75), layout="constrained")
    _panel(ax, "", "", "VMs within the bound", xcats=[_lab(c) for c in ONE_SERVER],
           message="Sys holds the most;\nsnapshot at every wait the fewest")
    _save(fig, "fig-e1-capacity.pdf")


def tmpl_e2():
    fig, ax = plt.subplots(figsize=(COL_W, 1.6), layout="constrained")
    _panel(ax, "", "Share of user waits (%)", "VMs within the bound", xlim=(0, 100),
           message="snapshots catch up only when long waits dominate;\nSys stays high")
    _legend(fig, [(_lab(c), COND[c], "line") for c in ["Sys", "Keep-alive snapshot", "Host moves whole VM",
                                                        "Compression"]], ncol=2, top=0.78)
    _save(fig, "fig-e2-waits.pdf")


def tmpl_e3():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.7), layout="constrained")
    a, b = axes
    _panel(a, "(a) CPU for memory work", "VM memory (GiB)", "Core-s per hour (log)", xlim=(0.5, 8), logx=True,
           logy=True, ylim=(1, 1e5), message="compression and whole-VM\nmoves grow with size")
    _panel(b, "(b) EPT faults", "VM memory (GiB)", "Faults per hour (log)", xlim=(0.5, 8), logx=True,
           logy=True, ylim=(1, 1e8), message="Sys leaves the EPT\nof the CXL part as is")
    for ax in axes:
        ax.set_xticks([0.5, 2, 8])
        ax.set_xticklabels(["0.5", "2", "8"])
    _legend(fig, [(_lab(c), COND[c], "line") for c in ["Compression", "Host moves whole VM",
                                                        "Keep-alive snapshot", "Sys"]], ncol=2, top=0.78)
    _save(fig, "fig-e3-cpu.pdf")


def tmpl_e4():
    fig, ax = plt.subplots(figsize=(COL_W, 1.6), layout="constrained")
    _panel(ax, "", "", "VMs within the bound",
           xcats=["Sys", "No shared budget", "Host picks pages", "Move all at wait", "Copy on a core", "No disk tier"],
           message="dropping the shared budget or\nthe guest's choice costs the most")
    _save(fig, "fig-e4-ablation.pdf")


def tmpl_e5():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.7), layout="constrained")
    a, b = axes
    conds = ["DRAM only", "CXL split per server", "Shared pool"]
    _panel(a, "(a) Sessions waiting to start", "", "Sessions", xcats=["DRAM only", "Split", "Shared"],
           message="a fixed split stalls\nthe busy server")
    _panel(b, "(b) VMs held", "", "VMs, both servers", xcats=["DRAM only", "Split", "Shared"],
           message="the shared pool lends\nthe idle half")
    _legend(fig, [(c, COND[c], "p") for c in conds], ncol=3)
    _save(fig, "fig-e5-pool.pdf")


def tmpl_e6():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.8), layout="constrained", width_ratios=[1.3, 1])
    a, b = axes
    conds = ["No moves", "VM migration", "Shadow copy", "Rebuilt EPT", "Sys"]
    _panel(a, "(a) Heavy-command slowdown", "", "Time \u00f7 DRAM only", xcats=[_lab(c) for c in conds],
           message="copies land after the burst;\nreuse lands in time")
    _panel(b, "(b) Extra memory held", "", "GiB", xcats=["Shadow copy", "Sys (ours)"],
           message="the shadow doubles\nmemory")
    _save(fig, "fig-e6-switch.pdf")


def tmpl_e7():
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
    _save(fig, "fig-e7-switch-cost.pdf")


def tmpl_e8():
    fig, axes = plt.subplots(1, 2, figsize=(COL_W, 1.75), layout="constrained", width_ratios=[1.4, 1])
    a, b = axes
    _panel(a, "(a) Correctness", "", "Tasks with wrong results",
           xcats=["No move", "Every cmd", "-dest. inval.", "-EPT A/D", "-dirty pages", "-state"],
           message="all steps needed;\nfull protocol correct")
    _panel(b, "(b) Standing cost", "", "Heavy-command time (\u00d7)",
           xcats=["2 MiB", "4 KiB", "4 KiB+PML"], message="small cost of\nstaying movable")
    _save(fig, "fig-e8-correct.pdf")


TEMPLATES = [tmpl_m1, tmpl_m2, tmpl_m3, tmpl_m4, tmpl_e1, tmpl_e2, tmpl_e3, tmpl_e4, tmpl_e5, tmpl_e6,
             tmpl_e7, tmpl_e8]


if __name__ == "__main__":
    # The data figures above (switch, stages, reuse, period, density, node0) read exports from the old
    # ~/agent-sandbox-cxl-latest checkout, deleted 12-02 (kept in git tags); the 12-02 paper uses none of them.
    for t in TEMPLATES:
        t()
    print("wrote", sorted(p.name for p in HERE.glob("fig-*.pdf")))
