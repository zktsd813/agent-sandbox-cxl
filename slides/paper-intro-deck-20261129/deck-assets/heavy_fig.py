import csv, math, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
R = "/home/ijkim/agent-sandbox-cxl-latest/docs/results/pv-demote-20261125/campaign"
rows = [r for r in csv.DictReader(open(R + "/tax-runs.csv")) if r["condition"] == "C"]
pts = []
for r in rows:
    v = r["vs_A"]
    if v in ("", "nan") or int(r["heavy_n"]) == 0: continue
    pts.append((100 * float(v), r["workload"], r["node0_mib"]))
pts.sort()
vals = [p[0] for p in pts]
print(len(vals), "median", round(statistics.median(vals), 2), "faster", sum(v < 0 for v in vals), "max", pts[-1])
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 16, "axes.spines.top": False,
                     "axes.spines.right": False, "axes.linewidth": 1.2})
fig, ax = plt.subplots(figsize=(6.6, 5.4), dpi=200, layout="constrained")
colors = ["#2F5597" if v >= 0 else "#9DC3E6" for v, w, _ in pts]
ax.bar(range(len(vals)), vals, color=colors, width=0.8, edgecolor="#000000", linewidth=0.4)
ax.axhline(0, color="#000000", lw=1.2)
ax.axhline(2.7, color="#C00000", lw=2, ls="--")
ax.text(1, 2.7 + 0.8, "CPU-weighted mean +2.7%", color="#C00000", fontsize=15, va="bottom")
ax.axhline(statistics.median(vals), color="#595959", lw=2, ls=":")
ax.text(24, statistics.median(vals) - 0.8, f"median {statistics.median(vals):+.1f}%", color="#595959", fontsize=15, va="top")
ax.set_xticks([])
ax.set_xlabel(f"{len(vals)} runs (trace × DRAM node size), sorted")
ax.set_ylabel("Heavy-command time vs.\nLinux tiering (%)")
ax.yaxis.grid(True, color="#E5E5E5", lw=0.8)
ax.set_axisbelow(True)
fig.savefig("/tmp/claude-1001/-home-ijkim-agent-sandbox-cxl/604dcbbc-4840-4322-ba41-563a76a4e763/scratchpad/deck-assets/fig-heavy-slide.png")
