#!/usr/bin/env python3
"""Summarize the four E2 variants against DRAM at the same VM concurrency."""
import csv
import json
from collections import Counter
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "experiments/pv-demote"))
import pvreport
from pvmem import replay_issue

NS = 1_000_000_000
COUNTERS = ("faults", "queued", "skipped", "moved", "failed", "pending", "batches", "retries",
            "requests", "kthread_ns", "fault_ns", "pgpromote_success")
CONDITIONS = ("DRAM", "E2", "E2-scan", "E2-promote", "E2-both")


def elapsed_vcpu(start, end, count):
    a, b = start["vcpu_run_ns"], end["vcpu_run_ns"]
    if len(a) != count or a.keys() != b.keys() or any(b[t] < a[t] for t in a):
        raise ValueError("incomplete QEMU vCPU schedstat interval")
    return sum(b[t] - a[t] for t in a) / NS


def summarize(run, campaign, reference):
    directory = Path(run["path"])
    opt = directory.relative_to(campaign).parts[0]
    out = directory / "out"
    expected = [opt, "Y" if opt in ("E2-scan", "E2-both") else "N",
                "1" if opt in ("E2-promote", "E2-both") else "0"]
    knobs = (out / "guest-opt.txt").read_text().splitlines()
    condition = "DRAM" if opt == "DRAM" else "E2" if expected[1] == "Y" else "E2-noscan"
    if knobs[0].split() not in (expected, [condition, *expected[1:]]):
        raise ValueError(f"{directory}: guest knob readback {knobs[0]}")
    stats = {}
    for line in (out / "hint-stats.txt").read_text().splitlines():
        phase, *fields = line.split()
        stats[phase] = dict(zip(COUNTERS, map(int, fields), strict=True))
    delta = {k: stats["complete"][k] - stats["ready"][k] for k in COUNTERS}
    if delta["pending"] or delta["queued"] != delta["moved"] + delta["failed"]:
        raise ValueError(f"{directory}: undrained promotion accounting {delta}")
    row, _ = pvreport.summarize(run, reference)
    issue = replay_issue(run)
    if not run["completed"] or run["qemu_rc"] or not run["pv_42_configured"] or run.get("pv_valid") is False:
        raise ValueError(f"{directory}: incomplete replay or invalid PV counters")
    bounds = {(b["idx"], b["phase"]): b for b in run["host_memory"]["boundaries"]}
    a, b = bounds[-1, "ready"], bounds[-1, "complete"]
    demotions = run["demotions"]
    ops = [op for op in run["operations"] if op["operation"] == "demote_all"]
    if len(demotions) != len(ops) or (opt != "DRAM" and len(ops) != len(run["commands"])):
        raise ValueError(f"{directory}: missing demote_all operation")
    scan = []
    if ops:
        scan = [tuple(map(int, line.split())) for line in (out / "demote-scan-work.txt").read_text().splitlines()]
        if [idx for idx, probes, visits in scan] != [d["idx"] for d in demotions]:
            raise ValueError(f"{directory}: incomplete scan counters")
    daemon_process = None
    daemon_request = None
    if (directory / "daemon-stats.json").exists():
        daemon_request = json.loads((directory / "daemon-stats.json").read_text())["cpu_ns"] / NS
    elif opt == "DRAM":
        daemon_process = 0
    else:
        daemon_process = (b["daemon_ticks"] - a["daemon_ticks"]) / run["host_memory"]["host_clock_hz"]
    if opt != "DRAM":
        if run.get("pv_valid") is not True:
            raise ValueError(f"{directory}: missing guest/host PV validation")
        engine = "cpu" if (campaign / "phase").read_text().strip().startswith("tiny") else "dsa"
        with (directory / "pvcopyd.jsonl").open() as log:
            for line in log:
                request = json.loads(line)
                if request["kind"] == "request" and (request["engine"] != engine or request["fallback"]):
                    raise ValueError(f"{directory}: COPY used {request['engine']} fallback={request['fallback']}")
    return dict(trace=run["name"], condition=opt, vm=directory.name, command_issue=issue,
                demote_wall_s=sum(d["guest_wall_ns"] for d in demotions) / NS,
                demote_kernel_s=sum(d["kernel_ns"] for d in demotions) / NS,
                demote_pfn_probes=sum(probes for _, probes, _ in scan),
                demote_list_visits=sum(visits for _, _, visits in scan),
                **{f"demote_{key}_pages": sum(d[key] for d in demotions)
                   for key in ("scanned", "isolated", "migrated", "failed", "dropped")},
                demote_caller_core_s=sum(op["guest_kernel_cpu_ns"] for op in ops) / NS,
                demote_vcpu_core_s=sum(elapsed_vcpu(bounds[d["idx"], "end"], bounds[d["idx"], "post-demote"],
                                                   run["vcpus"]) for d in demotions),
                promote_pages=delta["pgpromote_success"], promote_gib=delta["pgpromote_success"] / 262144,
                promoted_by_worker_pages=delta["moved"], hint_faults=delta["faults"],
                batches=delta["batches"], retry_batches=delta["retries"], promotion_requests=delta["requests"],
                promotion_skipped_pages=delta["skipped"], promotion_failed_pages=delta["failed"],
                kthread_core_s=delta["kthread_ns"] / NS, hint_fault_core_s=delta["fault_ns"] / NS,
                promotion_vcpu_core_s=(delta["kthread_ns"] + delta["fault_ns"]) / NS,
                replay_vcpu_core_s=elapsed_vcpu(a, b, run["vcpus"]),
                daemon_replay_process_core_s=daemon_process, daemon_vm_service_core_s=daemon_request,
                daemon_vm_replay_core_s=((b["daemon_vm_cpu_ns"] - a["daemon_vm_cpu_ns"]) / NS
                                         if "daemon_vm_cpu_ns" in a and "daemon_vm_cpu_ns" in b else None),
                heavy_tax_pct=row["heavy_tax_pct"] if not issue else None, heavy_commands=row["heavy_n"])


