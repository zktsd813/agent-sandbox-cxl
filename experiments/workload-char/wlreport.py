#!/usr/bin/env python3
"""Per-step and over-time tables for wlchar.py runs (docs/agent-workload-plan.md, section 4.4).

  python3 wlreport.py RUN_ROOT --out OUT       # RUN_ROOT/<trace>/n<node>-r<rep>/ from run_pilot.sh

OUT/steps.csv     one row per command per run: kind, program, time, CPU, memory, pages touched, counters, LLC, MBM
OUT/waits.csv     one row per LLM wait per run: background CPU, pages touched, LLC occupancy decay
OUT/cold.csv      at every checkpoint: the sandbox's memory by time since last touch
OUT/procs.csv     CPU by executed program per step kind
OUT/tax.csv       per step: DRAM vs CXL time and CPU (medians over repetitions), with DRAM counters
OUT/summary.json  the numbers the README quotes

  python3 wlreport.py FLUSH_ROOT --out OUT --baseline BASE_OUT/steps.csv   # runs with --flush-llc

OUT/flush.csv     per step and node: LLC emptied before the step vs left as it was (medians over repetitions)
"""
import argparse
import collections
import csv
import json
import os
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
import cmdkind  # noqa: E402  (command kinds by the program in command position)

COLD_AGES = [2, 5, 10, 30, 60, 120]


def read_csv(path):
    rows = list(csv.DictReader(open(path)))
    return {k: np.array([float(r[k]) if r[k] not in ("", None) else np.nan for r in rows]) for k in rows[0]}


def program(command):
    """The program that gives the command its kind."""
    k = cmdkind.kind(command)
    for stage in cmdkind.stages(command):
        words = cmdkind.words_of(stage)
        if words and cmdkind.stage_kind(stage) == k:
            return words[0].split("/")[-1]
    return "?"


