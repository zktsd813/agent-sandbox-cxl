"""Slides 17 (stop breakdown) and 18 (EPT reuse as a page-table example), 11-30."""
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
NAVY, SKY, GREY, RED, REDSOFT, NAVYSOFT, INK = "#2F5597", "#9DC3E6", "#BFBFBF", "#C00000", "#F4CCCC", "#DAE3F3", "#000000"
MONO = "font-family=\"'Courier New', monospace\""


def T(x, y, s, size=22, anchor="start", weight="400", color=INK, mono=False):
    f = f" {MONO}" if mono else ""
    return f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" font-weight="{weight}" fill="{color}"{f}>{s}</text>'


def rect(x, y, w, h, fill, stroke=INK, sw=2, extra=""):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{extra}/>'


def arrow(x1, y1, x2, y2, color=INK, sw=3):
    return (f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="{sw}" '
            f'marker-end="url(#ah{color[1:]})"/>')


def markers(*cols):
    return "<defs>" + "".join(
        f'<marker id="ah{c[1:]}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
        f'<path d="M0 0 L10 5 L0 10 z" fill="{c}"/></marker>' for c in cols) + "</defs>"


# ---------------- slide 17: where the 3.5 ms goes ----------------
# medians of 399 hops per direction, 2 GiB VM, 2 vCPUs, 256 MiB written between switches, EPT reuse (gov-01 A1)
rows = [("On A (source)", None, None),
        ("Stop vCPUs", 0.13, NAVY),
        ("Write back pages written since the wait", 0.40, RED),
        ("Release EPT, write back its region", 0.12, NAVY),
        ("Save vCPU and device state", 0.21, NAVY),
        ("Put the state in the pool mailbox", 0.31, NAVY),
        ("Between hosts", None, None),
        ("Notify B (derived)", 0.65, GREY),
        ("On B (destination)", None, None),
        ("Receive and read the state", 0.33, SKY),
        ("Invalidate pages A wrote", 0.45, RED),
        ("Reuse EPT: check, install root", 0.04, SKY),
        ("Load vCPU and device state", 0.58, SKY),
        ("Resume vCPUs", 0.03, SKY),
        ("Until the guest replies", 0.23, SKY)]
X0, PX, RH = 470, 200, 31          # bar start, pixels per ms, row height
b = [markers(INK)]
t, y = 0.0, 40
for name, ms, col in rows:
    if ms is None:
        b.append(T(10, y + 22, name, size=22, weight="700"))
    else:
        b.append(T(30, y + 21, name, size=20))
        w = max(4, ms * PX)
        b.append(rect(X0 + t * PX, y + 4, w, RH - 9, col, sw=1.5))
        b.append(T(X0 + t * PX + w + 8, y + 21, f"{ms:.2f}", size=19))
        t += ms
    y += RH
total = t
b.append(f'<line x1="{X0}" y1="{y + 6}" x2="{X0 + 3.6 * PX}" y2="{y + 6}" stroke="{INK}" stroke-width="2"/>')
for ms in [0, 1, 2, 3]:
    b.append(f'<line x1="{X0 + ms * PX}" y1="{y + 6}" x2="{X0 + ms * PX}" y2="{y + 14}" stroke="{INK}" stroke-width="2"/>')
    b.append(T(X0 + ms * PX, y + 36, str(ms), size=20, anchor="middle"))
