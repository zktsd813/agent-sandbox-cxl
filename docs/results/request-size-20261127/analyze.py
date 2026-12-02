#!/usr/bin/env python3
"""Read the bud05 sweep, pv40 C and completed 42e replays. Write CSVs beside this file."""
import argparse
import csv
import json
import math
import re
import sys
import time
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path
from statistics import fmean, median

sys.dont_write_bytecode = True  # Imported experiment readers live in read-only input directories.
import numpy as np

OUT = Path(__file__).resolve().parent
SWEEP = Path("/tmp/claude-1001/-home-ijkim-agent-sandbox-cxl/"
             "66fb69ff-ccd8-44e1-94d8-c36cc08ab09d/scratchpad/dbd")
PV40 = OUT.parents[2] / "experiments/tier-ratio/.local/runs/pv40"
WT42 = Path("/home/ijkim/agent-sandbox-cxl-wt/42e")
CAPS = (512, 2048, 4096, 8192, 32768, 65536)
SEGMENTS = ("unmap", "tlb_flush", "copy_prep", "pv_copy_wait", "move")
TARGETS = ("kernel_ms", "vcpu_ms", "pvcopyd_ms")
MIB = 1 << 20
MS = 1_000_000


def read_table(path, delimiter=","):
    with path.open() as file:
        return list(csv.DictReader(file, delimiter=delimiter))


def write_csv(name, rows):
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with (OUT / name).open("w", newline="") as file:
        writer = csv.DictWriter(file, keys, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: round(v, 9) if isinstance(v, float) else v for k, v in row.items()})


def requests(path):
    with path.open() as file:
        return [r for line in file if (r := json.loads(line)).get("kind") == "request"]


def quantile(values, q):
    """Empirical inverse CDF (nearest rank), including tails of short replays."""
    return sorted(values)[math.ceil(q * len(values)) - 1]


