"""Replay two SMT-off hosts, assigning new sessions using current RSS."""
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

from a_commands import CATEGORIES, load, indicators, score_string
from a_common import BUNDLES, LABELS, MIXES, RUNS, ratio, records, series, sweep, write
import numpy as np
import bundle_traits

DRAM_ONLY = 0
DRAM = 116.0
SHARED_POOL = 64
CAPACITY = 32
SPARE = 4
WARM = 600
HOUR = 3600
LOOK = 10
END = WARM + HOUR
SEEDS = (1, 2, 3)
JITTER = sweep.CLASSES["rlgrp"][1]
MATERIALS = tuple(LABELS)
POLICIES = ("last1", "last2", "last5", "heavy-string", "heavy-history", "random", "oracle")
EVENT_SETS = ("all-overflow", "one-host", "one-host-and-fit")
FILL_MODES = ("start-rss", "fits-4200s")


@dataclass
class Slot:
    material: str
    family: int | None
    record: np.ndarray
    age: np.ndarray
    initial_generation: int
    arrivals: list
    cpu: np.ndarray
    rss: np.ndarray
    idle_rss: np.ndarray


def prepare(z, profiles, split, fit):
    global LIB, PROFILE, SPLIT, AVAILABLE, CPU, RSS, COLD, PREFIX, LENGTH, CLASS, START
    LIB, PROFILE, SPLIT = z, profiles, split
    LENGTH = np.zeros(len(z["wl"]), dtype=np.int32)
    AVAILABLE = {}
    width = max(len(series(z, i)) for i in profiles)
    shape = len(profiles), width
    CPU, RSS, COLD = (np.zeros(shape, np.float32) for _ in range(3))
    CLASS = np.zeros((len(CATEGORIES), *shape), np.float32)
    START = np.zeros((2, *shape), np.float32)
    for index, (i, profile) in enumerate(profiles.items()):
        c, m = series(z, i), series(z, i, "rss") / 1024
        n = len(c)
        LENGTH[i] = n
        CPU[index, :n], RSS[index, :n] = c, m
        COLD[index, :n] = np.where(bundle_traits.runs(c < .1) >= 10, m, 0)
        CLASS[:, index, :n] = profile.cpu_by_class
        for a, rule in enumerate(("string", "history")):
            rates, prior, cut = fit[5, rule]
            p = (score_string(profile.commands, rates, prior) if rule == "string"
                 else indicators(profile.commands, 5, prior))
            for cmd, score in zip(profile.commands, p):
                # The next sampling boundary observes a start and whether it is still running.
                elapsed = int(np.floor(cmd.start)) + 1 - cmd.start
                if score >= cut and cmd.end - cmd.start > elapsed and 0 <= cmd.bin_start < n:
                    START[a, index, cmd.bin_start] = max(score, START[a, index, cmd.bin_start])
    PREFIX = np.pad(np.cumsum(CPU, axis=1, dtype=np.float64), ((0, 0), (1, 0)))
    # Convert sparse lib4 row ids to compact indices only once.
    global COMPACT
    COMPACT = {i: k for k, i in enumerate(profiles)}
    for material, label in LABELS.items():
        groups = defaultdict(list)
        for i in np.flatnonzero(z["wl"] == label):
            key = int(z["group"][i]) if material == "rl" else int(i)
            groups[key].append(int(i))
        for mode in ("all", "train", "held-out"):
            pool = [v for v in groups.values() if mode == "all" or split[profiles[v[0]].identity] == mode]
            lengths = np.array([max(LENGTH[i] for i in g) for g in pool], dtype=float)
            AVAILABLE[material, mode] = np.array(pool, dtype=np.int32), lengths / lengths.sum()


