#!/usr/bin/env python3
"""Fleet DRAM need from per-VM simulated node-0 series (sim.py, node 0 = largest step working set).

A fleet is N VMs drawn from the measured records (with replacement) in a fixed mix. Each record is tiled cyclically
over the horizon with a random offset; RL siblings of one recorded group share one offset, as they ran together.
Fleet DRAM(t) = sum over VMs of the VM's node-0 DRAM at t (1 s grid). Reported per policy:
  mean, p99 and max of fleet DRAM (GiB), and the ratio to TRAD with frames never returned (Firecracker today).
Also reported: how many VMs are in a step at the same time (mean, p99).

usage: fleet.py OUT_DIR [--seeds 20] [--horizon 1800]
"""
import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

GIB_PAGES = 2**18
DATA = Path("/Serverless/agent-sandbox-cxl/step-locality/campaign-1128-062305-o8xc9khw")
KIND = {"chain": "coding", "swe4x4": "rl", "tb2rec": "terminal"}
MIXES = {"mixed 16:32:16": {"coding": 16, "rl": 32, "terminal": 16},
         "coding 64": {"coding": 64}, "rl 64": {"rl": 64}, "terminal 64": {"terminal": 64}}


def groups():
    out = {}
    for m in KIND:
        for line in (DATA / m / "memscan/vms.jsonl").read_text().splitlines():
            v = json.loads(line)
            out[(m, str(v["vm"]))] = f"{m}:{v.get('group') or v['vm']}"
    return out


def load(out):
    vms = defaultdict(dict)
    for p in sorted(out.glob("series-*.npz")):
        m, vm, pol = p.stem.removeprefix("series-").split("__")
        z = np.load(p)
        t = z["t"]
        grid = np.arange(int(t[-1]))
        idx = np.minimum(np.searchsorted(t, grid, side="left"), len(t) - 1)
        vms[(m, vm)][f"used_{pol}"] = z["used"][idx]
        vms[(m, vm)][f"hw_{pol}"] = z["hw"][idx]
        vms[(m, vm)]["active"] = z["active"][idx]
    return dict(vms)


def fleet(vms, grp, mix, policies, rng, horizon):
    by_kind = defaultdict(list)
    for key in vms:
        by_kind[KIND[key[0]]].append(key)
    total = {p: np.zeros(horizon) for p in policies}
    active = np.zeros(horizon)
    for kind, n in mix.items():
        pool = by_kind[kind]
        if kind == "rl":  # draw whole recorded groups so siblings stay aligned
            gs = defaultdict(list)
            for k in pool:
                gs[grp[k]].append(k)
            names = sorted(gs)
            chosen = []
            while len(chosen) < n:
                g = gs[names[rng.integers(len(names))]]
                off = rng.integers(10**6)
                chosen += [(k, off) for k in g][: n - len(chosen)]
        else:
            chosen = [(pool[rng.integers(len(pool))], rng.integers(10**6)) for _ in range(n)]
        for k, off in chosen:
            s = vms[k]
            L = len(s["active"])
            ix = (np.arange(horizon) + off) % L
            active += s["active"][ix]
            for p in policies:
                total[p] += s[p][ix]
    return total, active


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--horizon", type=int, default=1800)
    a = ap.parse_args()
    vms = load(a.out)
    grp = groups()
    names = sorted({k.split("_", 1)[1] for s in vms.values() for k in s if k.startswith("used_")})
    policies = ["hw_TRAD"] + [f"used_{n}" for n in names]
    rows = []
    for mix_name, mix in MIXES.items():
        acc = defaultdict(list)
        act = []
        for seed in range(a.seeds):
            total, active = fleet(vms, grp, mix, policies, np.random.default_rng(seed), a.horizon)
            for p, v in total.items():
                acc[p].append((v.mean(), np.percentile(v, 99), v.max()))
            act.append((active.mean(), np.percentile(active, 99)))
        base = np.median([x[1] for x in acc["hw_TRAD"]])
        for p in policies:
            mean, p99, mx = (float(np.median([x[i] for x in acc[p]])) for i in range(3))
            rows.append(dict(mix=mix_name, vms=sum(mix.values()), policy=p, mean_gib=mean / GIB_PAGES,
                             p99_gib=p99 / GIB_PAGES, max_gib=mx / GIB_PAGES, p99_vs_trad_hw=p99 / base,
                             in_step_mean=float(np.median([x[0] for x in act])),
                             in_step_p99=float(np.median([x[1] for x in act]))))
    with (a.out / "fleet.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print(f"{r['mix']:16} {r['policy']:16} mean {r['mean_gib']:7.2f} p99 {r['p99_gib']:7.2f} max {r['max_gib']:7.2f} "
              f"p99/TRAD-hw {r['p99_vs_trad_hw']:.2f}  in-step VMs {r['in_step_mean']:.1f}/{r['in_step_p99']:.0f}")


if __name__ == "__main__":
    main()
