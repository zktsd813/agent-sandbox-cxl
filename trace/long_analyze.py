"""Results of one or more long finite-workload runs (queue mode), side by side.

usage: python3 -I long_analyze.py LABEL=RUN_DIR [LABEL=RUN_DIR ...] [--manifest M]
Definitions (all times in seconds from the steady start):
  finish time       = end of the last session that finished; 'done' = sessions finished / released
  queue wait        = session start - release time (waiting for memory)
  session time      = session end - release time
  command ratio     = run's command exec time / first run's exec time, same session and command index
                      (coding sessions only, their ids are unique; mix traces split human / auto)
  vCPU wait         = run-queue wait of vCPU threads (core-s); 'over 32' = seconds a host's demand exceeded 32 cores
"""
import json, statistics as st, sys, collections
from pathlib import Path

def q(xs, p):
    xs = sorted(xs); return xs[min(len(xs)-1, int(p*len(xs)))] if xs else float('nan')

def load(run):
    ev = [json.loads(l) for l in open(Path(run)/'events.jsonl')]
    t0 = next(e['s'] for e in ev if e['event'] == 'steady_start')
    sess = {}
    for e in ev:
        if e['event'] == 'session_start' and 'release_s' in e:
            for vm, rid in zip(e['slots'], e['records']):
                sess[rid] = dict(release=e['release_s'], start=e['start_s'], wait=e.get('queue_wait_s', 0))
        if e['event'] == 'session_end' and 'end_s' in e:
            pass
    ends = {}
    starts = [e for e in ev if e['event'] == 'session_start' and 'release_s' in e]
    endev = [e for e in ev if e['event'] == 'session_end' and 'end_s' in e]
    key = lambda e: (tuple(e['slots']), e['generation'])
    by = {key(e): e for e in starts}
    for e in endev:
        s = by.get(key(e))
        if s:
            for rid in s['records']:
                sess[rid]['end'] = e['end_s']
    cmds = {}
    for e in ev:
        if e['event'] == 'command' and str(e.get('session_id', '')).startswith(('long-coding', 'mix-human', 'mix-auto')):
            cmds[(e['session_id'], e['index'])] = e
    res = [e for e in ev if e['event'] == 'resource' and e['s'] >= t0]
    hosts = {}
    for h in 'AB':
        busy, wait, used, cxl, live = [], [], [], [], []
        for a, b in zip(res, res[1:]):
            x, y = a['hosts'][h], b['hosts'][h]; dt = b['s']-a['s']
            busy.append((y['busy_s']-x['busy_s'])/dt); wait.append(max(0, y['vcpu_wait_ns']-x['vcpu_wait_ns'])/1e9/dt)
            used.append(y['node0_used_mib']/1024); cxl.append(y['cxl_used_mib']/1024); live.append(y['live_vms'])
        hosts[h] = dict(busy=busy, wait=wait, used=used, cxl=cxl, live=live)
    hand = [e for e in ev if e['event'] == 'handoff']
    allcmd = [e for e in ev if e['event'] == 'command']
    return dict(sess=sess, cmds=cmds, hosts=hosts, hand=hand, allcmd=allcmd, ev=ev)

runs = [(a.split('=', 1)[0], load(a.split('=', 1)[1])) for a in sys.argv[1:] if '=' in a]
print('| run | sessions done / released | finish time min | session time p50/p90 min | queue wait mean / p90 s | sessions that waited |')
print('|---|---|---|---|---|---|')
for name, r in runs:
    s = r['sess']; done = [x for x in s.values() if 'end' in x]
    fin = max((x['end'] for x in done), default=float('nan'))
    tt = [(x['end']-x['release'])/60 for x in done]; w = [x['wait'] for x in s.values()]
    print(f"| {name} | {len(done)} / {len(s)} | {fin/60:.1f} | {q(tt,.5):.1f} / {q(tt,.9):.1f} | {st.mean(w):.0f} / {q(w,.9):.0f} | {100*sum(x > 5 for x in w)/len(w):.0f}% |")
print()
print('| run | host | live VMs mean / max | DRAM used GiB mean / max | CXL used GiB max | busy cores mean | vCPU wait core-s | seconds over 32 cores |')
print('|---|---|---|---|---|---|---|---|')
for name, r in runs:
    for h, x in r['hosts'].items():
        over = sum(b+w > 32 for b, w in zip(x['busy'], x['wait']))
        print(f"| {name} | {h} | {st.mean(x['live']):.0f} / {max(x['live'])} | {st.mean(x['used']):.1f} / {max(x['used']):.1f} | {max(x['cxl']):.1f} | "
              f"{st.mean(x['busy']):.1f} | {sum(x['wait']):.0f} | {over} ({100*over/len(x['busy']):.0f}%) |")
print()
if len(runs) > 1:
    base_name, base = runs[0]
    print(f'| run | paired coding commands | exec time ratio vs {base_name}: median / time-weighted | heavy (>=1 s) time-weighted |')
    print('|---|---|---|---|')
    for name, r in runs[1:]:
        pairs = [(base['cmds'][k]['exec_s'], r['cmds'][k]['exec_s']) for k in base['cmds'].keys() & r['cmds'].keys()]
        heavy = [(a, b) for a, b in pairs if a >= 1]
        if pairs:
            print(f"| {name} | {len(pairs)} | {st.median(b/a for a, b in pairs if a > 0):.3f} / {sum(b for _, b in pairs)/sum(a for a, _ in pairs):.3f} | "
                  f"{sum(b for _, b in heavy)/max(1e-9, sum(a for a, _ in heavy)):.3f} |")
        for cls in ('mix-human', 'mix-auto'):
            sub = [(base['cmds'][k]['exec_s'], r['cmds'][k]['exec_s']) for k in base['cmds'].keys() & r['cmds'].keys() if k[0].startswith(cls)]
            hv = [(a, b) for a, b in sub if a >= 1]
            if sub:
                print(f"| {name} {cls[4:]} | {len(sub)} | {st.median(b/a for a, b in sub if a > 0):.3f} / {sum(b for _, b in sub)/sum(a for a, _ in sub):.3f} | "
                      f"{sum(b for _, b in hv)/max(1e-9, sum(a for a, _ in hv)):.3f} |")
print()
for name, r in runs:
    h = r['hand']; diverged = sum(1 for e in r['ev'] if e['event'] == 'diverged')
    fails = [e for e in r['ev'] if e['event'] == 'vm_failed']
    timeout = sum('missed E2_DONE' in e.get('error', '') for e in fails)          # command ran past --command-timeout
    cut = sum('session duration elapsed' in e.get('error', '') for e in fails)    # cut by the run cap
    print(f"{name}: hand-offs {len(h)}; commands {len(r['allcmd'])}; diverged {diverged}; "
          f"command timeouts {timeout}; cut at the cap {cut}; other VM errors {len(fails)-timeout-cut}")
