"""Experiment-plan slides: one experiment per slide, sketch figures without numbers (11-30)."""
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
NAVY, SKY, GREY, RED, REDSOFT, NAVYSOFT, INK = "#2F5597", "#9DC3E6", "#BFBFBF", "#C00000", "#F4CCCC", "#DAE3F3", "#000000"


def T(x, y, s, size=24, anchor="middle", weight="400", color=INK, rot=None, italic=False):
    tr = f' transform="rotate({rot} {x} {y})"' if rot is not None else ""
    st = ' font-style="italic"' if italic else ""
    return (f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" font-weight="{weight}" '
            f'fill="{color}"{tr}{st}>{s}</text>')


def axes(x0, y0, w, h, ylabel, xlabel=None, title=None):
    """x0,y0 = top-left of plot area."""
    s = [f'<line x1="{x0}" y1="{y0}" x2="{x0}" y2="{y0+h}" stroke="{INK}" stroke-width="3"/>',
         f'<line x1="{x0}" y1="{y0+h}" x2="{x0+w}" y2="{y0+h}" stroke="{INK}" stroke-width="3"/>',
         T(x0 - 22, y0 + h / 2, ylabel, rot=-90)]
    if xlabel:
        s.append(T(x0 + w / 2, y0 + h + 70, xlabel))
    if title:
        s.append(T(x0 + w / 2, y0 - 22, title, size=26, weight="700"))
    return "".join(s)


