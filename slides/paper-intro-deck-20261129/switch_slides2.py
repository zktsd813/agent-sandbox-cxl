"""Slides 17 and 18, abstract versions (11-30, user: too complex)."""
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
NAVY, SKY, GREY, RED, REDSOFT, NAVYSOFT, INK, PAPER = ("#2F5597", "#9DC3E6", "#BFBFBF", "#C00000", "#F4CCCC",
                                                      "#DAE3F3", "#000000", "#FDFDFC")
MONO = "font-family=\"'Courier New', monospace\""


def T(x, y, s, size=24, anchor="middle", weight="400", color=INK, mono=False):
    f = f" {MONO}" if mono else ""
    return f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" font-weight="{weight}" fill="{color}"{f}>{s}</text>'


def rect(x, y, w, h, fill, stroke=INK, sw=2.5, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>'


def arrow(x1, y1, x2, y2, color=INK, sw=3):
    return (f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="{sw}" '
            f'marker-end="url(#ah{color[1:]})"/>')


def markers(*cols):
    return "<defs>" + "".join(
        f'<marker id="ah{c[1:]}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
        f'<path d="M0 0 L10 5 L0 10 z" fill="{c}"/></marker>' for c in cols) + "</defs>"


# ---------------- slide 17 ----------------
b = []
y, h = 150, 110
# wait (not to scale)
b.append(rect(20, y, 280, h, NAVYSOFT, dash="10 7"))
b.append(T(160, y + 48, "Wait", size=26, weight="700"))
b.append(T(160, y + 82, "write back, stage", size=22))
b.append(T(160, y - 20, "model is thinking", size=22, color="#555555"))
# stop: three blocks, 3.5 ms over 900 px
px, x = 900 / 3.5, 320
segs = [("Save on A", 1.2, NAVY, PAPER, "stop, write back, save state"),
        ("Notify", 0.65, GREY, INK, ""),
        ("Restore on B", 1.66, SKY, INK, "invalidate, reuse EPT, load, resume")]
for name, ms, col, tc, sub in segs:
    w = ms * px
    b.append(rect(x, y, w, h, col))
    b.append(T(x + w / 2, y + 48, name, size=26, weight="700", color=tc))
    b.append(T(x + w / 2, y + 84, f"{ms:.1f} ms" if ms != 0.65 else "0.6 ms", size=24, color=tc))
    if sub:
        b.append(T(x + w / 2, y + h + 40, sub, size=21))
    x += w
# bracket over the stop
b.append(f'<path d="M320 {y-14} L320 {y-34} L1220 {y-34} L1220 {y-14}" fill="none" stroke="{RED}" stroke-width="3"/>')
b.append(T(770, y - 48, "VM stopped ≈ 3.5 ms", size=28, weight="700", color=RED))
fig17 = f'<svg width="1240" height="360" viewBox="0 0 1240 360" role="img" aria-label="Timeline: bulk work in the wait, then a 3.5 ms stop made of save on A, notify, and restore on B">{"".join(b)}</svg>'
s17 = f"""<section id="switchtl">
<h2 class="title">Switch Timeline</h2>
<ul class="points">
<li><b>In the wait</b>: write back dirty pages and stage DRAM while the model thinks</li>
<li><b>In the stop</b>: A saves the state; B invalidates, <b>reuses the EPT</b>, and resumes</li>
<li><span style="color:{NAVY}"><b>The VM stops for only about 3.5 ms</b></span></li>
</ul>
<div class="fig">
{fig17}
</div>
<aside>Measured on two servers sharing the CXL device (2026-11-24): a 2 GiB VM with two vCPUs writes 256 MiB between switches and goes back and forth about 400 times; medians over both directions, first switch excluded. The wait block is not to scale: during the model's wait A writes back the pages written so far, publishes the write record, and stages the DRAM node, and B invalidates the listed pages. The stop then handles only what happened since. Save on A, 1.1–1.2 ms: pause vCPUs 0.13, write back pages written since the wait-time pass and publish the record 0.40, release the EPT and write back its region 0.12, read vCPU and device state 0.21, serialize into the pool mailbox 0.31. Notify, about 0.6 ms (0.57–0.73, derived as the total minus both sides because the hosts' clocks differ). Restore on B, about 1.7 ms: read the state 0.33, invalidate pages A wrote 0.45, EPT reuse 0.04, load vCPU and device state 0.58, resume 0.03, guest replies 0.23 later. Total stop 3.3–3.6 ms. Doing the wait-time write-back and invalidation inside the stop took 56.5–59.2 ms. Source: wt/29 .../metal/20261124-merged2/gov-01, v2-time-dirty256-combo-A1. Paper Section 6.5.</aside>
</section>
"""

# ---------------- slide 18 ----------------
b = [markers(NAVY)]
POOL_Y, POOL_H = 90, 230
for x, name in [(40, "Node A"), (1000, "Node B")]:
    b.append(T(x + 100, 40, name, size=26, weight="700"))
    b.append(rect(x, 60, 200, 410, PAPER))
    b.append(rect(x, POOL_Y, 200, POOL_H, SKY))
    b.append(T(x + 100, POOL_Y + 40, "CXL pool", size=24, weight="700"))
    b.append(rect(x + 25, POOL_Y + 70, 150, 60, PAPER, sw=2))
    b.append(T(x + 100, POOL_Y + 108, "VM memory", size=22))
    b.append(rect(x + 25, POOL_Y + 150, 150, 54, NAVYSOFT, sw=2))
    b.append(T(x + 100, POOL_Y + 185, "EPT", size=22))
    b.append(rect(x, 360, 200, 110, GREY))
    b.append(T(x + 100, 422, "local DRAM", size=22))
# same-address line
b.append(f'<line x1="20" y1="{POOL_Y}" x2="1220" y2="{POOL_Y}" stroke="{RED}" stroke-width="2.5" stroke-dasharray="10 7"/>')
b.append(T(620, POOL_Y - 12, "pool at the same address on both nodes: 0x47_8000_0000", size=22, weight="700", color=RED))
# EPT table (one level, simplified)
tx, ty, cw = 380, 150, 240
b.append(T(620, ty - 14, "EPT of the VM (kept in the pool)", size=24, weight="700"))
b.append(rect(tx, ty, cw, 44, NAVYSOFT))
b.append(rect(tx + cw, ty, cw, 44, NAVYSOFT))
b.append(T(tx + cw / 2, ty + 31, "guest page", size=22, weight="700"))
b.append(T(tx + cw * 1.5, ty + 31, "host address", size=22, weight="700"))
rows = [("0x0", "0x47_8000_0000"), ("0x1000", "0x47_8000_1000"), ("0x45_6000", "0x47_8045_6000")]
for i, (g, hpa) in enumerate(rows):
    yy = ty + 44 + i * 48
    b.append(rect(tx, yy, cw, 48, PAPER))
    b.append(rect(tx + cw, yy, cw, 48, PAPER))
    b.append(T(tx + cw / 2, yy + 33, g, size=22, mono=True))
    b.append(T(tx + cw * 1.5, yy + 33, hpa, size=22, weight="700", mono=True, color=NAVY))
# arrows from the table to the VM memory on both nodes
ay = ty + 44 + 2 * 48 + 24
b.append(arrow(tx, ay, 240 + 2, POOL_Y + 100, NAVY))
b.append(arrow(tx + 2 * cw, ay, 1000 + 25 - 2, POOL_Y + 100, NAVY))
b.append(T(620, 410, "Same entries are valid on A and on B", size=24, weight="700", color=NAVY))
fig18 = f'<svg width="1240" height="480" viewBox="0 0 1240 480" role="img" aria-label="Both nodes map the CXL pool at the same address, so the EPT entries, which hold host addresses in the pool, are valid on both">{"".join(b)}</svg>'
s18 = f"""<section id="eptwhy">
<h2 class="title">Why EPT Reuse Works</h2>
<ul class="points">
<li>EPT entries hold <b>host addresses</b> inside the pool</li>
<li>Every node maps the pool at the <b>same address</b>, with each VM at a <b>fixed offset</b></li>
<li><span style="color:{NAVY}"><b>So B runs on A’s EPT as is: no rebuild</b></span></li>
</ul>
<div class="fig">
{fig18}
</div>
<aside>The EPT maps guest-physical to host-physical addresses, and every entry stores a full host address: leaf entries point at guest pages and upper-level entries at the next table page, all inside the pool. Both measured servers map the CXL device at host physical address 0x47_8000_0000 (we had to move a DIMM and remove two CXL cards to align it); the VM's guest memory starts at pool offset 0 and its EPT region at offset 2 GiB (0x48_0000_0000). The table is drawn as one level for clarity; the real EPT has four levels. Because the pool sits at the same address on every node, the same bytes are valid on B; if B mapped the pool elsewhere, every entry would point at B's own DRAM or nothing and the table would have to be rebuilt, which is what an empty EPT costs (about 17,700 faults after a switch). The offsets also never change: the pool is device-DAX, so no host kernel migrates, swaps, or reclaims these pages. On release A gives up the table unchanged; B checks that the upper-level table pages lie inside the VM's EPT region, installs the root, flushes its translation caches, and resumes (30–90 µs). Requires the same pool address, CPU model, microcode, kernel, and hypervisor on all nodes. Paper Section 4.4.</aside>
</section>
"""
(OUT / "switchtl.html").write_text(s17)
(OUT / "eptwhy.html").write_text(s18)
print("ok")
