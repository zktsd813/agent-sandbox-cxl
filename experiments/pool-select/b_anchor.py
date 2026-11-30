"""Read the hardware price card and resolve replay identifiers."""
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

from b_fleet import remaining, score
from b_input import AGES, CAMPAIGN, LATEST, MATERIALS, STORE, jsonlines, section
from b_rules import admission_filter, cost

REPLAY = Path(__file__).resolve().parents[2] / "harness/trace-replay"
sys.path.insert(0, str(REPLAY))
from experiment import load_trace

PRICE = STORE / "wt48/64/physical/20261130T071838Z"
LIBRARY = LATEST / "experiments/core-trace/.local/bundle/lib4.npz"
CATALOG = STORE / "wt48/policy-20261128/catalog.json"
NATIVE_ALT = Path.home() / "agent-sandbox-cxl/harness/trace-replay/data/native"
TB_IMAGES = STORE / "step-locality/images"
TB_RUNS = STORE / "tb2/runs"
TB_TRAJECTORIES = LATEST / "experiments/tier-ratio/.local/tb2/traj"


def native_waits():
    """Summarize original tool-to-assistant waits independently of fitting."""
    native = LATEST / "harness/trace-replay/data/native"
    paths = {p.name: p for directory in (NATIVE_ALT, native) for p in directory.glob("*.traj.json")}
    rows = []
    for p in sorted(paths.values()):
        try:
            trace = load_trace(str(p))
        except ValueError as error:
            rows.append(dict(trace=p.name.removesuffix(".traj.json"), reason=str(error)))
            continue
        gaps = np.asarray([b["gap"] for b in trace["batches"][1:]])
        rows.append(dict(trace=trace["name"], waits=len(gaps), sum_wait_s=gaps.sum(),
                         mean_wait_s=gaps.mean() if len(gaps) else np.nan,
                         sum_wait_rl_x4_s=4*gaps.sum(), over_5s=(gaps >= 5).sum(),
                         over_10s=(gaps >= 10).sum(), over_30s=(gaps >= 30).sum(),
                         over_60s=(gaps >= 60).sum()))
    return rows


def library_features(lib):
    for m in MATERIALS:
        for i in np.flatnonzero(lib["wl"] == m):
            bounds = slice(*lib["offsets"][i:i+2])
            cpu, rss = lib["cpu"][bounds], lib["rss"][bounds]
            yield dict(material=m, library_row=i, trace=lib["trace"][i], seconds=len(cpu),
                       mean_core=cpu.mean(), cpu_ge_quarter_s=(cpu >= .25).sum(),
                       mean_gib=rss.mean()/1024, peak_gib=rss.max()/1024)


def time_mean(samples, stop):
    if len(samples) < 2:
        return np.nan, 0.
    a = np.array(samples)
    time = a[:, 0].clip(0, stop)
    dt = np.diff(time)
    span = dt.sum()
    return ((np.dot(a[:-1, 1], dt)/span if span else np.nan), span)


def hardware():
    pairs = defaultdict(dict)
    for condition in ("pool", "dram"):
        event_path, = (PRICE / f"pricecard-{condition}").glob("*/events.jsonl")
        profiles = json.loads(event_path.with_name("results.json").read_text())["profiles"]
        rows = list(jsonlines(event_path))
        allowed = {i: p for i, p in enumerate(profiles) if p["kind"] in ("coding", "rl", "terminal")}
        steady, = (e for e in rows if e["event"] == "steady_start")
        for i, profile in allowed.items():
            pairs[i][condition] = record_anchor(rows, i, profile, steady["s"], steady["duration_s"])
    results = []
    for vm, pair in sorted(pairs.items()):
        if "pool" not in pair or "dram" not in pair:
            continue
        pool, dram = pair["pool"], pair["dram"]
        if (pool["trace"], pool["material"]) != (dram["trace"], dram["material"]):
            raise ValueError(f"hardware profiles differ for VM {vm}")
        x = {f"{k}_{condition}": val for condition, r in pair.items()
             for k, val in r.items() if k not in ("trace", "material")}
        freed = dram["mean_dram_gib"] - pool["mean_dram_gib"]
        incremental = cost(pool["node1_gib"]) - dram["node1_gib"]/64
        results.append(dict(vm=vm, material=pool["material"], trace=pool["trace"],
                            node0_size_savings_gib=freed, priced_cost_gib=incremental,
                            priced_net_gib=freed-incremental,
                            priced_net_lowcost_gib=freed-incremental+24/1024,
                            priced_net_highcost_gib=freed-incremental-24/1024) | x)
    return results


