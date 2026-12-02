#!/usr/bin/env python3
"""Summarize completed bud05 replays. Write report tables and their per-run inputs beside this script."""
import json
from pathlib import Path
import runpy
import shlex
import sys

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
previous = runpy.run_path(str(HERE.with_name("host-vs-guest-tiering-20261127") / "analyze.py"))
pvmem, pv = previous["pvmem"], previous["pvreport"]
TRACES, CONDITIONS, GUEST = previous["TRACES"], previous["CONDITIONS"], previous["GUEST_MOVE"]
PAGES_PER_GIB, UP_COST = previous["PAGES_PER_GIB"], previous["COPY_CPU_S_PER_GIB"]
RUNS = previous["WORKTREE"] / ".local"


def run_path(campaign, trace, cond):
    root = RUNS / campaign
    folder = root / TRACES[trace]
    return (folder if folder.is_dir() else root / trace) / cond


def read_copy_log(run, path, engine, span):
    """Check the recorded engine, then total requests completed inside the replay."""
    if pv.is_dram(run):
        return 0, 0, 0
    args = shlex.split((path / "pvcopyd.cmd").read_text())
    if args[args.index("--engine") + 1] != engine:
        raise ValueError("pvcopyd command selected a different engine")
    if "host_tier" in run and run["host_tier"]["reclaim_engine"] != engine:
        raise ValueError("host condition selected a different guest reclaim engine")
    count = replay_count = cpu_ns = size = 0
    with (path / "pvcopyd.jsonl").open() as file:
        for line in file:
            request = json.loads(line)
            if request["kind"] != "request":
                continue
            if (request["engine"] != engine or request["status"] or request["fallback"]
                    or request["cid"] != run["guest_cid"]):
                raise ValueError(f"unexpected COPY record at seq {request['seq']}")
            count += 1
            if span[0] < request["t1_ns"] <= span[1]:
                replay_count += 1
                cpu_ns += request["cpu_ns"]
                size += request["bytes"]
    if count != run["pvcopyd"]["requests"]:
        raise ValueError("COPY log and daemon total disagree")
    return replay_count, cpu_ns, size


def load_run(path):
    file = path / "result.json"
    if not file.is_file():
        raise FileNotFoundError(file)
    run, = pv.load([file])
    return run


def guest_vmstat(path):
    start, end = (pv.counters(path / "out" / f"vmstat-{phase}.txt") for phase in ("start", "end"))
    promote = pvmem.counter_delta(start, end, "pgpromote_success")
    reclaim = [pvmem.counter_delta(start, end, k) for k in start.keys() | end.keys()
               if k.startswith("pgdemote_")]
    if promote is None or not reclaim or None in reclaim:
        raise ValueError("incomplete guest promotion or reclaim counters")
    return promote, sum(reclaim)


def rate(cpu, gib):
    return cpu / gib if gib else None


