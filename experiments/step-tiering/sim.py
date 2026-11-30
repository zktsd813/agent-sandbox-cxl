#!/usr/bin/env python3
"""Step tiering vs traditional tiering on measured per-page access traces (step-locality campaign, 11-28).

Each VM has node 0 (DRAM, capacity C pages) and node 1 (CXL). In every policy, as with Linux NUMA balancing in
tiering mode, a page accessed while on CXL is served from CXL for that scan window and promoted after it, and when
node 0 exceeds C the least recently accessed pages are demoted. Policies differ only at step boundaries:

  TRAD      nothing at boundaries (traditional tiering; the guest only demotes under node-0 pressure).
  STEP-ALL  every step end: demote all of node 0.
  ALL-T     when a wait reaches T s: demote all of node 0.
  IDLE-T    when a wait reaches T s: demote node-0 pages not accessed since the previous such op (the first op only
            marks); when a wait reaches T2 s: demote all.

Host DRAM per VM is reported two ways:
  hw    high-water of node-0 use: frames are never returned to the host (Firecracker E2 today).
  used  node-0 pages in use: freed and demoted frames go back to the host right away.

A page absent at the start of a window and accessed in it is a new allocation and goes to node 0.
Windows are the 1 s scan windows of the access record. A page touched on CXL counts as read from CXL for its whole
window (an upper bound). Pages never accessed during the record are not in it, so DRAM held by TRAD is a lower bound.

usage: sim.py [--jobs N] [--out DIR] [--self-test]
"""
import argparse
import csv
import json
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
LOC = HERE.parent / "step-locality"
sys.path.insert(0, str(LOC))

NS = 10**9
GIB_PAGES = 2**18
DATA = Path("/Serverless/agent-sandbox-cxl/step-locality/campaign-1128-062305-o8xc9khw")
MATERIALS = ("chain", "swe4x4", "tb2rec")  # real images only (user rule 11-30)
CAPS = (1.0, 0.5, 0.25)  # node-0 capacity as a fraction of the VM's largest step working set
POLICIES = [("TRAD", None), ("STEP-ALL", None), ("ALL-T", 2), ("ALL-T", 10),
            ("IDLE-T", 0), ("IDLE-T", 2), ("IDLE-T", 10), ("IDLE-T", 30)]
T2 = 30


def active_spans(t):
    spans = []
    for s in t.source.steps:
        act = np.flatnonzero((t.times[1:] >= s.start) & (t.times[:-1] < s.end + t.source.interval_ns))
        spans.append((int(act[0]), int(act[-1])) if len(act) else None)
    return spans


def boundary_ops(t, spans, policy, T):
    """window -> list of ops applied before that window starts."""
    W = len(t.owner)
    ops = {}
    real = [k for k, sp in enumerate(spans) if sp is not None]
    for i, k in enumerate(real):
        sp = spans[k]
        nxt = spans[real[i + 1]][0] if i + 1 < len(real) else W
        end_w = sp[1] + 1
        end_ns = t.source.steps[k].end
        if policy == "STEP-ALL":
            plan = [(0, "all")]
        elif policy == "ALL-T":
            plan = [(T, "all")]
        elif policy == "IDLE-T":
            plan = [(T, "idle")] + ([(T2, "all")] if T2 is not None and T2 > T else [])
        else:
            plan = []
        for thr, kind in plan:
            w = end_w if thr == 0 else max(end_w, int(np.searchsorted(t.times, end_ns + thr * NS)))
            if w < W and (w < nxt or (thr == 0 and w <= nxt)):
                ops.setdefault(w, []).append(kind)
    return ops


