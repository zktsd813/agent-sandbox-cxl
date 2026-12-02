#!/usr/bin/env python3
"""Summarize clos_scarcity.sh runs: per scenario and policy, the victim proxies' cycles per instruction relative to
solo (median over reps and seeds), LLC MPKI and L3-miss stall share, and the emulated population's work rate per busy
second for each tool-call kind relative to the no-RDT run (what throttling costs the population).
Usage: clos_report.py OUT_DIR [--json FILE]"""
import argparse
import collections
import json
from pathlib import Path
import statistics as st

POLICIES = ["solo", "none", "static2", "static4", "static8", "class", "dyn0", "dyn100", "dyn1000"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    victim = collections.defaultdict(list)
    for line in (args.out / "victim.csv").open():
        policy, scenario, seed, v, _, counters = line.strip().split(",", 5)
        c = [float(x) for x in counters.strip(";").split(";")]
        if len(c) == 4 and c[0] > 0:
            victim[(scenario, policy, seed, v)].append(c)
    emu = {}
    for f in args.out.glob("emu-*.json"):
        _, policy, scenario, seed = f.stem.split("-")
        text = f.read_text().strip()
        if text:
            emu[(scenario, policy, seed)] = json.loads(text)
    result = {}
    for scenario in sorted({k[0] for k in victim}):
        rows = {}
        extra = sorted({k[1] for k in victim if k[0] == scenario} - set(POLICIES))
        for policy in POLICIES + extra:
            row = {}
            for v in ("gcc", "py"):
                ratios, mpki, stall = [], [], []
                for seed in sorted({k[2] for k in victim if k[0] == scenario}):
                    solo, xs = victim.get((scenario, "solo", seed, v)), victim.get((scenario, policy, seed, v))
                    if not solo or not xs:
                        continue
                    cpi0 = st.median(c[1] / c[0] for c in solo)
                    ratios += [c[1] / c[0] / cpi0 for c in xs]
                    mpki += [c[2] / c[0] * 1000 for c in xs]
                    stall += [c[3] / c[1] for c in xs]
                if ratios:
                    row[v] = {"cpi_vs_solo": round(st.median(ratios), 3), "p90": round(sorted(ratios)[int(len(ratios) * .9)], 3),
                              "llc_mpki": round(st.median(mpki), 2), "l3_stall": round(st.median(stall), 3), "n": len(ratios)}
            rates = []
            for seed in sorted({k[2] for k in emu if k[0] == scenario}):
                e, base = emu.get((scenario, policy, seed)), emu.get((scenario, "none", seed))
                if e and base:
                    rate = lambda x: [x["light_ops"] / max(x["busy_s"][0], 1e-9), x["mid_reads"] / max(x["busy_s"][1], 1e-9),
                                      x["heavy_bytes"] / max(x["busy_s"][2], 1e-9)]
                    rates.append([a / b for a, b in zip(rate(e), rate(base))] + [e["moves"],
                                                                                  e["heavy_bytes"] / 1e9 / max(sum(e["busy_s"]), 1e-9) * e["n"]])
            if rates:
                row["population_rate_vs_none"] = {k: round(st.mean(r[i] for r in rates), 3)
                                                  for i, k in enumerate(["light", "mid", "heavy"])}
                row["moves"] = round(st.mean(r[3] for r in rates))
            if row:
                rows[policy] = row
        result[scenario] = rows
    if args.json:
        args.json.write_text(json.dumps(result, indent=1))
    for scenario, rows in result.items():
        print(f"== {scenario}")
        print(f"{'policy':<9} {'gcc CPI':>8} {'p90':>6} {'MPKI':>5} {'stall':>6} | {'py CPI':>7} {'p90':>6} {'MPKI':>5} {'stall':>6} | "
              f"{'light':>6} {'mid':>6} {'heavy':>6} {'moves':>6}")
        for policy, r in rows.items():
            g, p, pop = r.get("gcc", {}), r.get("py", {}), r.get("population_rate_vs_none", {})
            print(f"{policy:<9} {g.get('cpi_vs_solo', 0):8.3f} {g.get('p90', 0):6.3f} {g.get('llc_mpki', 0):5.2f} "
                  f"{g.get('l3_stall', 0):6.3f} | {p.get('cpi_vs_solo', 0):7.3f} {p.get('p90', 0):6.3f} {p.get('llc_mpki', 0):5.2f} "
                  f"{p.get('l3_stall', 0):6.3f} | {pop.get('light', 0):6.3f} {pop.get('mid', 0):6.3f} {pop.get('heavy', 0):6.3f} "
                  f"{r.get('moves', 0):6}")


if __name__ == "__main__":
    main()
