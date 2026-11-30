"""Read access, lifetime and step records without launching replay."""
import json
import os
import random
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import numpy as np

LATEST = Path(os.environ.get("POOL_B_LATEST", Path.home() / "agent-sandbox-cxl-latest"))
STORE = Path(os.environ.get("POOL_B_STORE", "/Serverless/agent-sandbox-cxl"))
CAMPAIGN = STORE / "step-locality/campaign-1128-062305-o8xc9khw"
MATERIALS = ("chain", "swe4x4", "tb2rec")
QUEUE_RUNS = ("1-swe", "3-swe-38", "1-rl", "2-rl-65", "2-rl-80", "2-rl-100")
AGES = np.array([5, 10, 30, 60])
N_HISTORY = 8
BUSY_WINDOW = 30
NS = 10**9
PAGES_GIB = 2**18
VIEWS = ("present", "seen")

sys.dont_write_bytecode = True
sys.path.insert(0, str(LATEST / "experiments/step-locality"))
from loader import (QUEUE, Masks, catalog, hot_sets, jsonlines,
                    known_set, packed_rounds)


def repo(trace):
    return re.sub(r"(?:-\d+(?:_\d+)?|_pr\d+_\d+)$", "", trace)


def read_sources(extra):
    paths = [QUEUE / name for name in QUEUE_RUNS] if extra else [CAMPAIGN / m for m in MATERIALS]
    sources, inventory, _ = catalog(paths)
    groups = defaultdict(dict)
    for path in paths:
        vms = {str(r["vm"]): r for r in jsonlines(path / "memscan/vms.jsonl")}
        lifetimes = defaultdict(list)
        if extra:
            for row in jsonlines(path / "sandboxes.jsonl"):
                lifetimes[str(row["vm"])] = [row["start_ns"], row["end_ns"]]
        else:
            for row in jsonlines(path / "lifetimes.jsonl"):
                if row["live"] is None:
                    lifetimes[str(row["vm"])].append(row["t_ns"])
                else:
                    lifetimes[str(row["vm"])] = [row["live"]["start_ns"]]
        for vid, vm in vms.items():
            groups[path][vid] = vm, lifetimes[vid]
    return [(s, *groups[s.path][s.key["vm"]]) for s in sources], inventory


