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
    # Sum repeated calls and promotion batches for one VM epoch
    # before taking medians. Host RPC envelopes and VMM details overlap.
    samples = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    edges = defaultdict(dict)
    completed={(h['vm'],h.get('session_generation',0),h['epoch']) for h in run['hand'] if 'epoch' in h}
    epoch_receipts=bool(completed) or 'memory' in run['res']
    outside_fc = defaultdict(int)
    pages = defaultdict(list)
    export_work = defaultdict(list)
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
                hop = (vm, d.get('session_generation',0), d['epoch'])
                if epoch_receipts and hop not in completed: continue
                if kind == 'E2_HOST_PHASE':
                    add('host RPC',d['side'],d['name'],hop,d['wall_ns'],d['cpu_ns'])
                    if d['name'] in ('export','import'): edges[hop][d['name']]=d
                elif kind == 'E2_PHASES':
                    for stage,wall,cpu,*daemon in d['stages']:
                        add('VMM detail',d['side'],stage,hop,wall,cpu)
                        if daemon: outside_fc[d['side'],d['operation'],hop]+=daemon[0]
                elif kind in ('E2_EXPORT','E2_IMPORT'):
                    edges[hop][kind]=d
                    for field in ('recopied_pages','wb_pages','logged_pages','inv_pages','dsa_pages'):
                        if field in d: pages[field].append(d[field])
                    if kind == 'E2_EXPORT':
                        for field in ('local_chunks', 'table_bytes', 'remap_bitmap_bytes', 'packet_bytes'):
                            if field in d: export_work[field].append(d[field])
                elif kind == 'E2_PRECOPY':
                    for field in ('copied_pages','wb_pages','dsa_pages'):
                        if field in d: pages['precopy_'+field].append(d[field])
                elif kind == 'E2_PROMOTE':
                    add('VMM detail','dest','background_promotion',hop,d['wall_ns'],d['cpu_ns'])
    for (side,op,hop),cpu in outside_fc.items():
        if hop in samples['host RPC',side,op]: samples['host RPC',side,op][hop][1]+=cpu
    stops=[]
    direct_stops=[]
    for h in run['hand']:
        if 'rpc_ns' not in h: continue
        hop = h['vm'], h.get('session_generation',0), h['epoch']
        local = [samples['host RPC',side,name].get(hop) for side,name in
                 [('source','export'),('dest','import')]]
        if all(local) and 'direct_link' in h:
            e=edges[hop]
            wire=h['direct_link']
            if 'paused_ns' not in e.get('E2_EXPORT', {}) or 'resume_request_ns' not in e.get('E2_IMPORT', {}):
                continue
            x,y=e['E2_EXPORT'],e['E2_IMPORT']
            before=wire['sending_ns']-x['paused_ns']
            after=y['resume_request_ns']-wire['received_ns']
            span=wire['received_ns']-wire['sending_ns']
            low=max(0,span-wire['offset_high_ns'])
            high=span-wire['offset_low_ns']
            add('host detail','source','resident_export',hop,wire['sending_ns']-wire['export_begin_ns'],0)
            add('host detail','dest','resident_import',hop,wire['import_reply_ns']-wire['received_ns'],0)
            if 'packet_ready_ns' in x:
                add('host detail','source','export_tail_to_send',hop,wire['sending_ns']-x['packet_ready_ns'],0)
            if 'import_start_ns' in y:
                add('host detail','dest','packet_to_fc_import',hop,y['import_start_ns']-wire['received_ns'],0)
            add('transport','source','pause_to_packet',hop,before,0)
            add('transport','link','clock_probe_rtt',hop,wire['offset_high_ns']-wire['offset_low_ns'],0)
            add('transport','link','packet_low',hop,low,h['rpc_controller_cpu_ns'])
            add('transport','link','packet_high',hop,high,0)
            add('transport','dest','packet_to_resume_request',hop,after,0)
            direct_stops.append(((before+low+after)/1e6,(before+high+after)/1e6))
        elif all(local):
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
    if pages:
        print('  hand-off pages                   median          sum')
        for field,values in pages.items():
            print(f'  {field:27} {st.median(values):10.1f} {sum(values):12d}')
    if export_work:
        print('  export work                      median          sum')
        for field,values in export_work.items():
            print(f'  {field:27} {st.median(values):10.1f} {sum(values):12d}')
    if direct_stops:
        lo,hi=zip(*direct_stops)
        print(f'  VM paused to resume request ms ({len(lo)} direct hops, clock bounds)')
        for label,fn in [('median',st.median),('mean',st.mean),
                         ('p95',lambda v: sorted(v)[(95*len(v)+99)//100-1]),
                         ('p99',lambda v: sorted(v)[(99*len(v)+99)//100-1])]:
            print(f'    {label}: [{fn(lo):.3f}, {fn(hi):.3f}]')
    if stops:
        lo,hi=zip(*stops)
        print(f'  VM stop bounds ms: median [{st.median(lo):.3f}, {st.median(hi):.3f}], sum [{sum(lo):.3f}, {sum(hi):.3f}]')
    totals=defaultdict(int)
    for (group,side,stage),pairs in samples.items():
        if group in ('transport','host RPC'):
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
    if 'receiver' in r['res']:
        result = r['res']
        print(f"  receiver {result['receiver']}")
        for role, end in result['after'].items():
            first = result['before'][role]
            if 'fc_processes' in end:
                timeline = result.get('fc_process_events', {}).get(role, end.get('process_events', []))
                start = first.get('process_event_index', len(first.get('process_events', [])))
                stop = end.get('process_event_index', len(timeline))
                counts = [event['count'] for event in timeline[start:stop]]
                peak = max([first['fc_processes'], *counts])
                print(f"  {role} FC processes before/peak/after replay "
                      f"{first['fc_processes']}/{peak}/{end['fc_processes']}")
        for field in ('prepare_receiver_wall_ns', 'prepare_receiver_cpu_ns', 'refill_receiver_cpu_ns',
                      'receiver_total_cpu_ns', 'wait_receiver_ns', 'decision_to_resume_ns'):
            values = sorted(hop[field]/1e6 for hop in result['handoffs'] if field in hop)
            if values:
                print(f"  {field.removesuffix('_ns')} ms ({len(values)} hops) "
                      f"median {st.median(values):.3f}, p95 {values[(95*len(values)+99)//100-1]:.3f}")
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


def tcg_table(log):
    # The host timestamps each guest boundary and charges the whole QEMU
    # process. All five stages must exist before using a warm return hop.
    samples=defaultdict(dict)
    pages=defaultdict(list)
    for line in Path(log).read_text(errors='replace').splitlines():
        if line.startswith('TCG_HOST '):
            r=json.loads(line[9:])
            if r['epoch']>1:
                samples[r['version'],r.get('trial',0),r['epoch']][r['phase']]=(r['wall_ns'],r['host_cpu_ns'])
        elif line.startswith('TCG_HOP '):
            r=json.loads(line[8:])
            if r['epoch']>1: pages[r['version']].append(r)
    stages=('precopy','finish','table','import','promotion')
    for rev in (49,50):
        hops=[v for (version,_,_),v in samples.items() if version==rev]
        if len(hops)!=len(pages[rev]) or not hops or any(set(h)!=set(stages) for h in hops):
            raise ValueError(f'incomplete TCG phases for {rev}')
        print(f'[{rev}] {len(hops)} warm transfers, host QEMU process')
        print('  phase                      wall med ms   wall sum ms   CPU med core-s   CPU sum core-s')
        for title,names in [(k,(k,)) for k in stages]+[('stopped mapper',stages[1:4]),('all measured',stages)]:
            wall=[sum(h[k][0] for k in names)/1e6 for h in hops]
            cpu=[sum(h[k][1] for k in names)/1e9 for h in hops]
            print(f'  {title:25} {st.median(wall):11.3f} {sum(wall):13.3f} {st.median(cpu):16.6f} {sum(cpu):16.6f}')
        print('  pages                  median       sum')
        for k in ('allocated','recopy','wb','inv'):
            v=[r[k] for r in pages[rev]]
            print(f'  {k:20} {st.median(v):8.0f} {sum(v):9d}')


if __name__ == '__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--tcg': tcg_table(sys.argv[2])
    elif len(sys.argv) in (2,3): main(*sys.argv[1:])
    else: sys.exit('usage: policy_compare.py RUN [RUN] | --tcg MAPPER_LOG')