class Run:
    def __init__(self, d):
        self.dir = d
        self.events = [json.loads(line) for line in open(d / "events.jsonl")]
        self.setup = next(e for e in self.events if e["event"] == "setup")
        self.node = self.setup["node"]
        self.trace = self.setup["name"]
        self.rep = int(d.name.split("-r")[-1]) if "-r" in d.name else 0
        starts = {e["batch"]: e for e in self.events if e["event"] == "command_start"}
        self.steps = []
        for e in self.events:
            if e["event"] == "command_end":
                s = starts[e["batch"]]
                self.steps.append({"batch": e["batch"], "t0": e["started_ns"], "t1": e["started_ns"] + int(e["duration_s"] * 1e9),
                                   "command": s["command"], "lateness_s": s["lateness_s"], "returncode": e["returncode"],
                                   "expected": e["expected_returncode"], "timed_out": e["timed_out"]})
        self.cps = [e for e in self.events if e["event"] == "checkpoint"]
        self.flush = {e["batch"]: e for e in self.events if e["event"] == "llc_flush"}
        self.cpu = read_csv(d / "cpu.csv")
        self.mem = read_csv(d / "mem.csv")
        self.perf = self.load_perf()
        self.idle = np.load(d / "idle.npz")
        self.load_pages()
        self.load_procs()

    # --- loading -------------------------------------------------------------------------------------------------
    def load_perf(self):
        start = next(e["t_ns"] for e in self.events if e["event"] == "perf_start")
        rows = collections.defaultdict(dict)
        for line in open(self.dir / "perf.csv"):
            f = line.strip().split(",")
            if len(f) < 5 or line.startswith("#"):
                continue
            try:
                t = float(f[0])
            except ValueError:
                continue
            rows[t][f[3]] = float(f[1]) if f[1] and not f[1].startswith("<") else 0.0
        times = np.array(sorted(rows))
        perf = {k: np.array([rows[t].get(k, 0.0) for t in times]) for k in rows[times[0]]}
        # perf -I prints the end of each interval relative to its own start; align to the cgroup CPU samples by the
        # shift (0-400 ms) that best matches cycles to CPU time
        ends = start + (times * 1e9).astype(np.int64)
        begins = np.concatenate([[start], ends[:-1]])
        usage = self.cpu["usage_usec"]
        best = (-2, 0)
        for shift in range(0, 400_000_000, 10_000_000):
            u = np.interp(ends + shift, self.cpu["t_ns"], usage) - np.interp(begins + shift, self.cpu["t_ns"], usage)
            if u.std() > 0 and perf["cycles"].std() > 0:
                best = max(best, (np.corrcoef(u, perf["cycles"])[0, 1], shift))
        self.perf_shift_ms, self.perf_corr = best[1] / 1e6, best[0]
        perf["t0"], perf["t1"] = begins + best[1], ends + best[1]
        return perf

    def load_pages(self):
        t, pfn, gen = [], [], []
        for line in open(self.dir / "pages.csv"):
            if line.startswith("A,"):
                _, a, b = line.split(",")
                t.append(int(a))
                pfn.append(int(b))
            elif line.startswith("Lost"):
                self.pages_lost = line.strip()
        self.reads = (np.array(t, np.int64), np.array(pfn, np.int64))

    def load_procs(self):
        exe, procs = {}, collections.defaultdict(lambda: {"cpu_ns": 0, "t_exit": 0, "comm": "?"})
        for line in open(self.dir / "proc.csv"):
            f = line.rstrip("\n").split(",")
            if f[0] == "E":
                exe[int(f[2])] = os.path.basename(f[4])
            elif f[0] == "X":
                p = procs[int(f[2])]
                p["cpu_ns"] += int(f[5])
                if f[2] == f[3]:
                    p["t_exit"] = int(f[1])
                    p["comm"] = f[4]
        self.procs = [{"pid": pid, "exe": exe.get(pid, p["comm"]), **p} for pid, p in procs.items() if p["t_exit"]]

    # --- helpers -------------------------------------------------------------------------------------------------
    def at(self, series, key, t):
        return float(np.interp(t, series["t_ns"], series[key]))

    def perf_sum(self, t0, t1):
        """Counters over [t0, t1], each interval weighted by its overlap."""
        p = self.perf
        overlap = np.clip(np.minimum(p["t1"], t1) - np.maximum(p["t0"], t0), 0, None) / np.maximum(p["t1"] - p["t0"], 1)
        return {k: float((v * overlap).sum()) for k, v in p.items() if k not in ("t0", "t1")}

    def checkpoint_index(self, label, batch):
        return next(i for i, c in enumerate(self.cps) if c["label"] == label and c.get("batch") == batch)

    def accessed(self, i):
        lens = self.idle["accessed_len"]
        a = int(lens[:i].sum())
        return self.idle["accessed"][:, a:a + int(lens[i])]


def counters(c):
    ins, cyc = c.get("instructions", 0), c.get("cycles", 0)
    slots = c.get("slots", 0)
    return {"instructions": ins, "ipc": ins / cyc if cyc else np.nan,
            "ghz": cyc / c["ref-cycles"] * 2.5 if c.get("ref-cycles") else np.nan,
            "l3_mpki": c.get("mem_load_retired.l3_miss", 0) / ins * 1e3 if ins else np.nan,
            "l2_mpki": c.get("mem_load_retired.l2_miss", 0) / ins * 1e3 if ins else np.nan,
            "cycles": cyc,
            **{name: c.get(f"topdown-{ev}", 0) / slots if slots else np.nan
               for name, ev in (("retiring", "retiring"), ("bad_spec", "bad-spec"), ("fe_bound", "fe-bound"),
                                ("be_bound", "be-bound"), ("mem_bound", "mem-bound"))},
            "l3_stall": c.get("cycle_activity.stalls_l3_miss", 0) / cyc if cyc else np.nan,
            "walk": c.get("dtlb_load_misses.walk_active", 0) / cyc if cyc else np.nan}