def write_csv(path, rows):
    with path.open("w", newline="") as file:
        out = csv.DictWriter(file, fieldnames=rows[0])
        out.writeheader()
        out.writerows(rows)


def main(campaign):
    runs = pvreport.load([campaign / opt for opt in CONDITIONS])
    refs = pvreport.references(runs, 1.0)
    rows = []
    for run in runs:
        ref = refs.get(pvreport.identity(run))
        if not ref:
            raise ValueError(f"{run['path']}: missing DRAM replay with matching kernel, image and trace")
        rows.append(summarize(run, campaign, ref))
    expected = Counter(row["trace"] for row in rows if row["condition"] == "DRAM")
    for opt in CONDITIONS:
        if not expected or Counter(row["trace"] for row in rows if row["condition"] == opt) != expected:
            raise ValueError(f"{opt}: incomplete condition matrix")
    write_csv(campaign / "metrics.csv", rows)
    if (campaign / "phase").read_text().strip().endswith("fleet"):
        totals = []
        for opt in CONDITIONS:
            manifest = json.loads((campaign / opt / "manifest.json").read_text())
            if manifest["state"] != "complete" or len(manifest["vms"]) != expected.total():
                raise ValueError(f"{opt}: fleet run did not complete")
            cpu = 0
            if opt != "DRAM":
                with (campaign / opt / "pvcopyd.jsonl").open() as file:
                    final, = (r for r in map(json.loads, file) if r["kind"] == "daemon_total")
                cpu = final["daemon_cpu_ns"] / NS
            totals.append(dict(condition=opt, vms=len(manifest["vms"]), daemon_lifetime_core_s=cpu))
        write_csv(campaign / "fleet-daemon.csv", totals)
    if any(row["command_issue"] for row in rows):
        raise SystemExit("replay divergence recorded in metrics.csv")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
