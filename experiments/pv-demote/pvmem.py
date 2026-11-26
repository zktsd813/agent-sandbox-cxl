#!/usr/bin/env python3
"""Report physical memfd allocation, guest used, replay tax and elasticity costs."""
import argparse
from collections import defaultdict
from itertools import chain
from pathlib import Path
import re
import statistics

import pvreport as pv

GIB = 1 << 30
NS = 1_000_000_000
TIERS = ("dram", "cxl")
KEYS = ("trace", "condition", "vm_mib", "node0_mib", "node1_mib", "trace_sha256", "image", "gap_cap", "kernel_id")
BALLOON = ("inflate_calls", "inflate_pages", "inflate_ns", "deflate_calls", "deflate_pages", "deflate_ns")
GUEST_FAILURE = re.compile(r"^(?:\d+\t)?(?:SWE_[^\[]*)?\[\s*\d+\.\d+\]\s+"
                           r"(?:BUG:|Kernel panic|general protection fault|trx\[\d+\]: segfault at|"
                           r"busybox\[1\]: segfault at|workqueue: .*flushing !WQ_MEM_RECLAIM .*:pv_copy_workfn)")


def replay_issue(run):
    for cmd in run["commands"]:
        if cmd["rc"] == 137 or cmd.get("expected_rc") not in (None, cmd["rc"]):
            return f"command {cmd['idx']} returned {cmd['rc']} (expected {cmd.get('expected_rc')})"
    directory = Path(run["path"])
    for name in ("serial.log", "out/dmesg.txt"):
        path = directory / name
        if path.exists():
            with path.open(errors="replace") as file:
                for line in file:
                    if GUEST_FAILURE.match(line):
                        return line.strip()
    return None


def host_series(run, memory, node):
    """The daemon reports the *entire inode* via its first GPA map, even across a PCI hole."""
    backend = next((b for b in memory.get("backends", []) if b["node"] == node), None)
    account, proc = {}, {}
    if backend:
        for r in memory.get("account", []):
            if r["cid"] != run["guest_cid"] or r["map"] not in backend["maps"]:
                continue
            if "inode" in r and (r["dev"], r["inode"]) != (backend["dev"], backend["ino"]):
                raise ValueError(f"{run['path']}: map {r['map']} and backend inode disagree")
            account[r["t_ns"]] = r["bytes"] / GIB
        for r in chain(memory.get("samples", []), memory.get("boundaries", [])):
            value = r.get(f"n{node}_bytes")
            if value is not None:
                proc[r["t_ns"]] = value / GIB
    return sorted(account.items()), sorted(proc.items())


def window(rows):
    ready, complete = rows.get((-1, "ready"), {}), rows.get((-1, "complete"), {})
    if "t_ns" in ready and "t_ns" in complete and complete["t_ns"] > ready["t_ns"]:
        return ready["t_ns"], complete["t_ns"]
    return None


def memory_stats(points, span):
    if span:
        area = pv.integral(points, [span])
        if area is not None:
            edges = [pv.interpolate(points, t) for t in span]
            peak = max(edges + [v for t, v in points if span[0] < t < span[1]])
            return area, area * NS / (span[1] - span[0]), peak
    return None, None, None


def change(points, start, end):
    a, b = pv.interpolate(points, start), pv.interpolate(points, end)
    return b - a if a is not None and b is not None else None


def event_costs(events, start_end, cid, measured):
    """Charge each request once, at completion, including retries and partial DISCARDs."""
    result = {}
    for kind, fields in (("discard", ("bytes", "wall_ns", "discard_ns")),
                         ("populate", ("populate_ns", "src_populate_ns"))):
        rows = events.get(kind)
        available = measured and rows is not None
        if available:
            rows = [r for r in rows if r["cid"] == cid]
            if start_end:
                rows = [r for r in rows if start_end[0] < r["t1_ns"] <= start_end[1]]
        result[f"{kind}_requests"] = len(rows) if available else None
        for field in fields:
            name = field if field.startswith(kind) or field.startswith("src_") else f"{kind}_{field}"
            value = sum(r[field] for r in rows) if available and all(field in r for r in rows) else None
            if field.endswith("_ns"):
                name = name[:-3] + "_s"
                value = value / NS if value is not None else None
            result[name] = value
    return result