def step_rows(run):
    rows = []
    rt, rp = run.reads
    cpu, mem = run.cpu, run.mem
    rate_t = cpu["t_ns"][1:]
    rate = np.diff(cpu["usage_usec"]) / (np.diff(cpu["t_ns"]) / 1e3)
    mbm_t, mbm = mem["t_ns"], mem["mbm_total_bytes"]
    for s in run.steps:
        t0, t1 = s["t0"], s["t1"]
        wall = (t1 - t0) / 1e9
        inside = (rate_t > t0) & (rate_t <= t1 + 20_000_000)
        cpu_s = (run.at(cpu, "usage_usec", t1) - run.at(cpu, "usage_usec", t0)) / 1e6
        sys_s = (run.at(cpu, "system_usec", t1) - run.at(cpu, "system_usec", t0)) / 1e6
        m_in = (mem["t_ns"] >= t0) & (mem["t_ns"] <= t1 + 100_000_000)
        end_cp = run.checkpoint_index("end", s["batch"])
        acc = run.accessed(end_cp)
        anon = acc[2].astype(bool)
        sel = (rt >= t0) & (rt <= t1)
        read_pfn = np.unique(rp[sel])
        idle_file = acc[0][~anon].astype(np.int64)
        read_only = np.setdiff1d(read_pfn, idle_file)
        bw = np.diff(mbm[m_in]) / (np.diff(mbm_t[m_in]) / 1e9) if m_in.sum() > 1 else np.array([0.0])
        mb = mbm[m_in]
        procs = [p for p in run.procs if t0 <= p["t_exit"] <= t1 + 50_000_000]
        by_exe = collections.Counter()
        for p in procs:
            by_exe[p["exe"]] += p["cpu_ns"] / 1e9
        c = counters(run.perf_sum(t0, t1))
        early = counters(run.perf_sum(t0, t0 + 500_000_000)) if wall >= 0.5 else {"cycles": np.nan}
        fl = run.flush.get(s["batch"])
        warm = np.nan
        if wall >= 1.0:   # IPC in the first 200 ms against the rest of the step
            a, b = counters(run.perf_sum(t0, t0 + 200_000_000)), counters(run.perf_sum(t0 + 200_000_000, t1))
            warm = a["ipc"] / b["ipc"] if b["ipc"] else np.nan
        rows.append({
            "trace": run.trace, "node": run.node, "rep": run.rep, "batch": s["batch"],
            "kind": cmdkind.kind(s["command"]), "program": program(s["command"]),
            "t0_s": (t0 - run.steps[0]["t0"]) / 1e9, "wall_s": wall, "lateness_s": s["lateness_s"],
            "rc_ok": s["expected"] is None or s["returncode"] == s["expected"], "timed_out": s["timed_out"],
            "cpu_s": cpu_s, "sys_frac": sys_s / cpu_s if cpu_s > 0 else np.nan,
            "cores_mean": cpu_s / wall if wall else np.nan,
            "cores_peak": float(rate[inside].max()) if inside.any() else np.nan,
            "mem_start_mb": run.at(mem, "memory_current", t0) / 2**20,
            "mem_peak_mb": float(np.nanmax(mem["memory_current"][m_in])) / 2**20 if m_in.any() else np.nan,
            "mem_end_mb": run.at(mem, "memory_current", t1) / 2**20,
            "anon_peak_mb": float(np.nanmax(mem["anon"][m_in])) / 2**20 if m_in.any() else np.nan,
            "file_peak_mb": float(np.nanmax(mem["file"][m_in])) / 2**20 if m_in.any() else np.nan,
            "pgfault": run.at(mem, "pgfault", t1) - run.at(mem, "pgfault", t0),
            "touched_anon_mb": float(acc[1][anon].sum()) * 4096 / 2**20,
            "touched_file_mb": (float(acc[1][~anon].sum()) + len(read_only)) * 4096 / 2**20,
            "tracked_mb": run.cps[end_cp]["tracked_4k"] * 4096 / 2**20,
            **{k: v for k, v in c.items()},
            "warm_ipc_ratio": warm, "cycles_500ms": early["cycles"],
            "llc_flushed_mb": (fl["llc_before"] - fl["llc_after"]) / 2**20 if fl else np.nan,
            "llc_after_flush_mb": fl["llc_after"] / 2**20 if fl else np.nan,
            "llc_start_mb": run.at(mem, "llc_occupancy", t0) / 2**20,
            "llc_peak_mb": float(np.nanmax(mem["llc_occupancy"][m_in])) / 2**20 if m_in.any() else np.nan,
            "mbm_gb": (run.at(mem, "mbm_total_bytes", t1) - run.at(mem, "mbm_total_bytes", t0)) / 1e9,
            "mbm_peak_gbs": float(bw.max()) / 1e9 if len(bw) else np.nan,
            "procs": len(procs), "top_programs": ";".join(f"{k}:{v:.1f}" for k, v in by_exe.most_common(4)),
        })
    return rows


