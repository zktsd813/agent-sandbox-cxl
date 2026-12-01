#!/usr/bin/env python3
"""Measured step-tiering comparison from two-host steady runs (one metric per table).

usage: measured.py DRAM_RUN LABEL=RUN [LABEL=RUN ...]
RUN is a run directory (or its parent with one run inside). Steady window = steady_start + 10 s .. session_cutoff.
Tables:
  host DRAM held by all VMs (GiB, time mean and max), and relative to the first labelled run
  host DRAM if node 0 were never returned (each VM life keeps its highest host DRAM; a lower bound)
  host DRAM held by working / waiting VMs (waiting split by wait so far <2 s, 2-10 s, >=10 s)
  CXL share of working VMs' memory (host view)
  heavy-command time ratio vs the DRAM run (commands >= 1 s there; plain sum and DRAM-CPU-weighted)
  first command after a boundary op vs the DRAM run
  boundary cost: guest wall core-s, pages demoted / returned, daemon and Firecracker CPU
  cold share (kernel-count runs): node-0 pages idle since the previous count / pages scanned
  guest promotions (pgpromote_success) and demotions (pgdemote_kswapd)
  guest node 0 per VM: kernel / anon / page cache
"""
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

GIB = 1024


def load(path):
    p = Path(path)
    if not (p / "events.jsonl").exists():
        p = next(x.parent for x in p.glob("*/events.jsonl"))
    ev = [json.loads(l) for l in (p / "events.jsonl").read_text().splitlines() if l.strip()]
    res = json.loads((p / "results.json").read_text()) if (p / "results.json").exists() else {}
    return p, ev, res


def window(ev):
    t0 = next(e["s"] for e in ev if e["event"] == "steady_start") + 10
    cut = next((e["s"] for e in ev if e["event"] == "session_cutoff"), max(e["s"] for e in ev))
    return t0, cut


def commands(ev):
    out = {}
    for e in ev:
        if e["event"] == "command":
            out[(e["vm"], e.get("session_id"), e.get("source"), e.get("source_index"), e.get("index"))] = e
    return out


def memory(ev):
    t0, cut = window(ev)
    ends = defaultdict(list)
    for e in ev:
        if e["event"] == "command":
            ends[e["vm"]].append(e["s"])
    for v in ends:
        ends[v].sort()
    acc = defaultdict(float)
    n = 0
    peak = 0.0
    hwm = {}  # highest host DRAM of each VM life so far (what a VMM that never returns node 0 would hold)
    for e in ev:
        if e["event"] != "resource":
            continue
        for h, row in e["hosts"].items():
            for name, r in (row.get("vms") or {}).items():
                k = (h, name, r.get("pid"))
                hwm[k] = max(hwm.get(k, 0.0), r.get("dram_mib", 0) / GIB)
        if not t0 <= e["s"] <= cut:
            continue
        n += 1
        tot = 0.0
        for h, row in e["hosts"].items():
            for name, r in (row.get("vms") or {}).items():
                vm = int(str(name).removeprefix("vm-"))
                d, c = r.get("dram_mib", 0) / GIB, r.get("cxl_mib", 0) / GIB
                acc["never_returned"] += hwm[(h, name, r.get("pid"))]
                tot += d
                if r.get("executing"):
                    k = "work"
                else:
                    prev = [x for x in ends.get(vm, []) if x <= e["s"]]
                    w = e["s"] - prev[-1] if prev else 0
                    k = "wait<2" if w < 2 else ("wait2-10" if w < 10 else "wait>=10")
                acc[k + "_dram"] += d
                acc[k + "_cxl"] += c
                acc[k + "_n"] += 1
        acc["total"] += tot
        peak = max(peak, tot)
    return {k: v / n for k, v in acc.items()}, peak


def heavy(dram_cmds, cmds):
    keys = [k for k in cmds if k in dram_cmds and dram_cmds[k]["exec_s"] >= 1.0
            and cmds[k].get("rc") == dram_cmds[k].get("rc")]
    if not keys:
        return None, None, 0
    plain = sum(cmds[k]["exec_s"] for k in keys) / sum(dram_cmds[k]["exec_s"] for k in keys)
    wsum = sum(dram_cmds[k].get("cpu_s") or 0 for k in keys)
    weighted = (sum((cmds[k]["exec_s"] / dram_cmds[k]["exec_s"]) * (dram_cmds[k].get("cpu_s") or 0) for k in keys) / wsum
                if wsum else None)
    return plain, weighted, len(keys)


