"""Reproduce the 11-27 material, mix, and generic-node definitions."""
from concurrent.futures import ProcessPoolExecutor
import json

from a_common import CLASSES, LABELS, LIBRARY, MIXES, library, ratio, series, sweep, write
import numpy as np
import bundle
import bundle_traits as traits
import core_v2 as core

Z = library()
SEED = core.DEFAULT["seed"]
SECONDS = 7200


def burst(x):
    return np.var(x, dtype=np.float64) / np.mean(x, dtype=np.float64)


def materials():
    out = []
    for name, label in (LABELS | {k: k for k in ("swe4", "swe1", "swe8")}).items():
        t = traits.member_traits(Z, label)
        ids = np.flatnonzero(Z["wl"] == label)
        means = np.array([series(Z, i, "rss").mean() for i in ids])
        group_b = None
        if name == "rl":
            lib = bundle.part_library(Z, dict(label=label))
            group_b = burst(np.concatenate([c.sum(0) for c, _, _ in lib["units"]]))
        out.append(dict(material=name, label=label, vms=t["sandboxes"], traces=t["traces"],
                        vm_s=t["seconds"], mean_cpu=t["mean_cpu"], b_vm=t["second_cpu"]/t["mean_cpu"]-t["mean_cpu"],
                        b_group_aligned=group_b, mean_gib=t["mean_gib"], peak_median_gib=np.median(t["peaks"]),
                        peak_p90_gib=np.quantile(t["peaks"], .9), peak_max_gib=t["peaks"].max(),
                        cv_mean_rss=means.std()/means.mean(), gib_per_busy_logical=t["mean_gib"]/t["mean_cpu"],
                        gib_per_busy_physical_smt=2*t["mean_gib"]/t["mean_cpu"], idle_time_share=t["idle_time"],
                        idle10_mem_share=t["cold"][10], idle60_mem_share=t["cold"][60],
                        wake2_cpu_share=t["wake_share"], wake2_cpu_core_s=wake_per_event(ids),
                        lifetime_median_s=np.median(t["lives"])))
    write("materials", out)


def wake_per_event(ids):
    cpu, count = 0., 0
    for i in ids:
        c = series(Z, i)
        runs = traits.runs(c < .1)
        start = np.flatnonzero((c[1:] >= .1) & (runs[:-1] >= 10)) + 1
        cpu += c[start].sum()
        nxt = (start + 1)[start + 1 < len(c)]
        cpu += c[nxt][c[nxt] >= .1].sum()
        count += len(start)
    return ratio(cpu, count)


def analyze(item):
    name, weights = item
    shares = {CLASSES[k]: v for k, v in weights.items()}
    mem = {LABELS[k]: traits.member_traits(Z, LABELS[k]) for k in weights}
    sb = traits.sandbox_mix(mem, shares)
    nd, _ = traits.node_traits(Z, shares, SECONDS, SEED)
    result = sweep.score_mix((LIBRARY, shares, SECONDS, SEED))
    rows = sorted((r for r in json.loads(json.dumps(bundle.clean_json(result["rows"])))
                   if r["cores"] == 64), key=lambda r: r["u"])
    by_mix = dict(mix=name, **{f"{k}_vm_share": weights.get(k, 0) for k in CLASSES})
    vm = dict(**by_mix, mean_cpu=sb["mean_cpu"], mean_gib=sb["mean_gib"],
              gib_per_busy_logical=sb["gib_per_busy_core"]/2, gib_per_busy_physical_smt=sb["gib_per_busy_core"],
              b_vm=sb["b_sandbox"], b_stream=result["b_stream"], idle_time_share=sb["idle_time"],
              idle10_mem_share=sb["cold"][10], idle60_mem_share=sb["cold"][60],
              wake2_cpu_share=sb["wake_share"], life_median_s=sb["life_q"][0], life_p90_s=sb["life_q"][1],
              peak_median_gib=sb["peak_q"][0], peak_p90_gib=sb["peak_q"][1], peak_max_gib=sb["peak_max"])
    for k, cls in CLASSES.items():
        for m in ("cpu", "mem"):
            vm[f"{k}_{m}_share"] = sb["members"].get(cls, {}).get(f"{m}_share", 0.)
    node = dict(**by_mix, vms_per_node=nd["sandboxes_per_node"], gib_per_core=nd["gib_per_core"],
                memory_node_headroom=nd["fullest"], memory_pool_headroom=nd["pool"], overflow_cpu_share=nd["overflow"],
                movable_share=nd["movable"], memory_half_s=nd["mem_half_s"], cpu_half_s=nd["cpu_half_s"],
                memory_cpu_corr_10min=nd["corr_10min"])
    for k, cls in CLASSES.items():
        for m in ("cpu", "mem"):
            node[f"{k}_{m}_variance_share"] = nd[f"{m}_from"].get(cls, 0.)
    stages = [dict(mix=name, dram_gib_per_physical_core=d, **sweep.stages(rows, d, .01)) for d in (6, 8)]
    return vm, node, stages


def main():
    materials()
    tasks = dict(MIXES)
    same = {"coding": "100-000-000", "rl": "000-100-000", "tb": "000-000-100", "pool": "050-050-000"}
    for k in same:
        del tasks[k]
    with ProcessPoolExecutor(max_workers=6) as pool:
        result = dict(zip(tasks, pool.map(analyze, tasks.items())))
    for k, ref in same.items():
        vm, node, stages = result[ref]
        result[k] = (dict(vm, mix=k), dict(node, mix=k), [dict(s, mix=k) for s in stages])
    write("mix_vm", (result[k][0] for k in MIXES))
    write("generic_nodes", (result[k][1] for k in MIXES))
    write("generic_stages", (s for k in MIXES for s in result[k][2]))


if __name__ == "__main__":
    main()