def summarize(run, trace, cond, engine, reference):
    path = Path(run["path"])
    if (run["pv_condition"] or "DRAM") != cond or run["name"] != TRACES[trace]:
        raise ValueError("trace or condition does not match directory")
    base, _, commands = pvmem.summarize(run, reference)
    issue = previous["run_issue"](run, base)
    if issue or not base["valid"]:
        raise ValueError(issue or "run validation failed")
    bounds = {(b["idx"], b["phase"]): b for b in run["host_memory"]["boundaries"]}
    span = pvmem.window(bounds)
    if not span:
        raise ValueError("missing host replay boundaries")
    requests, copy_ns, copy_bytes = read_copy_log(run, path, engine, span)
    previous["memory_allocation"](base, run, cond)
    steps = previous["step_rows"](trace, cond, run)
    is_guest = cond in GUEST
    host = run.get("host_tier", {})
    down_events = [e for e in host.get("events", []) if e["op"] == "demote"]
    up_pages, reclaim_pages = guest_vmstat(path)
    guest_up = up_pages / PAGES_PER_GIB
    guest_up_est = guest_up * UP_COST
    down_pages = base["demote_moved_pages"]
    down = down_pages / PAGES_PER_GIB
    down_cpu = base["demote_cpu_s"]
    # C/E use automatic promotion in lieu of an explicit return transaction.
    host_up = (0 if is_guest else base["promote_moved_pages"]) / PAGES_PER_GIB
    host_up_cpu = 0 if is_guest else base["promote_cpu_s"]
    policy_up = guest_up if is_guest else host_up
    policy_gib = down + policy_up
    measured_cpu = down_cpu + host_up_cpu
    policy_cpu = measured_cpu + (guest_up_est if is_guest else 0)
    step_copy_ns = sum(d["pv_host_cpu_ns"] for d in run["demotions"])
    other_copy_ns = copy_ns - step_copy_ns
    if other_copy_ns < 0:
        raise ValueError("explicit demotions exceed the COPY CPU recorded during replay")
    # Include guest NUMA activity in H as well. The guest kswapd caller has no CPU timer.
    extended_cpu = measured_cpu + other_copy_ns / pvmem.NS + guest_up_est
    free = 0 if cond == "DRAM" else base["free_moved_pages"]
    caller_cpu = sum(op["guest_kernel_cpu_ns"] for op in run["operations"]
                     if op["operation"] == "demote_all") / pvmem.NS
    return dict(
        policy_move_cpu_s=policy_cpu, policy_measured_cpu_s=measured_cpu,
        policy_estimated_part_s=guest_up_est if is_guest else 0,
        policy_down_gib=down, policy_up_gib=policy_up, policy_moved_gib=policy_gib,
        free_down_gib=free / PAGES_PER_GIB if free is not None else None,
        free_down_pct=100 * free / down_pages if free is not None and down_pages else None,
        policy_cpu_s_per_gib=rate(policy_cpu, policy_gib),
        pf_fixed=base["kvm_pf_fixed"], host_replay_s=base["host_replay_s"],
        heavy_tax_pct=base["heavy_tax_pct"], backing_avg_gib=base["backing_total_avg_gib"],
        step_down_cpu_s=down_cpu, step_down_cpu_s_per_gib=rate(down_cpu, down),
        step_down_pages=down_pages, step_down_failed_pages=base["demote_failed_pages"],
        step_guest_caller_cpu_s=caller_cpu if is_guest else None,
        step_pvcopyd_cpu_s=step_copy_ns / pvmem.NS if is_guest else None,
        step_pvcopyd_bytes=sum(d["pv_bytes"] for d in run["demotions"]) if is_guest else None,
        host_return_cpu_s=host_up_cpu, host_return_gib=host_up,
        host_return_cpu_s_per_gib=rate(host_up_cpu, host_up),
        guest_auto_up_pages=up_pages, guest_auto_up_gib=guest_up, guest_auto_up_copy_est_s=guest_up_est,
        guest_reclaim_down_gib=reclaim_pages / PAGES_PER_GIB,
        replay_pv_requests=requests, replay_pv_bytes=copy_bytes, replay_pv_cpu_s=copy_ns / pvmem.NS,
        other_pv_copy_cpu_s=other_copy_ns / pvmem.NS, extended_move_cpu_est_s=extended_cpu,
        extended_down_gib=down + reclaim_pages / PAGES_PER_GIB, extended_up_gib=host_up + guest_up,
        host_selected_down_pages=sum(e["selected_pages"] for e in down_events) if host else None,
        host_pte_refault_down_pages=sum(e["pte_refault_pages"] for e in down_events) if host else None,
        host_no_move_down_steps=sum(e["moved_pages"] == 0 for e in down_events) if host else None,
        host_no_move_down_cpu_s=(sum(e["cpu_ns"] for e in down_events if not e["moved_pages"])
                                 / pvmem.NS if host else None),
        after_first_cmd_pf_fixed=pvmem.sum_field([s for s in steps if s["idx"] > 0], "cmd_pf_fixed"),
        m0_alloc_avg_gib=base["m0_alloc_avg_gib"], m1_alloc_avg_gib=base["m1_alloc_avg_gib"],
        dram_host_avg_gib=base["dram_host_avg_gib"], dram_source=base["dram_source"],
        cxl_host_avg_gib=base["cxl_host_avg_gib"], cxl_source=base["cxl_source"],
        populate_wall_s=base["populate_s"],
        discard_gib=base["discard_bytes"] / pvmem.GIB if base["discard_bytes"] is not None else None,
        host_total_cpu_s=base["host_total_cpu_s"], commands=len(commands),
        heavy_commands=sum(c["heavy"] for c in commands), tax_valid=base["tax_valid"],
    )


