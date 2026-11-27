#!/usr/bin/env python3
"""Read tier-ratio result folders; write CSV and Markdown without changing them.

Guest CLOCK_MONOTONIC defines replay/memory windows. Host CLOCK_MONOTONIC is
used only for host counters and request attribution; the two are never mixed.
Memory is MemTotal-MemFree (including kernel memory), never anon+file. Linear
interpolation integrates samples plus measured command/step boundaries. NA is
preserved when actual node totals, coverage, CPU or a DRAM reference are absent.
"""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
import re
import statistics

GIB_KIB = 1 << 20
CPU_FIELDS = ("cpu_user_ticks", "cpu_sys_ticks", "cpu_softirq_ticks", "cpu_irq_ticks")
VM_FIELDS = ("pgpromote_success", "pgpromote_candidate", "numa_hint_faults", "numa_pages_migrated",
             "pgdemote_kswapd", "pgdemote_direct", "pgdemote_khugepaged")


def table(path):
    if not path.exists():
        return []
    with path.open() as file:
        reader = csv.DictReader(file, delimiter="\t")
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError(f"bad TSV header: {path}")
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"short/long TSV row: {path}")
            rows.append({key: int(value) if value.lstrip("-").isdigit() else value for key, value in row.items()})
        return rows


def counters(path):
    if not path.exists():
        return {}
    return {parts[0]: int(parts[1]) for line in path.read_text().splitlines()
            if len(parts := line.split()) == 2 and parts[1].lstrip("-").isdigit()}


def finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def median(values):
    values = [v for v in values if finite(v)]
    return statistics.median(values) if values else None


def is_dram(run):
    if "node1_mib" in run:
        return run["node1_mib"] == 0 and not run.get("pv_condition")
    return run.get("condition") == "dram" or (run.get("node0_mib") == run.get("vm_mib") and not run.get("pv_condition"))


def identity(run):
    # Different gap schedules, images, trace versions or total RAM are distinct
    # experiments. A nominal node-0 size is deliberately not a reference key.
    return (run["name"], run.get("trace_sha256"), run.get("image"), run.get("vm_mib"), run.get("gap_cap"),
            run.get("kernel_sha256") or run.get("kernel"))


def command_cpu(command, hz):
    if all(f in command for f in CPU_FIELDS):
        return sum(command[f] for f in CPU_FIELDS) / hz
    return command["busy_ticks"] / hz if "busy_ticks" in command else None


def load(paths):
    files = set()
    for raw in paths:
        path = Path(raw)
        if path.is_file():
            files.add(path.resolve())
        elif (path / "result.json").exists():
            files.add((path / "result.json").resolve())
        else:
            files.update(p.resolve() for p in path.rglob("result.json"))
    runs = []
    for path in sorted(files):
        run = json.loads(path.read_text())
        if "name" not in run or "commands" not in run:
            continue  # e.g. the TCG correctness result, not a replay
        run = dict(run, path=str(path.parent))
        out = path.parent / "out"
        for key, name in (("boundaries", "boundaries.tsv"), ("operations", "operations.tsv"),
                          ("promotions", "promote-back.tsv"), ("demotions", "demote-all.tsv"),
                          ("promote_records", "records.tsv"), ("bg_overlap", "bg-overlap.tsv"), ("schedule", "schedule.tsv")):
            if key not in run:
                run[key] = table(out / name)
        tick_file = out / "clock-ticks.txt"
        run["hz"] = run.get("guest_clock_hz") or (int(tick_file.read_text()) if tick_file.exists() else 100)
        run["hz_assumed"] = not run.get("guest_clock_hz") and not tick_file.exists()
        run["samples"] = table(out / "samples.tsv")
        runs.append(run)
    return runs


