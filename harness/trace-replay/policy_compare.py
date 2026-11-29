"""Compare two fc-e2 two-host runs of the same SWE manifest (e.g. static vs least-active).

Per command: wall = command finished_s - placement dispatch_s (includes any hand-off before it).
Only sandbox command time is compared (no LLM-wait gaps)."""
from collections import defaultdict
import json
import statistics as st
import sys
from pathlib import Path


def load(run):
    ev = [json.loads(l) for l in (Path(run)/'events.jsonl').read_text().splitlines()]
    res = json.loads((Path(run)/'results.json').read_text()) if (Path(run)/'results.json').exists() else {}
    cmds, pending = {}, {}
    for e in ev:
        vm = e.get('vm')
        if e['event'] == 'placement':
            pending[vm] = e
        elif e['event'] == 'command' and vm in pending:
            p = pending.pop(vm)
            cmds[(vm, e['index'])] = dict(wall=e['finished_s']-p['dispatch_s'], heavy=p['heavy'],
                                          moved=p['dest'] != p['source'], host=e['host'], rc=e['rc'],
                                          expected=e.get('expected_rc'), command=e['command'][:80])
    hand = [e for e in ev if e['event'] == 'handoff']
    div = [e for e in ev if e['event'] == 'diverged']
    failed = [e for e in ev if e['event'] == 'failed']
    return dict(cmds=cmds, hand=hand, div=div, failed=failed, res=res, events=ev)


def phase_table(run):
    # Sum repeated verification calls / promotion batches for one VM epoch
    # before taking medians. Host RPC envelopes and VMM details overlap.
    samples = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    edges = defaultdict(dict)
    outside_fc = defaultdict(int)
    def add(group, side, name, hop, wall, cpu):
        pair = samples[group, side, name][hop]
        pair[0] += wall
        pair[1] += cpu
    for workers in run['res'].get('receipts', {}).values():
        for worker, events in workers.items():
            if not isinstance(events, list): continue
            vm = int(worker.split('-')[0])
            for event in events:
                kind, d = event['event'], event['data']
                if 'epoch' not in d: continue
                hop = (vm, d['epoch'])
                if kind == 'E2_HOST_PHASE':
                    add('host RPC',d['side'],d['name'],hop,d['wall_ns'],d['cpu_ns'])
                    if d['name'] in ('export','import'): edges[hop][d['name']]=d
                elif kind == 'E2_PHASES':
                    for stage,wall,cpu,*daemon in d['stages']:
                        add('VMM detail',d['side'],stage,hop,wall,cpu)
                        if daemon: outside_fc[d['side'],d['operation'],hop]+=daemon[0]
                elif kind in ('E2_EXPORT','E2_IMPORT'):
                    edges[hop][kind]=d
                elif kind == 'E2_PROMOTE':
                    add('VMM detail','dest','background_promotion',hop,d['wall_ns'],d['cpu_ns'])
    for (side,op,hop),cpu in outside_fc.items():
        if hop in samples['host RPC',side,op]: samples['host RPC',side,op][hop][1]+=cpu
    stops=[]
    for h in run['hand']:
        if 'rpc_ns' not in h: continue
        hop = h['vm'], h['epoch']
        local = [samples['host RPC',side,name].get(hop) for side,name in
                 [('source','export'),('dest','import')]]
        if all(local):
            add('transport','A','rpc_outside_host',hop,h['rpc_ns']-sum(v[0] for v in local),
                h['rpc_controller_cpu_ns'])
            e=edges[hop]
            if ('pause_request_ns' in e.get('E2_EXPORT',{}) and 'resume_request_ns' in e.get('E2_IMPORT',{})
                and 'start_ns' in e['export'] and 'end_ns' in e['import'] and 'stop_envelope_ns' in h):
                # Each subtraction uses one host clock. The controller's
                # between-RPC interval is entirely inside the paused interval.
                x,y=e['E2_EXPORT'],e['E2_IMPORT']
                gap=h['stop_envelope_ns']-h['rpc_ns']
                lower=e['export']['end_ns']-x['paused_ns']+gap+y['resume_request_ns']-e['import']['start_ns']
                upper=h['stop_envelope_ns']-(x['pause_request_ns']-e['export']['start_ns'])-(e['import']['end_ns']-y['resumed_ns'])
                stops.append((lower/1e6,upper/1e6))
    if stops:
        lo,hi=zip(*stops)
        print(f'  VM stop bounds ms: median [{st.median(lo):.3f}, {st.median(hi):.3f}], sum [{sum(lo):.3f}, {sum(hi):.3f}]')
    totals=defaultdict(int)
    for (group,side,stage),pairs in samples.items():
        if group=='transport' or (group=='host RPC' and stage not in ('verification','verification_wait')):
            for hop,(_,cpu) in pairs.items(): totals[hop]+=cpu
    if totals:
        print(f'  source + destination foreground core-s per hand-off: median {st.median(totals.values())/1e9:.6f}, sum {sum(totals.values())/1e9:.6f}')
    if any(samples.values()):
        print('  scope       side   phase                         hops   wall med ms   wall sum ms   CPU med core-s   CPU sum core-s')
        for (group,side,stage),pairs in sorted(samples.items()):
            if not pairs: continue
            wall,cpu = zip(*pairs.values())
            print(f'  {group:11} {side:6} {stage:29} {len(pairs):4} {st.median(wall)/1e6:13.3f} '
                  f'{sum(wall)/1e6:13.3f} {st.median(cpu)/1e9:16.6f} {sum(cpu)/1e9:16.6f}')


