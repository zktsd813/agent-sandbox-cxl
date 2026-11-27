#!/usr/bin/env python3
"""Summarize fleetvm manifests, host samples and unmodified tier results."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
import csv
import json
import math
from pathlib import Path

import pvreport as pv


def manifest_paths(inputs):
    paths = set()
    for p in inputs:
        if p.is_dir():
            paths.update(p.rglob("manifest.json"))
        else:
            paths.add(p)
    return sorted(paths)


def reference_key(m, vm, run):
    # Heavy tax needs the same co-runners, clock, capacity, image, seed and CPU budget.
    opts = m["options"]
    bundle = tuple((v["trace_sha256"],v["image"],v["vm_mib"],v["vcpu_cpus"],v["offset_s"]) for v in m["vms"])
    settings = tuple(opts.get(k) for k in ("cpus","vcpus","tcg","pinned","seed","gap_cap","max_commands",
                                           "align_first_demote","timeout","upper_gib"))
    return (bundle, settings, vm["slot"], pv.identity(run))


def sum_known(values):
    values = list(values)
    return sum(values) if values and all(x is not None for x in values) else None


def step_cpu(run):
    boundaries = {(r["idx"],r["phase"]):r for r in run["host_memory"]["boundaries"]}
    windows, vcpus = [], []
    for demote in run["demotions"]:
        idx = demote["idx"]
        start, stop = (boundaries.get((idx,phase),{}) for phase in ("end","post-demote"))
        if "marker_ns" not in start or "marker_ns" not in stop:
            return None, None
        windows.append((start["marker_ns"],stop["marker_ns"]))
        vcpus.append(pv.vcpu_delta(start.get("vcpu"),stop.get("vcpu")))
    return windows, sum_known(vcpus) if windows else 0


def daemon_work(path, windows, mode):
    total, queue = {}, []
    service = step = engine = pop = punch = discarded = 0
    ends = [b for _,b in windows or []]
    if path.exists():
        with path.open() as stream:
            for line in stream:
                r = json.loads(line)
                if r["kind"] == "total":
                    total = r
                if r["kind"] not in ("request","discard","sync"):
                    continue
                service += r["cpu_ns"]
                engine += r.get("wait_ns", 0)  # devdax DISCARD can submit a DSA MEMFILL
                if r["kind"] == "request":
                    pop += r.get("populate_ns",0)
                    if "queue_wait_ns" in r:
                        queue.append(r["queue_wait_ns"])
                if r["kind"] == "discard":
                    punch += r.get("discard_ns",0)
                    discarded += r["bytes"]
                t0, t1 = r["t0_ns"], r["t1_ns"]
                i = bisect_right(ends,t0)
                while windows and i < len(windows) and windows[i][0] < t1:
                    a,b = windows[i]
                    step += r["cpu_ns"] * max(0,min(b,t1)-max(a,t0)) / max(1,t1-t0)
                    i += 1
    queue.sort()
    stats_file = path.with_name("daemon-stats.json")
    stats = json.loads(stats_file.read_text()) if stats_file.exists() else {}
    if mode != "dram" and not total:
        raise ValueError(f"no drained daemon totals in {path}")
    return dict(daemon_service_core_s=service/1e9,
                step_daemon_core_s_est=step/1e9 if windows is not None else None,
                copy_requests=total.get("requests",0), copy_bytes=total.get("bytes",0), discard_bytes=discarded, dsa_wait_s=engine/1e9,
                copy_queue_s=sum(queue)/1e9 if mode=="shared" else None,
                copy_queue_p95_ms=queue[math.ceil(len(queue)*.95)-1]/1e6 if queue else None,
                copy_queue_max_ms=queue[-1]/1e6 if queue else None,
                populate_s=pop/1e9, punch_s=punch/1e9,
                populate_core_s=stats["populate_cpu_ns"]/1e9 if "populate_cpu_ns" in stats else None,
                punch_core_s=stats["punch_cpu_ns"]/1e9 if "punch_cpu_ns" in stats else None,
                reuse_bytes=stats.get("reuse_bytes"), populate_bytes=stats.get("populate_bytes"),
                mixed_rounds=stats.get("mixed_rounds"), urgent_quanta=stats.get("urgent_quanta"),
                private_daemon_core_s=(total["daemon_cpu_ns"]/1e9 if "daemon_cpu_ns" in total else None))


def average(samples, key, window, scale):
    if window[1] <= window[0]:
        return None
    times = [s["t_ns"] for s in samples]
    left = bisect_right(times, window[0]) - 1
    right = bisect_left(times, window[1])
    if left < 0 or right >= len(samples):
        return None
    covered = samples[left:right + 1]
    if any(s.get(key) is None for s in covered):
        return None
    points = [(s["t_ns"], s[key]/scale) for s in covered]
    area = pv.integral(points,[window])
    return area/((window[1]-window[0])/1e9) if area is not None else None


def write_csv(path, rows, empty_fields):
    fields = list(dict.fromkeys(k for row in rows for k in row)) or empty_fields
    with path.open("w") as f:
        writer = csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def report(inputs, out, threshold=1.0):
    manifests = []
    for path in manifest_paths(inputs):
        m = json.loads(path.read_text())
        if "vms" in m and "node2_required_kib" in m:
            manifests.append((path.parent,m))
    if not manifests:
        raise ValueError("no fleetvm manifests")
    refs = defaultdict(list)
    for path, m in manifests:
        if m["state"] == "complete" and m["options"]["mode"] == "dram":
            for v in m["vms"]:
                run, = pv.load([path/v["directory"]/"result.json"])
                refs[reference_key(m,v,run)].append({k:run.get(k) for k in (
                    "name","trace_sha256","image","vm_mib","gap_cap","kernel_sha256","kernel","completed",
                    "commands","node1_mib","pv_condition","qemu_rc","hz")})
    references = {k:pv.references(runs,threshold) for k,runs in refs.items()}
    fleets, guests, heavy = [], [], []
    for path, m in manifests:
        opts = m["options"]
        mode = opts["mode"]
        row = dict(run=str(path), mode=mode, k=len(m["vms"]), state=m["state"], error=m.get("error"),
                   tcg=opts["tcg"], tuned=opts.get("tuned"), headroom_mib=opts.get("headroom_mib"),
                   pressure_hold_ms=opts.get("pressure_hold_ms"), reuse_populated=opts.get("reuse_populated"),
                   priority=opts.get("priority"), all_replays_overlap_s=m.get("all_replays_overlap_s"))
        fleets.append(row)
        if m["state"] != "complete":
            continue
        vrows, starts, stops = [], [], []
        for v in m["vms"]:
            directory = path / v["directory"]
            run, = pv.load([directory/"result.json"])
            ref = references.get(reference_key(m,v,run),{}).get(pv.identity(run),{})
            summary, commands = pv.summarize(run,ref)
            for c in commands:
                if c["heavy"]:
                    heavy.append(dict(run=str(path),vm=v["directory"],idx=c["idx"],trace=v["name"],
                                      comparable=c["comparable"],tax_pct=c["tax_pct"],wall_s=c["wall_s"],
                                      reference_wall_s=ref[c["idx"]]["wall_ns"]/1e9,
                                      reference_cpu_s=ref[c["idx"]]["cpu_s"]))
            windows, vcpu = step_cpu(run)
            work = daemon_work(directory/"pvcopyd.jsonl",windows,mode)
            ops = [o for o in run["operations"] if o["operation"]=="demote_all"]
            kernel = (sum(o["guest_kernel_cpu_ns"] for o in ops)/1e9
                      if len(ops)==len(run["demotions"]) else None)
            guest = dict(run=str(path),vm=v["directory"],cid=v["cid"],trace=v["name"],engine=v["engine"],
                         heavy_tax_pct=summary["heavy_tax_pct"],heavy_commands=summary["heavy_expected"],
                         heavy_matched=summary["heavy_n"],tax_valid=summary["tax_valid"],
                         guest_demote_kernel_core_s=kernel,vcpu_step_core_s=vcpu,
                         demote_migrated_pages=sum(d["migrated"] for d in run["demotions"]),
                         demote_failed_pages=sum(d["failed"] for d in run["demotions"]),
                         vcpu_replay_core_s=summary["host_vcpu_s"], **work)
            guest["step_host_core_s_est"] = sum_known([vcpu,work["step_daemon_core_s_est"]])
            guest["accounted_move_core_s"] = sum_known([kernel,work["daemon_service_core_s"]])
            guests.append(guest)
            vrows.append(guest)
            starts.append(run["ready_ns"])
            stops.append(next(t for t,s in run["markers"] if s.startswith("SWE_COMPLETE")))
        for key in ("daemon_service_core_s","guest_demote_kernel_core_s","vcpu_step_core_s","vcpu_replay_core_s",
                    "step_host_core_s_est","accounted_move_core_s","dsa_wait_s","copy_queue_s","copy_requests","copy_bytes","discard_bytes",
                    "demote_migrated_pages","demote_failed_pages",
                    "populate_s","punch_s","populate_core_s","punch_core_s","reuse_bytes","populate_bytes"):
            row[key] = sum_known(v[key] for v in vrows)
        row["daemon_total_core_s"] = (sum_known(v["private_daemon_core_s"] for v in vrows) if mode=="legacy" else 0)
        if mode == "shared":
            with (path / "pvcopyd.jsonl").open("rb") as log:
                total = json.loads(deque(log,maxlen=1)[0])
            if total["kind"] != "daemon_total" or total["vms"]:
                raise ValueError(f"{path}: missing shared daemon drain")
            row.update(daemon_total_core_s=total["daemon_cpu_ns"]/1e9,max_waiting_vms=total["max_waiting_vms"],
                       mixed_rounds=total["mixed_rounds"],mixed_dsa_batches=total.get("mixed_dsa_batches"))
        window = min(starts),max(stops)
        with (path/"host.jsonl").open() as f:
            samples = [{k:v for k,v in json.loads(line).items() if k!="dsa"} for line in f]
        row.update(replay_wall_s=(window[1]-window[0])/1e9,
                   host_node2_avg_gib=average(samples,"node2_used_kib",window,1<<20),
                   fleet_cxl_avg_gib=average(samples,"fleet_cxl_bytes",window,1<<30),
                   slow_memfd_avg_gib=average(samples,"n1_memfd_bytes",window,1<<30))
    out.mkdir(parents=True,exist_ok=True)
    write_csv(out/"fleet.csv", fleets, ("run", "mode", "k", "state"))
    write_csv(out/"vms.csv", guests, ("run", "vm", "cid", "trace", "engine", "heavy_tax_pct"))
    write_csv(out/"heavy-commands.csv", heavy, ("run", "vm", "idx", "trace", "comparable",
                                               "tax_pct", "wall_s", "reference_wall_s", "reference_cpu_s"))
    return fleets


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("inputs",nargs="+",type=Path)
    ap.add_argument("--out",type=Path,required=True)
    ap.add_argument("--heavy-cpu-s",type=float,default=1.)
    args = ap.parse_args()
    for row in report(args.inputs,args.out,args.heavy_cpu_s):
        print(json.dumps(row))