def record_anchor(rows, vm, profile, start, stop):
    dram, cxl, templates, guest = [], [], [], defaultdict(list)
    by_process = defaultdict(list)
    demoted = commands = 0
    for e in rows:
        kind = e["event"]
        if kind == "resource":
            for host, h in e["hosts"].items():
                res = (h.get("vms") or {}).get(f"vm-{vm}")
                if res is not None:
                    dram.append((e["s"]-start, res["dram_mib"]/1024))
                    cxl.append((e["s"]-start, res["cxl_mib"]/1024))
                    if 0 <= e["s"]-start <= stop:
                        by_process[host, res["pid"], res["generation"]].append(res["dram_mib"])
        elif e.get("vm") == vm:
            if kind == "template":
                templates.append(e)
            elif kind == "guest_mem" and 0 <= e["s"]-start <= stop:
                guest[e["generation"]].append(e["data"])
            elif kind == "demote" and 0 <= e["s"]-start <= stop:
                demoted += e.get("migrated", 0)
            elif kind == "command" and 0 <= e["finished_s"] <= stop:
                commands += 1
    d, span = time_mean(dram, stop)
    c, _ = time_mean(cxl, stop)
    nodes = [r["nodes_kib"].get("1", {}).get("MemUsed", 0) for g in guest.values() for r in g]
    template = templates[0] if templates else {}
    return dict(trace=profile["name"], material=profile["kind"],
                node0_gib=profile["n0"]/1024, node1_gib=profile["n1"]/1024,
                mean_dram_gib=d, mean_cxl_gib=c, seconds=span, processes=len(by_process),
                process_dram_drops=sum(b < a for v in by_process.values() for a, b in zip(v, v[1:])),
                template_node0_pages=template.get("node0_pages"), template_node1_pages=template.get("node1_pages"),
                guest_samples=len(nodes), guest_node1_used_mib=np.mean(nodes)/1024 if nodes else np.nan,
                commands=commands, vmm_demote_pages=demoted,
                guest_demote_pages=sum(g[-1]["vmstat"].get("pgdemote_kswapd", 0)
                                       - g[0]["vmstat"].get("pgdemote_kswapd", 0) for g in guest.values()),
                guest_promote_pages=sum(g[-1]["vmstat"].get("pgpromote_success", 0)
                                        - g[0]["vmstat"].get("pgpromote_success", 0) for g in guest.values()))


def exact_records(lib):
    """Map captured VM IDs to the record argument of bundle2fc Inputs.profile."""
    catalog = json.loads(CATALOG.read_text())
    terminal = {}
    index = 0
    for img in sorted(TB_IMAGES.glob("tb2-*/image.json")):
        task = img.parent.name[4:]
        for result in sorted(TB_RUNS.glob(f"*/{task}/result.json")):
            model = result.parent.parent.name
            raw = TB_TRAJECTORIES / model / f"{task}.json"
            if raw.is_file():
                rec = json.loads(result.read_text())
                if rec["completed"] and rec["commands"]:
                    terminal[task, model] = (index, rec["image"][0], img.with_name("rootfs.ext4"))
                    index += 1
    specs = {}
    for material, kind in zip(MATERIALS, ("coding", "rl", "terminal")):
        for p in (CAMPAIGN / material / "plans").glob("*.json"):
            plan = json.loads(p.read_text())
            s = plan["session"]
            name = s["trace"]
            for vm, lib_row in zip(plan["ids"], s["rows"]):
                if lib["trace"][lib_row] != name or lib["wl"][lib_row] != material:
                    continue
                if kind == "terminal":
                    entry = terminal.get((name, s["model"]))
                    if entry is None or entry[1] != s["digest"] or not entry[2].is_file():
                        continue
                    record, _, image = entry
                else:
                    e = catalog.get(name)
                    if not e or not all(Path(e[k]).is_file() for k in ("image", "trace")):
                        continue
                    record = lib_row
                    image = e["image"]
                specs[material, str(vm)] = dict(kind=kind, record=record, lib4_row=lib_row,
                                                 model=s.get("model", ""), trace=name, image=str(image))
    return specs


def spread(rows, limit):
    """Cover the observed feature ranges with a small number of real recordings."""
    if len(rows) <= limit:
        return rows
    keys = ["mean_gib", "peak_gib", "busy_share", "growth_gib", "mean_wait_s"]
    features = np.array([[r[k] for k in keys] for r in rows])
    f = np.log1p(np.nan_to_num(features))
    f = (f - f.min(axis=0)) / np.maximum(np.ptp(f, axis=0), 1e-9)
    picks = list(dict.fromkeys([*f.argmin(axis=0), *f.argmax(axis=0)]))[:limit]
    while len(picks) < min(limit, len(rows)):
        distance = ((f[:, None] - f[picks])**2).sum(axis=2).min(axis=1)
        distance[picks] = -1
        picks.append(distance.argmax())
    return [rows[i] for i in sorted(picks)]


