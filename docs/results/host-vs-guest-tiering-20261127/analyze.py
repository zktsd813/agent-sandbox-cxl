#!/usr/bin/env python3
"""Rebuild the 44 pvmem tables and the two report CSVs from the completed replay."""
import argparse
import csv
import json
from pathlib import Path
import subprocess
import sys

WORKTREE = Path("/home/ijkim/agent-sandbox-cxl-wt/44")
PV = WORKTREE / "experiments/pv-demote"
REPORT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(PV))
import pvmem
import pvreport

TRACES = {"bat": "sharkdp__bat-562", "hugo": "gohugoio__hugo-12579", "druid": "apache__druid-15402"}
CONDITIONS = ("DRAM", "C", "E1", "E2", "H-bulk", "H-bulk-bg", "H-none")
GUEST_MOVE = ("C", "E1", "E2")
PAGES_PER_GIB = 1 << 18  # 4 KiB pages
COPY_CPU_S_PER_GIB = 0.258  # bud05, one memcpy thread, CXL to DRAM, experiment 31f
NS = 1_000_000_000
KVM = ("pf_fixed", "exits")
BASE_FIELDS = (
    "heavy_tax_pct host_replay_s replay_s host_total_cpu_s vcpu_s guest_kernel_s pvcopyd_cpu_s "
    "demote_wall_s demote_cpu_s demote_moved_pages demote_failed_pages "
    "promote_wall_s promote_cpu_s promote_moved_pages promote_failed_pages "
    "free_moved_pages free_resident_pages free_scan_cpu_s free_scan_wall_s "
    "kvm_pf_fixed kvm_exits step_end_total_cpu_s residency_cpu_s discard_bytes populate_s"
).split()
for tier in ("dram", "cxl"):
    BASE_FIELDS += [f"{tier}_{field}" for field in ("source", "host_gib_s", "host_avg_gib", "host_max_gib", "proc_avg_gib")]


def write_csv(path, rows):
    fields = dict.fromkeys(key for row in rows for key in row)
    with path.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def run_issue(raw, base):
    issues = []
    if not raw["completed"]:
        issues.append("missing SWE_COMPLETE")
    if raw["qemu_rc"]:
        issues.append(f"QEMU rc {raw['qemu_rc']}")
    if base["replay_issue"]:
        issues.append(base["replay_issue"])
    if raw.get("pv_42_configured") is False:
        issues.append("boundary sequence or policy readback failed")
    if raw.get("pv_valid") is False:
        issues.append("COPY counter, fallback or completion check failed")
    mover = raw.get("host_tier", {})
    if mover.get("valid") is False:
        events = mover["events"]
        failed = sum(e["failed_pages"] for e in events)
        unverified = sum(not e["placement_verified"] for e in events)
        issues.append(f"host move validation failed ({failed} failed pages, {unverified} unverified placements)")
    return " | ".join(issues)


def step_rows(trace, cond, raw):
    host = {(b["idx"], b["phase"]): b.get("kvm", {}) for b in raw["host_memory"]["boundaries"]}
    moves = pvmem.migration_edges(raw)
    mover = raw.get("host_tier", {})
    returns = {e["idx"]: e for e in mover.get("events", []) if e["op"] == "promote"}
    schedule = {e["idx"]: e for e in mover.get("schedule", [])}
    rows = []
    for cmd in raw["commands"]:
        i = cmd["idx"]
        down = moves.get((i, "post-demote"), {})
        up = returns.get(i, {})
        row = dict(trace=trace, condition=cond, idx=i, command_wall_s=cmd["wall_ns"] / NS,
                   cmd_pgpromote_success=cmd.get("vmstat", {}).get("pgpromote_success"),
                   demote_wall_s=down.get("move_wall_s"), demote_cpu_s=down.get("move_cpu_s"),
                   demote_pages=down.get("moved_pages"), free_moved_pages=down.get("free_moved_pages"),
                   guest_caller_sys_s=down.get("guest_caller_sys_s"),
                   daemon_copy_cpu_s=down.get("daemon_copy_cpu_s"), host_promote_pages=up.get("moved_pages"))
        if up:
            timing = schedule[i]
            for name in ("wall", "cpu"):
                row[f"host_promote_{name}_s"] = up[name + "_ns"] / NS
            if "end_marker_ns" in timing:
                overlap = min(up["end_ns"], timing["end_marker_ns"]) - max(up["start_ns"], timing["release_ns"])
                row["host_promote_overlap_s"] = max(0, overlap) / NS
                row["host_promote_tail_s"] = max(0, up["end_ns"] - max(up["start_ns"], timing["end_marker_ns"])) / NS
        for phase, a, b in (("gap", (i - 1, "post-demote"), (i, "start")),
                            ("cmd", (i, "start"), (i, "end")),
                            ("step_end", (i, "end"), (i, "post-demote"))):
            for counter in KVM:
                row[f"{phase}_{counter}"] = pvmem.counter_delta(host.get(a, {}), host.get(b, {}), counter)
        rows.append(row)
    return rows


