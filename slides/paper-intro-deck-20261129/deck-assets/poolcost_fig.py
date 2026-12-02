import csv, statistics as st, random
from collections import defaultdict
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
rows = list(csv.DictReader(open("/home/ijkim/agent-sandbox-cxl-latest/experiments/step-locality/.local/reset/reset-vm.csv")))
lam = defaultdict(list)
for r in rows:
    if r["period"] != "4" or r["keep"] != "1": continue
    f = lambda c: float(r[c]); steps = f("steps")
    if not steps: continue
    act = f("active_s") / steps
    sd = 0.3 * f("step_cxl_share") + f("fetched_pages_step") * 0.4e-6 / act
    added_per_hour = sd * f("active_s") / f("seconds") * 3600
    freed = f("mean_present_gib") - f("mean_dram_gib")
    if freed > 0: lam[r["workload"]].append(added_per_hour / freed)
kinds = [("desk-slow", "Desktop"), ("swe4x4", "RL group"), ("android", "Android"),
         ("web", "Browser"), ("chain", "Long\ncoding"), ("tb2rec", "Terminal-\nBench")]
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 15, "axes.spines.top": False,
                     "axes.spines.right": False, "axes.linewidth": 1.2})
fig, ax = plt.subplots(figsize=(10, 5.2), dpi=200, layout="constrained")
random.seed(1)
for i, (k, name) in enumerate(kinds):
    v = lam[k]
    xs = [i + random.uniform(-0.18, 0.18) for _ in v]
    ax.scatter(xs, v, s=36, color="#2F5597", alpha=0.75, edgecolor="white", linewidth=0.6, zorder=3)
    m = st.median(v)
    ax.plot([i - 0.3, i + 0.3], [m, m], color="#C00000", lw=3, zorder=4, label="Median" if i == 0 else None)
    ax.text(i + 0.33, m, f"{m:.0f}" if m >= 10 else f"{m:.1f}", va="center", fontsize=13, color="#C00000")
    print(name, len(v), round(m, 1), round(min(v), 1), round(max(v), 1))
ax.set_yscale("log")
from matplotlib.ticker import FixedLocator, FixedFormatter
ax.yaxis.set_major_locator(FixedLocator([1, 10, 100, 1000, 10000]))
ax.yaxis.set_major_formatter(FixedFormatter(["1", "10", "100", "1,000", "10,000"]))
ax.yaxis.set_minor_formatter(FixedFormatter([]))
ax.set_ylim(0.2, 3e4)
ax.set_xticks(range(len(kinds)), [n for _, n in kinds])
ax.set_xlabel("VM kind (one dot = one VM)")
ax.set_ylabel("Step time added per GiB of DRAM freed\n(seconds per hour, log scale)")
ax.legend(loc="upper left", frameon=False, fontsize=14)
ax.yaxis.grid(True, color="#E5E5E5", lw=0.8)
ax.set_axisbelow(True)
fig.savefig("/tmp/claude-1001/-home-ijkim-agent-sandbox-cxl/604dcbbc-4840-4322-ba41-563a76a4e763/scratchpad/deck-assets/fig-poolcost.png")
