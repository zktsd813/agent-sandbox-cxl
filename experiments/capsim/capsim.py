#!/usr/bin/env python3
"""Memory-capacity fleet simulator: DRAM only vs per-node CXL expander vs shared CXL pool, with or without moving a
sandbox when a heavy command starts.

Inputs (prep.py): per command the 10 ms CPU demand of the 10-14 Docker DRAM replay (uncapped, up to 30 cores), the
recorded LLM gap before it, the memory at its start (state) and its peak; per trace the guest memory size (reservation,
1.5x Docker peak, at least 2 GiB).

Model
- N nodes, C cores, D GiB DRAM each. CXL: none, X GiB private per node (expander), or N*X GiB shared (pool).
- A fixed population of sandbox slots. A slot runs one trace (commands and recorded gaps); when it ends, a new random
  trace arrives 0.5 s later and must be admitted.
- Admission reserves the guest memory size: dram: node sum <= D; expander: node sum <= D + X; pool: each node uses its
  DRAM first and the excess over D comes from the pool, sum of excess <= N*X. Power-of-2 on CPU load among nodes that
  fit, else the least loaded node that fits, else wait.
- CPU: CFS-like water-filling per node, a command of demand d runs as ceil(d) equal threads.
- Memory placement on a node (expander and pool): new memory of running commands gets DRAM first; sandbox state
  (memory at command start) gets the DRAM left, the rest is in CXL. Tax stretches a command (more CPU time, same
  width): tax = cxl_state_fraction * tau_state + spilled_new_fraction * tau_new, with heavy and light values.
- Moves (optional) when a heavy command (>= 1 CPU-s, oracle) starts and its node lacks width + 1 free cores: go to the
  node with the most free cores (previous step demand) that admits its reservation and has DRAM for its new memory.
  The command pauses for the move: hand-off a fixed latency; copy also sends the state over a NIC.
"""
import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
from numba import njit

DT = 0.010
HERE = Path(__file__).resolve().parent
MODES = {"dram": 0, "expander": 1, "pool": 2}


@njit(cache=True)
def _admit_ok(mode, n, r, R_node, D, X, pool_used, pool_cap):
    if mode == 0:
        return R_node[n] + r <= D + 1e-9
    if mode == 1:
        return R_node[n] + r <= D + X + 1e-9
    old = max(0.0, R_node[n] - D)
    new = max(0.0, R_node[n] + r - D)
    return pool_used - old + new <= pool_cap + 1e-9


@njit(cache=True)
def _pool_delta(n, r, R_node, D):
    """Change of pool use when r is added to node n (r may be negative)."""
    return max(0.0, R_node[n] + r - D) - max(0.0, R_node[n] - D)