def memory_allocation(row, raw, cond):
    memory = raw["host_memory"]
    bounds = memory["boundaries"]
    span = pvmem.window({(r["idx"], r["phase"]): r for r in bounds})
    observations = memory["samples"] + bounds
    if not span:
        return
    averages = []
    for n, tier in enumerate(("dram", "cxl")):
        key = f"n{n}_bytes"
        points = sorted({r["t_ns"]: r[key] / pvmem.GIB for r in observations if key in r}.items())
        if n == 1 and raw["node1_mib"] == 0:
            points = [(t, 0) for t in span]
        stats = pvmem.memory_stats(points, span)
        averages.append(stats[1])
        for metric, value in zip(("gib_s", "avg_gib", "max_gib"), stats):
            row[f"m{n}_alloc_{metric}"] = value
        # A fixed backend's allocated blocks identify its tier even after QEMU unmaps it.
        if not cond.startswith("H-") and not raw.get("node1_dram") and not row[f"{tier}_host_gib_s"] and stats[0] is not None:
            row[f"{tier}_source"] = "fixed_memfd"
            for metric, value in zip(("gib_s", "avg_gib", "max_gib"), stats):
                row[f"{tier}_host_{metric}"] = value
    row["backing_total_avg_gib"] = sum(averages) if None not in averages else None


def vcpu_coverage(row, raw):
    if row["vcpu_s"]:
        row.update(vcpu_observed_s=float(row["vcpu_s"]), vcpu_source="ready..complete", vcpu_missing_tail_ms=0)
        return
    bounds = {b["phase"]: b for b in raw["host_memory"]["boundaries"] if b["idx"] == -1}
    first = bounds.get("ready", {}).get("vcpu", {})
    end = bounds.get("complete", {}).get("vcpu", {}).get("t_ns")
    if not first or not end:
        return
    host = raw["host"]
    snapshots = [(f"command {i} {phase}", s) for i, pair in host["vcpu_events"].items() for phase, s in pair.items()]
    snapshots += [("host 1 s sample", r["vcpu"]) for r in host["samples_1s"] if r.get("vcpu")]
    for source, snap in sorted(snapshots, key=lambda pair: pair[1]["t_ns"], reverse=True):
        if first["t_ns"] <= snap["t_ns"] <= end:
            cpu = pvreport.vcpu_delta(first, snap)
            if cpu is not None:
                row.update(vcpu_observed_s=cpu, vcpu_source=source, vcpu_missing_tail_ms=(end - snap["t_ns"]) / 1e6)
                return


