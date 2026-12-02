"""CXL cost per command: same command (trace, index, text) in a DRAM-only run vs a CXL pool run.

usage: python3 -I tax.py DRAM_RUN DRAM_MANIFEST POOL_RUN POOL_MANIFEST
Ratio = pool cpu_s / DRAM cpu_s. CPU time includes memory stalls but not run-queue wait, so the ratio
mostly isolates the memory tier (CPU contention differs between the runs, wall time would mix it in).
Only commands with >= 1 s CPU in the DRAM run and the same exit code in both runs are paired.
Also reports per-host CXL use in the pool run.
"""
import json, statistics as st, sys, collections
from pathlib import Path

def load(run, man):
    m = json.loads(Path(man).read_text())
    vcpu = {i: (v['kind'], v['vcpus']) for i, v in enumerate(m['vms'])}
    ev = [json.loads(l) for l in open(Path(run)/'events.jsonl')]
    cmds = collections.defaultdict(list)
    for e in ev:
        if e['event'] == 'command' and e.get('cpu_s') is not None:
            cmds[(e.get('source'), e.get('source_index'), e['command'][:200], vcpu[e['vm']])].append(e)
    return ev, cmds

dev, dc = load(sys.argv[1], sys.argv[2])
pev, pc = load(sys.argv[3], sys.argv[4])
pairs = []
for k, ds in dc.items():
    if k not in pc: continue
    d = st.median(e['cpu_s'] for e in ds); p = st.median(e['cpu_s'] for e in pc[k])
    if d >= 1 and all(e['rc'] == ds[0]['rc'] for e in ds + pc[k]):
        pairs.append((k, d, p))
r = [p/d for _, d, p in pairs]
print(f'paired commands (>=1 s CPU in DRAM run, same exit code): {len(pairs)}')
if pairs:
    print(f'  CPU-time ratio pool/DRAM: median {st.median(r):.3f}, CPU-weighted {sum(p for *_, p in pairs)/sum(d for _, d, _ in pairs):.3f}, '
          f'p10 {sorted(r)[len(r)//10]:.3f}, p90 {sorted(r)[9*len(r)//10]:.3f}')
    for kv in sorted({k[3] for k, *_ in pairs}):
        sub = [(d, p) for k, d, p in pairs if k[3] == kv]
        print(f'  {kv[0]}/vCPU{kv[1]}: n={len(sub)} CPU-weighted ratio {sum(p for _, p in sub)/sum(d for d, _ in sub):.3f}')
st0 = next(e['s'] for e in pev if e['event'] == 'steady_start')
res = [e for e in pev if e['event'] == 'resource' and e['s'] >= st0]
for h in 'AB':
    cxl = [e['hosts'][h]['cxl_used_mib']/1024 for e in res]
    vmc = [sum(r.get('cxl_mib', 0) for r in e['hosts'][h]['vms'].values())/1024 for e in res]
    print(f'host {h}: CXL used GiB mean {st.mean(cxl):.1f}, max {max(cxl):.1f}; VM CXL sum mean {st.mean(vmc):.1f}, max {max(vmc):.1f}')