def wait_rows(run):
    """Each gap between a step's end and the next step's start."""
    rows = []
    cpu, mem = run.cpu, run.mem
    rt, rp = run.reads
    for a, b in zip(run.steps, run.steps[1:]):
        t0, t1 = a["t1"], b["t0"]
        gap = (t1 - t0) / 1e9
        if gap <= 0:
            continue
        i0, i1 = run.checkpoint_index("end", a["batch"]), run.checkpoint_index("start", b["batch"])
        touched = sum(run.accessed(i)[1].sum() for i in range(i0 + 1, i1 + 1))
        reads = len(np.unique(rp[(rt > t0) & (rt < t1)]))
        occ = lambda dt: run.at(mem, "llc_occupancy", t0 + dt * 1e9) / 2**20 if dt < gap else np.nan
        rows.append({"trace": run.trace, "node": run.node, "rep": run.rep, "after_batch": a["batch"],
                     "after_kind": cmdkind.kind(a["command"]), "gap_s": gap,
                     "bg_cores": (run.at(cpu, "usage_usec", t1) - run.at(cpu, "usage_usec", t0)) / 1e6 / gap,
                     "touched_mb": (float(touched) + reads) * 4096 / 2**20,
                     "tracked_mb": run.cps[i1]["tracked_4k"] * 4096 / 2**20,
                     "llc_end_mb": occ(0), "llc_1s_mb": occ(1), "llc_5s_mb": occ(5), "llc_10s_mb": occ(10)})
    return rows


def cold_rows(run):
    """At each checkpoint: tracked memory by time since its last touch (allocation, idle-bit access or a read)."""
    idle, ev = run.idle, []   # (t, order, kind, pfns, extra); at equal t: new, dropped, touches, then the snapshot
    pos = 0
    for i, n in enumerate(idle["accessed_len"]):
        t = run.cps[i]["t_ns"]
        ev += [(t, 2, "touch", idle["accessed"][0, pos:pos + n], None), (t, 3, "snap", None, i)]
        pos += n
    for kind, order in (("new", 0), ("dropped", 1)):
        pos = 0
        for (s0, s1), n in zip(idle["scan_t_ns"], idle[f"{kind}_len"]):
            ev.append((int(s1), order, kind, idle[kind][0, pos:pos + n], idle[kind][1, pos:pos + n]))
            pos += n
    rt, rp = run.reads
    group = np.searchsorted(np.array([c["t_ns"] for c in run.cps]), rt)
    for g in np.unique(group):
        m = group == g
        ev.append((int(rt[m].max()), 2, "read", rp[m], rt[m]))
    universe = np.unique(np.concatenate([e[3].astype(np.int64) for e in ev if e[3] is not None]))
    last = np.full(len(universe), -1, np.int64)
    alive = np.zeros(len(universe), bool)
    weight = np.ones(len(universe), np.int64)
    rows = []
    for t, order, kind, pfn, extra in sorted(ev, key=lambda e: (e[0], e[1])):
        if kind == "snap":
            rows.append(cold_row(run, (t, extra), last, alive, weight))
            continue
        idx = np.searchsorted(universe, pfn.astype(np.int64))
        if kind == "new":
            alive[idx], weight[idx], last[idx] = True, extra, t
        elif kind == "dropped":
            alive[idx] = False
        elif kind == "touch":
            last[idx] = t
        else:
            known = alive[idx]
            last[idx[known]] = np.maximum(last[idx[known]], extra[known])
    return rows


