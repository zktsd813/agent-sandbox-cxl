"""DRAM split between waiting and working VMs, from a two-host replay's events.jsonl.

usage: dram_split.py RUN_DIR [RUN_DIR ...]
Per 1 s host 'resource' sample, each live VM is 'working' if a command is executing, else 'waiting'.
Waiting VMs are further split by how long they have waited so far (<2 s, 2-10 s, >=10 s).
Reports (time average over the steady window):
  DRAM held by waiting VMs / working VMs (GiB, and % of all VM DRAM)
  CXL share of working VMs' memory = working CXL / (working DRAM + CXL)
Waiting time comes from command events (end of the previous command to now).
"""
import json, sys, statistics as st
from collections import defaultdict
from pathlib import Path

def load(run):
    run = Path(run)
    if (run / 'events.jsonl').exists():
        p = run / 'events.jsonl'
    else:
        p = next(run.glob('*/events.jsonl'))
    return [json.loads(l) for l in p.read_text().splitlines()], p.parent

def analyze(run, kinds=None):
    ev, d = load(run)
    prof = {}
    rj = d / 'results.json'
    if rj.exists():
        prof = {i: v.get('kind') for i, v in enumerate(json.loads(rj.read_text()).get('profiles') or [])}
    steady = next((e for e in ev if e['event'] == 'steady_start'), None)
    t0 = steady['s'] if steady else 0.0
    cut = next((e['s'] for e in ev if e['event'] == 'session_cutoff'), None)
    # command intervals in event-clock seconds: event 's' is logged at command end
    ends = defaultdict(list)  # vm -> list of (start_s, end_s)
    for e in ev:
        if e['event'] == 'command':
            ends[e['vm']].append((e['s'] - e['exec_s'], e['s']))
    for v in ends: ends[v].sort()
    def waited(vm, t):
        last = None
        for a, b in ends.get(vm, []):
            if b <= t: last = b
            else: break
        return None if last is None else t - last
    acc = defaultdict(list)
    for e in ev:
        if e['event'] != 'resource' or e['s'] < t0 + 10 or (cut and e['s'] > cut):
            continue
        tot = defaultdict(float)
        for h, row in e['hosts'].items():
            for name, r in (row.get('vms') or {}).items():
                vm = int(str(name).removeprefix('vm-'))
                if kinds and prof.get(vm) not in kinds:
                    continue
                dram, cxl = r.get('dram_mib', 0) / 1024, r.get('cxl_mib', 0) / 1024
                if r.get('executing'):
                    k = 'work'
                else:
                    w = waited(vm, e['s'])
                    k = 'wait_lt2' if w is None or w < 2 else ('wait_2_10' if w < 10 else 'wait_ge10')
                tot[k + '_dram'] += dram; tot[k + '_cxl'] += cxl; tot[k + '_n'] += 1
        for k, x in tot.items(): acc[k].append(x)
        acc['samples'].append(1)
    n = len(acc['samples'])
    m = {k: sum(v) / n for k, v in acc.items() if k != 'samples'}
    return d, n, m

args = sys.argv[1:]
kinds = None
if args and args[0].startswith('--kinds='):
    kinds = set(args.pop(0).split('=', 1)[1].split(','))
for run in args:
    d, n, m = analyze(run, kinds)
    print(f'== {d}  ({n} samples)')
    total_dram = sum(v for k, v in m.items() if k.endswith('_dram'))
    for k in ('work', 'wait_lt2', 'wait_2_10', 'wait_ge10'):
        dr, cx, cnt = m.get(k + '_dram', 0), m.get(k + '_cxl', 0), m.get(k + '_n', 0)
        share = 100 * dr / total_dram if total_dram else 0
        cxlsh = 100 * cx / (dr + cx) if dr + cx else 0
        print(f'  {k:10} VMs {cnt:5.1f}  DRAM {dr:6.2f} GiB ({share:4.1f}%)  CXL {cx:6.2f} GiB  CXL share of own mem {cxlsh:4.1f}%')
    print(f'  all VM DRAM {total_dram:.2f} GiB')
