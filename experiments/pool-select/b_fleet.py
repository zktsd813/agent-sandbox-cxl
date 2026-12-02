"""Replay independently shifted fleet slots and rank waiting candidates."""
from collections import Counter
from dataclasses import dataclass
from itertools import product

import numpy as np

from b_input import AGES, MATERIALS, VIEWS, section

BUDGETS = (0.5, 2, 8)
MODES = ("periodic", "random-time")
COUNTS = (16, 12, 20)  # per host
HORIZON = 3600
WEIGHTS = (0, 15, 60, 180)
IDLE_LIMITS = (0, 5, 10, 30, 60)
METHODS = ("idle", "cold", "wait", "burst", "random", "oracle")
BINS = {
    "idle_s": (0, 5, 10, 30, 60, np.inf),
    "cold_gib": (0, .125, .5, 1, 2, np.inf),
    "busy_share": (0, .05, .15, .35, .60, np.inf),
}


def wait_sample(recordings):
    """Use complete gaps within each training recording's observed lifetime."""
    return np.sort(np.concatenate([
        (r.starts[1:] - r.ends[:-1])[(r.ends[:-1] >= 0) & (r.starts[1:] <= r.meta["duration_s"])]
        for r in recordings
    ]))


def remaining(wait, idle):
    """Estimate mean residual wait and pool the sparsest ages at minimum support."""
    prefix = np.r_[0., np.cumsum(wait)]
    support_edge = np.nextafter(wait[-min(len(wait), 20)], -np.inf)
    age = np.clip(idle, 0, support_edge)
    start = wait.searchsorted(age, side="right")
    return (prefix[-1] - prefix[start]) / (len(wait) - start) - age


@dataclass
class Fleet:
    idle: np.ndarray
    busy: np.ndarray
    offers: np.ndarray
    random_score: np.ndarray
    mix: Counter
    modes: int


def replay_fleet(recordings, seed):
    rng = np.random.default_rng(seed)
    by_material = [[r for r in recordings if r.meta["material"] == m] for m in MATERIALS]
    quota = np.array(COUNTS) * [bool(r) for r in by_material]
    if not quota.sum():
        raise ValueError("no material to replay")
    ideal = 48 * quota / quota.sum()
    quota = ideal.astype(int)
    quota[np.argsort(-(ideal-quota))[:48-quota.sum()]] += 1
    base = np.arange(0, HORIZON, 10)
    event = np.concatenate((base, base+rng.uniform(0, 10, size=len(base))))
    shape = (len(event)*2, 48)
    idle = np.full(shape, -1.)
    busy = np.zeros(shape)
    offers = np.zeros((len(VIEWS), len(AGES), *shape, 3))
    mix = Counter()
    for host in range(2):
        slot = 0
        for count, material, sources in zip(quota, MATERIALS, by_material):
            for _ in range(count):
                # Replay real segments on a slot, then replace at the recorded end.
                r = sources[rng.integers(len(sources))]
                start = -rng.uniform(0, r.meta["duration_s"])
                while start < HORIZON:
                    end = start + r.meta["duration_s"]
                    idx = np.flatnonzero((event >= start) & (event < end))
                    t = event[idx] - start
                    scan = r.times.searchsorted(t, side="right") - 1
                    idle[idx*2+host, slot], busy[idx*2+host, slot], _ = section(r.starts, r.ends, t)
                    o = r.offers[:, :, scan, :].copy()
                    o[..., 1] = np.maximum(0, o[..., 1] - o[..., 0]*(t-r.times[scan]))
                    offers[:, :, idx*2+host, slot] = o
                    start = end
                    r = sources[rng.integers(len(sources))]
                slot += 1
                mix[material] += 1
    return Fleet(idle, busy, offers, rng.random(shape), mix, len(base)*2)


def score(method, cold, idle, busy, expected, random_score, totals=None, weight=0):
    """Give ranks in descending order without using material or repository."""
    if method == "idle":
        return idle
    if method == "cold":
        return cold
    if method == "wait":
        return cold * expected
    if method == "burst":
        return cold * (expected - weight*busy)
    if method == "random":
        return random_score
    freed, pulled = totals
    return np.divide(freed, pulled, out=np.full_like(freed, np.inf), where=pulled > 0)


def selected(order, cold, freed, pulled, budget):
    """Allocate within each host, with uniform page selection in a partial VM."""
    c, f, p = (np.take_along_axis(x, order, axis=1) for x in (cold, freed, pulled))
    cum = np.cumsum(c, axis=1)
    use = np.minimum(c, np.maximum(0, budget - (cum - c)))
    frac = np.divide(use, c, out=np.zeros_like(use), where=c > 0)
    return use, f*frac, p*frac