def after_boundary(ev, dram_cmds):
    last_b = {}
    for e in ev:
        if e["event"] == "boundary":
            last_b[e["vm"]] = e.get("finished_s")
    # first command of each VM that started after a boundary op of that VM
    bounds = defaultdict(list)
    for e in ev:
        if e["event"] == "boundary":
            bounds[e["vm"]].append(e.get("finished_s") or 0)
    num = den = 0.0
    n = 0
    for k, c in commands(ev).items():
        start = c["finished_s"] - c["exec_s"]
        b = [x for x in bounds.get(c["vm"], []) if x <= start]
        if not b or k not in dram_cmds:
            continue
        prev = [x for x in bounds[c["vm"]] if x <= start]
        # is this the first command after the latest boundary?
        others = [d for kk, d in commands(ev).items() if kk[0] == c["vm"] and prev[-1] <= d["finished_s"] - d["exec_s"] < start]
        if others:
            continue
        num += c["exec_s"]
        den += dram_cmds[k]["exec_s"]
        n += 1
    return (num / den if den else None), n


def costs(ev):
    b = [e for e in ev if e["event"] == "boundary"]
    wall = sum((e.get("guest_wall_ns") or 0) for e in b) / 1e9
    dem = sum(e.get("pages_demoted") or 0 for e in b) * 4 / 1024 / 1024
    ret = sum(e.get("pages_returned") or 0 for e in b) * 4 / 1024 / 1024
    idle = [e.get("idle") or {} for e in b if e.get("action") in ("idle", "count")]
    mark = sum(int(x.get("mark_ns", 0)) for x in idle) / 1e9
    scanned = sum(int(x.get("scanned", 0)) for x in idle)
    idle_p = sum(int(x.get("idle", 0)) for x in idle)
    p = next((e for e in ev if e["event"] == "pass"), {})
    cs = p.get("core_seconds", {})
    fc = sum(h.get("allocated_core_busy_s", 0) for h in cs.values())  # fc_cpu_s misses exited VMs on the peer
    daemon = sum(h.get("daemon_cpu_s", 0) for h in cs.values())
    sys_cpu = sum(e.get("guest_system_cpu_ns") or 0 for e in b) / 1e9
    inflate = sum(e.get("balloon_inflate_ns") or 0 for e in b) / 1e9
    discard = sum(e.get("balloon_discard_host_ns") or 0 for e in b) / 1e9
    late = sum(e.get("late_start_s") or 0 for e in b)
    # free page reporting counters are cumulative per VM life; take the last value of each
    rep = {}
    for e in b:
        if "report_pages" in e:
            rep[(e["vm"], e.get("generation"))] = e
    rep_gib = sum(int(e["report_pages"]) for e in rep.values()) * 4 / 1024 / 1024
    rep_s = sum(int(e["report_ns"]) for e in rep.values()) / 1e9
    rep_host_s = sum(int(e["report_host_ns"]) for e in rep.values()) / 1e9
    rep_calls = sum(int(e["report_calls"]) for e in rep.values())
    rep_bad = sum(int(e["report_rejects"]) + int(e["report_errors"]) for e in rep.values())
    cmds = [e for e in ev if e["event"] == "command"]
    return dict(report_gib=rep_gib, report_s=rep_s, report_host_s=rep_host_s, report_calls=rep_calls, report_bad=rep_bad,
                n_cmds=len(cmds), cmd_cpu_s=sum(e.get("cpu_s") or 0 for e in cmds), ops=len(b), guest_wall_s=wall, demoted_gib=dem, returned_gib=ret, mark_s=mark,
                sys_cpu_s=sys_cpu, inflate_s=inflate, discard_host_s=discard, late_s=late,
                cold_share=(idle_p / scanned if scanned else None), fc_cpu_s=fc, daemon_cpu_s=daemon)


def node0_split(ev):
    """Guest view of node 0 per VM (MiB, mean over guest_mem samples in the steady window): kernel / anon / page cache."""
    t0, cut = window(ev)
    acc, n = defaultdict(float), 0
    for e in ev:
        if e["event"] != "guest_mem" or not t0 <= e["s"] <= cut:
            continue
        z = e["data"]["nodes_kib"].get("0")
        if not z:
            continue
        a, f = z.get("AnonPages", 0), z.get("FilePages", 0)
        acc["kernel"] += z.get("MemUsed", 0) - a - f
        acc["anon"] += a
        acc["file"] += f
        n += 1
    return {k: v / n / 1024 for k, v in acc.items()} if n else {}