def summarize(trace, cond, path, base):
    raw = json.loads((path / "result.json").read_text())
    valid = base["valid"] == "True"
    row = dict(trace=trace, condition=cond, valid=valid, issue=run_issue(raw, base), path=str(path))
    row.update((field, base[field]) for field in BASE_FIELDS)
    if not valid or not raw.get("host_memory"):
        return row, []
    if (raw.get("pv_condition") or "DRAM") != cond or raw["name"] != TRACES[trace]:
        raise ValueError(f"{path}: condition or trace mismatch")
    memory_allocation(row, raw, cond)
    vcpu_coverage(row, raw)
    steps = step_rows(trace, cond, raw)
    events = raw.get("host_tier", {}).get("events", [])
    down = [e for e in events if e["op"] == "demote"]
    up = [e for e in events if e["op"] == "promote"]
    row["host_mover_cpu_s"] = sum(e["cpu_ns"] for e in events) / NS
    if base["vcpu_s"] and base["pvcopyd_cpu_s"]:
        row["vcpu_daemon_mover_s"] = float(base["vcpu_s"]) + float(base["pvcopyd_cpu_s"]) + row["host_mover_cpu_s"]
    if cond in GUEST_MOVE:
        row["demote_copy_requests"] = pvmem.sum_field(raw["demotions"], "pv_requests")
        row["demote_copy_bytes"] = pvmem.sum_field(raw["demotions"], "pv_bytes")
        copy_ns = pvmem.sum_field(raw["demotions"], "pv_host_wall_ns")
        row["demote_daemon_copy_wall_s"] = copy_ns / NS if copy_ns is not None else None
        row["demote_guest_caller_sys_s"] = pvmem.sum_field(steps, "guest_caller_sys_s")
        row["demote_pvcopyd_copy_cpu_s"] = pvmem.sum_field(steps, "daemon_copy_cpu_s")
    if cond.startswith("H-"):
        free = int(base["free_moved_pages"])
        row["free_moved_gib"] = free / PAGES_PER_GIB
        moved = int(base["demote_moved_pages"])
        row["free_moved_pct"] = 100 * free / moved if moved else None
        row["demote_vm_pause_s"] = sum(e["pause_wall_ns"] for e in down) / NS
        row["promote_vm_pause_s"] = sum(e.get("pause_wall_ns", 0) for e in up) / NS
        return_steps = [s for s in steps if s["host_promote_pages"] is not None]
        for key in ("host_promote_overlap_s", "host_promote_tail_s"):
            row[key] = pvmem.sum_field(return_steps, key)
    start, end = (pvreport.counters(path / "out" / f"vmstat-{phase}.txt") for phase in ("start", "end"))
    for key in sorted((start.keys() | end.keys()) | {"pgpromote_success", "numa_pages_migrated"}):
        if key.startswith(("pgpromote_", "numa_")):
            row[key] = pvmem.counter_delta(start, end, key)
    pages = row["pgpromote_success"]
    row["guest_auto_promote_gib"] = pages / PAGES_PER_GIB if pages is not None else None
    if cond in GUEST_MOVE and pages is not None:
        row["guest_promote_copy_cpu_est_s"] = pages / PAGES_PER_GIB * COPY_CPU_S_PER_GIB
    row["cmd_pgpromote_success"] = pvmem.sum_field(steps, "cmd_pgpromote_success")
    later = [s for s in steps if s["idx"] > 0]
    for counter in KVM:
        for phase, windows in (("gap", later), ("cmd_after_first", later), ("step_end", steps)):
            key = "cmd" if phase == "cmd_after_first" else phase
            row[f"{phase}_{counter}"] = pvmem.sum_field(windows, f"{key}_{counter}")
    row["commands"] = len(steps)
    return row, steps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=WORKTREE / ".local/runs44")
    root = parser.parse_args().runs.resolve()
    log = root / "run.log"
    if not log.is_file() or "RUN44_DONE" not in log.read_text(errors="replace"):
        parser.exit(1, f"{log}: waiting for RUN44_DONE\n")
    paths = {}
    for trace, full_name in TRACES.items():
        directory = root / full_name
        if not directory.is_dir():
            directory = root / trace
        for cond in CONDITIONS:
            paths[trace, cond] = directory / cond
    inputs = [p / "result.json" for p in paths.values() if (p / "result.json").is_file()]
    base = {}
    if inputs:
        output = root / "analysis"
        subprocess.run([sys.executable, "-B", PV / "pvmem.py", *inputs, "--out", output], check=True)
        with (output / "runs.csv").open() as file:
            base = {Path(r["path"]): r for r in csv.DictReader(file)}
    rows, steps = [], []
    for (trace, cond), path in paths.items():
        if path not in base:
            rows.append(dict(trace=trace, condition=cond, valid=False, issue="missing replay result", path=str(path)))
            continue
        row, cmd_rows = summarize(trace, cond, path, base[path])
        rows.append(row)
        steps.extend(cmd_rows)
    write_csv(REPORT / "comparison.csv", rows)
    write_csv(REPORT / "steps.csv", steps)
    print(f"{sum(r['valid'] for r in rows)}/{len(rows)} valid runs, {len(steps)} command rows")


if __name__ == "__main__":
    main()
