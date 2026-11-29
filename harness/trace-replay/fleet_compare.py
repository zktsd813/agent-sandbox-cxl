"""Compare main-bundle E2E runs against the DRAM-only baseline.

Per run: VMs and commands completed, sandbox command time (sum of command exec time)
per material and per tier, ratio to the same commands in the baseline, hand-offs and
VM stop, host CPU busy, and pool/DRAM usage peaks from resource samples.
Only sandbox command time is compared (no LLM-wait gaps).

usage: fleet_compare.py BASELINE_RUN RUN [RUN ...]
"""
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path


def load(run):
    run = Path(run)
    events = [json.loads(line) for line in (run / 'events.jsonl').read_text().splitlines()]
    results = json.loads((run / 'results.json').read_text()) if (run / 'results.json').exists() else {}
    return events, results


def commands(events, results):
    profiles = results.get('profiles') or []
    out = {}
    for e in events:
        if e['event'] != 'command':
            continue
        p = profiles[e['vm']] if e['vm'] < len(profiles) else {}
        key = (p.get('id') or str(e['vm']), e.get('index'))
        out[key] = dict(exec_s=e['exec_s'], kind=p.get('kind', '?'), tier=e.get('tier') or p.get('tier', '?'),
                        heavy=None)
    return out


def summary(run, base_cmds=None):
    events, results = load(run)
    cmds = commands(events, results)
    failed = [e for e in events if e['event'] == 'vm_failed']
    hand = [e for e in events if e['event'] == 'handoff']
    res = [e for e in events if e['event'] == 'resource']
    row = dict(run=Path(run).name, vms=len(results.get('profiles') or []), commands=len(cmds),
               failed_vms=sorted({e['vm'] for e in failed}), handoffs=len(hand),
               replay_s=round(results.get('replay_wall_s', 0)))
    cpu = results.get('core_seconds', {})
    row['busy_core_s'] = {h: round(v.get('allocated_core_busy_s', 0)) for h, v in cpu.items()}
    if res:
        for key in ('node0_used_mib', 'cxl_used_mib'):
            row['peak_' + key] = {h: round(max(e['hosts'][h][key] for e in res if h in e['hosts']) / 1024, 1)
                                  for h in res[-1]['hosts']}
    if hand:
        env = [h['stop_envelope_ns'] / 1e6 for h in hand if 'stop_envelope_ns' in h]
        row['handoff_envelope_ms_median'] = round(st.median(env), 1) if env else None
    total = defaultdict(float)
    for c in cmds.values():
        total[c['kind']] += c['exec_s']
        total['tier:' + c['tier']] += c['exec_s']
        total['all'] += c['exec_s']
    row['exec_s'] = {k: round(v) for k, v in sorted(total.items())}
    if base_cmds is not None:
        ratio = defaultdict(lambda: [0.0, 0.0])
        for key, c in cmds.items():
            b = base_cmds.get(key)
            if not b:
                continue
            for group in (c['kind'], 'tier:' + c['tier'], 'all'):
                ratio[group][0] += c['exec_s']
                ratio[group][1] += b['exec_s']
        row['ratio_to_baseline'] = {k: round(v[0] / v[1], 3) for k, v in sorted(ratio.items()) if v[1]}
    return row, cmds


def main():
    base_row, base_cmds = summary(sys.argv[1])
    print(json.dumps(base_row))
    for run in sys.argv[2:]:
        row, _ = summary(run, base_cmds)
        print(json.dumps(row))


if __name__ == '__main__':
    main()