def simulate(t, cap, ops, spans, keep_series=False):
    size = t.size.astype(np.int64)
    G, W = len(size), len(t.owner)
    first = np.zeros(W, bool)
    for sp in spans:
        if sp is not None:
            first[sp[0]] = True
    inD = t.present[0].copy()
    before = t.present[0]
    last = np.full(G, -1, np.int64)
    mark = -1
    o = dict(allocated=0, act_acc=0, act_cxl=0, first_acc=0, first_cxl=0, wait_acc=0, wait_cxl=0, promoted=0, demoted_op=0,
             demoted_cap=0, ops_all=0, ops_idle=0, area_used=0.0, area_hw=0.0, area_used_wait=0.0, area_used_act=0.0,
             t_wait=0.0, t_act=0.0)

    def enforce(w, protect):
        used = int(size[inD].sum())
        if used <= cap:
            return used, 0, 0
        need = used - cap
        cand = np.flatnonzero(inD & ~protect)
        order = cand[np.argsort(last[cand], kind="stable")]
        cum = np.cumsum(size[order])
        k = int(np.searchsorted(cum, need)) + 1
        ev = order[:k]
        inD[ev] = False
        out = int(size[ev].sum())
        extra = 0
        if out < need:  # this window alone exceeds the cap: the overflow lives on CXL
            rest = np.flatnonzero(inD)
            cum = np.cumsum(size[rest])
            k = int(np.searchsorted(cum, need - out)) + 1
            ev2 = rest[:k]
            inD[ev2] = False
            extra = int(size[ev2].sum())
            out += extra
        return used - out, out, extra

    none = np.zeros(G, bool)
    used, _, _ = enforce(-1, none)
    hw = used
    series_used = np.zeros(W, np.int64) if keep_series else None
    series_hw = np.zeros(W, np.int64) if keep_series else None
    for w in range(W):
        dt = (t.times[w + 1] - t.times[w]) / NS
        for kind in ops.get(w, ()):
            sel = inD.copy() if kind == "all" else inD & (last < mark)
            o["demoted_op"] += int(size[sel].sum())
            inD &= ~sel
            o["ops_" + kind] += 1
            mark = w
        a = t.access[w]
        idx = np.flatnonzero(a)
        # A page absent at the window start is a new allocation: Linux places it on node 0 directly.
        miss = idx[~inD[idx] & before[idx]]
        acc, cxl = int(size[idx].sum()), int(size[miss].sum())
        o["allocated"] += int(size[idx[~before[idx]]].sum())
        active = t.owner[w] != -1
        if active:
            o["act_acc"] += acc
            o["act_cxl"] += cxl
            if first[w]:
                o["first_acc"] += acc
                o["first_cxl"] += cxl
        else:
            o["wait_acc"] += acc
            o["wait_cxl"] += cxl
        o["promoted"] += cxl
        inD[idx] = True
        last[idx] = w
        before = t.present[w + 1]
        inD &= before
        used, out, extra = enforce(w, a)
        o["demoted_cap"] += out
        if extra:
            if active:
                o["act_cxl"] += extra
            o["promoted"] -= extra
        hw = max(hw, used)
        o["area_used"] += used * dt
        o["area_hw"] += hw * dt
        if active:
            o["area_used_act"] += used * dt
            o["t_act"] += dt
        else:
            o["area_used_wait"] += used * dt
            o["t_wait"] += dt
        if keep_series:
            series_used[w], series_hw[w] = used, hw
    return o, series_used, series_hw


def step_ws(t, spans):
    """Largest set of pages one step touches (union over its active windows)."""
    best = 0
    for sp in spans:
        if sp is None:
            continue
        m = t.access.union(range(sp[0], sp[1] + 1))
        best = max(best, int(t.size[m].sum()))
    return best


_CACHE = {}