def cold_row(run, cp, last, alive, weight):
    t, i = cp
    c = run.cps[i]
    w = weight[alive]
    age = (t - last[alive]) / 1e9
    total = w.sum()
    row = {"trace": run.trace, "node": run.node, "rep": run.rep, "label": c["label"], "batch": c.get("batch"),
           "t_s": (t - run.steps[0]["t0"]) / 1e9, "tracked_mb": total * 4096 / 2**20}
    for a in COLD_AGES:
        row[f"cold_{a}s"] = float(w[age >= a].sum() / total) if total else np.nan
    return row


def tax_rows(steps):
    """Median over repetitions per (trace, batch, node); CXL over DRAM.

    clean: no run of the trace timed out at or before this step (a timed-out command keeps running in the container,
    as in mini, so later steps share the CPU with it). extra_*: where the extra CXL cycles went, as shares of
    (CXL cycles - DRAM cycles), from topdown slots (slots = 6 x cycles on this core).
    """
    by = collections.defaultdict(list)
    first_timeout = collections.defaultdict(lambda: 1 << 30)
    for r in steps:
        by[(r["trace"], r["batch"], r["node"])].append(r)
        if r["timed_out"]:
            first_timeout[r["trace"]] = min(first_timeout[r["trace"]], r["batch"])
    rows = []
    for (trace, batch, node), rs in sorted(by.items()):
        if node != 0 or (trace, batch, 2) not in by:
            continue
        cx = by[(trace, batch, 2)]
        med = lambda rr, k: float(np.median([r[k] for r in rr]))
        d_wall, c_wall = med(rs, "wall_s"), med(cx, "wall_s")
        d_cpu, c_cpu = med(rs, "cpu_s"), med(cx, "cpu_s")
        d_cyc, c_cyc = med(rs, "cycles"), med(cx, "cycles")
        extra = {}
        for k in ("retiring", "bad_spec", "fe_bound", "mem_bound"):
            extra[f"extra_{k}"] = ((med(cx, k) * c_cyc - med(rs, k) * d_cyc) / (c_cyc - d_cyc)
                                   if c_cyc - d_cyc > 0.05 * d_cyc else np.nan)
        extra["extra_core_bound"] = ((med(cx, "be_bound") - med(cx, "mem_bound")) * c_cyc -
                                     (med(rs, "be_bound") - med(rs, "mem_bound")) * d_cyc) / (c_cyc - d_cyc) \
            if c_cyc - d_cyc > 0.05 * d_cyc else np.nan
        rows.append({"trace": trace, "batch": batch, "kind": rs[0]["kind"], "program": rs[0]["program"],
                     "clean": batch < first_timeout[trace],
                     "reps": min(len(rs), len(cx)), "dram_wall_s": d_wall, "cxl_wall_s": c_wall,
                     "wall_tax": c_wall / d_wall - 1 if d_wall else np.nan,
                     "wall_spread": float(np.ptp([r["wall_s"] for r in rs]) / d_wall) if d_wall else np.nan,
                     "dram_cpu_s": d_cpu, "cxl_cpu_s": c_cpu, "cpu_tax": c_cpu / d_cpu - 1 if d_cpu > 0.05 else np.nan,
                     **{f"dram_{k}": med(rs, k) for k in ("ipc", "l3_mpki", "mem_bound", "l3_stall", "walk",
                                                         "mbm_peak_gbs", "touched_anon_mb", "touched_file_mb")},
                     **{f"cxl_{k}": med(cx, k) for k in ("ipc", "mem_bound", "l3_stall", "walk", "anon_peak_mb")},
                     "dram_anon_peak_mb": med(rs, "anon_peak_mb"), "cycle_tax": c_cyc / d_cyc - 1 if d_cyc else np.nan,
                     **extra})
    return rows


