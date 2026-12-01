#!/usr/bin/env python3
"""Equal fleet DRAM: step policies (node 0 = largest step WS, frames returned) vs TRAD with a smaller node 0.

For each material fleet of 64 VMs, a step policy needs fleet DRAM r (p99, relative to TRAD with node 0 = largest step
working set and frames never returned). TRAD holds a flat amount, so TRAD with node 0 = c x WS needs about the
per-VM ratio d(c). TRAD's CXL share at fleet DRAM r is interpolated linearly in d between c = 0.25, 0.5, 1.
usage: compare.py OUT_DIR
"""
import csv
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

KIND = {"chain": "coding", "swe4x4": "rl", "tb2rec": "terminal"}
MIX = {"coding": "coding 64", "rl": "rl 64", "terminal": "terminal 64"}


def main():
    out = Path(sys.argv[1])
    vm = list(csv.DictReader((out / "sim-vm.csv").open()))
    fl = list(csv.DictReader((out / "fleet.csv").open()))
    rows = []
    for kind, mix in MIX.items():
        def agg(pol, frac, key):
            return np.nanmean([float(r[key]) for r in vm if KIND[r["workload"]] == kind and r["policy"] == pol
                               and float(r["cap_frac"]) == frac])
        base = agg("TRAD", 1.0, "dram_used_gib")
        trad = sorted((agg("TRAD", c, "dram_used_gib") / base, agg("TRAD", c, "step_cxl_share"),
                       agg("TRAD", c, "promoted_gib") / agg("TRAD", c, "seconds") * 3600) for c in (0.25, 0.5, 1.0))
        xs, ys, ps = zip(*trad)
        for r in fl:
            if r["mix"] != mix or not r["policy"].startswith("used_") or r["policy"] == "used_TRAD":
                continue
            pol = r["policy"].removeprefix("used_")
            ratio = float(r["p99_vs_trad_hw"])
            share = agg(pol, 1.0, "step_cxl_share")
            first = agg(pol, 1.0, "first_cxl_share")
            prom = np.mean([float(x["promoted_gib"]) / float(x["seconds"]) * 3600 for x in vm
                            if KIND[x["workload"]] == kind and x["policy"] == pol and float(x["cap_frac"]) == 1.0])
            t_share = float(np.interp(ratio, xs, ys)) if xs[0] <= ratio <= xs[-1] else np.nan
            t_prom = float(np.interp(ratio, xs, ps)) if xs[0] <= ratio <= xs[-1] else np.nan
            rows.append(dict(kind=kind, policy=pol, fleet_dram_p99_ratio=ratio, step_cxl_share=share,
                             first_window_cxl_share=first, promoted_gib_vm_h=prom,
                             trad_same_dram_cxl_share=t_share, trad_same_dram_promoted_gib_vm_h=t_prom))
    rows.sort(key=lambda r: (r["kind"], r["fleet_dram_p99_ratio"]))
    with (out / "compare.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print(f"{r['kind']:9} {r['policy']:9} fleet DRAM {r['fleet_dram_p99_ratio']:.2f}  CXL share {r['step_cxl_share']:.3f} "
              f"(first {r['first_window_cxl_share']:.3f})  TRAD same DRAM {r['trad_same_dram_cxl_share']:.3f}  "
              f"promoted {r['promoted_gib_vm_h']:.1f} vs {r['trad_same_dram_promoted_gib_vm_h']:.1f} GiB/VM-h")


if __name__ == "__main__":
    main()
