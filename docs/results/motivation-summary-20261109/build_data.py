#!/usr/bin/env python3
"""Collect every number the motivation-summary deck charts into chart-data.json.

Run from the repository root:  python3 docs/results/motivation-summary-20261109/build_data.py

Each block reads the repo's own result files where they exist. Where a result exists only as a
table in a doc, the values are copied here with the doc and section named in `source`.
Nothing here reruns an experiment.
"""
import json
import statistics as st
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "chart-data.json"
R = ROOT / "docs" / "results"


def load(p):
    return json.loads((R / p).read_text())


def pct(x, nd=1):
    return round(100 * x, nd)


data = {}

# 11-05 pool mover: two 15-core nodes, new sandboxes go to the node with fewer containers -------
shuf = {r["condition"]: r for r in load("pool-mover-20261105/pools-shuffled-analysis.json")}
ext = {r["condition"]: r for r in load("pool-mover-20261105/extreme-analysis.json")}


def avg(field, *conds):
    return st.mean(ext[c][field] for c in conds)


# Rows by utilization. K=60 comes from the shuffled two-pool run (free rule), K=90/120 from the
# extreme sweep (gain rule); K=120 static and gain were run twice and are averaged.
k60 = {"static": shuf["static"], "move": shuf["move-0.06s"], "slow": shuf["move-5s"], "shared": shuf["shared"]}
wait = {
    "41%": (k60["static"]["wait_s_per_s"], k60["move"]["wait_s_per_s"], k60["slow"]["wait_s_per_s"], k60["shared"]["wait_s_per_s"]),
    "65%": (ext["k90-static"]["wait_s_per_s"], ext["k90-gain"]["wait_s_per_s"], None, ext["k90-shared"]["wait_s_per_s"]),
    "83%": (avg("wait_s_per_s", "k120-static", "k120-static-r2"), avg("wait_s_per_s", "k120-gain", "k120-gain-r2"),
            ext["k120-gain-5s"]["wait_s_per_s"], ext["k120-shared"]["wait_s_per_s"]),
}
cpu = {  # CPU-weighted command slowdown vs. K=4 alone
    "41%": (k60["static"]["cpu_weighted"], k60["move"]["cpu_weighted"], k60["shared"]["cpu_weighted"]),
    "65%": (ext["k90-static"]["bg_cpu_weighted"], ext["k90-gain"]["bg_cpu_weighted"], ext["k90-shared"]["bg_cpu_weighted"]),
    "83%": (avg("bg_cpu_weighted", "k120-static", "k120-static-r2"), avg("bg_cpu_weighted", "k120-gain", "k120-gain-r2"),
            ext["k120-shared"]["bg_cpu_weighted"]),
}


def recovered(row, i):
    s, _, _, sh = row
    return None if row[i] is None else pct((s - row[i]) / (s - sh))


data["placement_bursts"] = {
    "source": "docs/results/pool-mover-20261105/README.md 4절 (10-14 Docker profile, 264 traces, 100 ms samples)",
    "traces_with_8core_burst": [150, 264],
    # first 8+-core burst: 40% after 25% of lifetime, 17% after 50%
    "labels": ["First 25%", "25–50%", "After 50%"],
    "share_pct": [60, 23, 17],
    "bursts_per_sandbox_p50": 4,
}

data["one_node_full"] = {
    "source": "docs/results/pool-mover-20261105/README.md 2절 (K=60: 71%, idle cores 11) and extreme-analysis.json wait_share_one_hot (static)",
    "labels": ["41%", "65%", "83%", "95%"],
    "wait_share_pct": [71, round(pct(ext["k90-static"]["wait_share_one_hot"], 0)),
                       round(pct(avg("wait_share_one_hot", "k120-static", "k120-static-r2"), 0)),
                       round(pct(ext["k150-static"]["wait_share_one_hot"], 0))],
    "idle_cores_other_node_p50": 11,
}

data["recovered"] = {
    "source": "docs/results/pool-mover-20261105/{pools-shuffled-analysis.json, extreme-analysis.json}: (static − move) / (static − one merged 30-core node), PSI cpu some",
    "labels": ["41%", "65%", "83%"],
    "move_60ms_pct": [recovered(wait[k], 1) for k in ("41%", "65%", "83%")],
    "move_5s_pct": [recovered(wait[k], 2) for k in ("41%", "65%", "83%")],
    "wait_cut_60ms_pct": [pct(1 - wait[k][1] / wait[k][0]) for k in ("41%", "65%", "83%")],
}

# CPU wait at 83% split into all-busy wait (what one merged 30-core node still has) and imbalance
# wait (the rest). Approximation: the all-busy part is taken as equal in every policy.
w83 = wait["83%"]  # (balanced, 60 ms, 5 s, merged)
data["wait_parts_83"] = {
    "source": "extreme-analysis.json wait_s_per_s (PSI cpu some summed over sandboxes = sandboxes waiting on average); K=120 static and gain averaged over 2 runs",
    "labels": ["Balanced", "5 s moves", "60 ms moves", "One merged node"],
    "all_busy": [round(w83[3], 2)] * 4,
    "imbalance": [round(w83[0] - w83[3], 2), round(w83[2] - w83[3], 2), round(w83[1] - w83[3], 2), 0.0],
    "total": [round(w83[0], 2), round(w83[2], 2), round(w83[1], 2), round(w83[3], 2)],
    "cut_60ms_pct": pct(1 - w83[1] / w83[0]), "cut_5s_pct": pct(1 - w83[2] / w83[0]),
}