def references(runs, threshold, *, open_loop=False):
    groups = defaultdict(list)
    for run in runs:
        if is_dram(run) and run.get("completed") and run.get("qemu_rc", 0) == 0:
            groups[identity(run)].append(run)
    result = {}
    for key, group in groups.items():
        commands = defaultdict(list)
        for run in group:
            for command in run["commands"]:
                if open_loop or (command["rc"] != 137 and command.get("expected_rc") in (None, command["rc"])):
                    commands[command["idx"]].append((command, run["hz"]))
        reference = {}
        for idx, pairs in commands.items():
            rc = Counter(c["rc"] for c, _ in pairs).most_common(1)[0][0]
            pairs = [(c, hz) for c, hz in pairs if c["rc"] == rc]
            cpu = median(command_cpu(c, hz) for c, hz in pairs)
            reference[idx] = dict(wall_ns=median(c["wall_ns"] for c, _ in pairs), cpu_s=cpu,
                                  rc=rc, command=pairs[0][0].get("command"), gap_s=pairs[0][0].get("gap_s"),
                                  heavy=cpu is not None and cpu >= threshold)
        result[key] = reference
    return result


def merged(intervals):
    result = []
    for a, b in sorted(intervals):
        if b <= a:
            continue
        if result and a <= result[-1][1]:
            result[-1] = (result[-1][0], max(b, result[-1][1]))
        else:
            result.append((a, b))
    return result


def interpolate(points, t):
    if not points or t < points[0][0] or t > points[-1][0]:
        return None
    index = bisect_right(points, (t, math.inf)) - 1
    if points[index][0] == t or index == len(points) - 1:
        return points[index][1]
    a, x = points[index]
    b, y = points[index + 1]
    return x + (y - x) * (t - a) / (b - a)


def integral(points, windows):
    total = 0.0
    for a, b in merged(windows):
        x, y = interpolate(points, a), interpolate(points, b)
        if x is None or y is None:
            return None
        left = bisect_right(points, (a, math.inf))
        right = bisect_left(points, (b, -math.inf))
        inside = [(a, x), *points[left:right], (b, y)]
        total += math.fsum((t1 - t0) * (v0 + v1) / 2 for (t0, v0), (t1, v1) in zip(inside, inside[1:])) / 1e9
    return total


def node_totals(run):
    totals = {}
    out = Path(run["path"]) / "out"
    texts = [run.get("layout") or ""]
    texts += [p.read_text() for p in (out / "nodes-end.txt", out / "layout.txt") if p.exists()]
    for text in texts:
        for node, value in re.findall(r"Node\s+(\d+)\s+MemTotal:\s+(\d+)", text):
            totals[int(node)] = int(value)
    return totals


def memory_points(run, node):
    points, total = {}, node_totals(run).get(node)
    for row in run["samples"]:
        used = row.get(f"n{node}_Used")
        if used is None and (size := row.get(f"n{node}_MemTotal", total)) is not None:
            free = row.get(f"n{node}_MemFree")
            used = size - free if free is not None and free >= 0 else None
        if used is not None and used >= 0:
            points[row["t_ns"]] = used / GIB_KIB
    # Boundary data overrides an occasional sampler collision at the same ns.
    for row in run["boundaries"]:
        if (value := row.get(f"n{node}_used_kib")) is not None and value >= 0:
            points[row["t_ns"]] = value / GIB_KIB
    for row in run["commands"]:
        for phase, endpoint in ((0, "t0_ns"), (1, "t1_ns")):
            if (value := row.get(f"n{node}_used_kib_{phase}")) is not None and value >= 0:
                points[row[endpoint]] = value / GIB_KIB
    if node == 1 and is_dram(run) and not points:
        points = {t: 0.0 for t, _ in memory_points(run, 0)}
    return sorted(points.items())


def replay_windows(run):
    phases = {row["phase"]: row["t_ns"] for row in run["boundaries"] if row["phase"] in ("ready", "complete")}
    commands = merged((c["t0_ns"], c["t1_ns"]) for c in run["commands"])
    if not commands:
        return None, [], []
    span = (phases.get("ready", commands[0][0]), phases.get("complete", commands[-1][1]))
    waits = [(a[1], b[0]) for a, b in zip(commands, commands[1:]) if b[0] > a[1]]
    return span, commands, waits


def vcpu_delta(start, end):
    if not start or not end:
        return None
    a, b = start.get("threads", {}), end.get("threads", {})
    if not a or a.keys() != b.keys() or any(a[t]["start_ticks"] != b[t]["start_ticks"] for t in a):
        return None
    delta = sum(b[t][key] - a[t][key] for t in a for key in ("user_ticks", "sys_ticks"))
    return delta / start["hz"] if delta >= 0 else None


