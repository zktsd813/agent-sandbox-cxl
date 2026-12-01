"""Host A part vs host B part of one imbalance form, each run alone DRAM-only (pinned sessions).

usage: python3 -I imbalance_compare.py FORM=A_RUN_DIR,B_RUN_DIR [FORM=... ...] [--from 300 --to 1500] [--manifests DIR]
Per run, over [from, to] seconds after the steady start [실측]:
  live VMs          mean VMs alive on the host
  VM DRAM GiB       mean of the summed host DRAM held by the VMs
  free DRAM GiB     mean free DRAM on the host node (admission keeps 16 GiB in reserve)
  busy cores        mean busy cores of the 32
  demand cores      busy + vCPU run-queue wait (cores that wanted to run)
  over 32           share of seconds with demand above 32 cores
  sessions waited   sessions released in the window that waited > 5 s for memory, and the mean wait
  commands          commands finished in the window
  contended ratio   with --manifests (DIR/<FORM>-<A|B>-dram.json): same command and same vCPU count inside one
                    run and the window, median exec time when at least half its seconds had demand > 32 cores over the median
                    when not (mean of the two medians >= 0.5 s). A and B are not compared command by command:
                    the parts hold different session kinds (autonomous vs human), which changes speed by itself.
"""
import bisect, json, statistics as st, sys, collections
from pathlib import Path

args = [a for a in sys.argv[1:] if '=' in a and not a.startswith('--')]
lo = float(sys.argv[sys.argv.index('--from')+1]) if '--from' in sys.argv else 300
hi = float(sys.argv[sys.argv.index('--to')+1]) if '--to' in sys.argv else 1500
mdir = sys.argv[sys.argv.index('--manifests')+1] if '--manifests' in sys.argv else None


def vcpus(manifest):
    d = json.load(open(manifest)); out = {}
    for pool, cycles in d['steady']['extra'].items():
        for cyc in cycles:
            for x in (cyc if isinstance(cyc, list) else [cyc]):
                out[x['profile']['record_id']] = int(pool.split('-')[-2])
    return out


def contended(ev, vc, t0):
    res = [e for e in ev if e['event'] == 'resource']; ts, dem = [], []
    for x, y in zip(res, res[1:]):
        a, b = x['hosts']['A'], y['hosts']['A']; dt = y['s']-x['s']
        ts.append(y['s']); dem.append((b['busy_s']-a['busy_s']+max(0, b['vcpu_wait_ns']-a['vcpu_wait_ns'])/1e9)/dt)
    g = collections.defaultdict(lambda: ([], []))
    for e in ev:
        if e['event'] != 'command' or e['session_id'] not in vc or not lo <= e['s']-t0 <= hi:
            continue
        end = e['finished_s']; i, j = bisect.bisect_left(ts, end-e['exec_s']), bisect.bisect_right(ts, end+1)
        if i < j:
            g[(e['source'], e['source_index'], vc[e['session_id']])][sum(v > 32 for v in dem[i:j]) >= (j-i)/2].append(e['exec_s'])
    pairs = [(st.median(c), st.median(q)) for q, c in g.values() if c and q and (st.median(c)+st.median(q))/2 >= 0.5]
    return (len(pairs), sum(p[0] for p in pairs)/sum(p[1] for p in pairs)) if pairs else (0, None)


def load(run, manifest=None):
    ev = [json.loads(l) for l in open(Path(run)/'events.jsonl')]
    t0 = next(e['s'] for e in ev if e['event'] == 'steady_start')
    res = [e for e in ev if e['event'] == 'resource' and lo <= e['s']-t0 <= hi]
    live, vmd, free, busy, dem, over = [], [], [], [], [], 0
    for x, y in zip(res, res[1:]):
        a, b = x['hosts']['A'], y['hosts']['A']; dt = y['s']-x['s']
        bc = (b['busy_s']-a['busy_s'])/dt; w = max(0, b['vcpu_wait_ns']-a['vcpu_wait_ns'])/1e9/dt
        live.append(b['live_vms']); vmd.append(sum(v['dram_mib'] for v in b['vms'].values())/1024)
        free.append(b['dram_free_mib']/1024); busy.append(bc); dem.append(bc+w); over += bc+w > 32
    starts = [e for e in ev if e['event'] == 'session_start' and 'release_s' in e and lo <= e['release_s'] <= hi]
    waits = [e['queue_wait_s'] for e in starts]
    cmds = [e for e in ev if e['event'] == 'command' and lo <= e['s']-t0 <= hi]
    return dict(live=st.mean(live), vmd=st.mean(vmd), free=st.mean(free), busy=st.mean(busy), dem=st.mean(dem),
                over=over/max(1, len(busy)), waited=sum(w > 5 for w in waits), sessions=len(waits),
                wait=st.mean(waits) if waits else 0, cmds=len(cmds),
                cont=contended(ev, vcpus(manifest), t0) if manifest else (0, None))


print(f'window {lo:.0f}-{hi:.0f} s after the steady start')
print('| form | host | live VMs | VM DRAM GiB | free DRAM GiB | busy cores | demand cores | seconds over 32 | sessions waited >5 s | mean wait s | commands | contended ratio |')
print('|---|---|---|---|---|---|---|---|---|---|---|---|')
for arg in args:
    form, runs = arg.split('=', 1)
    for h, r in zip('AB', runs.split(',')):
        r = load(r, f'{mdir}/{form}-{h}-dram.json' if mdir else None); n, c = r['cont']
        print(f"| {form} | {h} | {r['live']:.0f} | {r['vmd']:.1f} | {r['free']:.1f} | {r['busy']:.1f} | {r['dem']:.1f} | "
              f"{100*r['over']:.0f}% | {r['waited']} / {r['sessions']} | {r['wait']:.0f} | {r['cmds']} | "
              f"{f'{c:.2f} ({n} cmds)' if c else '-'} |")