def request_profile(reqs, cap):
    wall = [r["wall_ns"] / MS for r in reqs]
    full = [r["wall_ns"]/MS for r in reqs if r["bytes"] >= .95*cap*4096]
    return dict(requests=len(reqs), host_req_p50_ms=quantile(wall, .5),
                host_req_p95_ms=quantile(wall, .95), host_req_max_ms=max(wall),
                at_least_95pct_full_n=len(full), full_req_wall_p50_ms=quantile(full, .5) if full else None,
                max_request_entries=max(r["entries"] for r in reqs),
                max_request_pages=max(r["bytes"] // 4096 for r in reqs),
                dsa_batches_per_req_max=max(r["batches"] for r in reqs),
                dsa_batches_inflight_max=max(r["max_inflight_batches"] for r in reqs))


def guest_limits(cap, entries):
    # x86-64 sizeof(pv_copy_pair) = 32, sizeof(pvcp_entry) = 24. One entry may span 2 MiB.
    return dict(pairs_kib=cap*32/1024, entries_kib=min(cap, entries)*24/1024,
                one_page_per_entry_failure_pages=min(cap, entries),
                coalesced_request_failure_pages_bound=min(cap, entries*512),
                array_failure_guest_batch_pages=cap)


def batch_windows(path, dban, mhz):
    """One outer interval and the enclosed flush-return to copy-return interval per call."""
    outer = flush = None
    rows = []
    ms_per_tick = .001 / mhz
    for ts, event, fn, _ in dban.parse_trace(path):
        if fn == "migrate_pages_batch" and event == "p":
            assert outer is None
            outer, flush, locked_ticks = ts, None, 0
        elif outer is not None:
            if fn == "try_to_unmap_flush" and event == "r":
                flush = ts
            elif fn == "pv_copy_batch" and event == "r":
                assert flush is not None
                locked_ticks = max(locked_ticks, ts - flush)
                flush = None
            elif fn == "migrate_pages_batch" and event == "r":
                rows.append(dict(batch=len(rows) + 1, locked_core_ms=locked_ticks * ms_per_tick,
                                 batch_envelope_ms=(ts - outer) * ms_per_tick))
                outer = None
    assert outer is None
    return rows


def rtt_row(run, number, rt, reqs):
    n = len(reqs)
    row = dict(run=run, round=number, requests=n, caller_probe_pairs=rt["caller_total"]["n"])
    sums = {}
    for name in ("dispatch", "send", "recv_wait", "wake_back", "caller_total"):
        assert name == "caller_total" or rt[name]["n"] == n
        sums[name] = rt[name]["sum_ns"]
        row[name + "_probe_median_us"] = rt[name]["med_us"]
    sums["host_wall"] = sum(r["wall_ns"] for r in reqs)
    sums["recv_minus_host"] = sums["recv_wait"] - sums["host_wall"]
    sums["caller_minus_host"] = sums["caller_total"] - sums["host_wall"]
    sums["unassigned"] = sums["caller_total"] - sum(sums[k] for k in ("dispatch", "send", "recv_wait", "wake_back"))
    for name, ns in sums.items():
        row[name + "_sum_ms"] = ns / MS
        row[name + "_us_per_request"] = ns / (1000 * n)
    return row


def sweep(root):
    sys.path.insert(0, str(root))
    import dban

    saved_windows = defaultdict(list)
    snapshot = OUT / "batch-windows.csv"
    if snapshot.exists():
        for row in read_table(snapshot):
            saved_windows[row["run"]].append(dict(batch=int(row["batch"]), locked_core_ms=float(row["locked_core_ms"]),
                                                  batch_envelope_ms=float(row["batch_envelope_ms"])))
    summary, rtts, windows, limits = [], [], [], []
    archived = json.loads((root / "an-R.json").read_text())
    for a in archived:
        name, args = a["run"], a["args"]
        d = root / "runsR" / name
        result = json.loads((d / "result.json").read_text())
        ser = dban.serial_fields((d / "serial.txt").read_text(errors="replace"))
        assert result["ok"] and a["ok"] and result["args"] == args and ser["knobs"] == a["knobs"]
        required = set()
        if args["probes"] != "none":
            required.update(("demote_all_store", "migrate_pages_batch", "lru_add_drain_all", "migrate_pages",
                             "migrate_pages_demote", "pv_copy_batch", "putback_movable_pages", "try_to_unmap_flush"))
        if args["probes"] == "rtt":
            required.update(("pv_copy_workfn", "kernel_sendmsg", "kernel_recvmsg"))
        assert all(a["probes"].get(k) == "OK" for k in required)
        probe_failures = " ".join(k for k,v in a["probes"].items() if v == "FAIL")
        cap = int(ser["knobs"]["bulk_pages"])
        clipped = ser["knobs"]["max_entries"] == "FAIL"
        entries = 1024 if clipped else int(ser["knobs"]["max_entries"])
        key = dict(run=name, page_type=args["type"], fill_mib=int(args["mib"]), probe=args["probes"],
                   bulk_pages=cap, max_entries=entries, max_entries_write="FAIL" if clipped else "OK",
                   guest_inflight=int(ser["knobs"]["inflight"]))
        log = requests(d / "pvcopyd.jsonl")
        assert all(r["engine"] == "dsa" and r["status"] == r["fallback"] == 0 for r in log)
        idle = dban.snap_diff(result["snaps"], "IDLE_BEGIN", "IDLE_END")
        cursor, rounds = 0, []
        for number in range(1, int(args["rounds"]) + 1):
            rec = a["rounds"][str(number)]
            dm = ser[number]["demote"]
            assert dm == rec["demote"] and dm["fallback_pages"] == 0
            n = dm["pv_requests"]
            reqs = log[cursor:cursor + n]
            cursor += n
            bs = list(map(int, ser[number]["bulk_stats"].split()))
            stats = ser[number]["pv_stats"]
            assert (len(bs), bs[0], bs[2], bs[13]) == (14, cursor, 1, cursor)
            assert not any(bs[i] for i in (3, 4, 9, 10, 11, 12))
            assert stats["requests"] == cursor and stats["fallback_pages"] == 0
            assert sum(r["entries"] for r in reqs) == stats["entries"] - (ser[number-1]["pv_stats"]["entries"] if number > 1 else 0)
            for field, guest in (("bytes", "pv_bytes"), ("wall_ns", "pv_host_wall_ns"), ("cpu_ns", "pv_host_cpu_ns")):
                assert sum(r[field] for r in reqs) == dm[guest], (name, number, field)
            snap = dban.snap_diff(result["snaps"], f"DEMOTE_BEGIN {number}", f"DEMOTE_END {number}")
            scale = snap["dt_ns"] / idle["dt_ns"]
            mib = dm["migrated"] / 256
            metrics = dict(migrated_mib=mib, pv_mib=dm["pv_bytes"] / MIB, requests=n,
                           kernel_ms=dm["kernel_ns"] / MS, s_per_gib=dm["kernel_ns"] / 1e9 / (mib / 1024),
                           host_wall_ms=dm["pv_host_wall_ns"] / MS, host_cpu_ms=dm["pv_host_cpu_ns"] / MS,
                           dsa_wait_ms=sum(r["wait_ns"] for r in reqs) / MS, marker_window_ms=snap["dt_ns"] / MS,
                           vcpu_ms=sum(snap["vcpu_run_ns"].values()) / MS, pvcopyd_ms=snap["pvcopyd_run_ns"] / MS,
                           halt_exits_raw=snap["kvm"]["halt_exits"], failed_pages=dm["failed"],
                           fallback_pages=dm["fallback_pages"], migrate_batch_calls=bs[7])
            for counter in ("halt_exits", "halt_wakeup", "pf_taken"):
                metrics[counter + "_net"] = snap["kvm"][counter] - scale * idle["kvm"][counter]
            tr = rec.get("trace")
            if tr:
                top = tr["top_ns"]
                metrics.update(scan_ms=top["scan_isolate"] / MS, lru_drain_ms=top["lru_drain"] / MS,
                               putback_ms=top["putback"] / MS, outside_batch_ms=top["migrate_outside_batch"] / MS)
                for phase in SEGMENTS:
                    metrics[phase + "_ms"] = tr["batch_seg_ns"].get(phase, 0) / MS
                metrics["phase_remainder_ms"] = metrics["kernel_ms"] - sum(
                    metrics[k + "_ms"] for k in (*SEGMENTS, "scan", "lru_drain", "putback", "outside_batch"))
                metrics["copy_wait_minus_host_ms"] = metrics["pv_copy_wait_ms"] - metrics["host_wall_ms"]
            if "rtt" in rec:
                rtts.append(dict(**rtt_row(name, number, rec["rtt"], reqs), failed_probes=probe_failures))
            if (key["fill_mib"], key["probe"], number) == (512, "batch", 2):
                trace = d / f"trace-{number}.txt"
                spans = batch_windows(trace, dban, ser["tsc_mhz"]) if trace.is_file() and trace.stat().st_size else saved_windows[name]
                assert len(spans) == bs[7] and math.isclose(sum(v["batch_envelope_ms"] for v in spans),
                    tr["func_ns"]["migrate_pages_batch"] / MS, abs_tol=1e-5), name
                windows.extend(dict(run=name, round=number, **s) for s in spans)
                worst = max(spans, key=lambda s: s["batch_envelope_ms"])
                limits.append(dict(**key, source="sweep_warm", **request_profile(reqs, min(cap, entries)),
                                   locked_core_ms=worst["locked_core_ms"], batch_envelope_ms=worst["batch_envelope_ms"],
                                   **guest_limits(cap, entries),
                                   observed_fallback_pages=dm["fallback_pages"], observed_quarantine_pages=bs[9],
                                   copy_prep_ms=metrics["copy_prep_ms"]))
            rounds.append(metrics)
        assert cursor == len(log)
        for phase, group in (("first", rounds[:1]), ("warm", rounds[1:])):
            summary.append(dict(**key, phase=phase, n_rounds=len(group),
                                **{k: fmean(r[k] for r in group) for k in group[0]}))
    assert len(archived) == 28
    return summary, rtts, windows, limits


def fit_models(sweep_rows):
    # One observation per condition: three loads x five valid caps, equal weight.
    valid_warm = []
    for row in sweep_rows:
        valid = row["probe"] == "batch" and row["phase"] == "warm" and row["max_entries_write"] == "OK"
        if valid:
            valid_warm.append(row)
        row["in_fit"] = valid and row["page_type"] == "cache"
    train = [r for r in valid_warm if r["in_fit"]]
    assert len(train) == 15
    x = np.array([[1., r["requests"], r["migrated_mib"]] for r in train])
    models = {}
    fastest = {}
    for r in valid_warm:
        group = (r["page_type"], r["fill_mib"])
        fastest[group] = min(fastest.get(group, math.inf), r["kernel_ms"])
    for r in valid_warm:
        fastest_ms = fastest[r["page_type"], r["fill_mib"]]
        r["pct_above_fastest"] = 100*(r["kernel_ms"]/fastest_ms - 1)
    for target in TARGETS:
        y = np.array([r[target] for r in train])
        (a, c, b), _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
        assert rank == 3
        errors = y - (a + c*x[:, 1] + b*x[:, 2])
        models[target] = dict(metric=target, cells=len(train), fixed_ms=a, ms_per_req=c, ms_per_mib=b,
                              rmse_ms=float(np.mean(errors**2)**.5), residual_min_ms=min(errors),
                              residual_max_ms=max(errors))
        # Full-load endpoint slopes are a sensitivity check on the R-independent request cost.
        full = {r["bulk_pages"]: r for r in train if r["fill_mib"] == 512}
        for cap, r in full.items():
            if cap != 512:
                models[target][f"ms_per_avoided_req_at_r{cap}"] = (
                    (full[512][target] - r[target]) / (full[512]["requests"] - r["requests"]))
        for row in sweep_rows:
            pred = a + c*row["requests"] + b*row["migrated_mib"]
            row["pred_" + target] = pred
            row["resid_" + target] = row[target] - pred
    return models


def count_requests(pages, cap):
    return (pages + cap - 1) // cap


def campaign(root, models):
    groups = {}
    for path in sorted(root.glob("*/n0-*-C-drop0-r0/out/demote-all.tsv")):
        trace, config = path.parts[-4:-2]
        n0 = int(re.fullmatch(r"n0-(\d+)m-nb\d+-C-drop0-r0", config)[1])
        rows = [{k: int(v) for k, v in r.items()} for r in read_table(path, "\t")]
        assert len({r["idx"] for r in rows}) == len(rows)
        groups[trace, n0] = rows
    pooled = [r for rows in groups.values() for r in rows]
    assert (len({t for t, _ in groups}), len(groups), len(pooled)) == (25, 45, 2881)
    groups["ALL", ""] = pooled
    out = []
    for (trace, n0), group in groups.items():
        pages = [r["migrated"] for r in group]
        mib = [p/256 for p in pages]
        kernel_s = sum(r["kernel_ns"] for r in group) / 1e9
        one_req = [r["kernel_ns"]/MS for r in group if r["pv_requests"] == 1 and r["migrated"] <= 32]
        observed = sum(r["pv_requests"] for r in group)
        n_base = sum(count_requests(p, 512) for p in pages)
        for cap in CAPS:
            n = sum(count_requests(p, cap) for p in pages)
            delta = n_base - n
            saved = {k: delta*m["ms_per_req"]/1000 for k, m in models.items()}
            row = dict(trace=trace, n0_mib=n0, step_count=len(group), cap_pages=cap, migrated_mib=sum(mib),
                       p50_mib=quantile(mib, .5), p90_mib=quantile(mib, .9), p99_mib=quantile(mib, .99),
                       max_mib=max(mib), above_n=sum(p > cap for p in pages),
                       above_steps_pct=sum(p > cap for p in pages)/len(group)*100,
                       above_bytes_pct=sum(p for p in pages if p > cap)/sum(pages)*100,
                       above_measured_40b_kernel_s=sum(r["kernel_ns"] for r in group if r["migrated"] > cap)/1e9,
                       tiny_single_req_n=len(one_req), tiny_single_req_median_ms=median(one_req) if one_req else None,
                       measured_40b_requests=observed, measured_40b_kernel_s=kernel_s,
                       estimated_requests=n, estimated_wall_saved_s=saved["kernel_ms"],
                       estimated_anchored_kernel_s=kernel_s-saved["kernel_ms"],
                       estimated_wall_saved_from_steps_gt_256m_s=models["kernel_ms"]["ms_per_req"]/1000 * sum(
                           count_requests(p, 512) - count_requests(p, cap) for p in pages if p > 65536),
                       estimated_vcpu_saved_s=saved["vcpu_ms"], estimated_pvcopyd_saved_s=saved["pvcopyd_ms"],
                       estimated_total_cpu_saved_s=saved["vcpu_ms"] + saved["pvcopyd_ms"])
            # Transport bytes omit ineligible pages; this is a sensitivity calculation.
            pv_delta = sum(count_requests(r["pv_bytes"]//4096, 512) - count_requests(r["pv_bytes"]//4096, cap)
                           for r in group)
            row["estimated_wall_saved_using_pv_bytes_s"] = pv_delta*models["kernel_ms"]["ms_per_req"]/1000
            for target, metric in models.items():
                slope = metric.get(f"ms_per_avoided_req_at_r{cap}")
                row[f"full_load_sensitivity_{target.removesuffix('_ms')}_saved_s"] = (
                    delta*slope/1000 if slope is not None else (0 if cap == 512 else None))
            out.append(row)
    return out


def wait_for_replays(wt):
    log = wt / ".local/runsR42/run.log"
    while not re.search(r"\bRUNR42_DONE\b", log.read_text()):
        time.sleep(60)


def tiny_step_node_fit(estimates):
    # One median per trace / node size. Tilt toward frequent step sizes is avoided.
    rows = [r for r in estimates if r["trace"] != "ALL" and r["cap_pages"] == 512 and r["tiny_single_req_n"]]
    x = np.array([r["n0_mib"]/1024 for r in rows])
    y = np.array([r["tiny_single_req_median_ms"] for r in rows])
    slope, intercept = np.polyfit(x, y, 1)
    errors = y - (intercept + slope*x)
    return dict(metric="40b_tiny_step_kernel_median_ms", cells=len(rows),
                steps=sum(r["tiny_single_req_n"] for r in rows), fixed_ms=intercept, ms_per_node0_gib=slope,
                rmse_ms=float(np.mean(errors**2)**.5), residual_min_ms=min(errors), residual_max_ms=max(errors),
                r_squared=1 - sum(errors**2)/sum((y-np.mean(y))**2))


def replay_copy_windows(run, log, steps):
    """Attribute COPY using host command markers. Validate every demote window against the guest counters."""
    edges = {(b["idx"], b["phase"]): b["marker_ns"] for b in run["host_memory"]["boundaries"]}
    starts = [r["t0_ns"] for r in log]
    assert starts == sorted(starts)
    command_reqs = 0
    chunks = []
    for step in steps:
        idx = step["idx"]
        start, end, post = (edges[idx, side] for side in ("start", "end", "post-demote"))
        i, j, k = (bisect_left(starts, t) for t in (start, end, post))
        command_reqs += sum(r["t1_ns"] <= end for r in log[i:j])
        chunk = [r for r in log[j:k] if r["t1_ns"] <= post]
        assert len(chunk) == step["pv_requests"]
        for field, guest in (("wall_ns", "pv_host_wall_ns"), ("cpu_ns", "pv_host_cpu_ns"), ("bytes", "pv_bytes")):
            assert sum(r[field] for r in chunk) == step[guest], (run["name"], idx, field)
        assert all(r["engine"] == "dsa" and r["status"] == r["fallback"] == 0 for r in chunk)
        chunks.append(chunk)
    return chunks, command_reqs


def replays(wt, models):
    sys.path.insert(0, str(wt / "experiments/pv-demote"))
    import pvmem
    import pvreport as pv

    old = wt / ".local/runs42e"
    new = wt / ".local/runsR42"
    summary, details, limits = [], [], []
    for trace in ("apache__druid-15402", "gohugoio__hugo-12579"):
        dram, = pv.load([old / trace / "DRAM"])
        assert pv.is_dram(dram) and dram["pv_42_configured"] and not pvmem.replay_issue(dram)
        reference = pv.references([dram], 1.)[pv.identity(dram)]
        configs = [(old, "DRAM", 0), (old, "C", 65536)] + [(new, f"C-r{r}", r) for r in (512, 4096, 65536)]
        for root, variant, nominal in configs:
            d = root / trace / variant
            run, = [dram] if nominal == 0 else pv.load([d])
            knobs = pv.counters(d / "out/bulk-knobs.txt") if nominal else {}
            cap = knobs.get("bulk_pages", 0)
            assert bool(cap) == bool(nominal)
            assert pv.identity(run) == pv.identity(dram) and run["pv_42"]
            m, _, cmds = pvmem.summarize(run, reference)
            key = dict(trace=trace, campaign=root.name, variant=variant,
                       nominal_bulk_pages=nominal, bulk_pages=cap, label_matches_readback=(cap == nominal) if nominal else None)
            row = dict(**key, n0_mib=m["node0_mib"], kernel_sha256=m["kernel_id"],
                       trace_sha256=m["trace_sha256"], commands=len(cmds), valid=m["valid"],
                       tax_valid=m["tax_valid"], heavy_n=sum(c["heavy"] and c["comparable"] for c in cmds),
                       replay_s=m["replay_s"], host_replay_s=m["host_replay_s"],
                       vcpu_s=m["vcpu_s"], guest_kernel_s=m["guest_kernel_s"],
                       pvcopyd_s=m["pvcopyd_cpu_s"], heavy_tax_pct=m["heavy_tax_pct"])
            assert row["valid"] and row["tax_valid"], (variant, run.get("pv_42_configured"), m["replay_issue"])
            if cap:
                assert knobs == {k: int(v) for k, v in run["bulk_knobs"].items()} and knobs["inflight"] == 1
                backends = [word for word in (d / "qemu.cmd").read_text().split() if "memory-backend-memfd," in word]
                assert len(backends) == 2 and all("prealloc=on" in b for b in backends)
                assert knobs["max_entries"] in ((512, 1024) if cap == 512 else (cap,))
                assert run["balloon_knobs"]["enabled"] == "0" and run["pv_valid"]
                row.update(max_entries=knobs["max_entries"], guest_inflight=knobs["inflight"])
                steps = pv.table(d / "out/demote-all.tsv")
                assert [s["idx"] for s in steps] == [c["idx"] for c in cmds]
                ops = {o["idx"]: o for o in run["operations"] if o["operation"] == "demote_all"}
                assert ops.keys() == {s["idx"] for s in steps}
                log = requests(d / "pvcopyd.jsonl")
                assert len(log) == run["pvcopyd"]["requests"] and all(r["cid"] == run["guest_cid"] for r in log)
                assert max(r["entries"] for r in log) <= knobs["max_entries"]
                demote_log = []
                chunks, command_reqs = replay_copy_windows(run, log, steps)
                for s, chunk in zip(steps, chunks, strict=True):
                    demote_log.extend(chunk)
                    details.append(dict(**key, idx=s["idx"], migrated_mib=s["migrated"]/256,
                                        pv_mib=s["pv_bytes"]/MIB, kernel_ms=s["kernel_ns"]/MS,
                                        guest_wall_ms=s["guest_wall_ns"]/MS, requests=s["pv_requests"],
                                        host_wall_ms=s["pv_host_wall_ns"]/MS, host_cpu_ms=s["pv_host_cpu_ns"]/MS,
                                        guest_kernel_cpu_ms=ops[s["idx"]]["guest_kernel_cpu_ns"]/MS,
                                        failed_pages=s["failed"], fallback_pages=s["fallback_pages"]))
                times = [s["kernel_ns"]/MS for s in steps]
                mib = sum(s["migrated"] for s in steps)/256
                assert sum(s["fallback_pages"] for s in steps) == 0
                row.update(steps=len(steps), migrated_mib=mib, pv_mib=sum(s["pv_bytes"] for s in steps)/MIB,
                           demote_s=sum(times)/1000, demote_s_per_gib=sum(times)/1000/(mib/1024),
                           p50_ms=quantile(times, .5), p90_ms=quantile(times, .9), p95_ms=quantile(times, .95),
                           p99_ms=quantile(times, .99),
                           max_ms=max(times), max_step_idx=steps[times.index(max(times))]["idx"],
                           demote_guest_kernel_s=sum(o["guest_kernel_cpu_ns"] for o in ops.values())/1e9,
                           demote_host_cpu_s=sum(r["cpu_ns"] for r in demote_log)/1e9,
                           demote_host_wall_s=sum(r["wall_ns"] for r in demote_log)/1e9,
                           daemon_all_copy_reqs=len(log), command_copy_reqs=command_reqs, **request_profile(demote_log, cap))
                if root == new and cap == 4096:
                    limits.append(dict(run=f"{trace}/{variant}", page_type="replay", fill_mib=None, probe="none",
                                       bulk_pages=cap, max_entries=knobs["max_entries"], max_entries_write="OK",
                                       guest_inflight=1, source="R42_demote", **request_profile(demote_log, cap),
                                       **guest_limits(cap, knobs["max_entries"]),
                                       locked_lower_bound_from_host_ms=row["host_req_max_ms"], observed_fallback_pages=0))
            summary.append(row)
        # Apply the campaign's fixed-work rule to these same-kernel R512 steps as a holdout.
        base = next(r for r in summary if r["trace"] == trace and r["variant"] == "C-r512")
        sizes = [round(r["migrated_mib"]*256) for r in details if r["trace"] == trace and r["variant"] == "C-r512"]
        for row in (r for r in summary if r["trace"] == trace and r["bulk_pages"]):
            delta = sum(count_requests(p, 512) - count_requests(p, row["bulk_pages"]) for p in sizes)
            row["fixed_work_predicted_saved_s"] = delta*models["kernel_ms"]["ms_per_req"]/1000
            row["observed_saved_s"] = base["demote_s"] - row["demote_s"]
            row["observed_minus_predicted_saved_s"] = row["observed_saved_s"] - row["fixed_work_predicted_saved_s"]
    return summary, details, limits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sweep-root", type=Path, default=SWEEP)
    parser.add_argument("--pv40-root", type=Path, default=PV40)
    parser.add_argument("--worktree42", type=Path, default=WT42)
    args = parser.parse_args()
    sweep_rows, rtts, windows, limits = sweep(args.sweep_root)
    models = fit_models(sweep_rows)
    estimates = campaign(args.pv40_root, models)
    wait_for_replays(args.worktree42)
    replay_rows, steps, replay_limits = replays(args.worktree42, models)
    for name, rows in (("sweep.csv", sweep_rows), ("rtt.csv", rtts), ("batch-windows.csv", windows),
                       ("limits.csv", limits + replay_limits), ("model.csv", [*models.values(), tiny_step_node_fit(estimates)]),
                       ("campaign.csv", estimates), ("replay.csv", replay_rows), ("replay-steps.csv", steps)):
        write_csv(name, rows)
        print(f"{name}  {len(rows)}")


if __name__ == "__main__":
    main()