def summarize(run, reference, *, open_loop=False):
    span, commands, waits = replay_windows(run)
    row = dict(trace=run["name"], condition="DRAM" if is_dram(run) else run.get("condition", run.get("pv_condition")),
               vm_mib=run.get("vm_mib"), node0_mib=run.get("node0_mib"), rep=run.get("rep", 0),
               trace_sha256=run.get("trace_sha256"), image=run.get("image"), gap_cap=run.get("gap_cap"),
               kernel_id=run.get("kernel_sha256") or run.get("kernel"),
               completed=bool(run.get("completed")), path=run["path"], guest_hz_assumed=run["hz_assumed"])
    row["pv_valid"] = run.get("pv_valid")
    warnings = []
    weighted, weight, heavy_n = 0.0, 0.0, 0
    per_command = []
    heavy_expected = sum(c["heavy"] for c in reference.values()) if reference else 0
    for c in run["commands"]:
        ref = reference.get(c["idx"]) if reference else None
        paired = bool(ref and ref["wall_ns"] > 0 and c.get("command") == ref.get("command"))
        if open_loop:
            paired = bool(paired and c["wall_ns"] > 0 and finite(ref["cpu_s"])
                          and c.get("gap_s") == ref.get("gap_s"))
        valid = paired and c["rc"] == ref["rc"] and (
            open_loop or (c["rc"] != 137 and c.get("expected_rc") in (None, c["rc"])))
        if valid and ref["heavy"]:
            weighted += ref["cpu_s"] * c["wall_ns"] / ref["wall_ns"]
            weight += ref["cpu_s"]
            heavy_n += 1
        host_cpu = c.get("host_vcpu", {})
        per_command.append(dict(trace=row["trace"], condition=row["condition"], rep=row["rep"],
            node0_mib=row["node0_mib"], idx=c["idx"], rc=c["rc"], wall_s=c["wall_ns"] / 1e9,
            guest_cpu_s=command_cpu(c, run["hz"]), heavy=bool(ref and ref["heavy"]), paired=paired, comparable=valid,
            tax_pct=(c["wall_ns"] / ref["wall_ns"] - 1) * 100 if valid else None,
            host_vcpu_s=(host_cpu["user_s"] + host_cpu["sys_s"]) if host_cpu.get("complete") else None,
            host_pvcopyd_cpu_s=c.get("host_pvcopyd", {}).get("cpu_ns", 0) / 1e9 if "host_pvcopyd" in c else None,
            host_pvcopyd_wall_s=c.get("host_pvcopyd", {}).get("wall_ns", 0) / 1e9 if "host_pvcopyd" in c else None,
            **{f: c.get(f) for f in (*CPU_FIELDS, "cpu_iowait_ticks")},
            **{key: c.get("vmstat", {}).get(key) for key in VM_FIELDS}))
    full_pair = bool(reference and len(per_command) == len(reference) and
                     {c["idx"] for c in per_command} == reference.keys() and all(c["paired"] for c in per_command))
    included = open_loop or (heavy_n == heavy_expected and all(c["comparable"] for c in per_command))
    tax_valid = bool(row["completed"] and run.get("qemu_rc", 0) == 0 and run.get("pv_valid") is not False
                     and weight and full_pair and included)
    row.update(heavy_n=heavy_n, heavy_expected=heavy_expected, tax_valid=tax_valid,
               heavy_tax_pct=(weighted / weight - 1) * 100 if tax_valid else None,
               heavy_matched_cpu_s=weight, full_dram_pair=full_pair,
               replay_s=(span[1] - span[0]) / 1e9 if span else None,
               command_s=sum(b - a for a, b in commands) / 1e9,
               llm_wait_s=sum(b - a for a, b in waits) / 1e9,
               replay_window="ready..complete" if any(b["phase"] == "complete" for b in run["boundaries"]) else "first..last command")
    if not reference:
        warnings.append("no compatible DRAM reference")
    if not tax_valid:
        warnings.append("tax unavailable: incomplete/divergent/missing heavy comparison")
    if run.get("pv_valid") is False:
        warnings.append("offload counters/fallback invalid")
    for node in (0, 1):
        points = memory_points(run, node)
        prefix = f"n{node}"
        area = integral(points, [span]) if span else None
        cmd_area, wait_area = integral(points, commands), integral(points, waits)
        peak_values = [v for t, v in points if span and span[0] <= t <= span[1]]
        row.update({f"{prefix}_integral_gib_s": area,
                    f"{prefix}_command_avg_gib": cmd_area / row["command_s"] if cmd_area is not None and row["command_s"] else None,
                    f"{prefix}_llm_avg_gib": wait_area / row["llm_wait_s"] if wait_area is not None and row["llm_wait_s"] else None,
                    f"{prefix}_max_gib": max(peak_values) if peak_values else None})
        for phase in ("start", "end", "post-demote", "post-promote"):
            values = [b[f"n{node}_used_kib"] / GIB_KIB for b in run["boundaries"]
                      if b["phase"] == phase and b.get(f"n{node}_used_kib", -1) >= 0]
            row[f"{prefix}_{phase.replace('-', '_')}_avg_gib"] = statistics.mean(values) if values else None
        if area is None:
            warnings.append(f"node {node} used unavailable or not covered")
    for operation, key in (("demote", "demotions"), ("promote", "promotions")):
        stats = run[key]
        row[f"{operation}_pages"] = sum(s["migrated"] for s in stats)
        row[f"{operation}_kernel_wall_s"] = sum(s["kernel_ns"] for s in stats) / 1e9
        row[f"{operation}_guest_wall_s"] = sum(s["guest_wall_ns"] for s in stats) / 1e9
        ops = [o for o in run["operations"] if o["operation"] == ("demote_all" if key == "demotions" else "promote_back")]
        row[f"{operation}_guest_kernel_s"] = sum(o["guest_kernel_cpu_ns"] for o in ops) / 1e9 if ops else (0 if not stats else None)
    for key in ("skipped_gone", "skipped_moved", "failed", "nospace"):
        row[f"promote_{key}"] = sum(s[key] for s in run["promotions"])
    row["demote_failed_pages"] = sum(s.get("failed", 0) for s in run["demotions"])
    row["demote_dropped_pages"] = sum(s.get("dropped", 0) for s in run["demotions"])
    row["turn_demote_pages"] = sum(s.get("n0_migrated", 0) for s in run.get("turns", []))
    row["turn_kernel_wall_s"] = sum(s.get("total_ns", 0) for s in run.get("turns", [])) / 1e9
    records = run.get("promote_records", [])
    bitmaps = [s for s in records if "bitmap_bytes" in s]
    for key in ("overflow_records", "overflow_pages"):
        legacy = [s[key] for s in records if key in s]
        row[f"record_{key}"] = sum(legacy) if legacy else (0 if bitmaps or not run["demotions"] else None)
    if row["record_overflow_pages"]:
        warnings.append("return-set record overflow")
    slab = [s["slab_bytes"] for s in records if "slab_bytes" in s]
    row["record_max_slab_mib"] = max(slab) / (1 << 20) if slab else None
    row["record_max_bitmap_mib"] = max(s["bitmap_bytes"] for s in bitmaps) / (1 << 20) if bitmaps else None
    out = Path(run["path"]) / "out"
    start, end = counters(out / "vmstat-start.txt"), counters(out / "vmstat-end.txt")
    for key in VM_FIELDS:
        row[key] = end[key] - start[key] if key in start and key in end else None
    cpu_start = next((b for b in run["boundaries"] if b["phase"] == "ready"), {})
    cpu_end = next((b for b in run["boundaries"] if b["phase"] == "complete"), {})
    cpu_source = "replay boundaries"
    if not all(f in cpu_start and f in cpu_end for f in CPU_FIELDS):
        cpu_start = run["samples"][0] if run["samples"] else {}
        cpu_end = run["samples"][-1] if run["samples"] else {}
        cpu_source = "sampler coverage"
    for field in (*CPU_FIELDS, "cpu_iowait_ticks", "cpu_steal_ticks"):
        row[field.removesuffix("_ticks") + "_s"] = (cpu_end[field] - cpu_start[field]) / run["hz"] if field in cpu_start and field in cpu_end else None
    values = [row[f.removesuffix("_ticks") + "_s"] for f in CPU_FIELDS]
    row["guest_cpu_s"] = sum(values) if all(finite(v) for v in values) else None
    row["guest_cpu_source"] = cpu_source
    host = run.get("host", {})
    row["host_vcpu_s"] = vcpu_delta(host.get("vcpu_at_ready"), host.get("vcpu_at_complete"))
    total = run.get("pvcopyd") or {}
    stats = run.get("pv_stats") or {}
    disabled = is_dram(run) or run.get("pv_condition") in ("A", "B", "P-sync-cpu", "P-bg-cpu") or stats.get("requests") == 0
    row["host_pvcopyd_cpu_s"] = total.get("cpu_ns", 0) / 1e9 if total else (0 if disabled else None)
    row["host_pvcopyd_wall_s"] = total.get("wall_ns", 0) / 1e9 if total else (0 if row["host_pvcopyd_cpu_s"] == 0 else None)
    before, after = host.get("cache_at_ready", {}), host.get("cache_at_complete", {})
    delta = after["node0_file_kib"] - before["node0_file_kib"] if "node0_file_kib" in before and "node0_file_kib" in after else None
    row["host_cache_delta_gib"] = delta / GIB_KIB if delta is not None else None
    row["host_cache_increase_gib"] = max(delta, 0) / GIB_KIB if delta is not None else None
    samples = host.get("samples_1s", [])
    live = [s for s in samples if before.get("t_ns", -math.inf) <= s["t_ns"] <= after.get("t_ns", math.inf)]
    row["host_cache_max_increase_gib"] = max(0, max(s["node0_file_kib"] for s in live) - before["node0_file_kib"]) / GIB_KIB if live and "node0_file_kib" in before else None
    row["host_node2_max_gib"] = max(s["node2_used_kib"] for s in live if "node2_used_kib" in s) / GIB_KIB if any("node2_used_kib" in s for s in live) else None
    row["bg_overlap_s"] = sum(s["overlap_ns"] for s in run["bg_overlap"]) / 1e9
    row["bg_tail_s"] = sum(s["tail_ns"] for s in run["bg_overlap"]) / 1e9
    row["late_s"] = sum(s["late_ns"] for s in run["schedule"]) / 1e9
    row["warnings"] = "; ".join(warnings)
    return row, per_command


