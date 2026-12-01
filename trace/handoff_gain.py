"""Upper-bound gain of cross-node context switch from a measured two-host run [계산].

usage: python3 -I handoff_gain.py RUN_DIR [CORES=32]
Per 1 s sample and host X with peer Y:
  wait_X  = vCPU run-queue wait (core-s per s) on X   (CPU time the VMs wanted but did not get)
  idle_Y  = CORES - busy_Y - wait_Y (cores Y could still give)
  movable = min(wait_X, idle_Y)                        (work that could have run on Y)
Variants: 'ideal' moves every second; 'detect 1 s' cannot help in the first second of each overflow
episode (demand > CORES); 'whole VMs' moves at most 8 cores per moved VM and at most M VMs per second.
Not modeled: backlog that balancing would have prevented (makes the bound low), the hop cost and
the destination DRAM for the VM's node-0 part (make it high).
"""
import json, sys
from pathlib import Path

run = Path(sys.argv[1]); cores = int(sys.argv[2]) if len(sys.argv) > 2 else 32
ev = [json.loads(l) for l in open(run/'events.jsonl')]
st = next(e['s'] for e in ev if e['event'] == 'steady_start'); dur = next(e['duration_s'] for e in ev if e['event'] == 'steady_start')
res = [e for e in ev if e['event'] == 'resource' and st <= e['s'] <= st+dur]
rows = []
for a, b in zip(res, res[1:]):
    dt = b['s']-a['s']; r = {}
    for h in 'AB':
        x, y = a['hosts'][h], b['hosts'][h]
        busy = (y['busy_s']-x['busy_s'])/dt; wait = max(0, y['vcpu_wait_ns']-x['vcpu_wait_ns'])/1e9/dt
        r[h] = dict(busy=busy, wait=wait, over=busy+wait > cores)
    rows.append(r)
cmd_cpu = sum(e['cpu_s'] for e in ev if e['event'] == 'command' and e.get('cpu_s') is not None)
total = {h: sum(r[h]['wait'] for r in rows) for h in 'AB'}
print(f'{run.name}: {len(rows)} s; command CPU {cmd_cpu:.0f} core-s; vCPU wait A {total["A"]:.0f}, B {total["B"]:.0f} core-s '
      f'(wait / command CPU = {(total["A"]+total["B"])/cmd_cpu:.2f})')
for name, delay, cap in (('ideal', 0, None), ('detect 1 s', 1, None), ('detect 1 s, <=2 VMs x 8 cores per s', 1, 16)):
    moved = 0.0; fixed_s = 0; over_s = 0
    for h, p in (('A', 'B'), ('B', 'A')):
        run_len = 0
        for r in rows:
            run_len = run_len+1 if r[h]['over'] else 0
            if not r[h]['over']:
                continue
            over_s += 1
            if run_len <= delay:
                continue
            idle = max(0.0, cores - r[p]['busy'] - r[p]['wait'])
            m = min(r[h]['wait'], idle, cap if cap else 1e9)
            moved += m
            if r[h]['wait'] - m <= 0.5:
                fixed_s += 1
    print(f'  {name:36s}: movable wait {moved:7.0f} core-s = {100*moved/(total["A"]+total["B"]):4.1f}% of all vCPU wait; '
          f'overflow seconds fully absorbed {fixed_s}/{over_s}')