b.append(T(X0 + 3.6 * PX + 10, y + 36, "ms", size=20))
b.append(f'<line x1="{X0 + total * PX}" y1="30" x2="{X0 + total * PX}" y2="{y + 6}" stroke="{RED}" stroke-width="2" stroke-dasharray="8 6"/>')
b.append(T(X0 + total * PX - 6, 26, "VM runs again: ≈3.5 ms", size=22, weight="700", color=RED, anchor="end"))
fig17 = f'<svg width="1240" height="{y + 50}" viewBox="0 0 1240 {y + 50}" role="img" aria-label="Waterfall of the work inside the 3.5 ms VM stop, on the source, between hosts, and on the destination">{"".join(b)}</svg>'
s17 = f"""<section id="switchtl">
<h2 class="title">Switch Stop: Where the 3.5 ms Goes</h2>
<ul class="points">
<li><b>On A</b>: stop the VM, write back the last writes, release the EPT, save the state</li>
<li><b>On B</b>: invalidate those pages, <b>reuse the EPT</b>, load the state, resume</li>
<li><span style="color:{NAVY}"><b>Bulk write-back and DRAM staging run during the wait, before the stop</b></span></li>
</ul>
<div class="fig">
{fig17}
</div>
<aside>Measured on two servers sharing the CXL device (2026-11-24): a 2 GiB VM with two vCPUs writes 256 MiB between switches and goes back and forth about 400 times; bars are medians over both directions (first switch excluded). Before the stop, during the wait, A already wrote back the pages written so far, published the write record, and staged the DRAM node; B already invalidated the listed pages. The stop handles only what happened since. On A (the old "export", about 1.1–1.2 ms): pause the vCPUs; write back the cache lines of pages written since the wait-time pass and publish their list with an epoch; release the EPT unchanged and write back its table region (the processor sets accessed/dirty bits outside the dirty logs); read vCPU registers and device state from KVM and Firecracker; serialize it (packet about 26 KB with the write record) into the pool mailbox. Between hosts: B is notified over the network; this time is derived as total minus the two sides because the hosts' clocks differ (0.57–0.73 ms). On B (the old "import" plus resume): read the packet; invalidate the pages in the new write record and the EPT region; check the EPT's upper levels and install its root (EPT reuse, about 0.04 ms); load vCPU registers and device state; resume; the guest answers about 0.22 ms later. Total stop 3.3–3.6 ms (median per direction). Doing the wait-time write-back and invalidation inside the stop instead took 56.5–59.2 ms. With an empty EPT the stop was similar (4.2–4.4 ms in this run) but about 17,700 EPT faults followed. Source: wt/29 .../metal/20261124-merged2/gov-01, v2-time-dirty256-combo-A1. Paper Section 6.5.</aside>
</section>
"""

# ---------------- slide 18: EPT reuse as a page-table walk ----------------
b = [markers(INK, NAVY, RED)]
# nodes
for x, name in [(40, "Node A"), (870, "Node B")]:
    b.append(rect(x, 10, 330, 92, "#FDFDFC", sw=2.5))
    b.append(T(x + 14, 40, name, size=24, weight="700"))
    b.append(T(x + 14, 68, "pool at 0x47_8000_0000", size=20, mono=True))
    b.append(T(x + 14, 92, "EPT root = 0x48_0000_0000", size=20, mono=True))
b.append(arrow(205, 102, 160, 178, INK))
b.append(arrow(1035, 102, 215, 182, NAVY))
b.append(T(620, 116, "same root, same bytes", size=22, weight="700", color=NAVY, anchor="middle"))
# EPT region
b.append(rect(20, 170, 1200, 210, NAVYSOFT, sw=2))
b.append(T(32, 370, "EPT pages: pool offset +2 GiB  (HPA 0x48_0000_0000)", size=20, weight="700"))
tables = [("PML4 @ 0x48_0000_0000", "[0] → 0x48_0000_1000"),
          ("PDPT @ 0x48_0000_1000", "[0] → 0x48_0000_2000"),
          ("PD @ 0x48_0000_2000", "[2] → 0x48_0000_3000"),
          ("PT @ 0x48_0000_3000", "[0x56] → 0x47_8045_6000")]