def split_keys(primary):
    groups = [sorted({v["group"] for v in primary if (v["material"] == "tb2rec") == terminal})
              for terminal in (False, True)]
    rng = random.Random(1)
    training = set()
    for g in groups:
        rng.shuffle(g)
        training.update(g[:len(g) // 2])
    return training


def packed_masks(source):
    """Keep all present histories, including pages without an observed access."""
    n = source.n_pages
    split = np.zeros((n + 7) // 8, np.uint8)
    ever_present = np.zeros_like(split)
    times = []
    for t, p, a in packed_rounds(source, 1):
        if times and (t <= times[-1] or np.any(a & ~p)):
            raise ValueError(f"{source.key}: invalid scan order or access without presence")
        ever_present |= p
        for bits in (p, a) if times else (p,):
            prev = bits >> 1
            prev[1:] |= bits[:-1] << 7
            split |= bits ^ prev
        times.append(t)
    split[0] |= 128
    starts = np.flatnonzero(np.unpackbits(split, count=n))
    weights = np.diff(np.r_[starts, n]).astype(np.int32)
    keep = np.unpackbits(ever_present, count=n)[starts] != 0
    starts, weights = starts[keep], weights[keep]
    byte = starts // 8
    bit = (128 >> (starts % 8)).astype(np.uint8)
    present, access = Masks(len(times), len(starts)), Masks(max(0, len(times) - 1), len(starts))
    for i, (_, p, a) in enumerate(packed_rounds(source, 1)):
        present.bits[i] = np.packbits((p[byte] & bit) != 0)
        if i:
            access.bits[i - 1] = np.packbits((a[byte] & bit) != 0)
    return np.asarray(times, dtype=np.int64), weights, present, access


def section(starts, ends, times, window=BUSY_WINDOW):
    """Return wait age, busy share and previous-command index at arbitrary times."""
    prev = np.searchsorted(starts, times, side="right") - 1
    active = (prev >= 0) & (times < ends[prev])
    idle = np.where((prev >= 0) & ~active, times - ends[prev], -1.0)
    duration = np.r_[0, np.cumsum(ends - starts)]

    def integral(t):
        i = np.searchsorted(starts, t, side="right") - 1
        return duration[i + 1] - np.where(i >= 0, np.maximum(ends[i] - t, 0), 0)

    return idle, (integral(times) - integral(times - window)) / window, prev


def step_features(source, absolute, weights, access, starts, ends, present_gib):
    """Align targets to the campaign's exclusive windows and truncate input at prediction time."""
    steps = source.steps
    owner = np.full(len(absolute) - 1, -1, np.int32)
    for k, s in enumerate(steps):
        hit = (absolute[1:] >= s.start) & (absolute[:-1] < s.end + source.interval_ns)
        owner[hit] = np.where(owner[hit] == -1, k, -2)
    exclusive = [np.flatnonzero(owner == k) for k in range(len(steps))]
    trace = SimpleNamespace(access=access, exclusive=exclusive)
    hot = hot_sets(trace)
    ws = np.array([weights[m].sum() / PAGES_GIB if len(edge) else np.nan
                   for edge, m in zip(exclusive, hot)])
    _, busy, _ = section(starts, ends, np.nextafter(starts, -np.inf))
    out = []
    known = np.full(len(steps), np.nan)
    unresolved = []
    latest = 0
    for k, s in enumerate(steps):
        completed = absolute[1:].searchsorted(s.start, side="right")
        while latest < k and steps[latest].end <= s.start:
            if len(exclusive[latest]):
                if exclusive[latest][-1] < completed:
                    known[latest] = ws[latest]
                else:
                    unresolved.append(latest)
            latest += 1
        values = known[:k].copy()
        still_unresolved = []
        for j in unresolved:
            if exclusive[j][-1] < completed:
                known[j] = values[j] = ws[j]
            else:
                still_unresolved.append(j)
                if exclusive[j][0] < completed:
                    values[j] = weights[known_set(trace, hot, j, completed)].sum() / PAGES_GIB
        unresolved = still_unresolved
        if s.start < absolute[0] or s.end > absolute[-1] or not np.isfinite(ws[k]):
            continue
        scan = absolute.searchsorted(s.start, side="right") - 1
        old_scan = absolute.searchsorted(s.start - BUSY_WINDOW * NS, side="right") - 1
        growth = present_gib[scan] - present_gib[max(0, old_scan)]
        wait = max(0, starts[k] - ends[k - 1]) if k else np.nan
        row = dict(step=s.k, start_s=starts[k], step_duration_s=ends[k]-starts[k],
                   ws_gib=ws[k], waited_s=wait,
                   busy_share=busy[k], present_gib=present_gib[scan], growth_gib=growth,
                   last_ws_gib=values[-1] if len(values) else np.nan)
        for n in (1, 3, 8, "all"):
            h = values if n == "all" else values[-n:]
            h = h[np.isfinite(h)]
            row[f"max_{n}"] = h.max() if len(h) else np.nan
            row[f"mean_{n}"] = h.mean() if len(h) else np.nan
        out.append(row)
    return out


@dataclass
class Recording:
    meta: dict
    times: np.ndarray
    starts: np.ndarray
    ends: np.ndarray
    offers: np.ndarray  # view, age, scan, (GiB, GiB*s at scan, GiB pulled)
    b1: list
    steps: list


def integrate(times, values, start, end):
    duration = np.maximum(0, np.minimum(times[1:], end) - np.maximum(times[:-1], start))
    return np.dot(values[:-1], duration) / (end - start) if end > start else np.nan


def read_recording(item):
    source, vm, life = item
    absolute, weights, present, access = packed_masks(source)
    if not len(source.steps) or len(absolute) < 2 or not len(weights):
        return None
    steps = source.steps
    origin = absolute[0]
    times = (absolute - origin) / NS
    lifetime_end = (life[-1] - origin) / NS if len(life) > 1 else times[-1]
    end = min(times[-1], lifetime_end)
    starts = np.array([(s.start - origin) / NS for s in steps])
    ends = np.array([(s.end - origin) / NS for s in steps])
    if end <= 0:
        return None
    if np.any(starts[1:] < ends[:-1]):
        raise ValueError(f"{source.key}: overlapping command sections")
    idle, _, previous = section(starts, ends, times)
    considered = (starts >= 0) & (ends <= end)
    first_steps = ends[considered]
    cut = first_steps[N_HISTORY - 1] if len(first_steps) >= N_HISTORY else end
    near_end = min(end, max(0, starts[0]) + 240)
    key = source.key
    material = key["material"] or ("swe4x4" if "rl" in key["run"] else "chain")
    meta = dict(run=key["run"], vm=key["vm"], trace=key["trace"], material=material,
                group=key["trace"] if material == "tb2rec" else repo(key["trace"]),
                requested_gib=vm["mem_mib"] / 1024, cadence_s=source.interval_ns / NS,
                duration_s=end, first_step_s=starts[0], life_start_ns=life[0] if life else "",
                life_end_ns=life[-1] if len(life) > 1 else "", prefix_s=cut,
                completed_steps=int(considered.sum()), available_240_s=near_end-max(0, starts[0]))
    present_gib = np.empty((len(VIEWS), len(times)))
    freed = np.zeros((len(VIEWS), len(AGES), len(times)))
    # The forward pass records causal demotions and the eligible scan edges.
    # Store only the most recent access index for each group at each scan.
    index_type = np.uint16 if len(times) <= 65536 else np.uint32
    last = np.zeros((len(times), len(weights)), dtype=index_type)
    last_touch = last[0].copy()
    demoted = np.zeros((len(VIEWS), len(AGES), len(weights)), bool)
    last_wait = np.full(len(AGES), -2)
    suffix_wait = last_wait.copy()
    suffix_demoted = demoted.copy()
    suffix = np.zeros_like(freed)
    amounts = np.zeros(demoted.shape[:2], np.int64)
    suffix_amounts = amounts.copy()
    cutoff = np.maximum(0, times.searchsorted(times[:, None] - AGES, side="right") - 1)
    # Some events land between scans. Keep an offer if that interval can contain
    # a waiting VM, even if the scan itself was taken during its command.
    before_next = np.r_[times[1:], end]
    may_offer = (ends[np.maximum(previous, 0)] < before_next) & (times < end)
    for i in range(len(times)):
        p = present[i]
        if i:
            a = access[i-1]
            last_touch[a] = i
            amounts -= demoted[:, :, a] @ weights[a].astype(np.int64)
            demoted[:, :, a] = False
            if times[i] >= cut:
                suffix_amounts -= suffix_demoted[:, :, a] @ weights[a].astype(np.int64)
                suffix_demoted[:, :, a] = False
        if may_offer[i]:
            last[i] = last_touch
        visible = (p, p & (last_touch > 0))
        for v, m in enumerate(visible):
            present_gib[v, i] = weights[m].sum() / PAGES_GIB
        ready = (idle[i] >= AGES) & (times[i] >= AGES)
        schedules = [(last_wait, demoted, amounts)]
        if times[i] >= cut:
            schedules.append((suffix_wait, suffix_demoted, suffix_amounts))
        for wait_seen, placement, occupied in schedules:
            for j in np.flatnonzero(ready & (wait_seen != previous[i])):
                cold = last_touch <= cutoff[i, j]
                for v, m in enumerate(visible):
                    new = m & cold & ~placement[v, j]
                    placement[v, j] |= new
                    occupied[v, j] += weights[new].sum()
                wait_seen[j] = previous[i]
        freed[:, :, i] = amounts / PAGES_GIB
        suffix[:, :, i] = suffix_amounts / PAGES_GIB

    gaps = starts[1:] - ends[:-1]
    regular = (ends[:-1] >= 0) & (starts[1:] <= end)
    meta["mean_wait_s"] = gaps[regular].mean() if regular.any() else np.nan
    meta["busy_share"] = np.maximum(0, np.minimum(ends, end) - np.maximum(starts, 0)).sum() / end
    dt = (np.minimum(end, times[1:]) - np.minimum(end, times[:-1])).sum()
    meta["covered_s"] = dt
    rows = []
    for v, view in enumerate(VIEWS):
        peak = present_gib[v, times <= end].max()
        base = present_gib[v, 0] if v == 0 else present_gib[v, times <= min(5, end)].max()
        for j, t in enumerate(AGES):
            rows.append(dict(view=view, cold_s=t,
                             mean_gib=integrate(times, present_gib[v], 0, end),
                             peak_gib=peak, growth_gib=peak-base,
                             peak_prefix_gib=present_gib[v, times <= cut].max(),
                             freed_gib=integrate(times, freed[v, j], 0, end),
                             prefix_freed_gib=integrate(times, freed[v, j], 0, cut),
                             suffix_freed_gib=integrate(times, suffix[v, j], cut, end),
                             short_freed_gib=integrate(times, freed[v, j], max(0, starts[0]), near_end)))
    offers = np.zeros((len(VIEWS), len(AGES), len(times), 3))
    future = np.full(len(weights), len(times), np.int32)
    end_times = np.minimum(np.r_[times, end], end)
    for i in range(len(times)-1, -1, -1):
        if may_offer[i] and times[i] >= AGES[0]:
            p = present[i]
            seen = last[i] > 0
            extra = weights * (end_times[future] - times[i])
            returned = weights * (future < len(times))
            for j in np.flatnonzero(times[i] >= AGES):
                m = p & (last[i] <= cutoff[i, j])
                for v in range(len(VIEWS)):
                    candidate = m if v == 0 else m & seen
                    offers[v, j, i] = (weights[candidate].sum(), extra[candidate].sum(),
                                       returned[candidate].sum())
        if i and times[i] <= end:
            future[access[i-1]] = i
    offers /= PAGES_GIB
    return Recording(meta, times, starts, ends, offers, rows,
                     step_features(source, absolute, weights, access, starts, ends, present_gib[0]))
