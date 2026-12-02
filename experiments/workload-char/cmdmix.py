#!/usr/bin/env python3
"""Command mix of the 264 multilingual SWE traces with cmdkind, using per-command CPU of the 10-14 DRAM replay.

  python3 cmdmix.py --out cmdrows.json > cmdmix.txt

Prints the share of calls, tool time and CPU per kind, the programs behind each kind, and where the heavy commands
(>= 10 CPU-s) sit. cmdrows.json has one row per command (input of wlplot.py --mix).
"""
import argparse
import collections
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "contention"))
import trace_kinds as tk  # noqa: E402  (10-14 replay loader)
import cmdkind  # noqa: E402

SUBCOMMAND = {"go", "cargo", "npm", "yarn", "pnpm", "bundle", "npx"}


def key(command, kind):
    """The program that does the kind's work: the first stage of that kind, with its subcommand for go/cargo/npm/..."""
    for stage in cmdkind.stages(command):
        if cmdkind.stage_kind(stage) == kind:
            words = cmdkind.words_of(stage)
            prog = words[0].split("/")[-1]
            sub = next((w for w in words[1:] if not w.startswith("-")), "")
            return f"{prog} {sub}" if prog in SUBCOMMAND and sub and not sub.startswith(("/", ".")) else prog
    return "?"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    measured = tk.replayed_ml()
    entries = json.loads(tk.ML_CANDIDATES.read_text())["traces"]
    rows = []
    for e in entries:
        batches = tk.replay.load_trace(str(tk.REPO / e["trace"]))["batches"]
        calls = measured.get(e["name"])
        ok = calls is not None and len(calls) == len(batches)
        for i, b in enumerate(batches):
            command = b["actions"][0].get("command", "")
            k = cmdkind.kind(command)
            rows.append({"trace": e["name"], "i": i, "n": len(batches), "kind": k, "key": key(command, k),
                         "command": command, "cpu": calls[i][2] if ok else None, "wall": calls[i][1] if ok else None})
    timed = [r for r in rows if r["cpu"] is not None]
    cpu_all, wall_all = sum(r["cpu"] for r in timed), sum(r["wall"] for r in timed)
    print(f"commands {len(rows)} in {len(entries)} traces; with replay CPU {len(timed)} "
          f"({cpu_all / 3600:.1f} core-h CPU, {wall_all / 3600:.1f} h tool time, 10-14 DRAM replay)")
    print(f"{'kind':8s} {'calls':>6s} {'time':>6s} {'CPU':>6s} {'CPU/call':>8s} {'p50 s':>6s} {'p90 s':>6s}")
    for k in cmdkind.KINDS:
        sel = [r for r in rows if r["kind"] == k]
        t = [r for r in timed if r["kind"] == k]
        if not sel:
            continue
        w = np.array([r["wall"] for r in t]) if t else np.array([np.nan])
        print(f"{k:8s} {len(sel) / len(rows):6.1%} {sum(r['wall'] for r in t) / wall_all:6.1%} "
              f"{sum(r['cpu'] for r in t) / cpu_all:6.1%} {sum(r['cpu'] for r in t) / max(len(t), 1):8.2f} "
              f"{np.median(w):6.2f} {np.percentile(w, 90):6.2f}")
    print("\nprograms behind each kind (calls, share of the kind's CPU)")
    for k in cmdkind.KINDS:
        calls, cpu = collections.Counter(), collections.Counter()
        for r in timed:
            if r["kind"] == k:
                calls[r["key"]] += 1
                cpu[r["key"]] += r["cpu"]
        total = sum(cpu.values()) or 1
        if calls:
            top = sorted(calls, key=lambda p: -cpu[p])[:8]
            print(f"  {k:8s} " + ", ".join(f"{p} {calls[p]} ({cpu[p] / total:.0%})" for p in top))
    heavy = [r for r in timed if r["cpu"] >= 10]
    print(f"\ncommands with >= 10 CPU-s: {len(heavy)} ({len(heavy) / len(timed):.1%} of calls, "
          f"{sum(r['cpu'] for r in heavy) / cpu_all:.0%} of CPU); kinds {collections.Counter(r['kind'] for r in heavy).most_common()}")
    deciles = np.zeros(10)
    for r in timed:
        deciles[min(int(10 * r["i"] / r["n"]), 9)] += r["cpu"]
    print("CPU by position in the trajectory (deciles):", np.round(deciles / deciles.sum(), 2).tolist())
    per_trace = collections.Counter(r["trace"] for r in heavy)
    with_cpu = {r["trace"] for r in timed}
    counts = [per_trace.get(t, 0) for t in with_cpu]
    print(f"heavy commands per trace: p50 {np.median(counts):.0f}, p90 {np.percentile(counts, 90):.0f}, "
          f"traces with none {sum(1 for c in counts if c == 0)} of {len(counts)}")
    seen, repeats = collections.defaultdict(set), 0
    for r in sorted(timed, key=lambda r: (r["trace"], r["i"])):
        if r["cpu"] >= 10:
            repeats += r["command"] in seen[r["trace"]]
        seen[r["trace"]].add(r["command"])
    print(f"heavy commands identical to an earlier command of the same trace: {repeats} of {len(heavy)}")
    args.out.write_text(json.dumps([{k: v for k, v in r.items() if k != "command"} for r in timed]))


if __name__ == "__main__":
    main()
