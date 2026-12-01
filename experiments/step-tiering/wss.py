#!/usr/bin/env python3
"""Per-VM working-set size (WSS) from a DRAM-only steady run.

usage: wss.py RUN [OUT.json]
WSS = peak over the run of the guest's AnonPages + FilePages (all nodes), per VM slot.
Also prints the guest kernel share right after restore (MemUsed - Anon - File at the first
sample), the host DRAM peak, and how many commands each slot ran.
"""
import json
import sys
from collections import defaultdict
from pathlib import Path


def load(path):
    p = Path(path)
    if not (p / "events.jsonl").exists():
        p = next(x.parent for x in p.glob("*/events.jsonl"))
    return p, [json.loads(l) for l in (p / "events.jsonl").read_text().splitlines() if l.strip()]


def main():
    p, ev = load(sys.argv[1])
    src, ncmd, gens = {}, defaultdict(int), defaultdict(set)
    for e in ev:
        if e["event"] == "command":
            src[e["vm"]] = str(e["source"]).split("/")[-1].replace(".json", "")
            ncmd[e["vm"]] += 1
            gens[e["vm"]].add(e.get("generation"))
    wss, base, host = defaultdict(float), {}, defaultdict(float)
    for e in ev:
        if e["event"] == "guest_mem":
            nk = e["data"]["nodes_kib"]
            a = sum(n.get("AnonPages", 0) for n in nk.values()) / 1024
            f = sum(n.get("FilePages", 0) for n in nk.values()) / 1024
            u = sum(n.get("MemUsed", 0) for n in nk.values()) / 1024
            wss[e["vm"]] = max(wss[e["vm"]], a + f)
            base.setdefault(e["vm"], u - a - f)
        elif e["event"] == "resource":
            for row in e["hosts"].values():
                for name, r in (row.get("vms") or {}).items():
                    v = int(str(name).removeprefix("vm-"))
                    host[v] = max(host[v], r.get("dram_mib", 0))
    print(f"run {p}")
    print(f"{'vm':>3} {'source':28} {'WSS MiB':>8} {'30%':>6} {'70%':>6} {'kernel MiB':>10} {'host DRAM peak':>14} {'cmds':>5} {'VM lives':>8}")
    rows = []
    for v in sorted(wss):
        w = wss[v]
        rows.append(dict(vm=v, source=src.get(v), wss_mib=round(w, 1), kernel_mib=round(base[v], 1),
                         host_dram_peak_mib=round(host[v], 1), commands=ncmd[v], lives=len(gens[v])))
        print(f"{v:3d} {str(src.get(v))[:28]:28} {w:8.0f} {0.3 * w:6.0f} {0.7 * w:6.0f} {base[v]:10.0f} {host[v]:14.0f} {ncmd[v]:5d} {len(gens[v]):8d}")
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps(dict(run=str(p), vms=rows), indent=1) + "\n")


if __name__ == "__main__":
    main()