def rect(x, y, w, h, fill, stroke=INK, sw=2, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>'


def line(pts, color, sw=5, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    p = " ".join(f"{x},{y}" for x, y in pts)
    return f'<polyline points="{p}" fill="none" stroke="{color}" stroke-width="{sw}" stroke-linejoin="round"{d}/>'


def legend(x, y, items, gap=36):
    s, cx = [], x
    for lab, col, kind in items:
        if kind == "line":
            s.append(f'<line x1="{cx}" y1="{y-8}" x2="{cx+36}" y2="{y-8}" stroke="{col}" stroke-width="5"/>')
        else:
            s.append(rect(cx, y - 22, 28, 28, col))
        s.append(T(cx + 46, y, lab, size=22, anchor="start"))
        cx += 46 + len(lab) * 12.5 + gap
    return "".join(s)


def svg(w, h, body, label):
    return (f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{label}">'
            f'{body}</svg>')


def slide(sid, title, run, look, msg, fig, notes):
    return f"""<section id="{sid}">
<h2 class="title">{title}</h2>
<ul class="points">
<li><b>Run</b>: {run}</li>
<li><b>Look at</b>: {look}</li>
<li><span style="color:{NAVY}"><b>{msg}</b></span></li>
</ul>
<div class="fig">
{fig}
</div>
<aside>{notes}</aside>
</section>
"""


SKETCH = "Sketch of the expected result: no data yet, no numbers. "
slides = {}

# ---------------- setup: bundle composition ----------------
kinds = [("Long coding", NAVY), ("RL groups", SKY), ("Desktop", GREY), ("Browser", NAVYSOFT),
         ("Terminal-Bench", REDSOFT), ("Android", RED)]
bundles = [("Main", [45, 20, 15, 10, 8, 2], "all four problems"), ("Density", [70, 0, 30, 0, 0, 0], "added capacity"),
           ("Pool", [50, 50, 0, 0, 0, 0], "memory imbalance"), ("Switch", [0, 0, 70, 0, 0, 30], "CPU imbalance")]
b = [legend(150, 30, [(k, c, "box") for k, c in kinds[:3]], gap=40), legend(150, 74, [(k, c, "box") for k, c in kinds[3:]], gap=40)]
x0, bw, y = 150, 720, 120
for name, mix, shows in bundles:
    b.append(T(x0 - 20, y + 46, name, size=26, anchor="end", weight="700"))
    cx = x0
    for (k, c), v in zip(kinds, mix):
        if v:
            b.append(rect(cx, y, bw * v / 100, 64, c))
            cx += bw * v / 100
    b.append(T(x0 + bw + 30, y + 44, shows, size=26, anchor="start", weight="700", color=NAVY))
    y += 104
b.append(T(x0 + bw / 2, y + 20, "Share of VMs", size=22, color="#555555"))
slides["expsetup"] = f"""<section id="expsetup">
<h2 class="title">Experiment Plan: Setup</h2>
<ul class="points">
<li>Two hosts: <b>32 cores</b> and <b>116 GiB DRAM</b> each, sharing <b>64 GiB of CXL</b></li>
<li><b>Six measured agent workloads</b>, mixed into <b>four bundles</b></li>
<li><b>Scenario runs</b> fill both hosts until memory is full; <b>microbenchmarks</b> test one mechanism</li>
</ul>
<div class="fig">
{svg(1240, 530, "".join(b), "Four bundles as stacked bars of VM shares by workload")}
</div>
<aside>Plan from docs/results/paper-plan-20261130 and e2e-scenario-20261130; none of these runs has been done yet. Hosts: bud05 and bud04, NUMA node 0 each (32 cores, SMT off, 116 GiB for guests), one shared 64 GiB CXL region: 3.6 GiB of DRAM per core, so all four bundles run out of memory before CPU. Each workload was replayed alone on one host and recorded every second (host CPU and host memory): long coding = SWE-bench Multilingual with up to 8 tasks chained per VM (100 VMs, 25 repositories); RL groups = 40 traces × 8 siblings with model waits ×4 (assumed); desktop = OSWorld-Verified, 168 VMs; browser = WebArena/VisualWebArena human demos, 120; Terminal-Bench 2.0, 85 tasks; Android = AndroidWorld, 3 groups of 8 emulators without GPU. Bars: share of VMs per workload, main 45/20/15/10/8/2, density 70/30, pool 50/50, switch 70/30 (desktop/Android); the ratios are assumptions. Android (2% of VMs) makes 73% of the main bundle's CPU imbalance; RL siblings placed together make 38% of its memory imbalance. Scenario runs: snapshot restore for every VM, a finished session's slot starts the next session at once, VMs added until measured memory is full, first 10 minutes discarded, next 60 measured. Paper Section 6.1.</aside>
</section>
"""

# ---------------- motivation 1 ----------------
b = [axes(110, 60, 560, 340, "Utilization", "Time", "Two hosts, DRAM only")]
b.append(rect(112, 60, 70, 338, "#EEEEEE", stroke="none", sw=0))
b.append(T(147, 430, "warm-up", size=20, color="#555555"))
b.append(f'<line x1="112" y1="80" x2="670" y2="80" stroke="{INK}" stroke-width="2" stroke-dasharray="10 8"/>')
b.append(T(676, 88, "100%", size=22, anchor="start"))
b.append(line([(112, 390), (170, 250), (230, 150), (290, 96), (330, 82), (670, 82)], RED))
b.append(line([(112, 395), (170, 345), (230, 330), (290, 318), (350, 330), (410, 312), (470, 326), (530, 314), (590, 328), (670, 318)], NAVY))
b.append(legend(150, 520, [("Memory", RED, "line"), ("CPU", NAVY, "line")]))
b.append(axes(920, 60, 220, 340, "Memory held", None, "Who holds it"))
b.append(rect(985, 80, 100, 250, GREY))
b.append(rect(985, 330, 100, 68, NAVY))
b.append(legend(840, 520, [("Idle > 10 s", GREY, "box"), ("Working", NAVY, "box")]))
slides["planm1"] = slide("planm1", "Motivation 1: Memory as the First Limit",
                         "fill both hosts with the main bundle, using DRAM only",
                         "memory at 100% while CPU stays low; who holds that memory",
                         "Memory runs out first, and idle VMs hold most of it",
                         svg(1240, 530, "".join(b), "Sketch: memory line rising to 100 percent while CPU stays low; most memory held by idle VMs"),
                         SKETCH + "Scenario run with DRAM only, VMs added until memory is full. Metrics: VMs at full memory, mean CPU utilization, memory held by VMs idle for over 10 s (CPU under 0.1 for over 10 s), also by workload. If CPU passes 60% before memory fills, the premise fails. Already measured elsewhere: in container replays, 78–98% of the memory a sandbox kept through a wait went untouched for over 10 s; a single-node microVM replay ran out of memory with 9–20% of hardware threads busy. Paper Section 3.1.")

# ---------------- motivation 2 ----------------
b = [axes(110, 60, 520, 340, "Slowdown on CXL", None, "By command kind")]
cmds = [("test", 300, RED), ("build", 260, RED), ("install", 190, RED), ("git", 26, NAVY), ("grep", 18, NAVY), ("edit", 14, NAVY)]
for i, (c, hgt, col) in enumerate(cmds):
    x = 135 + i * 82
    b.append(rect(x, 398 - hgt, 56, hgt, col))
    b.append(T(x + 28, 432, c, size=22))
b.append(T(240, 480, "heavy", size=24, weight="700", color=RED))
b.append(T(490, 480, "light", size=24, weight="700", color=NAVY))
b.append(axes(900, 60, 260, 340, "Host DRAM", None, "Fixed ratio, guest tiering"))
b.append(rect(965, 80, 120, 230, GREY))
b.append(rect(965, 310, 120, 88, NAVY))
b.append(legend(830, 520, [("Idle VMs", GREY, "box"), ("Working VMs", NAVY, "box")]))
slides["planm2"] = slide("planm2", "Motivation 2: CXL Tax and Idle VMs’ DRAM",
                         "every VM keeps 78% in DRAM and 22% in CXL, with guest tiering",
                         "which commands slow down on CXL, and who holds the DRAM",
                         "Heavy steps need DRAM, but idle VMs keep it",
                         svg(1240, 530, "".join(b), "Sketch: heavy commands slow down on CXL, light ones barely; most host DRAM held by idle VMs"),
                         SKETCH + "Left, per command kind: slowdown with memory in CXL against DRAM. Earlier measurements already show heavy commands (tests, builds) 23–86% slower and light ones 1–9% slower on this device. Right: from the fixed-ratio scenario run (78% DRAM, 22% CXL per VM, guest kernel tiering, no moves): DRAM held by idle VMs against working VMs over the measured hour, and the share of working VMs' memory that sits in CXL. Guest tiering moves pages only when its own DRAM node runs low and cannot see that the host is short of DRAM. Needs the guest to see the CXL node as a slower tier (HMAT, being checked). Paper Section 3.3.")

# ---------------- motivation 3 ----------------
b = [axes(150, 60, 900, 360, "CPU demand (cores)", "Time")]
b.append(f'<line x1="152" y1="170" x2="1050" y2="170" stroke="{INK}" stroke-width="2" stroke-dasharray="10 8"/>')
b.append(T(1058, 178, "32 cores", size=22, anchor="start"))
b.append(rect(470, 62, 120, 356, REDSOFT, stroke="none", sw=0))
b.append(line([(152, 300), (250, 280), (350, 250), (420, 220), (470, 150), (520, 110), (560, 130), (590, 175), (650, 240), (760, 260), (860, 230), (960, 250), (1050, 240)], NAVY))
b.append(line([(152, 330), (250, 320), (350, 340), (420, 330), (470, 350), (520, 345), (560, 340), (590, 330), (650, 325), (760, 300), (860, 320), (960, 310), (1050, 330)], SKY))
b.append(T(530, 100 - 18, "overflow", size=24, weight="700", color=RED))
b.append(legend(300, 530, [("Host A", NAVY, "line"), ("Host B", SKY, "line"), ("One host over, other has idle cores", REDSOFT, "box")]))
slides["planm3"] = slide("planm3", "Motivation 3: One-Sided CPU Overflow",
                         "fill DRAM and CXL with the main bundle; no moves",
                         "one host above 32 cores while the other has idle cores",
                         "Bursts overflow one host for seconds while the other has room",
                         svg(1240, 530, "".join(b), "Sketch: host A briefly exceeds 32 cores while host B stays below"),
                         SKETCH + "Same fixed-ratio scenario run with DRAM and CXL full. CPU demand = cores used plus waiting vCPUs, per host per second. Metrics: share of seconds with one-sided overflow (one host has waiting vCPUs while the other has at least four idle cores), how long each overflow lasts, and which commands were running. Already measured: with 115 VMs, too few to fill memory, no second exceeded 31 busy cores. If the full run shows under 1%, it is repeated with the switch bundle. Placement at creation cannot prevent these bursts: 40% of sandboxes that used several cores first did so after a quarter of their lifetime. Paper Section 3.4.")

# ---------------- motivation 4 ----------------
b = [T(455, 40, "When the CPU is spent", size=26, weight="700")]
rows = [("Compression", "decompress"), ("Snapshot", "restore"), ("CXL", None)]
for i, (name, what) in enumerate(rows):
    y = 80 + i * 120
    b.append(T(210, y + 44, name, size=24, anchor="end", weight="700"))
    b.append(rect(230, y, 150, 64, NAVYSOFT))
    b.append(rect(380, y, 150, 64, "#FDFDFC"))
    b.append(rect(530, y, 150, 64, NAVYSOFT))
    if what:
        b.append(rect(534, y + 8, 44, 48, RED, sw=0))
        b.append(T(588, y + 98, what, size=20, color=RED, anchor="start"))
    else:
        b.append(T(605, y + 98, "read in place", size=20, color=NAVY))
for x, lab in [(305, "Step"), (455, "Wait"), (605, "Next step")]:
    b.append(T(x, 450, lab, size=22))
b.append(axes(860, 60, 300, 340, "CPU per move", "VM size", "Moving a VM"))
b.append(line([(862, 360), (1000, 250), (1160, 90)], RED))
b.append(line([(862, 380), (1000, 300), (1160, 170)], GREY))
b.append(line([(862, 392), (1000, 391), (1160, 390)], NAVY))
b.append(legend(780, 530, [("Copy", RED, "line"), ("Snapshot", GREY, "line"), ("Switch", NAVY, "line")], gap=28))
slides["planm4"] = slide("planm4", "Motivation 4: CPU to Free and Move Memory",
                         "measure the CPU each method spends, and when it spends it",
                         "CPU at the next step start; CPU per move as VMs grow",
                         "Compression and snapshots pay at step start; copies grow with size",
                         svg(1240, 530, "".join(b), "Sketch: compression and snapshot spend CPU at the next step start, CXL reads in place; copy and snapshot moves grow with VM size, switch stays flat"),
                         SKETCH + "Left: freeing an idle VM's memory. Compression (zswap, lz4 or zstd) and snapshots spend little CPU in the wait, but the pages must be decompressed or restored before the next step reads them, so the CPU lands at step start, when bursts gather on a full host. CXL pages are read in place; only a heavy step's pages move to DRAM. Metrics: compression ratio and CPU per page on real sandbox memory, snapshot write and restore CPU, CXL demotion and promotion CPU; how much of the restore CPU falls inside an overflow in the full run. Right: CPU per move against VM size for copying over 100 GbE, snapshot moves, and the switch, compared with the vCPU wait one overflow could recover. Already measured: copying a 1 GiB VM over the network stopped it for 773 ms. Paper Section 3.4.")

# ---------------- evaluation 1 ----------------
b = [axes(170, 50, 760, 360, "Sandboxes within +5%")]
conds = [("DRAM only", GREY, 120), ("Fixed ratio", SKY, 210), ("Fixed ratio", NAVYSOFT, 255), ("Step-driven", NAVY, 300)]
subs = ["", "", "+ switch", "+ switch"]
for i, ((c, col, hgt), sub) in enumerate(zip(conds, subs)):
    x = 220 + i * 180
    b.append(rect(x, 408 - hgt, 110, hgt, col))
    b.append(T(x + 55, 446, c, size=22))
    if sub:
        b.append(T(x + 55, 474, sub, size=22))
for i, lab in [(1, "pool"), (2, "switch"), (3, "tiering")]:
    xa, xb = 220 + (i - 1) * 180 + 55, 220 + i * 180 + 55
    b.append(T((xa + xb) / 2, 408 - conds[i][2] - 24, f"+ {lab}", size=24, weight="700", color=RED))
slides["plane1"] = slide("plane1", "Evaluation 1: Sandboxes at Equal Slowdown",
                         "four conditions, two bundles, hosts filled until memory is full",
                         "how many sandboxes fit before heavy commands slow down by 5%",
                         "Step-driven tiering with switches fits the most sandboxes",
                         svg(1240, 530, "".join(b), "Sketch: four bars for DRAM only, fixed ratio, fixed ratio plus switch, step-driven plus switch, with the gain of each step marked"),
                         SKETCH + "The headline result. Conditions: DRAM only; fixed ratio (every VM 78% DRAM, 22% CXL, guest kernel tiering, set at creation, Pond plus TPP style; the strongest baseline); fixed ratio plus switch; step-driven tiering plus switch. Slowdown = mean time of heavy commands (tests, builds, installs) against an uncontended DRAM-only run; the +5% bound is an assumption. Each condition runs at full memory and is rerun with 15% fewer VMs if it exceeds the bound. The gaps read as: pool over DRAM only, switch over fixed ratio, step-driven tiering over fixed ratio plus switch. Not yet decided by the user: whether every VM shares the pool, this headline metric, and the strongest baseline. Paper Section 6.2.")

# ---------------- evaluation 2 ----------------
b = [axes(330, 50, 560, 360, "Host DRAM")]
for i, (name, idle, work) in enumerate([("Fixed ratio", 250, 88), ("Step-driven", 60, 278)]):
    x = 420 + i * 230
    b.append(rect(x, 70, 140, idle, GREY))
    b.append(rect(x, 70 + idle, 140, work, NAVY))
    b.append(T(x + 70, 446, name, size=24, weight="700"))
b.append(legend(380, 520, [("Held by idle VMs", GREY, "box"), ("Used by working VMs", NAVY, "box")]))
slides["plane2"] = slide("plane2", "Evaluation 2: DRAM for Working VMs",
                         "fixed ratio vs. step-driven tiering at the same VM count, no moves",
                         "DRAM held by idle VMs against DRAM used by working VMs",
                         "Step-driven tiering gives idle VMs’ DRAM to working VMs",
                         svg(1240, 530, "".join(b), "Sketch: with step-driven tiering, little DRAM stays with idle VMs and most goes to working VMs"),
                         SKETCH + "Main and density bundles, at the VM count where the fixed-ratio pool fills; host-side tiering is an optional third condition. Metrics, one per table: DRAM held by idle VMs (time average), share of working VMs' memory in CXL, heavy-command slowdown, CPU spent on demotion and promotion, slowdown in the first 2 s after a wait. The value of step-driven tiering is the DRAM it frees, not speed. The earlier step-driven prototype measurements were withdrawn. Paper Section 6.3.")

# ---------------- evaluation 3 ----------------
b = [axes(170, 50, 900, 360, "Core-seconds")]
conds = [("No move", 300, 0), ("Switch", 60, 14), ("Snapshot move", 150, 170), ("Copy, 100 GbE", 150, 240)]
for i, (c, wait, move) in enumerate(conds):
    x = 230 + i * 215
    b.append(rect(x, 408 - wait, 70, wait, RED))
    if move:
        b.append(rect(x + 76, 408 - move, 70, move, GREY))
    b.append(T(x + 73, 446, c, size=22))
b.append(legend(330, 520, [("CPU wait above capacity", RED, "box"), ("CPU spent on moves", GREY, "box")]))
slides["plane3"] = slide("plane3", "Evaluation 3: CPU Overflow Relief",
                         "switch bundle at full memory: no move, switch, snapshot move, copy",
                         "CPU wait above capacity, and CPU spent on moves",
                         "Switches remove most of the wait for little CPU",
                         svg(1240, 530, "".join(b), "Sketch: switch leaves little CPU wait and spends little CPU; snapshot and copy moves spend much more"),
                         SKETCH + "Rule: when a host's CPU demand exceeds its cores, move the VM using the most CPU to a host with idle cores and free DRAM. Switch bundle (desktop 70, Android 30) and main bundle at full memory. Metrics, one per table: CPU wait above capacity (core-seconds), heavy-command slowdown, CPU spent on moves (source and destination), number of moves. Copying over 100 GbE is simulated from measured CPU per GiB; snapshot moves need free DRAM on the destination. Paper Section 6.4.")

# ---------------- evaluation 4 ----------------
b = [axes(130, 60, 440, 340, "VM stop", "VM size", "Stop time")]
b.append(line([(132, 370), (350, 368), (570, 366)], NAVY))
b.append(line([(132, 350), (350, 270), (570, 120)], GREY))
for x, lab in [(132, "1 GiB"), (350, "4"), (570, "16")]:
    b.append(T(x, 432, lab, size=22))
b.append(axes(800, 60, 360, 340, "EPT faults after switch", None, "Faults"))
for i, (c, hgt, col) in enumerate([("Reuse", 8, NAVY), ("Empty", 300, RED), ("Pre-faulted", 8, GREY)]):
    x = 830 + i * 115
    b.append(rect(x, 398 - hgt, 80, hgt, col))
    b.append(T(x + 40, 432, c, size=22))
b.append(legend(150, 530, [("EPT reuse", NAVY, "line"), ("Pre-faulted EPT", GREY, "line")]))
slides["plane4"] = slide("plane4", "Evaluation 4: Cost of One Switch",
                         "one VM of 1–16 GiB; 64 VMs switching back and forth",
                         "VM stop as the VM grows, and EPT faults after arrival",
                         "A switch takes a few ms, whatever the VM size",
                         svg(1240, 530, "".join(b), "Sketch: stop time stays flat with EPT reuse and grows with pre-faulting; an empty EPT leaves many faults"),
                         SKETCH + "Microbenchmark. VM of 1, 4, or 16 GiB with 1, 2, or 4 vCPUs, and 64 VMs switched back and forth. EPT handling: reuse, empty EPT, or pre-faulted before resume (KVM_PRE_FAULT_MEMORY, not built yet). Metrics: VM stop and its breakdown, decision to resume, CPU per switch on source and destination, EPT faults after arrival. Already measured: with 64 VMs the median VM stop was 5.4–6.6 ms and a switch took 302 ms from decision to resume; EPT reuse cut post-switch faults from about 17,700 with an empty table to 1–16. Paper Section 6.5.")

# ---------------- evaluation 5 ----------------
b = [axes(150, 50, 600, 360, "Tasks with wrong results", None, "Correctness")]
for i, (c, hgt, col) in enumerate([("Full", 0, NAVY), ("−inval.", 220, RED), ("−EPT", 220, RED), ("−dirty", 220, RED), ("−state", 220, RED)]):
    x = 180 + i * 115
    if hgt:
        b.append(rect(x, 408 - hgt, 76, hgt, col))
    else:
        b.append(T(x + 38, 396, "0", size=26, weight="700", color=NAVY))
    b.append(T(x + 38, 446, c, size=22))
b.append(axes(930, 50, 260, 360, "Heavy-command time", None, "Staying movable"))
b.append(rect(960, 160, 90, 248, GREY))
b.append(rect(1080, 150, 90, 258, NAVY))
b.append(T(1005, 446, "2 MiB", size=22))
b.append(T(1125, 446, "4 KiB+PML", size=22))
slides["plane5"] = slide("plane5", "Evaluation 5: Correctness and Standing Cost",
                         "switch before every SWE command; drop one protocol step at a time",
                         "wrong task results, and the cost of keeping every VM movable",
                         "Every step is needed, and staying movable costs little",
                         svg(1240, 530, "".join(b), "Sketch: no wrong results with the full protocol, wrong results when any step is dropped; small cost of 4 KiB pages with dirty logging"),
                         SKETCH + "Correctness is judged only by SWE task results (return codes and patches) against runs without switches. Dropped steps: destination invalidation, EPT accessed/dirty write-back, dirty-page write-back, state write-back. Already measured: without source write-back the destination read stale data in about 43% of written lines; Gin, PHP-CS-Fixer, and MicroPython runs with mid-task switches gave identical results. The rare first-switch corruption (about 1 in 260 hops) must be fixed first. Standing cost: heavy-command time with 4 KiB mappings and always-on dirty logging (PML) against 2 MiB without logging, plus pool management memory and snapshot restore time. Paper Section 6.6.")

for sid, html in slides.items():
    (OUT / f"{sid}.html").write_text(html)
print(sorted(slides))