TW, TX0, TG = 274, 36, 22
for i, (hdr, entry) in enumerate(tables):
    x = TX0 + i * (TW + TG)
    b.append(rect(x, 186, TW, 150, "#FDFDFC"))
    b.append(T(x + 10, 212, hdr, size=17, weight="700", mono=True))
    b.append(rect(x + 8, 226, TW - 16, 30, "#FDFDFC", sw=1))
    b.append(T(x + 16, 248, "[ ] → ...", size=17, mono=True, color="#7F7F7F"))
    b.append(rect(x + 8, 262, TW - 16, 34, REDSOFT, stroke=RED, sw=2))
    b.append(T(x + 12, 286, entry, size=16, weight="700", mono=True, color=RED))
    b.append(rect(x + 8, 302, TW - 16, 28, "#FDFDFC", sw=1))
    b.append(T(x + 16, 322, "[ ] → ...", size=17, mono=True, color="#7F7F7F"))
    if i < 3:
        b.append(arrow(x + TW - 10, 279, x + TW + TG + 4, 214, RED, sw=2.5))
# guest memory region
b.append(rect(20, 410, 1200, 120, SKY, sw=2))
b.append(T(32, 520, "Guest memory: pool offset +0  (HPA 0x47_8000_0000)", size=20, weight="700"))
gx = TX0 + 3 * (TW + TG)
b.append(rect(gx - 10, 424, 290, 62, "#FDFDFC", stroke=RED, sw=2.5))
b.append(T(gx, 450, "guest page GPA 0x45_6000", size=17, weight="700", mono=True))
b.append(T(gx, 474, "at HPA 0x47_8045_6000", size=17, weight="700", mono=True, color=RED))
b.append(arrow(gx + 150, 300, gx + 150, 422, RED, sw=2.5))
fig18 = f'<svg width="1240" height="540" viewBox="0 0 1240 540" role="img" aria-label="Page-table walk for one guest page; every entry holds an absolute host physical address inside the pool, so both nodes can use the same table">{"".join(b)}</svg>'
s18 = f"""<section id="eptwhy">
<h2 class="title">Why EPT Reuse Needs Fixed Pool Addresses</h2>
<ul class="points">
<li>Every EPT entry holds an <b>absolute host physical address</b>: of the next table or of the guest page</li>
<li>All nodes map the pool at the <b>same address</b>; each VM’s memory and EPT sit at <b>fixed offsets</b></li>
<li><span style="color:{NAVY}"><b>So B runs on A’s table as is; at any other address, every entry would need rewriting</b></span></li>
</ul>
<div class="fig">
{fig18}
</div>
<aside>The pool base and offsets are those of the measured two-server setup (2026-11-24): the device is mapped at host physical address 0x47_8000_0000 on both servers (we had to move a DIMM and remove two CXL cards to align it), the VM's 2 GiB of guest memory starts at pool offset 0, its EPT region (16 MiB) at offset 2 GiB = 0x48_0000_0000, and its metadata 16 MiB after that. The table pages and indices in the walk are an example: guest-physical address 0x45_6000 uses PML4 entry 0, PDPT entry 0, PD entry 2, PT entry 0x56, and the leaf points to pool base + 0x45_6000. Because every entry, upper level and leaf, stores a full host physical address, the table is valid only where the pool sits at that address. If B mapped the pool elsewhere, the entries would point at B's own DRAM or at nothing, and B would have to rebuild or rewrite the whole table, which is what an empty EPT costs (about 17,700 faults after a switch). The offsets must also never change: the pool is exposed as device-DAX, so no host kernel migrates, swaps, or reclaims these pages behind the table. On release, A gives up the table without changing a byte; B checks that every upper-level table page lies inside the VM's EPT region and has no cycle, installs the root, flushes its translation caches, and resumes (30–90 µs). Requires the same pool address, CPU model, microcode, kernel, and hypervisor on all nodes. Paper Section 4.4.</aside>
</section>
"""
(OUT / "switchtl.html").write_text(s17)
(OUT / "eptwhy.html").write_text(s18)
print("ok", round(total, 2))