def vmstat(ev):
    first, last = {}, {}
    for e in ev:
        if e["event"] != "guest_mem":
            continue
        k = (e["vm"], e.get("generation"))
        first.setdefault(k, e)
        last[k] = e
    tot = defaultdict(int)
    for k in last:
        a, b = first[k]["data"]["vmstat"], last[k]["data"]["vmstat"]
        for x in ("pgpromote_success", "pgdemote_kswapd", "workingset_refault_file", "numa_miss", "pgpromote_candidate",
                  "numa_hint_faults", "allocstall_normal", "allocstall_movable", "pgdemote_direct"):
            tot[x] += b.get(x, 0) - a.get(x, 0)
    # page counts to GiB; hint faults and allocation stalls stay counts
    return {k: (v if k in ("numa_hint_faults", "allocstall_normal", "allocstall_movable") else v * 4 / 1024 / 1024)
            for k, v in tot.items()}


def management(ev, res):
    boots, nodes, reserved = {}, defaultdict(list), []
    for e in ev:
        if e["event"] == "guest_mem" and (boot := e["data"].get("boot_memory")):
            boots.setdefault((e["vm"], e.get("generation")), boot)
    for boot in boots.values():
        if "kernel_reserved_kib" in boot:
            reserved.append(boot["kernel_reserved_kib"] / 1024)
        for node, zone in boot["zones_pages"].items():
            present, managed = zone["present"], zone["managed"]
            nodes[node].append((present, managed, (present-managed)*boot["page_bytes"]/(1<<20),
                                present*64/(1<<20)))
    slots = [p["meta_slot"][2] for p in res.get("profiles", []) if p.get("meta_slot")]
    return nodes, reserved, slots


