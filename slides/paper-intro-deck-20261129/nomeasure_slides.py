"""Slides 17, 21, 22 without measured numbers (11-30, user: remove all measured results; expected shapes are OK)."""
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
NAVY, SKY, GREY, RED, NAVYSOFT, INK, PAPER = "#2F5597", "#9DC3E6", "#BFBFBF", "#C00000", "#DAE3F3", "#000000", "#FDFDFC"


def T(x, y, s, size=24, anchor="middle", weight="400", color=INK):
    return f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" font-weight="{weight}" fill="{color}">{s}</text>'


def rect(x, y, w, h, fill, stroke=INK, sw=2.5, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>'


EXP = "Expected shape, synthesized for illustration; not measured. "

# ---------------- 17: switch timeline, no numbers ----------------
b, y, h = [], 150, 110
b.append(rect(20, y, 280, h, NAVYSOFT, dash="10 7"))
b.append(T(160, y + 48, "Wait", size=26, weight="700"))
b.append(T(160, y + 82, "write back, stage", size=22))
b.append(T(160, y - 20, "model is thinking", size=22, color="#555555"))
x = 320
for name, w, col, tc, sub in [("Save on A", 330, NAVY, PAPER, "stop, write back, save state"),
                              ("Notify B", 200, GREY, INK, ""),
                              ("Restore on B", 370, SKY, INK, "invalidate, reuse EPT, load, resume")]:
    b.append(rect(x, y, w, h, col))
    b.append(T(x + w / 2, y + 64, name, size=26, weight="700", color=tc))
    if sub:
        b.append(T(x + w / 2, y + h + 40, sub, size=21))
    x += w
b.append(f'<path d="M320 {y-14} L320 {y-34} L1220 {y-34} L1220 {y-14}" fill="none" stroke="{RED}" stroke-width="3"/>')
b.append(T(770, y - 48, "VM stopped: a few ms", size=28, weight="700", color=RED))
fig = f'<svg width="1240" height="360" viewBox="0 0 1240 360" role="img" aria-label="Timeline: bulk work in the wait, then a short stop made of save on A, notify B, and restore on B">{"".join(b)}</svg>'
(OUT / "switchtl.html").write_text(f"""<section id="switchtl">
<h2 class="title">Switch Timeline</h2>
<ul class="points">
<li><b>In the wait</b>: write back dirty pages and stage DRAM while the model thinks</li>
<li><b>In the stop</b>: A saves the state; B invalidates, <b>reuses the EPT</b>, and resumes</li>
<li><span style="color:{NAVY}"><b>The VM stops only while the state moves</b></span></li>
</ul>
<div class="fig">
{fig}
</div>
<aside>{EXP}Block widths are not to scale. During the model's wait, A writes back the pages written so far, publishes the write record, and stages the DRAM node; B invalidates the listed pages. The stop then handles only what happened since. Save on A: pause the vCPUs, write back pages written since the wait-time pass and publish their list, release the EPT and write back its region, read vCPU and device state, and put it in the pool mailbox. Notify B. Restore on B: read the state, invalidate the pages A wrote, reuse the EPT (check and install its root), load vCPU and device state, resume. The stop is expected to take a few milliseconds and not to grow with VM size; this will be measured again (paper Section 6.5).</aside>
</section>
""")

# ---------------- 21: switch results, expected shapes ----------------
b = []
panels = [("VM stop", [("EPT reuse", 60, NAVY), ("Empty EPT", 70, GREY)]),
          ("Time until the guest replies", [("EPT reuse", 120, NAVY), ("Empty EPT", 200, GREY)]),
          ("EPT faults after a switch", [("EPT reuse", 6, NAVY), ("Empty EPT", 260, GREY)])]
for i, (title, bars) in enumerate(panels):
    x0 = 30 + i * 410
    b.append(T(x0 + 170, 36, title, size=24, weight="700"))
    b.append(f'<line x1="{x0+30}" y1="60" x2="{x0+30}" y2="340" stroke="{INK}" stroke-width="3"/>')
    b.append(f'<line x1="{x0+30}" y1="340" x2="{x0+330}" y2="340" stroke="{INK}" stroke-width="3"/>')
    for j, (lab, hgt, col) in enumerate(bars):
        bx = x0 + 70 + j * 140
        b.append(rect(bx, 340 - hgt, 100, hgt, col))
        b.append(T(bx + 50, 374, lab, size=21))
fig = f'<svg width="1240" height="390" viewBox="0 0 1240 390" role="img" aria-label="Expected: similar short stops; EPT reuse replies sooner and leaves almost no EPT faults">{"".join(b)}</svg>'
(OUT / "switchresult.html").write_text(f"""<section id="switchresult">
<h2 class="title">Cross-node Context Switch: Results</h2>
<ul class="points">
<li>VM stop: <b>a few ms</b>, whatever the VM size</li>
<li>EPT reuse: <b>almost no EPT faults</b> after a switch, so the guest replies sooner</li>
<li>Every injected coherence fault caught; switched tasks give <b>the same results</b></li>
</ul>
<div class="fig">
{fig}
</div>
<aside>{EXP}Bars show the expected direction only, without values. With EPT reuse the destination runs on the table the source built, so the guest touches its memory without EPT faults; with an empty EPT the stop is similar but every first access faults afterwards, so the guest replies later. Correctness is judged by task results: SWE tasks switched before every command should give the same return codes and patches, and removing any write-back or invalidation step should change results. All of this will be measured again (paper Sections 6.5 and 6.6).</aside>
</section>
""")

# ---------------- 22: environment only ----------------
b = []
for x, name in [(60, "Host A"), (760, "Host B")]:
    b.append(rect(x, 20, 420, 190, PAPER))
    b.append(T(x + 210, 56, name, size=26, weight="700"))
    for r in range(2):
        for c in range(8):
            b.append(rect(x + 30 + c * 32, 80 + r * 32, 24, 24, PAPER, sw=1.5))
    b.append(T(x + 140, 172, "32 cores", size=22))
    b.append(rect(x + 300, 80, 96, 110, GREY))
    b.append(T(x + 348, 128, "DRAM", size=22, weight="700"))
    b.append(T(x + 348, 156, "116 GiB", size=20))
    b.append(f'<line x1="{x+210}" y1="210" x2="{x+210 if x < 400 else x+210}" y2="270" stroke="{INK}" stroke-width="3"/>')
b.append(rect(270, 270, 700, 100, SKY))
b.append(T(620, 312, "CXL device: 64 GiB shared pool", size=26, weight="700"))
b.append(T(620, 346, "same address on both hosts, no coherence between them", size=22))
b.append(f'<line x1="270" y1="240" x2="270" y2="270" stroke="{INK}" stroke-width="0"/>')
fig = f'<svg width="1240" height="390" viewBox="0 0 1240 390" role="img" aria-label="Two hosts with 32 cores and 116 GiB DRAM each, connected to one shared 64 GiB CXL device">{"".join(b)}</svg>'
(OUT / "expsetup.html").write_text(f"""<section id="expsetup">
<h2 class="title">Experiment Plan: Setup</h2>
<ul class="points">
<li>Two hosts sharing one <b>CXL device</b> without coherence</li>
<li>Three workloads that run <b>real commands in their original images</b>: long coding, RL groups, Terminal-Bench</li>
<li><b>Scenario runs</b> fill both hosts until memory is full; <b>microbenchmarks</b> test one mechanism</li>
</ul>
<div class="fig">
{fig}
</div>
<aside>Environment and plan only; no results. Hosts: two servers, one NUMA node each (32 cores, SMT off, 116 GiB of DRAM for guests), sharing a 64 GiB region of one CXL device mapped at the same physical address on both, with no hardware coherence between hosts. Workloads (user, 11-30: only traces that run real commands in real images): long coding sessions from SWE-bench Multilingual with up to eight tasks chained per VM; RL groups of eight siblings replaying the same SWE trace; Terminal-Bench 2.0 tasks in their own images with real terminal commands. Desktop, browser, and Android are left out until their real applications can be replayed. The four bundles (main, density, pool, switch) are being redefined from these three workloads; their mixes are not decided yet. Scenario runs: every VM starts from a snapshot restore, a finished session's slot starts the next session at once, VMs are added until memory is full, the first 10 minutes are discarded and the next 60 measured. Microbenchmarks: one or a few VMs, one condition changed at a time. Paper Section 6.1.</aside>
</section>
""")
print("ok")