@njit(cache=True)
def simulate(tr_first, tr_count, tr_reserve, c_gap, c_off, c_len, c_state, c_new, c_cpu, c_heavy, c_width, demand,
             mode, n_nodes, cores, D, X, n_slots, seed, ramp_steps, end_steps, move_kind, move_lat_steps,
             nic_gib_s, copy_base_gib, tau_hs, tau_ls, tau_hn, tau_ln, margin, max_rec, hwm_model):
    np.random.seed(seed)
    n_tr = tr_first.shape[0]
    pool_cap = n_nodes * X if mode == 2 else 0.0
    node = np.full(n_slots, -1, np.int64)
    trace = np.zeros(n_slots, np.int64)
    cmd = np.zeros(n_slots, np.int64)
    phase = np.zeros(n_slots, np.int64)  # 0 wait admission, 1 gap, 2 run, 3 paused (moving)
    cnt = np.zeros(n_slots, np.int64)
    prog = np.zeros(n_slots)
    start = np.zeros(n_slots, np.int64)
    cur_d = np.zeros(n_slots)
    park = np.zeros(n_slots)  # resident memory between commands counted on the node
    for s in range(n_slots):
        trace[s] = np.random.randint(n_tr)
        cnt[s] = np.random.randint(max(1, ramp_steps // 2))
    R_node = np.zeros(n_nodes)
    P_node = np.zeros(n_nodes)
    W_node = np.zeros(n_nodes)
    load = np.zeros(n_nodes)
    pool_used = 0.0
    f_park = np.zeros(n_nodes)
    f_spill = np.zeros(n_nodes)
    # records
    rec_slow = np.zeros(max_rec)
    rec_cpu = np.zeros(max_rec)
    rec_heavy = np.zeros(max_rec, np.bool_)
    n_rec = 0
    stats = np.zeros(16)  # 10 resident GiB sum (P+W) per node-step  # 0 admitted-slot-steps, 1 waiting-slot-steps, 2 served core-steps, 3 moves, 4 move tries
    # 5 taxed extra cpu (core-steps), 6 spill node-steps, 7 pool used sum, 8 sandboxes started, 9 blocked moves
    counts = np.zeros(n_nodes, np.int64)
    order = np.zeros(n_slots, np.int64)
    first = np.zeros(n_nodes + 1, np.int64)
    u = np.zeros(n_slots)
    th = np.zeros(n_slots)
    served = np.zeros(n_slots)
    reserved_now = np.zeros(n_nodes)
    for step in range(end_steps):
        measure = step >= ramp_steps
        reserved_now[:] = load
        # 1. transitions
        for s in range(n_slots):
            if phase[s] == 0:
                cnt[s] -= 1
                if cnt[s] > 0:
                    continue
                r = tr_reserve[trace[s]]
                a = np.random.randint(n_nodes)
                b = np.random.randint(n_nodes)
                best = -1
                for cand in (a, b):
                    if _admit_ok(mode, cand, r, R_node, D, X, pool_used, pool_cap):
                        if best < 0 or load[cand] < load[best]:
                            best = cand
                if best < 0:
                    for cand in range(n_nodes):
                        if _admit_ok(mode, cand, r, R_node, D, X, pool_used, pool_cap):
                            if best < 0 or load[cand] < load[best]:
                                best = cand
                if best < 0:
                    cnt[s] = 10
                    continue
                if mode == 2:
                    pool_used += _pool_delta(best, r, R_node, D)
                R_node[best] += r
                node[s] = best
                cmd[s] = tr_first[trace[s]]
                park[s] = c_state[cmd[s]]
                P_node[best] += park[s]
                phase[s] = 1
                cnt[s] = c_gap[cmd[s]]
                if measure:
                    stats[8] += 1
            if phase[s] == 1:
                if cnt[s] > 0:
                    cnt[s] -= 1
                    continue
                c = cmd[s]
                n = node[s]
                start[s] = step
                prog[s] = 0.0
                phase[s] = 2
                if move_kind > 0 and c_heavy[c]:
                    w = c_width[c]
                    free_n = cores - reserved_now[n]
                    if free_n < w + margin:
                        stats[4] += 1
                        r = tr_reserve[trace[s]]
                        best = -1
                        bestfree = free_n + 1.0
                        for m in range(n_nodes):
                            if m == n:
                                continue
                            fm = cores - reserved_now[m]
                            if fm < bestfree:
                                continue
                            if mode != 0 and D - W_node[m] < c_new[c]:
                                continue
                            if mode == 2:
                                delta = _pool_delta(n, -r, R_node, D)
                                R_node[n] -= r
                                ok = _admit_ok(mode, m, r, R_node, D, X, pool_used + delta, pool_cap)
                                R_node[n] += r
                            else:
                                ok = _admit_ok(mode, m, r, R_node, D, X, pool_used, pool_cap)
                            if ok:
                                best = m
                                bestfree = fm
                        if best >= 0:
                            if mode == 2:
                                pool_used += _pool_delta(n, -r, R_node, D)
                            R_node[n] -= r
                            if mode == 2:
                                pool_used += _pool_delta(best, r, R_node, D)
                            R_node[best] += r
                            P_node[n] -= park[s]
                            P_node[best] += park[s]
                            reserved_now[best] += w
                            reserved_now[n] -= w
                            node[s] = best
                            n = best
                            pause = move_lat_steps
                            if move_kind == 2:
                                pause += int(math.ceil((park[s] + copy_base_gib) / nic_gib_s / DT))
                            phase[s] = 3
                            cnt[s] = pause
                            if measure:
                                stats[3] += 1
                        elif measure:
                            stats[9] += 1
                W_node[n] += c_new[c]
                continue
            if phase[s] == 3:
                cnt[s] -= 1
                if cnt[s] <= 0:
                    phase[s] = 2
        # 2. per-node memory placement
        for n in range(n_nodes):
            if mode == 0:
                f_park[n] = 0.0
                f_spill[n] = 0.0
                continue
            f_spill[n] = (W_node[n] - D) / W_node[n] if W_node[n] > D else 0.0
            left = max(0.0, D - W_node[n])
            f_park[n] = (P_node[n] - left) / P_node[n] if P_node[n] > left else 0.0
            if measure and f_spill[n] > 0:
                stats[6] += 1
        if measure:
            stats[7] += pool_used
            for n in range(n_nodes):
                stats[10] += P_node[n] + W_node[n]
        # 3. CPU: bucket running slots by node
        counts[:] = 0
        for s in range(n_slots):
            if phase[s] == 2:
                cur_d[s] = demand[c_off[cmd[s]] + int(prog[s])]
                counts[node[s]] += 1
        first[0] = 0
        for n in range(n_nodes):
            first[n + 1] = first[n] + counts[n]
        counts[:] = 0
        for s in range(n_slots):
            if phase[s] == 2:
                n = node[s]
                order[first[n] + counts[n]] = s
                counts[n] += 1
        for n in range(n_nodes):
            total = 0.0
            for i in range(first[n], first[n + 1]):
                total += cur_d[order[i]]
            load[n] = total
            if total <= cores:
                for i in range(first[n], first[n + 1]):
                    served[order[i]] = cur_d[order[i]]
                continue
            k = first[n + 1] - first[n]
            idx = np.empty(k, np.int64)
            tt = 0.0
            for j in range(k):
                s = order[first[n] + j]
                th[s] = max(1.0, math.ceil(cur_d[s] - 1e-9))
                u[s] = cur_d[s] / th[s]
                idx[j] = s
                tt += th[s]
            keys = np.empty(k)
            for j in range(k):
                keys[j] = u[idx[j]]
            srt = idx[np.argsort(keys)]
            cap = float(cores)
            for j in range(k):
                s = srt[j]
                if u[s] * tt <= cap:
                    served[s] = cur_d[s]
                    cap -= cur_d[s]
                    tt -= th[s]
                else:
                    level = cap / tt
                    for jj in range(j, k):
                        s2 = srt[jj]
                        served[s2] = th[s2] * level
                    break
        # 4. progress and completion
        for s in range(n_slots):
            if phase[s] == 0:
                if measure:
                    stats[1] += 1
                continue
            if measure:
                stats[0] += 1
            if phase[s] != 2:
                continue
            c = cmd[s]
            n = node[s]
            if c_heavy[c]:
                tax = f_park[n] * tau_hs + f_spill[n] * tau_hn
            else:
                tax = f_park[n] * tau_ls + f_spill[n] * tau_ln
            if cur_d[s] > 0:
                prog[s] += served[s] / cur_d[s] / (1.0 + tax)
                if measure:
                    stats[2] += served[s]
                    stats[5] += served[s] * tax / (1.0 + tax)
            else:
                prog[s] += 1.0
            if prog[s] >= c_len[c] - 1e-9:
                if start[s] >= ramp_steps and n_rec < max_rec:
                    rec_slow[n_rec] = (step + 1 - start[s]) / c_len[c]
                    rec_cpu[n_rec] = c_cpu[c]
                    rec_heavy[n_rec] = c_heavy[c]
                    n_rec += 1
                W_node[n] -= c_new[c]
                last = tr_first[trace[s]] + tr_count[trace[s]] - 1
                if hwm_model:
                    newpark = max(park[s], c_state[c] + c_new[c])
                elif c < last:
                    newpark = c_state[c + 1]
                else:
                    newpark = park[s]
                P_node[n] += newpark - park[s]
                park[s] = newpark
                if c < last:
                    cmd[s] = c + 1
                    phase[s] = 1
                    cnt[s] = c_gap[c + 1]
                else:
                    P_node[n] -= park[s]
                    park[s] = 0.0
                    r = tr_reserve[trace[s]]
                    if mode == 2:
                        pool_used += _pool_delta(n, -r, R_node, D)
                    R_node[n] -= r
                    node[s] = -1
                    phase[s] = 0
                    cnt[s] = 50
                    trace[s] = np.random.randint(n_tr)
    return rec_slow[:n_rec], rec_cpu[:n_rec], rec_heavy[:n_rec], stats


def load_inputs(path):
    z = np.load(path)
    ct = z["cmd_trace"]
    n_tr = len(z["names"])
    first = np.searchsorted(ct, np.arange(n_tr))
    count = np.bincount(ct, minlength=n_tr)
    offs = z["offs"]
    demand = z["demand"]
    c_len = np.diff(offs)
    c_cpu = np.add.reduceat(demand, offs[:-1]) * DT
    c_cpu[c_len == 0] = 0.0
    return dict(tr_first=first.astype(np.int64), tr_count=count.astype(np.int64),
                tr_reserve=z["reserve_gib"].astype(float),
                c_gap=np.ceil(z["gap_s"] / DT - 1e-9).astype(np.int64), c_off=offs[:-1].astype(np.int64),
                c_len=c_len.astype(np.int64), c_state=z["state_gib"].astype(float),
                c_new=np.maximum(0.0, z["peak_gib"] - z["state_gib"]).astype(float), c_cpu=c_cpu,
                c_heavy=c_cpu >= 1.0, c_width=c_cpu / np.maximum(DT, c_len * DT), demand=demand.astype(float))


def run(cfg, inputs):
    t0 = time.time()
    move = {"none": (0, 0), "handoff": (1, cfg.get("lat_ms", 10)), "copy": (2, cfg.get("lat_ms", 10))}[cfg["move"]]
    n_slots = int(round(cfg["density"] * cfg["cores"] * cfg["nodes"]))
    slow, cpu, heavy, st = simulate(
        **inputs, mode=MODES[cfg["mem"]], n_nodes=cfg["nodes"], cores=cfg["cores"],
        D=cfg["dram_per_core"] * cfg["cores"], X=cfg["cxl_per_core"] * cfg["cores"], n_slots=n_slots,
        seed=cfg["seed"], ramp_steps=int(cfg["ramp_s"] / DT), end_steps=int((cfg["ramp_s"] + cfg["dur_s"]) / DT),
        move_kind=move[0], move_lat_steps=max(1, int(round(move[1] / 1000 / DT))), nic_gib_s=cfg.get("nic_gbps", 100) / 8 * 1e9 / 2**30,
        copy_base_gib=cfg.get("copy_base_gib", 0.1), tau_hs=cfg["tau_hs"], tau_ls=cfg["tau_ls"], tau_hn=cfg["tau_hn"],
        tau_ln=cfg["tau_ln"], margin=1.0, max_rec=4_000_000, hwm_model=cfg.get("resident", "actual") == "hwm")
    steps = cfg["dur_s"] / DT
    nc = cfg["nodes"] * cfg["cores"]
    hs = slow[heavy]
    out = dict(cfg)
    out.update(
        commands=int(len(slow)),
        cpu_weighted=float((slow * cpu).sum() / max(cpu.sum(), 1e-9)),
        heavy_p50=float(np.quantile(hs, 0.5)) if len(hs) else None,
        heavy_p99=float(np.quantile(hs, 0.99)) if len(hs) else None,
        all_p99=float(np.quantile(slow, 0.99)) if len(slow) else None,
        running_per_core=float(st[0] / steps / nc),
        waiting_per_core=float(st[1] / steps / nc),
        util=float(st[2] / steps / nc),
        tax_cpu_frac=float(st[5] / max(st[2], 1e-9)),
        useful_util=float((st[2] - st[5]) / steps / nc),
        moves_per_s=float(st[3] / cfg["dur_s"]),
        blocked_moves_per_s=float(st[9] / cfg["dur_s"]),
        spill_node_frac=float(st[6] / steps / cfg["nodes"]),
        pool_used_frac=float(st[7] / steps / max(1e-9, cfg["nodes"] * cfg["cxl_per_core"] * cfg["cores"])) if cfg["mem"] == "pool" else None,
        sandboxes_per_s=float(st[8] / cfg["dur_s"]),
        resident_gib_per_core=float(st[10] / steps / nc),
        wall_s=time.time() - t0)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", default=str(HERE / ".local/inputs.npz"))
    ap.add_argument("--config", required=True, help="JSON object")
    args = ap.parse_args()
    print(json.dumps(run(json.loads(args.config), load_inputs(args.inputs))))


if __name__ == "__main__":
    main()