def main():
    dpath, *rest = sys.argv[1:]
    runs = [("DRAM", dpath)] + [tuple(x.split("=", 1)) for x in rest]
    data = []
    overhead = {}
    for label, path in runs:
        p, ev, res = load(path)
        mem, peak = memory(ev)
        data.append((label, p, ev, mem, peak))
        overhead[label] = management(ev, res)
    dram_cmds = commands(data[0][2])
    ref = data[1][3]["total"] if len(data) > 1 else data[0][3]["total"]
    print("runs:")
    for label, p, *_ in data:
        print(f"  {label:14} {p}")
    print("\n## host DRAM held by all VMs (GiB): time mean / max / mean relative to", data[1][0] if len(data) > 1 else "DRAM")
    for label, p, ev, mem, peak in data:
        print(f"  {label:14} {mem['total']:7.2f} {peak:7.2f} {mem['total'] / ref:6.2f}")
    print("\n## host DRAM if node 0 were never returned (GiB, time mean of each VM life's highest host DRAM so far; a lower bound)")
    for label, p, ev, mem, peak in data:
        print(f"  {label:14} {mem.get('never_returned', 0):7.2f}")
    print("\n## host DRAM held by working / waiting VMs (GiB, time mean); VM count in brackets")
    for label, p, ev, mem, peak in data:
        cells = [f"{k}: {mem.get(k + '_dram', 0):6.2f} ({mem.get(k + '_n', 0):4.1f})" for k in ("work", "wait<2", "wait2-10", "wait>=10")]
        print(f"  {label:14} " + "  ".join(cells))
    print("\n## CXL share of working VMs' memory (host view)")
    for label, p, ev, mem, peak in data:
        d, c = mem.get("work_dram", 0), mem.get("work_cxl", 0)
        print(f"  {label:14} {c / (d + c) if d + c else float('nan'):6.3f}")
    print("\n## heavy commands (>= 1 s in DRAM run, same rc): time ratio vs DRAM (plain / DRAM-CPU-weighted, commands)")
    for label, p, ev, mem, peak in data[1:]:
        pl, w, n = heavy(dram_cmds, commands(ev))
        print(f"  {label:14} {pl if pl else float('nan'):6.3f} {w if w else float('nan'):6.3f} {n}")
    print("\n## first command after a boundary op: time ratio vs DRAM (commands)")
    for label, p, ev, mem, peak in data[1:]:
        r, n = after_boundary(ev, dram_cmds)
        print(f"  {label:14} {r if r else float('nan'):6.3f} {n}")
    print("\n## boundary cost and CPU")
    for label, p, ev, mem, peak in data:
        c = costs(ev)
        print(f"  {label:14} ops {c['ops']:5d} guest wall {c['guest_wall_s']:7.2f} s  late starts {c['late_s']:6.2f} s  "
              f"guest sys CPU {c['sys_cpu_s']:6.2f}  balloon inflate {c['inflate_s']:6.2f}  host discard {c['discard_host_s']:6.2f} s  mark {c['mark_s']:6.2f} s  "
              f"demoted {c['demoted_gib']:6.2f} GiB  returned {c['returned_gib']:7.2f} GiB  "
              f"VM cores busy {c['fc_cpu_s']:8.1f}  commands {c['n_cmds']} (guest CPU {c['cmd_cpu_s']:.1f})  daemon CPU {c['daemon_cpu_s']:6.1f} core-s  cold share {c['cold_share']}  "
              f"reported {c['report_gib']:6.2f} GiB in {c['report_calls']} calls, guest {c['report_s']:6.2f} s, host {c['report_host_s']:6.2f} s, failed {c['report_bad']}")
    print("\n## guest page moves (GiB): promoted / promotion candidates / kswapd demoted / direct demoted / file refault")
    for label, p, ev, mem, peak in data:
        v = vmstat(ev)
        print(f"  {label:14} {v.get('pgpromote_success', 0):7.2f} {v.get('pgpromote_candidate', 0):7.2f} {v.get('pgdemote_kswapd', 0):7.2f} "
              f"{v.get('pgdemote_direct', 0):7.2f} {v.get('workingset_refault_file', 0):7.2f}")
    print("\n## new allocations that missed node 0 (GiB, guest numa_miss) / hint faults / allocation stalls")
    for label, p, ev, mem, peak in data:
        v = vmstat(ev)
        print(f"  {label:14} {v.get('numa_miss', 0):7.2f} {v.get('numa_hint_faults', 0):9.0f} {v.get('allocstall_normal', 0) + v.get('allocstall_movable', 0):7.0f}")
    print("\n## guest node 0 per VM (MiB, time mean): kernel (used - anon - page cache) / anon / page cache")
    for label, p, ev, mem, peak in data:
        z = node0_split(ev)
        if z:
            print(f"  {label:14} {z['kernel']:6.0f} {z['anon']:6.0f} {z['file']:6.0f}")
    print("\n## guest boot memory, mean per VM")
    print(f"  {'Run':14} {'Node':>4} {'VMs':>4} {'Present pages':>14} {'Managed pages':>14} {'Unmanaged MiB':>14} {'Memmap est. MiB':>15}")
    for label, (nodes, reserved, slots) in overhead.items():
        for node, samples in sorted(nodes.items()):
            present, managed, unmanaged, memmap = map(mean, zip(*samples))
            print(f"  {label:14} {node:>4} {len(samples):4d} {present:14.0f} {managed:14.0f} {unmanaged:14.2f} {memmap:15.2f}")
        if reserved:
            print(f"  {label:14} kernel boot reserved {mean(reserved):.2f} MiB per VM ({len(reserved)} samples)")
    print("\n## host CXL lane extents, mean reserved MiB per VM")
    for label, (nodes, reserved, slots) in overhead.items():
        if slots:
            print(f"  {label:14} EPT 16.00  metadata {mean(slots)-16:.2f}  total {sum(slots)} MiB across {len(slots)} VMs")
    print("\n## node-0 pages not accessed since the previous count, at 2 s into a wait (count runs): share / mean GiB per counted VM / counts")
    for label, p, ev, mem, peak in data:
        idle = [e.get("idle") or {} for e in ev if e["event"] == "boundary" and e.get("action") == "count"]
        idle = [x for x in idle if int(x.get("scanned", 0))]
        if idle:
            sc = sum(int(x["scanned"]) for x in idle)
            il = sum(int(x["idle"]) for x in idle)
            print(f"  {label:14} {il / sc:6.3f} {il / len(idle) * 4 / 1024 / 1024:7.3f} {len(idle)}")


if __name__ == "__main__":
    main()