def cohort(recordings, lib, config, wait, birth, runtime, b1_age, train_groups):
    """Rank a reproducible short cohort at 10 s checkpoints from the first command."""
    specs = exact_records(lib)
    available = defaultdict(list)
    coding_traces = set()
    for r in sorted(recordings, key=lambda r: -r.meta["duration_s"]):
        m = r.meta
        key = m["material"], m["vm"]
        if key not in specs:
            continue
        row, = (row for row in r.b1 if row["view"] == "present" and row["cold_s"] == b1_age)
        seen, = (row for row in r.b1 if row["view"] == "seen" and row["cold_s"] == b1_age)
        fixed = cost(m["requested_gib"])
        short_net = row["short_freed_gib"] - fixed
        seen_net = seen["short_freed_gib"] - fixed
        if m["available_240_s"] < 120 and short_net > 0:
            continue
        if key[0] == "chain":
            if m["trace"] in coding_traces:
                continue
            coding_traces.add(m["trace"])
        after8 = m["prefix_s"] <= max(0, m["first_step_s"])+120 and m["completed_steps"] >= 8
        predicted = admission_filter(row | m | dict(fixed_cost_gib=fixed), *(runtime if after8 else birth))
        available[key[0]].append(m | specs[key] | dict(
            split="train" if m["group"] in train_groups else "holdout",
            study_node1_gib=m["requested_gib"], study_cost_gib=fixed,
            rounded_peak_node1_gib=np.ceil(row["peak_gib"]*8)/8,
            mean_gib=row["mean_gib"], peak_gib=row["peak_gib"], growth_gib=row["growth_gib"],
            prefix_peak_gib=row["peak_prefix_gib"] if after8 else np.nan,
            prefix_freed_gib=row["prefix_freed_gib"] if after8 else np.nan,
            admit_at_birth=admission_filter(m, *birth), sign_prediction_120="+" if predicted else "<=0",
            prediction_stage_120="after8" if after8 else "birth",
            short_net_gib=short_net, short_net_sign="+" if short_net > 0 else "<=0",
            short_seen_net_gib=seen_net, short_seen_net_sign="+" if seen_net > 0 else "<=0",
            ranks=[], recording=r))

    # Keep the captured rollout group together and balance the other slots.
    picks = available["swe4x4"].copy()
    for r in picks:
        r["host"] = 1
    short = [r for r in available["tb2rec"] if r["available_240_s"] < 120]
    terminal = [r for r in available["tb2rec"] if r["available_240_s"] >= 120]
    for r in available["chain"] + spread(terminal, 12-len(short)) + short:
        r["host"] = int(sum(x["host"] == 1 for x in picks) < sum(x["host"] == 0 for x in picks))
        picks.append(r)

    for checkpoint in range(10, 241, 10):
        for host in range(2):
            scored = []
            for r in (r for r in picks if r["host"] == host):
                trace = r["recording"]
                t = trace.meta["first_step_s"] + checkpoint
                idle, busy, _ = section(trace.starts, trace.ends, np.array([t]))
                scan = trace.times.searchsorted(t, side="right")-1
                cold = trace.offers[0, list(AGES).index(config["cold_s"]), scan, 0]
                eligible = t < trace.meta["duration_s"] and idle[0] >= config["min_idle_s"] and cold > 0
                value = score("burst", cold, idle[0], busy[0], remaining(wait, idle)[0], 0,
                              weight=config["weight_s"]) if eligible else np.nan
                if checkpoint == 120:
                    r.update(idle_120_s=idle[0] if idle[0] >= 0 else 0, cold_120_gib=cold,
                             busy_120_share=busy[0], score_120_gibs=value, rank_120="")
                if eligible and r["admit_at_birth"]:
                    scored.append((value, r))
            for rank, (_, r) in enumerate(sorted(scored, key=lambda item: -item[0]), 1):
                r["ranks"].append((checkpoint, rank))
                if checkpoint == 120:
                    r["rank_120"] = rank
    for row in picks:
        ranks = row.pop("ranks")
        row.pop("recording")
        row["eligible_checkpoints"] = len(ranks)
        row["mean_eligible_rank"] = np.mean([rank for _, rank in ranks]) if ranks else np.nan
        row["ranks_by_checkpoint"] = " ".join(f"{t}:{rank}" for t, rank in ranks)
        row["host"] = "AB"[row["host"]]
    return sorted(picks, key=lambda r: (r["host"], r["kind"], int(r["vm"])))
