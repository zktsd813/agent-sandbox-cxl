"""Overflow episodes (demand > cores), lost vCPU time, and peer idle cores at those moments.
usage: python3 -I wide_overflow.py RUN_DIR MANIFEST [CORES=32]"""
import json, sys, collections, statistics as st
from pathlib import Path
run = Path(sys.argv[1]); man = json.loads(Path(sys.argv[2]).read_text()); cores = int(sys.argv[3]) if len(sys.argv) > 3 else 32
ev = [json.loads(l) for l in open(run/'events.jsonl')]
start = next(e['s'] for e in ev if e['event'] == 'steady_start'); dur = next(e['duration_s'] for e in ev if e['event'] == 'steady_start')
res = [e for e in ev if e['event'] == 'resource' and start <= e['s'] <= start+dur]
kind = {i: v['kind'] for i, v in enumerate(man['vms'])}
rows = []
for a, b in zip(res, res[1:]):
    dt = b['s']-a['s']; r = {}
    for h in 'AB':
        x, y = a['hosts'][h], b['hosts'][h]
        busy = (y['busy_s']-x['busy_s'])/dt; wait = max(0, y['vcpu_wait_ns']-x['vcpu_wait_ns'])/1e9/dt
        ex = collections.Counter(kind[int(v.removeprefix('vm-'))] for v, q in y['vms'].items() if q['executing'])
        r[h] = dict(busy=busy, wait=wait, demand=busy+wait, ex=ex)
    rows.append(r)
for h, p in (('A', 'B'), ('B', 'A')):
    over = [r for r in rows if r[h]['demand'] > cores]
    runs, cur = [], 0
    for r in rows:
        if r[h]['demand'] > cores: cur += 1
        elif cur: runs.append(cur); cur = 0
    if cur: runs.append(cur)
    wait_all = sum(r[h]['wait'] for r in rows); wait_over = sum(r[h]['wait'] for r in over)
    print(f'host {h}: {len(over)} overflow seconds in {len(runs)} episodes; episode length s: '
          f'median {st.median(runs) if runs else 0}, max {max(runs) if runs else 0}; '
          f'vCPU wait core-s total {wait_all:.0f}, {100*wait_over/max(wait_all,1e-9):.0f}% of it in overflow seconds')
    if over:
        idle = [cores - r[p]['busy'] for r in over]
        print(f'   peer {p} idle cores at those seconds: median {st.median(idle):.1f}, '
              f'>= 8 idle in {100*sum(i>=8 for i in idle)/len(idle):.0f}%, >= 16 idle in {100*sum(i>=16 for i in idle)/len(idle):.0f}%')
        ex = collections.Counter()
        for r in over: ex.update(r[h]['ex'])
        print(f'   executing VMs per overflow second by material: { {k: round(v/len(over),1) for k, v in ex.items()} }')
both = sum(r['A']['demand'] > cores and r['B']['demand'] > cores for r in rows)
print(f'seconds where both hosts overflow: {both}; sum of both hosts demand > {2*cores}: {sum(r["A"]["demand"]+r["B"]["demand"] > 2*cores for r in rows)}')