def totals(use, freed, pulled):
    d, f, p = use.sum(), freed.sum(), pulled.sum()
    return dict(demoted_gib=d, freed_gibs=f, pulled_gib=p,
                freed_per_gib=f/d if d else np.nan, pulled_per_gib=p/d if d else np.nan,
                freed_per_pulled=f/p if p else (np.inf if f else np.nan))


def ranking(fleet, wait, view, age, minimum, weight, method):
    a = list(AGES).index(age)
    c, f, p = np.moveaxis(fleet.offers[VIEWS.index(view), a], -1, 0)
    eligible = (fleet.idle >= minimum) & (c > 0)
    c, f, p = (np.where(eligible, x, 0.) for x in (c, f, p))
    scores = score(method, c, fleet.idle, fleet.busy, wait, fleet.random_score, (f, p), weight)
    order = np.argsort(-np.where(eligible, scores, -np.inf), axis=1, kind="stable")
    return order, c, f, p


def choose(fleet, wait, view):
    """Choose age, wait gate and burst weight on training outcomes only."""
    candidates = []
    for age, minimum, weight in product(AGES, IDLE_LIMITS, WEIGHTS):
        population = ranking(fleet, wait, view, age, minimum, weight, "burst")
        acc = np.array([[m.sum() for m in selected(*population, x)] for x in BUDGETS]).sum(axis=0)
        row = dict(view=view, cold_s=age, min_idle_s=minimum, weight_s=weight) | totals(*acc)
        row["fill_share"] = acc[0] / (len(fleet.idle) * sum(BUDGETS))
        candidates.append(row)

    def objective(r):
        adequate = r["fill_share"] >= .95
        pull = r["pulled_per_gib"]
        frees = r["freed_per_gib"]
        if adequate and pull <= .10:
            return 2, frees, -pull
        if adequate:
            return 1, -pull, frees
        return 0, r["fill_share"], -pull if np.isfinite(pull) else -np.inf

    return max(candidates, key=objective), candidates


def compare(name, fleet, wait, view, config, all_ages=False):
    overall, bins = [], []
    age, minimum, weight = (config[k] for k in ("cold_s", "min_idle_s", "weight_s"))
    ages = AGES if all_ages else (age,)
    for t, method in product(ages, METHODS):
        population = ranking(fleet, wait, view, t, minimum, weight, method)
        order = population[0]
        characteristics = {
            "idle_s": np.take_along_axis(fleet.idle, order, axis=1),
            "cold_gib": np.take_along_axis(population[1], order, axis=1),
            "busy_share": np.take_along_axis(fleet.busy, order, axis=1),
        }
        for budget in BUDGETS:
            allocation = selected(*population, budget)
            for mode_idx, mode in enumerate(MODES):
                event = slice(mode_idx*fleet.modes, (mode_idx+1)*fleet.modes)
                use, freed, pulled = (x[event] for x in allocation)
                key = dict(split=name, mode=mode, view=view, cold_s=t, min_idle_s=minimum,
                           weight_s=weight, target_gib=budget, method=method)
                overall.append(key | dict(host_events=len(use), fill_share=use.sum()/(len(use)*budget),
                                          filled_event_share=(use.sum(axis=1) >= budget-1e-10).mean())
                               | totals(use, freed, pulled))
                if t != age:
                    continue
                for trait, values in characteristics.items():
                    for lo, hi in zip(BINS[trait], BINS[trait][1:]):
                        v = values[event]
                        inside = (v >= lo) & (v < hi)
                        bins.append(key | dict(characteristic=trait, lo=lo, hi=hi)
                                    | totals(use[inside], freed[inside], pulled[inside]))

    for rows, grouping in ((overall, ()), (bins, ("characteristic", "lo", "hi"))):
        keys = ("mode", "cold_s", "target_gib", *grouping)
        anchors = {tuple(r[k] for k in keys): r for r in rows if r["method"] == "oracle"}
        for r in rows:
            anchor = anchors[tuple(r[k] for k in keys)]
            for metric in ("freed_per_gib", "pulled_per_gib", "freed_per_pulled"):
                a, b = r[metric], anchor[metric]
                r[metric+"_oracle_pct"] = (
                    100*a/b if np.isfinite(b) and b > 0 else
                    0. if np.isinf(b) and np.isfinite(a) else np.nan
                )
    return overall, bins
