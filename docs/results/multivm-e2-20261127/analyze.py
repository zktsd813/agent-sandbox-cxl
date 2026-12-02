#!/usr/bin/env python3
"""Rebuild the 47m report CSVs from saved measurements on bud05."""
import argparse
import csv
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
CAMPAIGN = Path("/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T083609Z-rR86")
PV_DIR = Path("/home/ijkim/agent-sandbox-cxl-wt/47m/experiments/pv-demote")


def common_heavy(out, fleets):
    """Use the same heavy commands and DRAM CPU weights across all completed trials."""
    trials = {r["run"]: {} for r in fleets if r["state"] == "complete"}
    with (out / "heavy-commands.csv").open() as f:
        for c in csv.DictReader(f):
            if c["run"] in trials and c["comparable"] == "True":
                trials[c["run"]][c["vm"], c["idx"]] = c
    indices = set.intersection(*(set(t) for t in trials.values())) if trials else set()
    rows = []
    for r in fleets:
        if r["run"] in trials:
            commands = [trials[r["run"]][i] for i in sorted(indices)]
            weight = sum(float(c["reference_cpu_s"]) for c in commands)
            total = sum(float(c["reference_cpu_s"]) * float(c["tax_pct"]) for c in commands)
            rows.append(dict(condition=r["condition"], rep=r["rep"], matched=len(commands),
                             dram_cpu_s=weight, tax_pct=total / weight if weight else None))
    return rows


def demotion_steps(fleets):
    import node0mov
    import pvreport as pv

    steps, placement = [], []
    for fleet in fleets:
        if fleet["state"] != "complete" or not fleet["demote_steps"] or fleet["condition"] in ("E2-hm1", "E2-hm1s"):
            continue
        path = Path(fleet["run"])
        for v in json.loads((path / "manifest.json").read_text())["vms"]:
            directory = path / v["directory"]
            run, = pv.load([directory / "result.json"])
            tag = dict(condition=fleet["condition"], rep=fleet["rep"], vm=v["directory"], trace=v["name"])
            memory, image = node0mov.placement(run, {})
            post = {}
            for m in memory:
                if m["phase"] == "post-demote":
                    post[m["idx"], m["node"]] = m
                else:
                    placement.append(dict(**tag, **m, node1_image_bytes=image if m["node"] == 1 else None))
            work = {}
            for line in (directory / "out/demote-scan-work.txt").read_text().splitlines():
                idx, probes, visits = map(int, line.split())
                work[idx] = probes, visits
            calls = {o["idx"]: o for o in run["operations"] if o["operation"] == "demote_all"}
            for d, cmd in zip(pv.table(directory / "out/demote-all.tsv"), run["commands"], strict=True):
                idx = d["idx"]
                if idx != cmd["idx"]:
                    raise ValueError(f"{directory}: demotion order differs from the command sequence")
                row = dict(**tag, **d, demote_core_s=calls[idx]["guest_kernel_cpu_ns"] / 1e9,
                           pfn_probes=work[idx][0], list_visits=work[idx][1])
                for node in (0, 1):
                    row[f"n{node}_file_before_kib"] = cmd[f"n{node}_file_kib_1"]  # command end
                    row[f"n{node}_file_after_kib"] = post[idx, node]["file_kib"]
                    row[f"n{node}_kernel_after_kib"] = post[idx, node]["counted_kernel_kib"]
                steps.append(row)
    return steps, placement


def handoff_attempts(fleets, out):
    """Retain guest bitmaps and failed reservations even when no host event survived."""
    with (out / "handoffs.csv").open() as f:
        saved = {(r["run"], r["vm"], int(r["idx"])): r for r in csv.DictReader(f)}
    rows = []
    for fleet in fleets:
        if fleet["condition"] not in ("E2-hm1", "E2-hm1s"):
            continue
        path = Path(fleet["run"])
        manifest = json.loads((path / "manifest.json").read_text())
        for vm in manifest["vms"]:
            directory = path / vm["directory"]
            descriptors = {}
            serial = directory / "serial.log"
            if serial.exists():
                for line in serial.read_text(errors="replace").splitlines():
                    m = re.match(r"^\d+\tSWE_HANDOFF (\d+) (.*)", line)
                    if m:
                        fields = dict(re.findall(r"(\w+)=(0x[0-9a-fA-F]+|\d+)", m[2]))
                        descriptors[int(m[1])] = {k: int(v, 0) for k, v in fields.items()}
            failure = path / (vm["directory"] + ".log")
            refused = re.search(r"capacity exceeded: VM (\d+) needs (\d+) KiB",
                                failure.read_text(errors="replace")) if failure.exists() else None
            for idx in vm.get("heavy_idx", []):
                row = dict(condition=fleet["condition"], rep=fleet["rep"], vm=vm["directory"],
                           trace=vm["name"], idx=idx, status="unreached", headroom_kib=manifest.get("handoff_headroom_kib"))
                if idx in descriptors:
                    g = descriptors[idx]
                    row.update(status="announced", used_mib=g["pages"]/256, home_chunks=g["chunks"],
                               shrink_core_s=g["shrink_cpu_ns"]/1e9, **{k: g[k] for k in ("slab","pgtable","stack","reserved","other")})
                    if (directory / f"handoff-{idx}.bin").exists():
                        row["status"] = "departure_bitmap"
                    if refused and idx == max(descriptors) and (int(refused[1]), int(refused[2])) == (vm["cid"], 4*g["pages"]):
                        row.update(status="capacity_refused", demand_kib=int(refused[2]))
                event = saved.get((fleet["run"], vm["directory"], idx))
                if event:
                    if row.get("used_mib") != float(event["used_mib"]) or row["home_chunks"] != int(event["home_chunks"]):
                        raise ValueError(f"{directory}: guest descriptor differs from saved hand-off {idx}")
                    row["status"] = "complete_event"
                rows.append(row)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--campaign", type=Path, default=CAMPAIGN)
    ap.add_argument("--pv-dir", type=Path, default=PV_DIR)
    ap.add_argument("--out", type=Path, default=HERE)
    ap.add_argument("--strict", action="store_true", help="return a failure if campaign validation finds any missing measurement")
    args = ap.parse_args()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(args.pv_dir.resolve()))
    import fleetreport

    fleets = fleetreport.report([args.campaign.resolve()], args.out, write_markdown=False)
    steps, placement = demotion_steps(fleets)
    for name, rows in (("demotion-steps", steps), ("placement", placement),
                       ("common-heavy", common_heavy(args.out, fleets)), ("handoff-attempts", handoff_attempts(fleets, args.out))):
        fleetreport.write_csv(args.out / f"{name}.csv", rows, ("condition", "rep"))
    try:
        fleetreport.validate_campaign(args.campaign / "campaign.json", fleets)
    except ValueError as error:
        print(error, file=sys.stderr)
        if args.strict:
            return 1
    print(f"{sum(r['state'] == 'complete' for r in fleets)}/{len(fleets)} complete fleets. CSVs in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