def proc_rows(run):
    """CPU of every executed program, by the kind of the step it ran in ("wait" between steps)."""
    out = collections.defaultdict(lambda: [0, 0.0])
    for p in run.procs:
        step = next((s for s in run.steps if s["t0"] <= p["t_exit"] <= s["t1"] + 50_000_000), None)
        kind = cmdkind.kind(step["command"]) if step else "wait"
        out[(kind, p["exe"])][0] += 1
        out[(kind, p["exe"])][1] += p["cpu_ns"] / 1e9
    return [{"trace": run.trace, "node": run.node, "rep": run.rep, "kind": k, "program": e, "processes": n, "cpu_s": c}
            for (k, e), (n, c) in out.items()]


def flush_rows(steps, baseline):
    """Steps that started on an emptied LLC (--flush-llc) against the same steps in the baseline runs."""
    base = collections.defaultdict(list)
    for r in csv.DictReader(open(baseline)):
        base[(r["trace"], int(r["node"]), int(r["batch"]))].append({k: _num(v) for k, v in r.items()})
    by = collections.defaultdict(list)
    for r in steps:
        by[(r["trace"], r["node"], r["batch"])].append(r)
    rows = []
    for key, fs in sorted(by.items()):
        bs = base.get(key)
        if not bs or any(r["timed_out"] for r in fs) or any(r["timed_out"] for r in bs):
            continue
        med = lambda rr, k: float(np.nanmedian([r[k] for r in rr])) if any(np.isfinite(r[k]) for r in rr) else np.nan
        b_wall, f_wall = med(bs, "wall_s"), med(fs, "wall_s")
        b_cyc, f_cyc = med(bs, "cycles"), med(fs, "cycles")
        rows.append({"trace": key[0], "node": key[1], "batch": key[2], "kind": fs[0]["kind"], "program": fs[0]["program"],
                     "reps": min(len(fs), len(bs)), "base_wall_s": b_wall, "flush_wall_s": f_wall,
                     "wall_delta_ms": (f_wall - b_wall) * 1e3, "wall_delta": f_wall / b_wall - 1 if b_wall else np.nan,
                     "cycle_delta": f_cyc / b_cyc - 1 if b_cyc else np.nan,
                     "cycles_500ms_delta_m": (med(fs, "cycles_500ms") - med(bs, "cycles_500ms")) / 1e6,
                     "base_warm_ipc_ratio": med(bs, "warm_ipc_ratio"), "flush_warm_ipc_ratio": med(fs, "warm_ipc_ratio"),
                     "base_llc_start_mb": med(bs, "llc_start_mb"), "flushed_mb": med(fs, "llc_flushed_mb"),
                     "llc_after_flush_mb": med(fs, "llc_after_flush_mb")})
    return rows


def _num(v):
    if v in ("True", "False"):
        return v == "True"
    try:
        return float(v)
    except ValueError:
        return v