def slots_for(material, serial, seed, mode):
    groups, weights = AVAILABLE[material, mode]
    width = groups.shape[1]
    rng = np.random.default_rng(np.random.SeedSequence([seed, MATERIALS.index(material), serial]))
    first = groups[rng.choice(len(groups), p=weights)]
    phase = rng.integers(LENGTH[first].min())
    shifts = JITTER - rng.integers(JITTER + 1, size=width) if width > 1 else np.zeros(1, int)
    groups = np.vstack([first, groups[rng.integers(len(groups), size=(END + JITTER)//LENGTH[groups].min()+2)]])
    if width > 1:
        # Keep the same trace and all eight measured variants. When lengths
        # would push the next starts outside the jitter window, put longer
        # variants in the earlier slots to keep the next cohort within it.
        begins = -shifts
        for group in groups:
            lengths = LENGTH[group]
            if np.ptp(begins + lengths) > JITTER:
                early = np.argsort(begins, kind="stable")
                long = np.argsort(-lengths, kind="stable")
                group[early] = group[long]
            begins = begins + LENGTH[group]
    slots = []
    for member in range(width):
        rows = groups[:, member]
        lengths = LENGTH[rows]
        ends = np.cumsum(lengths)
        start = phase + shifts[member]
        stops = ends - start
        gen = int(np.searchsorted(stops, 0, side="right"))
        events = [(int(stops[k]), k+1) for k in range(gen, np.searchsorted(stops, END))]
        boundaries = [(0, gen), *events, (END, len(rows))]
        levels, age = np.empty(END, np.int16), np.empty(END, np.int16)
        for (a, k), (b, _) in zip(boundaries, boundaries[1:]):
            levels[a:b] = COMPACT[rows[k]]
            age[a:b] = np.arange(a, b) - (stops[k-1] if k else -start)
        slots.append(Slot(material, serial if width > 1 else None, levels, age, gen, events,
                          CPU[levels, age], RSS[levels, age], COLD[levels, age]))
    return slots


def arrivals(shares, seed, mode):
    served = dict.fromkeys(shares, 0)
    serial = 0
    widths = {k: (8 if k == "rl" else 1) for k in shares}
    while True:
        material = min(shares, key=lambda k: (served[k] + widths[k]/2)/shares[k])
        yield slots_for(material, serial, seed, mode)
        served[material] += widths[material]
        serial += 1


def need_pool(mem):
    return float(np.maximum(mem - DRAM, 0).sum())


def add_initial(mem, cohort, pool, placement):
    host = np.empty(len(cohort), dtype=np.int8)
    sizes = np.array([s.rss[0] for s in cohort], dtype=float)
    first = int(np.argmin(mem))
    new = mem.copy()
    if len(cohort) == 1 or placement == "together":
        host.fill(first)
        new[first] += sizes.sum()
    else:
        for j, size in enumerate(sizes):
            eligible = np.flatnonzero(np.bincount(host[:j], minlength=2) < 4)
            h = eligible[np.argmin(new[eligible])]
            host[j] = h
            new[h] += size
    if need_pool(new) > pool:
        return None, mem
    return host, new


def initial_fill(candidates, pool, placement):
    mem = np.zeros(2)
    fleet, start_host = [], []
    for cohort in candidates:
        hosts, new = add_initial(mem, cohort, pool, placement)
        if hosts is None:
            break
        fleet.extend(cohort)
        start_host.extend(hosts.tolist())
        mem = new
    return fleet, np.array(start_host, np.int8), mem


def feasible_fill(candidates, pool, placement):
    """Find the largest admitted prefix that fits for this entire replay."""
    total = np.zeros(END)
    viable = []
    for cohort in candidates:
        total += np.sum([s.rss for s in cohort], axis=0, dtype=np.float64)
        if total.max() > 2*DRAM + pool:
            break
        viable.append(cohort)
    fleet, start, _ = initial_fill(viable, pool, placement)
    prefix = np.cumsum([len(c) for c in viable])
    rss = np.stack([s.rss for s in fleet])
    for n in reversed(prefix[prefix <= len(fleet)]):
        group = fleet[:n]
        mem = totals(rss[:n], assign(group, start[:n], rss[:n], placement))
        if np.maximum(mem - DRAM, 0).sum(axis=0).max() <= pool:
            return group, start[:n], mem[:, 0]
    raise ValueError("No nonempty prefix fits")


def assign(fleet, host, rss, placement):
    host = host.copy()
    locations = np.empty(rss.shape, dtype=np.int8)
    events = defaultdict(list)
    cohorts = defaultdict(lambda: np.zeros(2, np.int8))
    starts = np.zeros(len(fleet), dtype=int)
    for j, s in enumerate(fleet):
        if s.family is not None:
            cohorts[s.family, s.initial_generation][host[j]] += 1
        for t, generation in s.arrivals:
            events[t].append((j, s.family, generation))
    for t, changes in sorted(events.items()):
        js = [row[0] for row in changes]
        new = rss[:, t].copy()
        new[js] = 0
        mem = np.bincount(host, weights=new, minlength=2)
        for j, family, generation in changes:
            locations[j, starts[j]:t] = host[j]
            starts[j] = t
            eligible = np.arange(2)
            if family is not None:
                count = cohorts[family, generation]
                if placement == "together" and count.any():
                    eligible = np.flatnonzero(count)
                elif placement == "spread":
                    eligible = np.flatnonzero(count < 4)
                    # At time zero, members of an earlier cohort can already have finished.
                    if not len(eligible):
                        eligible = np.arange(2)
            h = eligible[np.argmin(mem[eligible])]
            host[j] = h
            if family is not None:
                count[h] += 1
            mem[h] += rss[j, t]
    for j, a in enumerate(starts):
        locations[j, a:] = host[j]
    return locations


def episode_lengths(excess):
    lens, amounts = [], []
    for amounts_by_second in excess:
        edges = np.flatnonzero(np.diff(np.r_[False, amounts_by_second > 0, False]))
        for a, b in zip(edges[::2], edges[1::2]):
            lens.append(b-a)
            amounts.append(amounts_by_second[a:b].sum())
    return list(zip(lens, amounts))


def weighted_median(episodes):
    if not episodes:
        return None
    lens, weight = np.array(sorted(episodes)).T
    return int(lens[np.searchsorted(weight.cumsum(), weight.sum()/2)])


def totals(matrix, hosts):
    return np.array([np.sum(matrix, axis=0, where=hosts == i, dtype=np.float64) for i in range(2)])


def source_cpu(fleet, hosts, demand, excess, rec, age):
    by = np.zeros((len(MATERIALS), len(CATEGORIES)))
    for h, e in enumerate(excess):
        hot = np.flatnonzero(e)
        if not len(hot):
            continue
        frac = e[hot] / demand[h, hot]
        for k, material in enumerate(MATERIALS):
            which = np.array([i for i, s in enumerate(fleet) if s.material == material])[:, None]
            if not len(which):
                continue
            have = hosts[which, hot] == h
            c = CLASS[:, rec[which, hot], age[which, hot]]
            by[k] += ((c * have).sum(axis=1) @ frac)
    return by


def move_scores(hosts, excess, eligible, fits, record, age, life, seed):
    rewards = defaultdict(list)
    rng = np.random.default_rng(seed)
    for h, t in zip(*np.nonzero(excess)):
        candidates = np.flatnonzero(hosts[:, t] == h)
        r, a = record[candidates, t], age[candidates, t]
        end = np.minimum(a+1+LOOK, life[candidates, t])
        future = PREFIX[r, end] - PREFIX[r, a+1]
        recent = [PREFIX[r, a+1] - PREFIX[r, np.maximum(a+1-k, 0)] for k in (1, 2, 5)]
        prior = [int(np.argmax(x)) for x in recent]
        started = START[:, r, a]
        score_picks = [int(np.lexsort((recent[0], x))[-1]) if x.any() else prior[0] for x in started]
        oracle = int(np.argmax(future))
        picks = [*prior, *score_picks, int(rng.integers(len(candidates))), oracle]
        carried = future[picks]
        observation = np.stack([carried, carried < 1, np.full(len(picks), future[oracle]),
                                np.array([1, 1, 1, started[0].any(), started[1].any(), 1, 1])])
        rewards["all-overflow"].append(observation)
        if eligible[h, t]:
            rewards["one-host"].append(observation)
            if fits[t]:
                rewards["one-host-and-fit"].append(observation)
    return rewards


def simulate(fleet, start, initial, pool, placement, seed, do_moves):
    cpu, rss, cold, record, age = (np.stack([getattr(s, k) for s in fleet]) for k in
                                   ("cpu", "rss", "idle_rss", "record", "age"))
    hosts = assign(fleet, start, rss, placement)[:, WARM:]
    demand = totals(cpu[:, WARM:], hosts)
    mem = totals(rss[:, WARM:], hosts)
    idle = totals(cold[:, WARM:], hosts)
    used = np.maximum(mem - DRAM, 0).sum(0)
    excess = np.maximum(demand - CAPACITY, 0)
    fits = used <= pool
    eligible = (excess > 0) & (demand[::-1] <= CAPACITY-SPARE)
    movable_excess = excess * eligible
    rec, age = record[:, WARM:], age[:, WARM:]
    events = (excess, movable_excess, movable_excess * fits)
    source = [source_cpu(fleet, hosts, demand, over, rec, age) for over in events]
    e = [episode_lengths(over) for over in events]
    moves = {}
    if do_moves:
        life = np.array([LENGTH[k] for k in COMPACT])  # compact row order
        moves = move_scores(hosts, excess, eligible, fits, rec, age, life[rec], seed)
    metrics = dict(vms=len(fleet), **{f"{k}_vms": sum(s.material == k for s in fleet) for k in MATERIALS},
                   initial_a_gib=initial[0], initial_b_gib=initial[1],
                   demand_a_util=demand[0].mean()/CAPACITY, demand_b_util=demand[1].mean()/CAPACITY,
                   busy_a_util=np.minimum(demand[0], CAPACITY).mean()/CAPACITY,
                   busy_b_util=np.minimum(demand[1], CAPACITY).mean()/CAPACITY,
                   mean_a_gib=mem[0].mean(), mean_b_gib=mem[1].mean(),
                   idle10_gib=idle.sum()/HOUR, idle10_memory_share=idle.sum()/mem.sum(),
                   memory_over_budget_share=np.mean(~fits),
                   memory_fit_s=fits.sum(), one_host_and_fit_s=(eligible & fits).sum(),
                   mean_memory_over_budget_gib=np.maximum(used-pool, 0).mean(),
                   overflow_wall_s=int((excess > 0).any(0).sum()),
                   one_host_overflow_s=int(eligible.sum()),
                   one_host_and_fit_share=(eligible & fits).sum()/HOUR,
                   one_host_overflow_share=eligible.sum()/HOUR,
                   overflow_core_s_per_h=excess.sum(), one_host_core_s_per_h=movable_excess.sum(),
                   one_host_and_fit_core_s_per_h=(movable_excess * fits).sum(),
                   overflow_episode_median_s=weighted_median(e[0]),
                   one_host_episode_median_s=weighted_median(e[1]),
                   one_host_and_fit_episode_median_s=weighted_median(e[2]))
    return metrics, source, e, moves


def all_conditions(item):
    name, shares = item
    rows, sources, episodes = [], defaultdict(list), defaultdict(list)
    moves, move_fills = defaultdict(list), []
    placements = ("together", "spread") if "rl" in shares else ("independent",)
    modes = ("all", "train", "held-out") if name in BUNDLES else ("all",)
    for mode in modes:
        for seed in SEEDS:
            pool_sizes = (DRAM_ONLY, SHARED_POOL) if mode == "all" else (SHARED_POOL,)
            candidate_stream = arrivals(shares, seed, mode)
            candidates = []

            def resume():
                yield from candidates
                while True:
                    candidate = next(candidate_stream)
                    candidates.append(candidate)
                    yield candidate

            for pool in pool_sizes[::-1]:
                for placement in placements:
                    for fill in FILL_MODES:
                        fill_fleet = initial_fill if fill == "start-rss" else feasible_fill
                        selected = fill_fleet(resume(), pool, placement)
                        score = name in BUNDLES and pool == SHARED_POOL
                        data, src, e, rewards = simulate(*selected, pool, placement, seed, score)
                        key = pool, placement, fill
                        condition = dict(mix=name, pool_gib=pool, placement=placement, fill=fill, seed=seed)
                        if mode == "all":
                            rows.append(dict(**condition, **data))
                            for tag, s, es in zip(EVENT_SETS, src, e):
                                sources[*key, tag].append(s)
                                episodes[*key, tag].extend(es)
                        if score:
                            move_fills.append(dict(**condition, split=mode, **data))
                            for tag in EVENT_SETS:
                                moves[*key, mode, tag].extend(rewards.get(tag, []))
    summary, class_rows, move_rows = [], [], []
    for key in sorted({(r["pool_gib"], r["placement"], r["fill"]) for r in rows}):
        pool, placement, fill = key
        found = [r for r in rows if (r["pool_gib"], r["placement"], r["fill"]) == key]
        means = {k: np.mean([r[k] for r in found]) for k in data
                 if not k.endswith("_episode_median_s")}
        condition = dict(mix=name, pool_gib=pool, placement=placement, fill=fill)
        summary.append(dict(**condition, **means,
                            one_host_given_memory_fit=ratio(means["one_host_and_fit_s"], means["memory_fit_s"]),
                            overflow_episode_median_s=weighted_median(episodes[*key, "all-overflow"]),
                            one_host_episode_median_s=weighted_median(episodes[*key, "one-host"]),
                            one_host_and_fit_episode_median_s=weighted_median(
                                episodes[*key, "one-host-and-fit"])))
        for tag in EVENT_SETS:
            block = np.mean(sources[*key, tag], axis=0)
            for m, material in enumerate(MATERIALS):
                if material in shares:
                    for c, label in enumerate(CATEGORIES):
                        class_rows.append(dict(**condition, seconds_set=tag,
                                               material=material, command_class=label, core_s_per_h=block[m, c],
                                               share=ratio(block[m, c], block.sum())))
    for (pool, placement, fill, mode, tag), picks in moves.items():
        values = np.stack(picks) if picks else np.empty((0, 4, len(POLICIES)))
        carried, wasted, oracle, coverage = values.transpose(1, 2, 0)
        for j, rule in enumerate(POLICIES):
            good = oracle[j] > 0
            move_rows.append(dict(mix=name, pool_gib=pool, placement=placement, fill=fill, split=mode, seconds_set=tag,
                                  rule=rule, picks=len(picks), oracle_positive=good.sum(),
                                  mean_ratio=ratio((carried[j, good]/oracle[j, good]).sum(), good.sum()),
                                  ratio_of_sums=ratio(carried[j].sum(), oracle[j].sum()),
                                  carried_core_s_per_pick=ratio(carried[j].sum(), len(picks)),
                                  wasted_share=ratio(wasted[j].sum(), len(picks)),
                                  heavy_start_coverage=ratio(coverage[j].sum(), len(picks))
                                  if rule.startswith("heavy-") else None))
    return summary, rows, class_rows, move_rows, move_fills


def overlap(cpus, tests=None):
    occupied = np.zeros_like(cpus, dtype=bool) if tests is None else tests
    rows = []
    for cutoff in (2, 4):
        for condition in ("all", "test runner"):
            burst = cpus >= cutoff
            if condition != "all":
                burst &= occupied
            count = burst.sum(0)
            rows.append((cutoff, condition, len(count), (count >= 1).sum(), (count >= 2).sum()))
    return rows


def sibling_stats(direct, boxes):
    out = defaultdict(lambda: np.zeros(3, dtype=np.int64))
    start_spreads = defaultdict(list)
    groups, _ = AVAILABLE["rl", "all"]
    jittered = []
    for seed in SEEDS:
        rng = np.random.default_rng(seed)
        for g in groups:
            shifts = rng.integers(JITTER+1, size=len(g))
            shifts -= shifts.min()
            start_spreads["swe4x4-jitter"].append(shifts.max())
            length = max(LENGTH[i]+s for i, s in zip(g, shifts))
            c, test = np.zeros((len(g), length)), np.zeros((len(g), length), dtype=bool)
            for j, (i, s) in enumerate(zip(g, shifts)):
                k, n = COMPACT[i], LENGTH[i]
                c[j, s:s+n] = CPU[k, :n]
                k_test = CATEGORIES.index("test runner")
                test[j, s:s+n] = PROFILE[i].cpu_by_class.argmax(axis=0) == k_test
            jittered.append(c.sum(axis=0))
            for cutoff, cls, n, one, two in overlap(c, test):
                out["swe4x4-jitter", cutoff, cls] += [n, one, two]
    for group in records(RUNS / "code-v4-rl/steps.jsonl"):
        if group["kind"] != "group":
            continue
        members = [k for k, b in boxes.items() if b["group"] == group["group"] and k in direct]
        if len(members) < 2:
            continue
        start = min(boxes[k]["start_ns"] for k in members)
        shifts = [round((boxes[k]["start_ns"]-start)/1e9) for k in members]
        start_spreads["code-v4-rl-measured"].append(max(shifts))
        n = max(len(direct[k][1])+s for k, s in zip(members, shifts))
        c, test = np.zeros((len(members), n)), np.zeros((len(members), n), dtype=bool)
        for j, (k, s) in enumerate(zip(members, shifts)):
            values, prof = direct[k][1], direct[k][-1]
            c[j, s:s+len(values)] = values
            test[j, s:s+len(values)] = prof.cpu_by_class.argmax(axis=0) == CATEGORIES.index("test runner")
        for cutoff, cls, n, one, two in overlap(c, test):
            out["code-v4-rl-measured", cutoff, cls] += [n, one, two]
    summed = np.concatenate(jittered)
    write("sibling_burst", [dict(source="swe4x4-jitter", groups=len(jittered), group_seconds=len(summed),
                                b_group=np.var(summed)/np.mean(summed))])
    write("sibling_overlap", (dict(source=s, threshold_logical=d, command_class=k, cohort_seconds=n,
                                   cohorts=len(start_spreads[s]), median_start_spread_s=np.median(start_spreads[s]),
                                   at_least_one_s=one, at_least_two_s=two, coincidence_share=ratio(two, n),
                                   coincidence_given_any=ratio(two, one)) for (s, d, k), (n, one, two) in out.items()))


def main():
    z, profiles, split, fit, direct, boxes = load()
    prepare(z, profiles, split, fit)
    sibling_stats(direct, boxes)
    from a_replay_set import short_replay
    short_replay(z)
    duplicate = {"100-000-000": "coding", "000-100-000": "rl", "000-000-100": "tb", "050-050-000": "pool"}
    tasks = {k: v for k, v in MIXES.items() if k not in duplicate}
    with ProcessPoolExecutor(max_workers=6) as pool:
        calculated = dict(zip(tasks, pool.map(all_conditions, tasks.items())))
    for alias, name in duplicate.items():
        calculated[alias] = tuple([dict(row, mix=alias) for row in rows] if i < 3 else []
                                  for i, rows in enumerate(calculated[name]))
    for j, table in enumerate(("hardware", "hardware_seeds", "hardware_overflow_sources", "move", "move_fills")):
        write(table, (r for k in MIXES for r in calculated[k][j]))


if __name__ == "__main__":
    main()