def footprints(runs, refs):
    groups = defaultdict(list)
    for run in runs:
        if not is_dram(run) or not run.get("completed"):
            continue
        reference = refs.get(identity(run), {})
        heavy = [c for c in run["commands"] if reference.get(c["idx"], {}).get("heavy")]
        peaks = []
        for command in heavy:
            for sample in run["samples"]:
                if command["t0_ns"] <= sample["t_ns"] <= command["t1_ns"]:
                    values = [sample.get(f"n{n}_{field}") for n in (0, 1) for field in ("AnonPages", "FilePages")]
                    if all(v is not None for v in values):
                        peaks.append(sum(max(v, 0) for v in values) / 1024)
            for phase in (0, 1):
                values = [command.get(f"n{n}_{field}_kib_{phase}") for n in (0, 1) for field in ("anon", "file")]
                if all(v is not None for v in values):
                    peaks.append(sum(max(v, 0) for v in values) / 1024)
        groups[identity(run)].append(dict(trace=run["name"], vm_mib=run["vm_mib"],
             heavy_peak_mib=max(peaks) if peaks else None, heavy_idx=",".join(str(c["idx"]) for c in heavy),
             trace_sha256=run.get("trace_sha256"), gap_cap=run.get("gap_cap"), image=run.get("image")))
    return [{**rows[0], "heavy_peak_mib": max((r["heavy_peak_mib"] for r in rows if r["heavy_peak_mib"] is not None), default=None)}
            for rows in groups.values()]