def prepared(source):
    """Load and pre-compute once per worker process (tasks of one VM are submitted together)."""
    key = (source.key["workload"], source.key["vm"])
    if key not in _CACHE:
        from loader import load_trace
        _CACHE.clear()
        t, reason = load_trace(source)
        if t is None:
            _CACHE[key] = (None, reason)
        else:
            spans = active_spans(t)
            real = [k for k, sp in enumerate(spans) if sp is not None]
            waits = [(t.source.steps[real[i + 1]].start - t.source.steps[k].end) / NS for i, k in enumerate(real[:-1])]
            peak = max(int(t.size[t.present[i]].sum()) for i in range(0, len(t.times), max(1, len(t.times) // 200)))
            _CACHE[key] = ((t, spans, step_ws(t, spans), waits, peak), "")
    return _CACHE[key]


def worker(source, outdir, frac, policy, T):
    pre, reason = prepared(source)
    if pre is None:
        return source.key, reason, []
    t, spans, ws, waits, peak_present = pre
    seconds = (t.times[-1] - t.times[0]) / NS
    steps = sum(sp is not None for sp in spans)
    cap = max(1, int(ws * frac))
    ops = boundary_ops(t, spans, policy, T)
    keep = frac == 1.0
    o, su, sh = simulate(t, cap, ops, spans, keep_series=keep)
    name = policy if T is None else f"{policy}{T}"
    if keep:
        key = f"{source.key['workload']}__{source.key['vm']}__{name}"
        np.savez_compressed(outdir / f"series-{key}.npz", t=(t.times[1:] - t.times[0]) / NS,
                            active=(t.owner != -1), used=su, hw=sh)
    row = dict(
        workload=source.key["workload"], vm=source.key["vm"], cap_frac=frac, cap_gib=cap / GIB_PAGES,
        policy=name, steps=steps, seconds=seconds, active_s=o["t_act"], wait_s=o["t_wait"],
        mean_wait_s=float(np.mean(waits)) if waits else np.nan,
        step_ws_gib=ws / GIB_PAGES, peak_present_gib=peak_present / GIB_PAGES,
        dram_used_gib=o["area_used"] / seconds / GIB_PAGES,
        dram_hw_gib=o["area_hw"] / seconds / GIB_PAGES,
        dram_used_wait_gib=o["area_used_wait"] / o["t_wait"] / GIB_PAGES if o["t_wait"] else np.nan,
        dram_used_act_gib=o["area_used_act"] / o["t_act"] / GIB_PAGES if o["t_act"] else np.nan,
        step_cxl_share=o["act_cxl"] / o["act_acc"] if o["act_acc"] else np.nan,
        first_cxl_share=o["first_cxl"] / o["first_acc"] if o["first_acc"] else np.nan,
        wait_cxl_share=o["wait_cxl"] / o["wait_acc"] if o["wait_acc"] else np.nan,
        promoted_gib=o["promoted"] / GIB_PAGES, demoted_op_gib=o["demoted_op"] / GIB_PAGES,
        demoted_cap_gib=o["demoted_cap"] / GIB_PAGES, allocated_gib=o["allocated"] / GIB_PAGES,
        promoted_pages_step=o["promoted"] / steps if steps else np.nan,
        ops_all=o["ops_all"], ops_idle=o["ops_idle"])
    return source.key, "", [row]


def self_test():
    from types import SimpleNamespace as NSp

    class M:
        def __init__(self, rows):
            self.rows = np.array(rows, bool)

        def __getitem__(self, i):
            return self.rows[i].copy()

        def union(self, ws):
            return self.rows[list(ws)].any(axis=0)
    # windows: 0 step0 {0,1}; 1 wait; 2 step1 {1,2}; 3 wait; 4 step2 {1,3}; 5 wait. All four pages present from start.
    acc = M([[1, 1, 0, 0], [0, 0, 0, 0], [0, 1, 1, 0], [0, 0, 0, 0], [0, 1, 0, 1], [0, 0, 0, 0]])
    pres = M([[1, 1, 1, 1]] * 7)
    steps = [NSp(start=2 * k * NS + 1, end=2 * k * NS + 1) for k in range(3)]
    t = NSp(owner=np.array([0, -1, 1, -1, 2, -1]), size=np.ones(4, int), times=np.arange(7) * NS, access=acc,
            present=pres, source=NSp(steps=steps, interval_ns=NS // 2))
    spans = active_spans(t)
    assert spans == [(0, 0), (2, 2), (4, 4)], spans
    o, _, _ = simulate(t, 4, boundary_ops(t, spans, "TRAD", None), spans)
    assert (o["act_cxl"], o["promoted"], o["area_used"]) == (0, 0, 24), o
    o, _, _ = simulate(t, 4, boundary_ops(t, spans, "STEP-ALL", None), spans)
    assert (o["act_cxl"], o["demoted_op"], o["area_used"], o["area_hw"]) == (4, 8, 8, 24), o
    o, _, _ = simulate(t, 4, boundary_ops(t, spans, "IDLE-T", 0), spans)
    assert (o["act_cxl"], o["demoted_op"], o["area_used"]) == (1, 3, 19), o
    o, _, _ = simulate(t, 2, boundary_ops(t, spans, "TRAD", None), spans)  # cap 2: LRU keeps the last step's pages
    assert (o["act_cxl"], o["area_used"], o["demoted_cap"]) == (4, 12, 4), o
    print("self-test OK")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--out", type=Path, default=Path("/Serverless/agent-sandbox-cxl/step-tiering-sim/out"))
    ap.add_argument("--only", help="comma-separated materials")
    ap.add_argument("--limit", type=int, help="first N VMs only (smoke)")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        self_test()
        return
    from loader import catalog
    mats = a.only.split(",") if a.only else MATERIALS
    runs = [DATA / m for m in mats if (DATA / m / "done.json").exists()]
    sources, _, _ = catalog(runs)
    sources = sorted(sources, key=lambda s: -s.n_pages)
    if a.limit:
        sources = sources[:a.limit]
    a.out.mkdir(parents=True, exist_ok=True)
    rows = []
    tasks = [(s, frac, p, T) for s in sources for frac in CAPS for p, T in POLICIES]
    with ProcessPoolExecutor(a.jobs) as pool, (a.out / "sim-vm.csv").open("w", newline="") as f:
        futs = [pool.submit(worker, s, a.out, frac, p, T) for s, frac, p, T in tasks]
        w = None
        for i, fut in enumerate(as_completed(futs), 1):
            key, reason, r = fut.result()
            if r:
                if w is None:
                    w = csv.DictWriter(f, list(r[0]))
                    w.writeheader()
                w.writerows(r)
                f.flush()
                rows.extend(r)
            if i % 50 == 0 or reason:
                print(f"{i}/{len(futs)} {key['workload']} {key['vm']} {reason}", flush=True)
    print(f"wrote {a.out / 'sim-vm.csv'} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