def summary(steps, waits, colds, taxes):
    """Headline numbers per (trace, node): heavy steps before any timeout, LLM waits, cold memory, clean-step tax."""
    out = {}
    first_timeout = {}
    for r in steps:
        if r["timed_out"]:
            key = (r["trace"], r["node"], r["rep"])
            first_timeout[key] = min(first_timeout.get(key, 1 << 30), r["batch"])
    for trace, node in sorted({(r["trace"], r["node"]) for r in steps}):
        heavy = [r for r in steps if r["trace"] == trace and r["node"] == node and r["kind"] in ("test", "build")
                 and r["wall_s"] >= 1 and r["batch"] < first_timeout.get((trace, node, r["rep"]), 1 << 30)]
        w = [r for r in waits if r["trace"] == trace and r["node"] == node]
        c = [r for r in colds if r["trace"] == trace and r["node"] == node and r["label"] == "wait"]
        med = lambda rr, k: float(np.nanmedian([r[k] for r in rr])) if rr else np.nan
        out[f"{trace} node{node}"] = {
            "heavy_steps": len(heavy), **{f"heavy_{k}_median": med(heavy, k) for k in (
                "wall_s", "cpu_s", "cores_mean", "anon_peak_mb", "touched_anon_mb", "touched_file_mb", "llc_peak_mb",
                "mbm_peak_gbs", "ipc", "mem_bound", "warm_ipc_ratio")},
            "heavy_cores_peak_max": float(max((r["cores_peak"] for r in heavy), default=np.nan)),
            "heavy_mbm_peak_gbs_max": float(max((r["mbm_peak_gbs"] for r in heavy), default=np.nan)),
            "waits": len(w), **{f"wait_{k}_median": med(w, k) for k in (
                "gap_s", "bg_cores", "touched_mb", "tracked_mb", "llc_end_mb", "llc_1s_mb", "llc_5s_mb", "llc_10s_mb")},
            **{f"wait_{k}_median": med(c, k) for k in [f"cold_{a}s" for a in COLD_AGES]}}
    clean = [r for r in taxes if r["clean"] and r["dram_wall_s"] >= 0.3]
    out["tax_clean_steps_0.3s"] = {
        "steps": len(clean),
        "wall_tax_median": float(np.median([r["wall_tax"] for r in clean])) if clean else np.nan,
        "cycle_tax_median": float(np.median([r["cycle_tax"] for r in clean])) if clean else np.nan,
        "extra_mem_bound_median": float(np.nanmedian([r["extra_mem_bound"] for r in clean])) if clean else np.nan}
    return out


def write(path, rows):
    if not rows:
        return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        for r in rows:
            w.writerow({k: (f"{v:.6g}" if isinstance(v, float) else v) for k, v in r.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help="steps.csv of runs without --flush-llc; writes flush.csv")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    steps, waits, colds, runs, procs = [], [], [], [], []
    for d in sorted(args.root.glob("*/n*-r*")):
        if not (d / "idle.npz").exists():
            continue
        run = Run(d)
        runs.append({"trace": run.trace, "node": run.node, "rep": run.rep, "perf_shift_ms": run.perf_shift_ms,
                     "perf_corr": run.perf_corr, "lost": getattr(run, "pages_lost", None),
                     "late_p50_s": float(np.median([s["lateness_s"] for s in run.steps])),
                     "late_max_s": max(s["lateness_s"] for s in run.steps),
                     "rc_mismatch": sum(1 for s in run.steps if s["expected"] is not None and s["returncode"] != s["expected"]),
                     "peak_mb": max(np.nanmax(run.mem["memory_current"]) / 2**20, 0)})
        steps += step_rows(run)
        waits += wait_rows(run)
        colds += cold_rows(run)
        procs += proc_rows(run)
        print(f"{d}: {len(run.steps)} steps, perf shift {run.perf_shift_ms:.0f} ms (r={run.perf_corr:.2f})", file=sys.stderr)
    write(args.out / "steps.csv", steps)
    write(args.out / "waits.csv", waits)
    write(args.out / "cold.csv", colds)
    write(args.out / "runs.csv", runs)
    write(args.out / "procs.csv", procs)
    taxes = tax_rows(steps)
    write(args.out / "tax.csv", taxes)
    (args.out / "summary.json").write_text(json.dumps(summary(steps, waits, colds, taxes), indent=1) + "\n")
    if args.baseline:
        write(args.out / "flush.csv", flush_rows(steps, args.baseline))


if __name__ == "__main__":
    main()