def write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def markdown(rows, columns):
    def cell(value):
        if value is None:
            return "NA"
        if isinstance(value, float):
            return f"{value:.5g}"
        return str(value).replace("|", "\\|").replace("\n", " ")
    return "\n".join(["| " + " | ".join(columns) + " |", "| " + " | ".join("---" for _ in columns) + " |",
                       *["| " + " | ".join(cell(row.get(c)) for c in columns) + " |" for row in rows]])


def report(runs, destination, threshold=1.0):
    destination.mkdir(parents=True, exist_ok=True)
    refs, summaries, commands, boundaries = references(runs, threshold), [], [], []
    for run in runs:
        row, per_command = summarize(run, refs.get(identity(run)))
        summaries.append(row)
        commands.extend(per_command)
        boundaries.extend(dict(trace=row["trace"], condition=row["condition"], node0_mib=row["node0_mib"], rep=row["rep"], **b) for b in run["boundaries"])
    groups = defaultdict(list)
    group_keys = ("trace", "vm_mib", "node0_mib", "condition", "trace_sha256", "image", "gap_cap", "kernel_id")
    for row in summaries:
        groups[tuple(row[key] for key in group_keys)].append(row)
    aggregate = []
    for key, group in sorted(groups.items(), key=lambda pair: str(pair[0])):
        row = dict(zip(group_keys, key))
        row.update(reps=len(group), completed_reps=sum(g["completed"] for g in group), tax_reps=sum(g["tax_valid"] for g in group),
                   offload_invalid_reps=sum(g["pv_valid"] is False for g in group))
        for field in group[0]:
            if field not in row and any(finite(g[field]) and not isinstance(g[field], bool) for g in group):
                row[field] = median(g[field] for g in group)
        aggregate.append(row)
    for name, rows in (("runs", summaries), ("summary", aggregate), ("commands", commands), ("boundaries", boundaries), ("footprints", footprints(runs, refs))):
        write_csv(destination / f"{name}.csv", rows)
    panels = [
        ["reps", "completed_reps", "tax_reps", "offload_invalid_reps", "heavy_tax_pct", "replay_s", "command_s", "llm_wait_s", "late_s", "bg_overlap_s", "bg_tail_s"],
        *[[f"n{n}_{key}" for key in ("integral_gib_s", "command_avg_gib", "llm_avg_gib", "start_avg_gib", "end_avg_gib", "post_demote_avg_gib", "post_promote_avg_gib", "max_gib")] for n in (0, 1)],
        [f"{op}_{key}" for op in ("demote", "promote") for key in ("pages", "kernel_wall_s", "guest_wall_s", "guest_kernel_s")],
        [*VM_FIELDS, "demote_dropped_pages", "turn_demote_pages", "promote_skipped_gone", "promote_skipped_moved", "promote_failed", "promote_nospace", "record_overflow_pages", "record_max_bitmap_mib", "record_max_slab_mib"],
        ["guest_cpu_s", "cpu_user_s", "cpu_sys_s", "cpu_softirq_s", "cpu_iowait_s", "host_pvcopyd_cpu_s", "host_pvcopyd_wall_s", "host_vcpu_s", "host_cache_delta_gib", "host_cache_increase_gib", "host_cache_max_increase_gib", "host_node2_max_gib"],
    ]
    text = ("# Trace × condition (medians over repetitions)\n\n"
            "Tax uses DRAM-reference CPU weights, heavy CPU ≥ " + str(threshold) + " s. Divergent/incomplete runs have NA tax.\n\n"
            "Used = actual MemTotal−MemFree. GiB·s uses linear interpolation; max is a sampled maximum. "
            "LLM averages cover command-end→next-command-start, including migration and overruns. "
            "Replay covers ready→complete, including final maintenance. Iowait/steal are excluded from guest CPU. "
            "Kernel wall and measured wrapper system CPU are distinct. Missing data stays NA.\n\n")
    text += "\n\n".join(markdown(aggregate, ["trace", "node0_mib", "condition", *panel]) for panel in panels)
    text += "\n\nIndividual step values: boundaries.csv; command host CPU/request attribution: commands.csv. "
    text += "Host FilePages includes memfd and unrelated activity; overlay mincore is not added to it.\n"
    (destination / "summary.md").write_text(text)
    (destination / "boundaries.md").write_text(markdown(boundaries, ["trace", "node0_mib", "condition", "rep", "idx", "phase", "t_ns", "n0_used_kib", "n1_used_kib"]) + "\n")
    return summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--heavy-cpu-s", type=float, default=1.0)
    args = parser.parse_args()
    runs = load(args.runs)
    if not runs:
        parser.error("no tier-ratio replay result.json found")
    rows = report(runs, args.out, args.heavy_cpu_s)
    print(f"{len(rows)} runs → {args.out}/summary.csv and summary.md")


if __name__ == "__main__":
    main()