data["time_full"] = {
    "source": "extreme-analysis.json / pools-shuffled-analysis.json contended_time_per_pool, both_hot (static); K=60 both-full 0.7% from README 2절",
    "labels": ["41%", "65%", "83%", "95%"],
    "per_node_pct": [pct(k60["static"]["contended_time_per_pool"]), pct(ext["k90-static"]["contended_time_per_pool"]),
                     pct(avg("contended_time_per_pool", "k120-static", "k120-static-r2")), pct(ext["k150-static"]["contended_time_per_pool"])],
    "both_pct": [0.7, pct(ext["k90-static"]["both_hot"]), pct(avg("both_hot", "k120-static", "k120-static-r2")), pct(ext["k150-static"]["both_hot"])],
    "targets_full_within_2s": "80–97% (gain moves, README 6절)",
}

data["slowdown"] = {
    "source": "CPU-weighted command slowdown vs. K=4 alone; pools-shuffled-analysis.json (41%), extreme-analysis.json (65%, 83%)",
    "labels": ["41%", "65%", "83%"],
    "balanced": [round(cpu[k][0], 2) for k in ("41%", "65%", "83%")],
    "move_60ms": [round(cpu[k][1], 2) for k in ("41%", "65%", "83%")],
    "merged": [round(cpu[k][2], 2) for k in ("41%", "65%", "83%")],
    "move_cut_pct": [pct(1 - cpu[k][1] / cpu[k][0]) for k in ("41%", "65%", "83%")],
    "merged_cut_pct": [pct(1 - cpu[k][2] / cpu[k][0]) for k in ("41%", "65%", "83%")],
    # 65/83/95%: CPU time per command and clock of busy cores (K=4 alone: 4.02 GHz)
    "cpu_inflation": [round(ext["k90-static"]["bg_cpu_inflation"], 2),
                      round(avg("bg_cpu_inflation", "k120-static", "k120-static-r2"), 2),
                      round(ext["k150-static"]["bg_cpu_inflation"], 2)],
    "busy_ghz": [round(ext["k90-static"]["busy_ghz"], 2), round(avg("busy_ghz", "k120-static", "k120-static-r2"), 2),
                 round(ext["k150-static"]["busy_ghz"], 2)],
}

# Why commands slow down (65/83/95%, where CPU time per command was recorded). Additive split of
# the CPU-weighted slowdown S: alone 1.0 | more CPU time per command (I - 1, mostly the lower
# clock) | waiting for cores that remains in one merged node (M - I) | node imbalance (S - M).
# Approximate: the merged run's own CPU inflation is slightly higher (more workers on 30 cores).
dec = {
    "65%": (ext["k90-static"]["bg_cpu_weighted"], ext["k90-static"]["bg_cpu_inflation"], ext["k90-shared"]["bg_cpu_weighted"]),
    "83%": (avg("bg_cpu_weighted", "k120-static", "k120-static-r2"), avg("bg_cpu_inflation", "k120-static", "k120-static-r2"),
            ext["k120-shared"]["bg_cpu_weighted"]),
    "95%": (ext["k150-static"]["bg_cpu_weighted"], ext["k150-static"]["bg_cpu_inflation"], ext["k150-shared"]["bg_cpu_weighted"]),
}
data["slowdown_parts"] = {
    "source": "extreme-analysis.json bg_cpu_weighted, bg_cpu_inflation (static, shared), busy_ghz; K=4 alone = 4.02 GHz (README 5.2)",
    "labels": list(dec),
    "alone": [1.0] * 3,
    "clock": [round(i - 1, 2) for _, i, _ in dec.values()],
    "load_wait": [round(m - i, 2) for _, i, m in dec.values()],
    "imbalance": [round(s - m, 2) for s, _, m in dec.values()],
    "total": [round(s, 2) for s, _, _ in dec.values()],
    # time the merged 30-core node was full (all cores busy, sandboxes waiting)
    "merged_full_pct": [pct(ext[c]["contended_time_per_pool"], 0) for c in ("k90-shared", "k120-shared", "k150-shared")],
}

# CXL tax (10-14 Docker, 211 comparable pairs) vs. what moves recover for 8+-core sandboxes -----
s = load("numa-immediate-20261014/summary.json")
wide_static, wide_move = shuf["static"]["tool_total_wide"], shuf["move-0.06s"]["tool_total_wide"]
data["cxl_tax"] = {
    "source": "numa-immediate-20261014/summary.json; 8+-core tax: cap-sweep-20261104/README.md 8.5; move gain: pools-shuffled-analysis.json tool_total_wide (41%)",
    "pairs": s["eligible_pairs"],
    "all_p50_pct": pct(s["trace_latency_ratio_cxl_over_dram"]["p50"] - 1),
    "all_p95_pct": pct(s["trace_latency_ratio_cxl_over_dram"]["p95"] - 1),
    "wide_tax_p50_pct": 14, "wide_tax_p90_pct": 35, "narrow_tax_p50_pct": 2,
    "wide_tool_static": round(wide_static, 3), "wide_tool_60ms": round(wide_move, 3),
    "wide_move_gain_pct": pct(1 - wide_move / wide_static),
}

