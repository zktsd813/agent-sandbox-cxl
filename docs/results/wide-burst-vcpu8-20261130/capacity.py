"""How many VMs fit in DRAM alone vs with a CXL pool, from one DRAM-only run's per-VM DRAM series.

usage: python3 -I capacity.py RUN_DIR MANIFEST CXL_DATA_GIB
Per host and 1 s sample, with u_i(t) = VM i's host DRAM (MiB) in the DRAM-only run:
  DRAM-only need(t)   = sum u_i(t)
  pool with cap c_i   : DRAM need(t) = sum min(u_i(t), c_i), CXL need(t) = sum max(0, u_i(t) - c_i)
  c_i = s x base cap of the VM's material (fixed-ratio pool: coding 1536, RL 896, Terminal-Bench 640 MiB)
VMs that fit at scale s = N x min(DRAM budget / peak DRAM need, CXL budget / peak CXL need), summed over hosts.
DRAM budget = host free DRAM before any VM minus the host's own use at the peak; CXL budget = CXL_DATA_GIB / 2 per host. s = inf is DRAM-only.
Linear in VM count (peaks grow sublinearly with more VMs), so the counts are conservative [계산].
"""
import json, math, sys
from pathlib import Path

run, man = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text())
cxl_host = float(sys.argv[3])/2*1024
base_cap = dict(coding=1536, rl=896, terminal=640)
kind = {i: v['kind'] for i, v in enumerate(man['vms'])}
ev = [json.loads(l) for l in open(run/'events.jsonl')]
start = next(e['s'] for e in ev if e['event'] == 'steady_start'); dur = next(e['duration_s'] for e in ev if e['event'] == 'steady_start')
res = [e for e in ev if e['event'] == 'resource' and start <= e['s'] <= start+dur]
adm = {e['host']: e['free_dram_mib'] for e in ev if e['event'] == 'admission'}
hosts = {}
for h in 'AB':
    series = [{int(vm[3:]): r['dram_mib'] for vm, r in e['hosts'][h]['vms'].items()} for e in res]
    vm_sum = [sum(u.values()) for u in series]
    i = max(range(len(res)), key=lambda k: res[k]['hosts'][h]['node0_used_mib'])
    host_part = res[i]['hosts'][h]['node0_used_mib'] - vm_sum[i]          # VMM processes, harness, host page cache
    n = sum(len(u) for u in series)/len(series)                            # VMs live on this host (mean)
    hosts[h] = dict(n=n, free=adm[h] - host_part, series=series)
    print(f'host {h}: free DRAM before VMs {adm[h]/1024:.1f} GiB, host part at peak {host_part/1024:.1f} GiB -> VM budget {(adm[h]-host_part)/1024:.1f} GiB; '
          f'VM DRAM peak {max(vm_sum)/1024:.1f} GiB; live VMs {n:.1f}')

def fit(s):
    total, detail = 0.0, {}
    for h, x in hosts.items():
        cap = {k: (math.inf if s == math.inf else s*c) for k, c in base_cap.items()}
        d = max(sum(min(m, cap[kind[v]]) for v, m in u.items()) for u in x['series'])
        c = max(sum(max(0.0, m - cap[kind[v]]) for v, m in u.items()) for u in x['series'])
        f = x['n']*min(x['free']/d, cxl_host/c if c > 0 else math.inf)
        total += f; detail[h] = (f, d/1024, c/1024)
    return total, detail

print(f'{sum(x["n"] for x in hosts.values()):.0f} VMs live on average; CXL budget {cxl_host/1024:.0f} GiB per host')
print('cap scale s | VMs that fit | per host (fit, DRAM peak GiB, CXL peak GiB)')
rows = []
for s in (0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4, 6, math.inf):
    t, d = fit(s); rows.append((t, s))
    print(f'  {s:>5} | {t:6.0f} | ' + '  '.join(f'{h}: {f:.0f}, {dd:.1f}, {cc:.1f}' for h, (f, dd, cc) in d.items()))
best = max(rows); dram_only = fit(math.inf)[0]
print(f'DRAM-only fit {dram_only:.0f}; best with CXL {best[0]:.0f} at s={best[1]} (+{100*(best[0]/dram_only-1):.0f}%)')