def write_tables(rows):
    metrics = (
        ("A1", "policy_move_cpu_s", "core-s"), ("A2", "extended_move_cpu_est_s", "core-s"),
        ("B1", "policy_down_gib", "GiB"), ("B2", "policy_up_gib", "GiB"),
        ("B3", "free_down_gib", "GiB"),
        ("C1", "policy_cpu_s_per_gib", "core-s/GiB"), ("C2", "step_down_cpu_s_per_gib", "core-s/GiB"),
        ("D", "pf_fixed", "count"), ("E1", "host_replay_s", "s"), ("E2", "heavy_tax_pct", "%"),
        ("F", "backing_avg_gib", "GiB"),
        ("G1", "policy_move_cpu_s", "core-s"), ("G2", "policy_cpu_s_per_gib", "core-s/GiB"),
    )
    by_run = {(r["campaign"], r["trace"], r["condition"]): r for r in rows}
    tables = []
    for panel, metric, unit in metrics:
        cases = [("runs44cpu", c, c) for c in CONDITIONS]
        if panel.startswith("G"):
            cases = [(group, c, f"{c} · {engine}") for c in GUEST
                     for group, engine in (("runs44", "DSA"), ("runs44cpu", "CPU"))]
        for group, cond, label in cases:
            row = dict(table=panel, metric=metric, unit=unit, condition=label)
            row.update((t, by_run[group, t, cond].get(metric)) for t in TRACES)
            tables.append(row)
    previous["write_csv"](HERE / "tables.csv", tables)


def main():
    for campaign, marker in (("runs44cpu", "RUN44CPU_DONE"), ("runs44", "RUN44_DONE")):
        log = RUNS / campaign / "run.log"
        if not log.is_file() or marker not in log.read_text(errors="replace"):
            sys.exit(f"Waiting for {marker} in {log}")

    rows = []
    for trace in TRACES:
        # The CPU campaign links the original DRAM control. Count it only once.
        control_path = run_path("runs44cpu", trace, "DRAM")
        original = run_path("runs44", trace, "DRAM")
        if not (control_path / "result.json").samefile(original / "result.json"):
            raise ValueError(f"{trace}: DRAM reference differs between campaigns")
        control = load_run(control_path)
        refs = pv.references([control], 1.0) if not pvmem.replay_issue(control) else {}
        for campaign, engine, conditions in (("runs44cpu", "cpu", CONDITIONS), ("runs44", "dsa", GUEST)):
            for cond in conditions:
                path = run_path(campaign, trace, cond)
                row = dict(campaign=campaign, trace=trace, condition=cond,
                           pv_engine="none" if cond == "DRAM" else engine, path=str(path.resolve()))
                try:
                    run = load_run(path)
                    if run["vcpus"] != control["vcpus"] or pvmem.accelerator(run) != pvmem.accelerator(control):
                        raise ValueError("incompatible DRAM reference setup")
                    reference = refs.get(pv.identity(run))
                    values = summarize(run, trace, cond, engine, reference)
                    row.update(valid=True, issue="", **values)
                except (FileNotFoundError, ValueError) as exc:
                    row.update(valid=False, issue=str(exc))
                    print(f"{campaign}/{trace}/{cond}: {exc}", file=sys.stderr)
                rows.append(row)
    previous["write_csv"](HERE / "comparison.csv", rows)
    write_tables(rows)
    print(f"{sum(r['valid'] for r in rows)}/{len(rows)} valid rows, report tables in tables.csv")


if __name__ == "__main__":
    main()