# microVM system resources (11-06, ×0.25, 32 → 192 concurrent VMs, 3 seeds) -------------------
cond = load("microvm-system-20261106/conditions.json")
lo, hi = cond["x0.25-k32"], cond["x0.25-k192"]
m = lambda c, k: st.mean(c[k]) if isinstance(c[k], list) else c[k]
flat = [("Non-HLT exit", "exit us"), ("virtio notify", "ept_misconfig us"), ("EPT violation", "ept_violation us"),
        ("VMM readv", "readv us"), ("VM boot", "boot_p50")]
data["system"] = {
    "source": "docs/results/microvm-system-20261106/conditions.json",
    "labels": [a for a, _ in flat],
    "ratio": [round(m(hi, k) / m(lo, k), 2) for _, k in flat],
    "cmd_p50_ratio": round(hi["cmd_p50"] / lo["cmd_p50"], 2),
}

# What rises with 6x more microVMs, against command time (same conditions.json, 3 seeds averaged)
rise = [("Block I/O latency", "block lat us"), ("VMM wake-up wait", "VMM wake wait us"), ("Host lock wait", "lock host ms/s"),
        ("Journal commit", "jbd2 commit ms"), ("VM exit cost", "exit us")]
data["system_rise"] = {
    "source": "docs/results/microvm-system-20261106/conditions.json (x0.25-k192 ÷ x0.25-k32)",
    "labels": [a for a, _ in rise] + ["Command time"],
    "ratio": [round(m(hi, k) / m(lo, k), 2) for _, k in rise] + [round(hi["cmd_p50"] / lo["cmd_p50"], 2)],
}

# GPU side: GPU workers' own CPU per phase (C4, steps 1-2, 'FSDP worker' column) and vLLM decode
# step time with busy loops pinned on the engine's cores (README 5.3, second run). Branch only.
data["gpu_share"] = {
    "source": "origin/gpu-harvest-a6000-results: gpu-harvest-a6000-20261109/g1/C4-analysis.json (FSDP worker); decode/busyloop-colocation.txt (README 5.3); real sandbox replay README 5.5",
    "phase_labels": ["Rollout", "Log-prob", "Update", "Checkpoint"],
    "worker_cores": [round((2.04 + 2.05) / 2, 2), 2.04, 2.28, round((5.09 + 5.13) / 2, 2)],
    "loop_labels": ["0", "1", "2"],
    "vllm_b320": [1.0, round(21.71 / 17.15, 2), round(25.70 / 17.15, 2)],
    "vllm_b16": [1.0, round(8.66 / 7.33, 2), round(9.08 / 7.33, 2)],
    "real_sandbox_vllm_sync_pct": -4.0,
    "per_gpu_core_share_of_samples": "0.9–1.1 core in 79% of 100 ms samples (C1)",
}

# GPU node (A6000 × 2, C4 = Qwen3-32B LoRA agentic RL). Only on branch gpu-harvest-a6000-results;
# copied from g1/C4-analysis.json, steps 1 and 2 averaged. ------------------------------------------
c4 = {  # (mean, p99) training-side cores per phase, step 1 and step 2
    "Rollout": ((2.37, 5.05), (2.39, 5.03)),
    "Log-prob": ((2.35, 4.37), (2.35, 4.95)),
    "Update": ((2.58, 5.06), (2.59, 5.14)),
    "Checkpoint": ((5.45, 12.36), (5.46, 12.35)),
}
data["gpu"] = {
    "source": "origin/gpu-harvest-a6000-results: docs/results/gpu-harvest-a6000-20261109/g1/C4-analysis.json (phases, steps 1–2), README 0·2·4절",
    "labels": list(c4),
    "mean": [round(st.mean(v[0] for v in c4[k]), 1) for k in c4],
    "p99": [round(st.mean(v[1] for v in c4[k]), 1) for k in c4],
    "node_threads": 32, "free_threads_worst1pct": "26.9–27.6 (checkpoint 19.6)",
    "spin_share_pct": {"gen": 77, "logprob": 96, "update": 91},
}

# Work outside sandboxes (11-09) ----------------------------------------------------------------
data["outside"] = {
    "source": "docs/results/trace-character-20261109/README.md 0절, 2.1~2.3절",
    "reward_cpu_vs_agent": "0.12× (p90 0.59×)", "reward_concurrent": "median 2–3 of 150–190 live (max 17–25)",
    "env_unpack": "~15 CPU-s per compressed GiB; 0.1 CPU-s if the image is present",
    "image_read_share": "2% (p90 4%)",
}

OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1))
print(f"wrote {OUT.relative_to(ROOT)}")
for k, v in data.items():
    print(k, {kk: vv for kk, vv in v.items() if kk != "source"})
