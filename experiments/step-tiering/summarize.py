#!/usr/bin/env python3
"""Tables from sim-vm.csv: one metric per table, rows = policy, columns = material (VM-weighted mean).

usage: summarize.py OUT_DIR
Costs per VM-hour use measured unit costs: demotion 0.16 core-s/GiB (bulk DSA path, bud05 11-26),
promotion copy 0.258 core-s/GiB (one CPU thread CXL->DRAM, bud05 11-24); hint-fault handling is not included.
"""
import csv
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

KIND = {"chain": "coding", "swe4x4": "rl", "tb2rec": "terminal"}
ORDER = ["TRAD", "STEP-ALL", "ALL-T2", "ALL-T10", "IDLE-T0", "IDLE-T2", "IDLE-T10", "IDLE-T30"]
DEMOTE, PROMOTE = 0.16, 0.258


def main():
    out = Path(sys.argv[1])
    rows = list(csv.DictReader((out / "sim-vm.csv").open()))
    for r in rows:
        for k, v in r.items():
            if k not in ("workload", "vm", "policy"):
                r[k] = float(v)
        r["kind"] = KIND[r["workload"]]
        h = r["seconds"] / 3600
        r["promoted_gib_h"] = r["promoted_gib"] / h
        r["moved_cpu_s_h"] = (r["demoted_op_gib"] + r["demoted_cap_gib"]) * DEMOTE / h + r["promoted_gib"] * PROMOTE / h
    kinds = ["coding", "rl", "terminal"]
    vms = {k: len({r["vm"] for r in rows if r["kind"] == k}) for k in kinds}
    print("VMs:", vms)
    char = defaultdict(list)
    for r in rows:
        if r["policy"] == "TRAD" and r["cap_frac"] == 1.0:
            char[r["kind"]].append(r)
    print("\n## characteristics (measured, VM mean)")
    print("kind      in-step share  mean wait s  largest step WS GiB  peak present GiB")
    for k in kinds:
        c = char[k]
        print(f"{k:9} {np.mean([x['active_s'] / x['seconds'] for x in c]):12.2f} {np.nanmean([x['mean_wait_s'] for x in c]):11.1f} "
              f"{np.mean([x['step_ws_gib'] for x in c]):19.3f} {np.mean([x['peak_present_gib'] for x in c]):16.3f}")
    metrics = [
        ("dram_hw_gib", "DRAM held per VM, frames never returned (GiB, time mean)"),
        ("dram_used_gib", "DRAM held per VM, frames returned when freed or demoted (GiB, time mean)"),
        ("dram_used_wait_gib", "DRAM held per VM while waiting, frames returned (GiB)"),
        ("step_cxl_share", "share of step accesses served from CXL"),
        ("first_cxl_share", "share of accesses served from CXL in a step's first window"),
        ("promoted_gib_h", "promoted GiB per VM-hour"),
        ("moved_cpu_s_h", "demotion + promotion CPU, core-s per VM-hour (estimate from unit costs)"),
    ]
    for frac in (1.0, 0.5, 0.25):
        print(f"\n# node 0 = {frac:g} x largest step working set")
        for key, title in metrics:
            print(f"\n## {title}")
            print("policy    " + "".join(f"{k:>12}" for k in kinds))
            for p in ORDER:
                vals = []
                for k in kinds:
                    sel = [r[key] for r in rows if r["kind"] == k and r["policy"] == p and r["cap_frac"] == frac]
                    vals.append(np.nanmean(sel) if sel else np.nan)
                print(f"{p:10}" + "".join(f"{v:12.3f}" for v in vals))


if __name__ == "__main__" and len(sys.argv) == 2:
    main()


def frontier(out):
    """Per material: every (policy, node-0 size) point as (mean DRAM per VM, share of step accesses from CXL)."""
    rows = list(csv.DictReader((out / "sim-vm.csv").open()))
    pts = defaultdict(list)
    for r in rows:
        pts[(KIND[r["workload"]], r["policy"], float(r["cap_frac"]))].append(r)
    for k in ("coding", "rl", "terminal"):
        base = np.mean([float(r["dram_used_gib"]) for r in pts[(k, "TRAD", 1.0)]])
        print(f"\n## frontier {k}: DRAM relative to TRAD with node 0 = largest step WS ({base:.3f} GiB/VM); CXL share of step accesses")
        line = []
        for (kk, p, frac), rs in pts.items():
            if kk != k:
                continue
            d = np.mean([float(r["dram_used_gib"]) for r in rs])
            c = np.nanmean([float(r["step_cxl_share"]) for r in rs])
            pr = np.mean([float(r["promoted_gib"]) / float(r["seconds"]) * 3600 for r in rs])
            line.append((d / base, c, p, frac, pr, len(rs)))
        for d, c, p, frac, pr, n in sorted(line):
            print(f"  {p:9} node0={frac:<4g} DRAM {d:5.2f}  CXL share {c:5.3f}  promoted {pr:7.2f} GiB/VM-h  (VMs {n})")


if __name__ == "__main__" and len(sys.argv) > 2 and sys.argv[2] == "frontier":
    frontier(Path(sys.argv[1]))
