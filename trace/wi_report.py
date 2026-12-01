"""Per-phase report of one host part of the two-phase imbalance trace (imbalance_trace.py), run alone DRAM-only.

usage: python3 -I wi_report.py RUN_DIR MANIFEST [RUN_DIR MANIFEST ...]
Windows: each phase of the manifest's workload, skipping the first 5 min of the run and the first 30 min after a
flip (sessions of the previous phase drain). All values are measured [실측] unless marked:
  designed load     memory load the generator aimed at for this phase [계산]
  live VMs          mean VMs alive on the host
  VM DRAM GiB       mean summed host DRAM held by the VMs
  free DRAM GiB     mean free DRAM on the NUMA node (admission keeps a 16 GiB reserve)
  busy cores        mean busy cores of 32
  over 32           share of seconds with demand (busy + vCPU run-queue wait) above 32 cores
  waited            sessions released in the window that waited > 5 s for memory / all released; mean start wait
  wait mix          share of VM idle time between two commands of a session, by idle length, weighted by the
                    VM's mean DRAM in the window (same definition as the generator's design table)
"""
import collections, json, statistics as st, sys
from pathlib import Path

BINS = (2, 30, 120, float('inf'))
NAMES = ('<2 s', '2-30 s', '30 s-2 min', '>2 min')


def report(run, manifest):
    wl = json.load(open(manifest))['workload']
    ev = [json.loads(l) for l in open(Path(run)/'events.jsonl')]
    t0 = next(e['s'] for e in ev if e['event'] == 'steady_start')
    res = [e for e in ev if e['event'] == 'resource']
    cmds = sorted((e for e in ev if e['event'] == 'command'), key=lambda e: (e['vm'], e['finished_s']))
    starts = [e for e in ev if e['event'] == 'session_start' and 'release_s' in e]
    last = max(e['s'] for e in ev) - t0
    rows = []
    for ph in wl['phases']:
        lo = ph['start_min']*60 + (300 if ph['start_min'] == 0 else 1800)
        hi = min(ph['end_min']*60, last)
        if hi <= lo:
            continue
        live, vmd, free, busy, over, per_vm = [], [], [], [], 0, collections.defaultdict(list)
        for x, y in zip(res, res[1:]):
            if not lo <= y['s'] - t0 <= hi:
                continue
            a, b = x['hosts']['A'], y['hosts']['A']; dt = y['s'] - x['s']
            bc = (b['busy_s'] - a['busy_s'])/dt; w = max(0, b['vcpu_wait_ns'] - a['vcpu_wait_ns'])/1e9/dt
            live.append(b['live_vms']); vmd.append(sum(v['dram_mib'] for v in b['vms'].values())/1024)
            free.append(b['dram_free_mib']/1024); busy.append(bc); over += bc + w > 32
            for k, v in b['vms'].items():
                per_vm[str(k)].append(v['dram_mib'])
        mem = {k: st.mean(v) for k, v in per_vm.items()}
        rel = [e for e in starts if lo <= e['release_s'] <= hi]
        waits = [e['queue_wait_s'] for e in rel]
        mix, prev = [0.0]*len(BINS), None
        for e in cmds:
            if prev is not None and prev['vm'] == e['vm'] and e['index'] == prev['index'] + 1 and lo <= e['finished_s'] <= hi:
                gap = (e['finished_s'] - e['exec_s']) - prev['finished_s']
                if gap >= 0:
                    mix[next(i for i, b in enumerate(BINS) if gap < b)] += gap*mem.get(f"vm-{e['vm']}", 0)
            prev = e
        tot = sum(mix) or 1
        rows.append((wl['host'], f"{lo/60:.0f}-{hi/60:.0f}", ph['side'], ph['load'], st.mean(live), st.mean(vmd), st.mean(free),
                     st.mean(busy), over/max(1, len(busy)), sum(w > 5 for w in waits), len(waits), st.mean(waits) if waits else 0,
                     sum(lo <= e['finished_s'] <= hi for e in cmds), [m/tot for m in mix]))
    fails = sum(e['event'] == 'vm_failed' for e in ev)
    div = sum(e['event'] == 'diverged' for e in ev)
    ends = sum(e['event'] == 'session_end' for e in ev)
    return rows, dict(run_min=last/60, commands=len(cmds), diverged=div, vm_failed=fails, sessions_started=len(starts), sessions_ended=ends)


if __name__ == '__main__':
    args = sys.argv[1:]
    out, notes = [], []
    for run, man in zip(args[::2], args[1::2]):
        rows, n = report(run, man); out += rows; notes.append((json.load(open(man))['workload']['host'], n))
    print('| host | window min | side | designed load | live VMs | VM DRAM GiB | free DRAM GiB | busy cores | over 32 | waited >5 s | mean start wait s | commands | '
          + ' | '.join(f'wait {n}' for n in NAMES) + ' |')
    print('|' + '---|'*(12 + len(NAMES)))
    for r in out:
        print(f'| {r[0]} | {r[1]} | {r[2]} | {r[3]:.2f} | {r[4]:.0f} | {r[5]:.1f} | {r[6]:.1f} | {r[7]:.1f} | {100*r[8]:.0f}% | '
              f'{r[9]} / {r[10]} | {r[11]:.0f} | {r[12]} | ' + ' | '.join(f'{100*m:.0f}%' for m in r[13]) + ' |')
    for h, n in notes:
        print(f"host {h}: ran {n['run_min']:.0f} min, sessions started {n['sessions_started']}, ended {n['sessions_ended']}, "
              f"commands {n['commands']}, diverged {n['diverged']} ({100*n['diverged']/max(1, n['commands']):.1f}%), VMs failed {n['vm_failed']}")
