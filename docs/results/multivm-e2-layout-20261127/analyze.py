#!/usr/bin/env python3
"""Rebuild the design-layout fleet report from saved measurements on bud05."""
import argparse
import csv
import json
from pathlib import Path
import re
from statistics import mean
import sys

HERE = Path(__file__).resolve().parent
CAMPAIGN = Path("/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0")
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
        if fleet["state"] != "complete" or not fleet["demote_steps"]:
            continue
        handoff = fleet["condition"] in ("E2-hm1", "E2-hm1s")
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
            if not run["demotions"]:
                continue
            work = {}
            for line in (directory / "out/demote-scan-work.txt").read_text().splitlines():
                idx, probes, visits = map(int, line.split())
                work[idx] = probes, visits
            calls = {o["idx"]: o for o in run["operations"] if o["operation"] == "demote_all"}
            commands = {cmd["idx"]: cmd for cmd in run["commands"]}
            for d in pv.table(directory / "out/demote-all.tsv"):
                idx = d["idx"]
                row = dict(**tag, **d, phase="pre-handoff" if handoff else "post-command",
                           demote_core_s=calls[idx]["guest_kernel_cpu_ns"] / 1e9,
                           pfn_probes=work[idx][0], list_visits=work[idx][1])
                # The command-end placement samples surround only a post-command demotion.
                if not handoff:
                    for node in (0, 1):
                        row[f"n{node}_file_before_kib"] = commands[idx][f"n{node}_file_kib_1"]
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


