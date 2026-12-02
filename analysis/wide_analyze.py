"""Burst width, node CPU overflow and memory for one steady two-host run.

usage: python3 -I wide_analyze.py RUN_DIR [HOST_CORES=32]
Per host, per 1 s resource sample:
  busy cores   = delta of host busy core-seconds on the allocated cores (0-31)
  demand cores = busy cores + delta of summed vCPU run-queue wait (s/s) = vCPUs that wanted to run
Per VM:
  1 s CPU series = each command's cpu_s spread evenly over its execution interval
  burst size b  = variance / mean of that series (cores), over the steady window
Per command: mean cores = cpu_s / exec_s.
"""
import json, sys, math, collections, statistics as st
from pathlib import Path

run = Path(sys.argv[1]); cores = int(sys.argv[2]) if len(sys.argv) > 2 else 32
ev = [json.loads(l) for l in open(run/'events.jsonl')]
start = next(e['s'] for e in ev if e['event'] == 'steady_start')
dur = next(e['duration_s'] for e in ev if e['event'] == 'steady_start')
q = lambda xs, p: sorted(xs)[min(len(xs)-1, int(p*len(xs)))] if xs else float('nan')

# --- node CPU and memory
res = [e for e in ev if e['event'] == 'resource' and start <= e['s'] <= start+dur]
print(f'run {run.name}: steady {dur:.0f} s, {len(res)} resource samples')
for h in 'AB':
    busy, demand, used, live = [], [], [], []
    for a, b in zip(res, res[1:]):
        x, y = a['hosts'].get(h), b['hosts'].get(h)
        if not x or not y: continue
        dt = b['s']-a['s']
        bc = (y['busy_s']-x['busy_s'])/dt
        wc = max(0, y['vcpu_wait_ns']-x['vcpu_wait_ns'])/1e9/dt
        busy.append(bc); demand.append(bc+wc); used.append(y['node0_used_mib']/1024); live.append(y['live_vms'])
    if not busy: continue
    vms = [sum(1 for _ in e['hosts'][h]['vms']) for e in res if h in e['hosts']]
    over = sum(d > cores for d in demand)/len(demand)
    print(f'host {h}: live VMs mean {st.mean(live):.1f}; busy cores mean {st.mean(busy):.1f}, max {max(busy):.1f}; '
          f'demand cores mean {st.mean(demand):.1f}, p50 {q(demand,.5):.1f}, p90 {q(demand,.9):.1f}, max {max(demand):.1f}; '
          f'seconds with demand > {cores}: {100*over:.1f}%')
    print(f'        node-0 DRAM used GiB mean {st.mean(used):.1f}, max {max(used):.1f}; '
          f'free at start {res[0]["hosts"][h]["dram_free_mib"]/1024:.1f}')

# --- per-VM DRAM
dram = collections.defaultdict(list)
for e in res:
    for h, x in e['hosts'].items():
        for vm, r in x['vms'].items():
            dram[int(vm.removeprefix('vm-'))].append(r['dram_mib']/1024)

# --- per-VM 1 s CPU from commands
cmds = [e for e in ev if e['event'] == 'command' and e.get('cpu_s') is not None and e.get('exec_s')]
man = json.loads(Path(sys.argv[3]).read_text()) if len(sys.argv) > 3 else None
kind = {i: f"{v['kind']}/vCPU{v['vcpus']}" for i, v in enumerate(man['vms'])} if man else {}
series = collections.defaultdict(lambda: [0.0]*int(dur+1))
for c in cmds:
    t1 = c['finished_s']; t0 = t1-c['exec_s']
    if t1 <= 0 or t0 >= dur: continue
    rate = c['cpu_s']/c['exec_s']; t = max(0.0, t0)
    while t < min(t1, dur):
        nxt = min(math.floor(t)+1, t1, dur); series[c['vm']][int(t)] += rate*(nxt-t); t = nxt
rows = []
for vm, s in series.items():
    m = st.mean(s)
    if m <= 0: continue
    rows.append(dict(vm=vm, kind=kind.get(vm, '?'), mean=m, b=st.pvariance(s)/m, peak=max(s), dram=st.mean(dram.get(vm, [0]))))
print(f'\nper VM (n={len(rows)}): mean cores, burst size b = var/mean (cores), peak 1 s cores, mean DRAM GiB')
for k in sorted({r['kind'] for r in rows}):
    rs = [r for r in rows if r['kind'] == k]
    print(f'  {k:9s} n={len(rs):2d} mean cores {st.mean(r["mean"] for r in rs):.2f}  b median {q([r["b"] for r in rs],.5):.2f} '
          f'p90 {q([r["b"] for r in rs],.9):.2f}  peak median {q([r["peak"] for r in rs],.5):.1f} max {max(r["peak"] for r in rs):.1f}  '
          f'DRAM {st.mean(r["dram"] for r in rs):.2f}')
tot = sum(r['mean'] for r in rows)
print(f'  all: sum of VM mean cores {tot:.1f}; CPU-weighted b {sum(r["mean"]*r["b"] for r in rows)/tot:.2f}')

# --- command width
tot_cpu = sum(c['cpu_s'] for c in cmds)
for lo in (1, 2, 4, 6):
    share = sum(c['cpu_s'] for c in cmds if c['cpu_s']/c['exec_s'] >= lo)/tot_cpu
    print(f'commands with mean >= {lo} cores: {100*share:.0f}% of command CPU')
print(f'commands {len(cmds)}, command CPU {tot_cpu:.0f} core-s')
allc = [e for e in ev if e['event'] == 'command']
known = [e for e in allc if e.get('expected_rc') is not None]
bad = collections.Counter(kind.get(e['vm'], '?') for e in known if e['rc'] != e['expected_rc'])
tot = collections.Counter(kind.get(e['vm'], '?') for e in known)
print('exit code differs from record (commands with a recorded code):', {k: f'{bad[k]}/{tot[k]}' for k in sorted(tot)})
