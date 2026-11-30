"""Fit and compare admission, node sizing and next-step predictors."""
import numpy as np

from b_fleet import BINS
from b_input import VIEWS

OVERHEAD_MIB = 56
UNIT_GIB = 1/8
ADMISSION_BINS = {
    "mean_gib": (0, .125, .25, .5, 1, 2, 4, np.inf),
    "peak_gib": (0, .125, .25, .5, 1, 2, 4, np.inf),
    "growth_gib": (0, .125, .5, 1, 2, np.inf),
    "busy_share": BINS["busy_share"],
    "mean_wait_s": BINS["idle_s"],
}
STEP_BINS = {
    "waited_s": BINS["idle_s"],
    "busy_share": BINS["busy_share"],
    "present_gib": ADMISSION_BINS["mean_gib"],
    "growth_gib": (-np.inf, 0, .125, .5, np.inf),
    "last_ws_node0_ratio": (0, .125, .5, 1, np.inf),
}
PREDICTORS = tuple(f"{method}_{n}" for method in ("max", "mean") for n in (1, 3, 8, "all"))


def rounded(gib):
    return max(UNIT_GIB, np.ceil(gib / UNIT_GIB) * UNIT_GIB)


def cost(gib, mib=OVERHEAD_MIB):
    """Charge the measured fixed overhead range and node-1 memmap."""
    return gib / 64 + mib / 1024


def vm_economics(recordings, name):
    for r in recordings:
        for row in r.b1:
            fixed = r.meta["requested_gib"]
            size = rounded(row["peak_gib"])
            prefix_size = rounded(row["peak_prefix_gib"])
            f = row["freed_gib"]
            yield r.meta | row | dict(split=name, fixed_node1_gib=fixed, peak_node1_gib=size,
                                      prefix_node1_gib=prefix_size,
                                      fixed_cost_gib=cost(fixed), peak_cost_gib=cost(size),
                                      fixed_net_gib=f-cost(fixed), peak_net_gib=f-cost(size),
                                      net_fixed_lowcost_gib=f-cost(fixed, 32),
                                      net_fixed_highcost_gib=f-cost(fixed, 80),
                                      peak_node1_save_gib=cost(fixed)-cost(size),
                                      break_even_node1_gib=64*(f-cost(0)),
                                      beyond_prefix_gib=max(0, row["peak_gib"]-prefix_size))


def mean(values):
    return float(np.mean(values)) if len(values) else np.nan


def economics_bins(econ):
    groups, crossings = [], []
    partitions = sorted({(r["split"], r["view"], r["cold_s"]) for r in econ})
    for split, view, age in partitions:
        rows = [r for r in econ if (r["split"], r["view"], r["cold_s"]) == (split, view, age)]
        for sizing in ("fixed", "peak"):
            target = f"{sizing}_net_gib"
            for trait, edges in ({"overall": (-np.inf, np.inf)} | ADMISSION_BINS).items():
                estimates = []
                for lo, hi in zip(edges, edges[1:]):
                    cell = rows if trait == "overall" else [r for r in rows if lo <= r[trait] < hi]
                    x = mean([r[trait] for r in cell]) if trait != "overall" else np.nan
                    y = mean([r[target] for r in cell])
                    key = dict(split=split, view=view, cold_s=age, sizing=sizing, characteristic=trait)
                    groups.append(key | dict(lo=lo, hi=hi, vms=len(cell), mean_feature=x, mean_net_gib=y,
                                             positive_share=mean([r[target] > 0 for r in cell])))
                    if cell:
                        estimates.append((x, y))
                for (a, x), (b, y) in zip(estimates, estimates[1:]):
                    if (x < 0 <= y) or (x >= 0 > y):
                        crossings.append(key | dict(left_mean=a, right_mean=b, left_net_gib=x,
                                                    right_net_gib=y, crossing=a+(b-a)*x/(x-y)))
    return groups, crossings


def admission_filter(row, condition, limit):
    if condition == "all":
        return True
    if condition == "le":
        return row["requested_gib"] <= limit
    if condition == "ge":
        return row["requested_gib"] >= limit
    if condition == "prefix":
        return row["prefix_freed_gib"] > limit * row["fixed_cost_gib"]
    if condition == "peak_prefix":
        return row["peak_prefix_gib"] > limit * row["fixed_cost_gib"]
    return False