def boot_reservations(fleets):
    """Locate the image and bounce pool in the guest's boot map and saved bitmaps."""
    import pvreport as pv

    rows = []
    for f in fleets:
        if f["condition"] not in ("E2-hm1", "E2-hm1s") or f["state"] != "complete":
            continue
        path = Path(f["run"])
        for vm in json.loads((path / "manifest.json").read_text())["vms"]:
            directory = path / vm["directory"]
            serial = (directory / "serial.log").read_text(errors="replace")
            available, total, detail = re.search(r"Memory: (\d+)K/(\d+)K available \(([^)]+)\)", serial).groups()
            boot = {name: int(size) for size, name in re.findall(r"(\d+)K ([\w -]+)", detail)}
            node0 = [(int(a, 16), int(b, 16) + 1) for a, b in
                     re.findall(r"node\s+0: \[mem (0x\w+)-(0x\w+)\]", serial)]
            iomem = (directory / "out/iomem-boot.txt").read_text()
            image = [(int(a, 16), int(b, 16) + 1) for a, b in
                     re.findall(r"^\s*([\da-f]+)-([\da-f]+) : Kernel (?:code|rodata|data|bss)$", iomem, re.M)]
            # swiotlb prints the end address exclusive, iomem prints it inclusive.
            pool = [(int(a, 16), int(b, 16)) for a, b in
                    re.findall(r"software IO TLB: mapped \[mem (0x\w+)-(0x\w+)\]", serial)]
            if len(image) != 4 or not all(any(lo <= a < b <= hi for lo, hi in node0) for a, b in image + pool):
                raise ValueError(f"{directory}: expected kernel image and bounce pool on node 0")
            image_kib = sum(b-a for a, b in image) // 1024
            if image_kib != sum(boot[k] for k in ("kernel code", "rwdata", "rodata", "bss")):
                raise ValueError(f"{directory}: kernel section sizes disagree with boot iomem")
            reserved = sum(z["present"] - z["managed"] for z in pv.table(directory / "out/zones.tsv")
                           if z["phase"] == "boot" and z["node"] == 0)
            events = json.loads((directory / "result.json").read_text())["handoff"]["events"]
            for e in events:
                guest = e["guest"]
                bits = int.from_bytes((directory / f"handoff-{e['idx']}.bin").read_bytes(), "little")
                if guest["reserved"] != reserved or bits.bit_count() != guest["pages"]:
                    raise ValueError(f"{directory}: descriptor counts disagree at hand-off {e['idx']}")
                for a, b in image + pool:
                    count = (b-a) // 4096
                    mask = (1 << count) - 1
                    if (bits >> (a // 4096 - guest["base_pfn"])) & mask != mask:
                        raise ValueError(f"{directory}: missing image or bounce-buffer page at hand-off {e['idx']}")
            rows.append(dict(condition=f["condition"], rep=f["rep"], vm=vm["directory"], trace=vm["name"],
                             vm_mib=vm["vm_mib"], node0_mib=vm["node0_mib"], handoffs=len(events),
                             boot_available_kib=available, boot_phys_kib=total, boot_reserved_kib=boot["reserved"],
                             node0_reserved_pages=reserved, node0_kernel_image_kib=image_kib,
                             boot_init_kib=boot["init"], node0_swiotlb_mib=sum(b-a for a, b in pool) / 2**20,
                             node0_memmap_mib_est=vm["node0_mib"] * 64 / 4096))
    return rows


def break_even(fleets, out):
    """Compare per-handoff increments with the steady cost per command of movable node 0."""
    complete = {f["condition"]: f for f in fleets if f["state"] == "complete" and f["rep"] == 1}
    with (out / "handoffs.csv").open() as stream:
        events = list(csv.DictReader(stream))
    if not events or "E2-mov" not in complete or "DRAM" not in complete:
        return []
    movable = complete["E2-mov"]
    rows = []
    for base in fleets:
        if base["condition"] != "E2" or base["state"] != "complete":
            continue
        wall_deltas = []
        for directory in sorted(Path(base["run"]).glob("vm-??")):
            trials = [json.loads((Path(f["run"]) / directory.name / "result.json").read_text())["commands"]
                      for f in (complete["DRAM"], base, movable)]
            for ref, ordinary, mov in zip(*trials, strict=True):
                if not (ref["idx"] == ordinary["idx"] == mov["idx"] and ref["command"] == ordinary["command"] == mov["command"]):
                    raise ValueError(f"{directory}: mismatched command sequence")
                if ref["rc"] == ordinary["rc"] == mov["rc"]:
                    wall_deltas.append((mov["wall_ns"] - ordinary["wall_ns"]) / 1e9)
        sys_delta = movable["guest_system_core_s"] - base["guest_system_core_s"]
        cpu_per_cmd = sys_delta / base["commands"]
        wall_per_cmd = mean(wall_deltas)
        for name in ("E2-hm1", "E2-hm1s"):
            if name not in complete:
                continue
            group = [e for e in events if e["run"] == complete[name]["run"]]
            for model in ("move_pages", "dsa_depart_4k"):
                cpu = mean(sum(float(e[k]) for k in ("depart_total_core_s", "return_total_core_s",
                                                     "scan_core_s", "shrink_core_s")) for e in group)
                pause = mean(float(e["pause_ms"]) for e in group)
                if model == "dsa_depart_4k":
                    cpu += mean(float(e["dsa_4k_est_core_s"]) - float(e["depart_move_core_s"]) for e in group)
                    pause += mean(float(e["dsa_4k_est_ms"]) - float(e["depart_move_ms"]) for e in group)
                rows.append(dict(condition=name, base_rep=base["rep"], model=model, handoffs=len(group),
                                 commands=base["commands"], guest_system_delta_core_s=sys_delta,
                                 matched_commands=len(wall_deltas), matched_wall_delta_s=sum(wall_deltas),
                                 guest_system_delta_core_s_per_command=cpu_per_cmd, wall_delta_s_per_command=wall_per_cmd,
                                 residual_core_s_per_handoff=cpu, pause_ms_per_handoff=pause,
                                 cpu_commands_per_handoff=cpu/cpu_per_cmd if cpu_per_cmd > 0 else None,
                                 wall_commands_per_handoff=pause/1000/wall_per_cmd if wall_per_cmd > 0 else None))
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
                       ("common-heavy", common_heavy(args.out, fleets)), ("handoff-attempts", handoff_attempts(fleets, args.out)),
                       ("boot-reservations", boot_reservations(fleets)), ("break-even", break_even(fleets, args.out))):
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