def costs(run, memory, span, balloon):
    end = balloon.get((-1, "complete"), {})
    ready = balloon.get((-1, "ready"), {})
    row = {}
    for whole_vm, prefix in ((False, ""), (True, "vm_")):
        measured = bool(whole_vm or span) and bool(run.get("pvcopyd") or pv.is_dram(run))
        for name, value in event_costs(memory, None if whole_vm else span, run.get("guest_cid"), measured).items():
            row[prefix + name] = value
        for field in BALLOON:
            value = None
            if field in end and (whole_vm or field in ready):
                value = end[field] - (0 if whole_vm else ready[field])
                if value < 0:
                    value = None
            elif run.get("pv_42") and run.get("pv_condition") not in ("E1", "E2") and run.get("completed"):
                value = 0  # explicitly disabled in this profile, even on a 41 kernel
            name = field
            if field.endswith("_ns"):
                name = field[:-3] + "_s"
                value = value / NS if value is not None else None
            row[prefix + name] = value
    return row


def command_metrics(run, base, host_edges, series, comparisons):
    pgfaults = sorted((s["t_ns"], s["pgfault"]) for s in run["samples"] if s.get("pgfault", -1) >= 0)
    rows = []
    for command, comparison in zip(run["commands"], comparisons):
        idx, t0, t1 = command["idx"], command["t0_ns"], command["t1_ns"]
        duration = min(t1 - t0, NS // 10)
        faults = None
        if 0 < t1 - t0 <= NS // 10:
            faults = command.get("vmstat", {}).get("pgfault", command.get("pgfault"))
        elif duration > 0:
            faults = change(pgfaults, t0, t0 + duration)
        row = dict(**base, idx=idx, rc=command["rc"], wall_s=comparison["wall_s"],
                   heavy=comparison["heavy"], comparable=comparison["comparable"], tax_pct=comparison["tax_pct"],
                   guest_window_ms=duration / 1e6,
                   guest_pgfault=faults if faults is not None and faults >= 0 else None)
        start = host_edges.get((idx, "start"), {}).get("t_ns")
        end = host_edges.get((idx, "end"), {}).get("t_ns")
        dt = min(end - start, NS // 10) if start is not None and end is not None and end > start else None
        row["host_window_ms"] = dt / 1e6 if dt else None
        for tier, points in zip(TIERS, series):
            delta = change(points, start, start + dt) if dt else None
            row[f"{tier}_host_net_mib_s"] = delta * 1024 * NS / dt if delta is not None else None
        rows.append(row)
    return rows


def summarize(run, reference):
    previous, comparisons = pv.summarize(run, reference)
    memory = run.get("host_memory", {})
    balloon = {(b["idx"], b["phase"]): b for b in run.get("balloon", [])}
    host = {(b["idx"], b["phase"]): b for b in memory.get("boundaries", [])}
    host_span = window(host)
    guest_span, _, _ = pv.replay_windows(run)
    keep = ("trace", "vm_mib", "node0_mib", "image", "gap_cap", "kernel_id", "trace_sha256",
            "rep", "completed", "pv_valid", "heavy_tax_pct", "tax_valid", "replay_s", "path")
    row = {k: previous[k] for k in keep}
    row["condition"] = run["condition"]
    row["node1_mib"] = run.get("node1_mib", max(0, run["vm_mib"] - run["node0_mib"]))
    row["pv_42_configured"] = run.get("pv_42_configured")
    row["replay_issue"] = run["replay_issue"] if "replay_issue" in run else replay_issue(run)
    row["valid"] = bool(row["completed"] and run.get("qemu_rc", 0) == 0
                        and row["pv_valid"] is not False and row["pv_42_configured"] is not False
                        and not row["replay_issue"])
    if not row["valid"]:
        row.update(tax_valid=False, heavy_tax_pct=None)
    row["host_replay_s"] = (host_span[1] - host_span[0]) / NS if host_span else None
    row["guest_kernel_s"] = previous["cpu_sys_s"]
    a, b = host.get((-1, "ready"), {}), host.get((-1, "complete"), {})
    row["vcpu_s"] = pv.vcpu_delta(a.get("vcpu"), b.get("vcpu")) if host else previous["host_vcpu_s"]
    row["pvcopyd_cpu_s"] = None
    if "daemon_ticks" in a and "daemon_ticks" in b and memory.get("host_clock_hz"):
        row["pvcopyd_cpu_s"] = (b["daemon_ticks"] - a["daemon_ticks"]) / memory["host_clock_hz"]
    elif pv.is_dram(run):
        row["pvcopyd_cpu_s"] = 0
    # On older runs only the COPY request CPU is available.
    row["pvcopyd_copy_cpu_s"] = previous["host_pvcopyd_cpu_s"]
    row.update(costs(run, memory, host_span, balloon))

    base = {k: row[k] for k in (*KEYS, "rep", "valid", "path")}
    boundaries = []
    for g in run["boundaries"]:
        key = (g["idx"], g["phase"])
        boundaries.append(dict(**base, idx=key[0], phase=key[1], guest_t_ns=g["t_ns"],
                               host_t_ns=host.get(key, {}).get("t_ns")))
    series = []
    for n, tier in enumerate(TIERS):
        mib = min(row["node0_mib"], row["vm_mib"]) if n == 0 else row["node1_mib"]
        capacity = mib / 1024
        row[f"{tier}_capacity_gib"] = capacity
        account, proc = host_series(run, memory, n)
        primary, source = [], None
        for name, points in (("account", account), ("proc", proc)):
            stats = memory_stats(points, host_span)
            row[f"{tier}_{name}_avg_gib"] = stats[1]
            if not primary and stats[0] is not None:
                primary, source = points, name
        if mib == 0 and host_span:
            primary, source = [(t, 0) for t in host_span], "absent-node"
        series.append(primary)
        row[f"{tier}_source"] = source
        area, avg, peak = memory_stats(primary, host_span)
        row[f"{tier}_host_gib_s"], row[f"{tier}_host_avg_gib"], row[f"{tier}_host_max_gib"] = area, avg, peak
        unused = [(t, capacity - v) for t, v in primary]
        unused_area, unused_avg, _ = memory_stats(unused, host_span)
        row[f"{tier}_capacity_minus_host_avg_gib"] = unused_avg
        row[f"{tier}_capacity_minus_host_gib_s"] = unused_area
        guest = memory_stats(pv.memory_points(run, n), guest_span)
        for field, value in zip(("gib_s", "avg_gib", "max_gib"), guest):
            row[f"{tier}_guest_used_{field}"] = value
        for edge, g in zip(boundaries, run["boundaries"]):
            t, idx, phase = edge["host_t_ns"], edge["idx"], edge["phase"]
            for name, points in (("host", primary), ("account", account), ("proc", proc)):
                edge[f"{tier}_{name}_gib"] = pv.interpolate(points, t) if t is not None else None
            actual = edge[f"{tier}_host_gib"]
            edge[f"{tier}_capacity_minus_host_gib"] = capacity - actual if actual is not None else None
            used = g.get(f"n{n}_used_kib", -1)
            edge[f"{tier}_guest_used_gib"] = used / pv.GIB_KIB if used >= 0 else (0 if mib == 0 else None)
            stats = balloon.get((idx, phase), {})
            for field in ("held", "returned", "pending", "target"):
                edge[f"{tier}_{field}_pages"] = stats.get(f"n{n}_{field}")
            held, returned = stats.get(f"n{n}_held"), stats.get(f"n{n}_returned")
            edge[f"{tier}_guest_used_minus_held_gib"] = (used - 4*held) / pv.GIB_KIB if used >= 0 and held is not None else None
            if returned is None and run.get("pv_42") and run.get("pv_condition") in (None, "C"):
                returned = 0  # the preallocated reference disables the balloon, including on kernel 41
            retained = capacity - returned * 4096 / GIB if returned is not None else None
            edge[f"{tier}_capacity_minus_returned_gib"] = retained
            edge[f"{tier}_retained_minus_host_gib"] = retained - actual if retained is not None and actual is not None else None
        for metric in ("host_gib", "guest_used_gib"):
            values = [e[f"{tier}_{metric}"] for e in boundaries if e["phase"] == "post-demote"
                      and e[f"{tier}_{metric}"] is not None]
            row[f"{tier}_post_demote_{metric}"] = statistics.mean(values) if values else None
    commands = command_metrics(run, base, host, series, comparisons)
    for field in ("guest_pgfault", "dram_host_net_mib_s", "cxl_host_net_mib_s"):
        row[f"early_{field}_median"] = pv.median(r[field] for r in commands)
    return row, boundaries, commands


def report(runs, out, threshold=1.0):
    runs = [dict(r, replay_issue=replay_issue(r)) for r in runs]
    references = {}
    for profile in (False, True):
        candidates = [r for r in runs if bool(r.get("pv_42")) == profile
                      and r.get("pv_42_configured") is not False and not r["replay_issue"]]
        references[profile] = pv.references(candidates, threshold)
    rows, boundaries, commands = [], [], []
    groups = defaultdict(list)
    for run in runs:
        profile = bool(run.get("pv_42"))
        key = pv.identity(run)
        if key not in references[profile]:
            profile = not profile
        reference = references[profile].get(key)
        row, edges, faults = summarize(run, reference)
        row["tax_reference_source"] = ("42" if profile else "legacy") if reference else None
        rows.append(row)
        boundaries.extend(edges)
        commands.extend(faults)
        groups[tuple(row[k] for k in KEYS)].append(row)
    summary = []
    for key, group in sorted(groups.items(), key=lambda pair: str(pair[0])):
        r = dict(zip(KEYS, key))
        valid = [v for v in group if v["valid"]]
        r.update(reps=len(group), valid_reps=len(valid), tax_reps=sum(v["tax_valid"] for v in valid))
        for field in group[0]:
            if field in r or field in ("path", "rep", "valid", "completed", "pv_valid", "pv_42_configured", "replay_issue", "tax_valid"):
                continue
            if field.endswith("_source"):
                r[field] = ", ".join(sorted({v[field] for v in valid if v[field]})) or None
            else:
                r[field] = pv.median(v[field] for v in valid)
        summary.append(r)

    out.mkdir(parents=True, exist_ok=True)
    for name, data in (("summary", summary), ("runs", rows), ("boundaries", boundaries), ("commands", commands)):
        pv.write_csv(out / f"{name}.csv", data)
    ident = ["trace", "condition", "node0_mib", "node1_mib"]
    if len({tuple(r[k] for k in ident) for r in summary}) < len(summary):
        ident += [k for k in KEYS if k not in ident and len({r[k] for r in summary}) > 1]
    panels = [
        ["reps", "valid_reps", "tax_reps", "tax_reference_source", "heavy_tax_pct", "replay_s", "host_replay_s",
         "guest_kernel_s", "pvcopyd_cpu_s", "pvcopyd_copy_cpu_s", "vcpu_s"],
        *[[f"{tier}_{f}" for f in ("source", "host_gib_s", "guest_used_gib_s", "host_avg_gib", "guest_used_avg_gib",
            "host_max_gib", "guest_used_max_gib", "capacity_gib", "capacity_minus_host_avg_gib",
            "capacity_minus_host_gib_s", "post_demote_host_gib", "post_demote_guest_used_gib",
            "account_avg_gib", "proc_avg_gib")] for tier in TIERS],
        *[[prefix + f for f in ("inflate_calls", "inflate_pages", "inflate_s", "deflate_calls", "deflate_pages",
            "deflate_s", "discard_requests", "discard_bytes", "discard_wall_s", "discard_s", "populate_requests",
            "populate_s", "src_populate_s")] for prefix in ("", "vm_")],
        ["early_guest_pgfault_median", "early_dram_host_net_mib_s_median", "early_cxl_host_net_mib_s_median"],
    ]
    text = "# Trace × condition\n\nMedians over completed repetitions with matching command exit codes, valid offload/policy checks and no detected guest failure. "
    text += "Host and guest each use their own ready-to-complete clock. Capacity is the configured backend address size. "
    text += "Host allocation uses allocated inode blocks. Guest used includes balloon-held pages. "
    text += "VM costs include initialization. Request costs are charged at completion. "
    text += f"Heavy tax uses compatible DRAM references with CPU ≥ {threshold:g} s.\n\n"
    (out / "summary.md").write_text(text + "\n\n".join(pv.markdown(summary, ident + p) for p in panels) + "\n")
    for name, data in (("boundaries", boundaries), ("commands", commands)):
        columns = ident + ["rep"] + [k for k in data[0] if k not in (*KEYS, "rep")] if data else ident
        (out / f"{name}.md").write_text(pv.markdown(data, columns) + "\n")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--heavy-cpu-s", type=float, default=1.0)
    args = parser.parse_args()
    runs = pv.load(args.runs)
    if not runs:
        parser.error("no replay results found")
    summary = report(runs, args.out, args.heavy_cpu_s)
    print(f"{len(runs)} runs, {len(summary)} trace × condition rows in {args.out}")


if __name__ == "__main__":
    main()