def summary(name, r):
    c = r['cmds']
    heavy = [v['wall'] for v in c.values() if v['heavy']]
    allw = [v['wall'] for v in c.values()]
    print(f"[{name}] commands {len(c)}, heavy {len(heavy)}, hand-offs {len(r['hand'])}, diverged {len(r['div'])}, failed {len(r['failed'])}")
    print(f"  command wall sum {sum(allw):.1f} s, heavy sum {sum(heavy):.1f} s")
    if r['hand']:
        w = [h['wall_ns']/1e6 for h in r['hand']]
        print(f"  hand-off wall ms: median {st.median(w):.1f}, max {max(w):.1f}")
    if r['res']:
        print(f"  memory {r['res'].get('memory','e2')}, admitted {len(r['res'].get('owners',{}))}, "
              f"budget skips {len(r['res'].get('skipped_vms',{}))}, failed VMs {r['res'].get('failed_vms',[])}")
        for when in ('before','after'):
            for role,stats in r['res'].get(when,{}).items():
                used=dict(stats.get('memory',{}))
                if stats.get('pages'):
                    used['cxl_home_mib']=sum(p[0]+p[1] for p in stats['pages'].values())/256
                if used: print(f'  {role} {when} replay, memory MiB {json.dumps(used)}')
    phase_table(r)
    cs = r['res'].get('core_seconds')
    if cs:
        print(f"  core-seconds: {json.dumps(cs)}")
        elapsed=r['res'].get('replay_wall_s',0)
        if elapsed:
            print(f'  command replay elapsed {elapsed:.3f} s')
            for role,detail in cs.items():
                cores=r['res']['after'][role].get('allocated_cpus')
                if cores: print(f"  {role} allocated CPU busy {100*detail['allocated_core_busy_s']/(cores*elapsed):.1f}% across {cores} cores")


def main(a, b=None):
    ra = load(a)
    summary('A=' + Path(a).name, ra)
    if b is None: return
    rb = load(b)
    summary('B=' + Path(b).name, rb)
    common = sorted(set(ra['cmds']) & set(rb['cmds']), key=lambda k: (k[0], k[1]))
    hv = [k for k in common if ra['cmds'][k]['heavy']]
    sa = sum(ra['cmds'][k]['wall'] for k in hv)
    sb = sum(rb['cmds'][k]['wall'] for k in hv)
    print(f"paired heavy commands {len(hv)}: A {sa:.1f} s, B {sb:.1f} s, B/A {sb/sa if sa else float('nan'):.3f}")
    ta = sum(ra['cmds'][k]['wall'] for k in common)
    tb = sum(rb['cmds'][k]['wall'] for k in common)
    print(f"paired all commands {len(common)}: A {ta:.1f} s, B {tb:.1f} s, B/A {tb/ta if ta else float('nan'):.3f}")
    rows = sorted(hv, key=lambda k: -(ra['cmds'][k]['wall']))[:15]
    for k in rows:
        x, y = ra['cmds'][k], rb['cmds'][k]
        print(f"  vm{k[0]:>2} #{k[1]:>3} A {x['wall']:7.1f}s@{x['host']} B {y['wall']:7.1f}s@{y['host']}{' moved' if y['moved'] else ''}  {x['command']}")


if __name__ == '__main__':
    main(*sys.argv[1:3])
