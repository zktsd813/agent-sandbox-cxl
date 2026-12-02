#!/usr/bin/env python3
"""Compact per-GiB table from dban.py --json outputs. Usage: dbsum.py LABEL=analysis.json ..."""
import json
import sys
from collections import defaultdict


def gib(R):
    return R["demote"]["migrated"] * 4096 / 2**30


rows = defaultdict(dict)
for arg in sys.argv[1:]:
    label, path = arg.split("=", 1)
    for a in json.load(open(path)):
        t, e, p = a["args"]["type"], a["args"]["engine"], a["args"]["probes"]
        rows[(label, t, e)][p] = a

print("machine type   engine | none r1  none r2 | scan  unmap flush prep  copywait(host) move | EPT r1/r2 | vCPU-s host-s /GiB")
for (label, t, e), by in sorted(rows.items()):
    def tot(r):
        a = by.get("none")
        if not a or r not in a["rounds"] or "demote" not in a["rounds"][r]:
            return float("nan")
        R = a["rounds"][r]
        return R["demote"]["kernel_ns"] / 1e9 / gib(R)
    b = by.get("batch")
    seg = dict(scan=float("nan"))
    ept = ("", "")
    cpu = ""
    if b and "2" in b["rounds"] and "trace" in b["rounds"]["2"]:
        R = b["rounds"]["2"]
        g = gib(R)
        tr = R["trace"]
        s = tr["batch_seg_ns"]
        seg = dict(scan=tr["top_ns"]["scan_isolate"] / 1e9 / g, unmap=s.get("unmap", 0) / 1e9 / g,
                   flush=s.get("tlb_flush", 0) / 1e9 / g, prep=s.get("copy_prep", 0) / 1e9 / g,
                   wait=s.get("pv_copy_wait", 0) / 1e9 / g, host=R["demote"]["pv_host_wall_ns"] / 1e9 / g,
                   move=s.get("move", 0) / 1e9 / g)
        R1 = b["rounds"]["1"]
        ept = (f"{R1['host']['kvm_net']['pf_taken'] / gib(R1):.0f}", f"{R['host']['kvm_net']['pf_taken'] / g:.0f}")
        h = R["host"]
        cpu = f"{sum(h['vcpu_run_ns'].values()) / 1e9 / g:.3f} {h['pvcopyd_run_ns'] / 1e9 / g:.3f}"
    if "unmap" in seg:
        mid = (f"{seg['scan']:.3f} {seg['unmap']:.3f} {seg['flush']:.3f} {seg['prep']:.3f} "
               f"{seg['wait']:.3f}({seg['host']:.3f}) {seg['move']:.3f}")
    else:
        mid = "-"
    print(f"{label:7s} {t:6s} {e:7s}| {tot('1'):.3f}   {tot('2'):.3f}  | {mid} | {ept[0]}/{ept[1]} | {cpu}")