def admission_fit(econ, age):
    """Fit one birth gate and one eight-step gate by mean realized net DRAM."""
    eligible = [r for r in econ if r["split"] == "train" and r["view"] == "present" and r["cold_s"] == age]
    suffix = [r for r in eligible if np.isfinite(r["suffix_freed_gib"])]
    sizes = sorted({r["requested_gib"] for r in eligible})

    def training_net(rows, condition, threshold, outcome):
        return mean([r[outcome]-r["fixed_cost_gib"] if admission_filter(r, condition, threshold) else 0.
                     for r in rows])

    birth = [("all", 0), ("none", 0)] + [(m, cap) for m in ("le", "ge") for cap in sizes]
    multiples = (.25, .5, .75, 1., 1.25, 1.5, 2., 3.)
    runtime = [(feature, x) for feature in ("prefix", "peak_prefix") for x in multiples]
    fitted_birth = max(birth, key=lambda a: training_net(eligible, *a, "freed_gib"))
    fitted_runtime = max(runtime, key=lambda a: training_net(suffix, *a, "suffix_freed_gib"))
    grid = [dict(stage=stage, condition=m, threshold=x, train_mean_net_gib=training_net(rows, m, x, key))
            for stage, rows, choices, key in (
                ("birth", eligible, birth, "freed_gib"), ("after8", suffix, runtime, "suffix_freed_gib"))
            for m, x in choices]
    return fitted_birth, fitted_runtime, grid


def admission_eval(econ, age, birth, runtime):
    result = []
    for split in sorted({r["split"] for r in econ}):
        selected = [r for r in econ if r["split"] == split and r["view"] == "present" and r["cold_s"] == age]
        for stage, key, config in (("birth", "freed_gib", birth), ("after8", "suffix_freed_gib", runtime)):
            rows = [r for r in selected if np.isfinite(r[key])]
            for name, (condition, threshold) in (("fitted", config), ("all", ("all", 0)), ("none", ("none", 0))):
                admit = [admission_filter(r, condition, threshold) for r in rows]
                net = [r[key] - r["fixed_cost_gib"] for r in rows]
                result.append(dict(split=split, stage=stage, rule=name, condition=condition, threshold=threshold,
                                   cold_s=age, vms=len(rows), population_vms=len(selected), admitted=sum(admit),
                                   sign_accuracy=mean([a == (n > 0) for a, n in zip(admit, net)]),
                                   mean_net_gib=mean([n if a else 0 for a, n in zip(admit, net)])))
    return result


def step_rows(recordings, name):
    return [r.meta | s | dict(split=name, last_ws_node0_ratio=s["last_ws_gib"]/.5)
            for r in recordings for s in r.steps]


def step_metrics(rows, predictor):
    fit = [r for r in rows if np.isfinite(r[predictor])]
    d = np.array([r[predictor]-r["ws_gib"] for r in fit])
    return dict(target_steps=len(rows), predicted_steps=len(fit), coverage=mean(d >= 0),
                all_target_coverage=float((d >= 0).sum()/len(rows)) if rows else np.nan,
                mean_excess_gib=mean(np.maximum(d, 0)))


def next_step_fit(rows):
    train = [r for r in rows if r["split"] == "train" and np.isfinite(r["max_1"])]

    def objective(p):
        m = step_metrics(train, p)
        c, e = m["coverage"], m["mean_excess_gib"]
        return (1, -e, c) if c >= .90 else (0, c, -e)

    return max(PREDICTORS, key=objective)


def next_step_eval(rows):
    for split in sorted({r["split"] for r in rows}):
        targets = [r for r in rows if r["split"] == split]
        paired = [r for r in targets if np.isfinite(r["max_1"])]
        for p in PREDICTORS:
            key = dict(split=split, predictor=p)
            yield key | dict(characteristic="all-targets", lo=-np.inf, hi=np.inf) | step_metrics(targets, p)
            yield key | dict(characteristic="overall", lo=-np.inf, hi=np.inf) | step_metrics(paired, p)
            long = [r for r in paired if r["step_duration_s"] >= 5]
            yield key | dict(characteristic="step_duration_s", lo=5, hi=np.inf) | step_metrics(long, p)
            for trait, edges in STEP_BINS.items():
                for lo, hi in zip(edges, edges[1:]):
                    cell = [r for r in paired if lo <= r[trait] < hi]
                    yield key | dict(characteristic=trait, lo=lo, hi=hi) | step_metrics(cell, p)
