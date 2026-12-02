#!/usr/bin/env python3
"""Summaries of a restore_cmd.py result directory: restore and snapshot times, command time after a restore against
the same command in the VM that stayed up, grouped by point, command kind, language and duration; per-fault and
per-MiB cost; memory resident after a restore. Commands that used the network are listed apart and left out of
the grouped lines (their time follows the download).

  python3 restore_report.py .local/restore-cmd/run2
"""
import collections
import glob
import json
import re
import statistics as st
import sys

R = sys.argv[1].rstrip("/") + "/"
med=lambda v: st.median(v) if v else float('nan')
def pq(v,q): v=sorted(v); return v[min(len(v)-1,int(q*len(v)))] if v else float('nan')
LANG={'gin':'Go','caddy':'Go','redis':'C','jq':'C','json':'C++','tokio':'Rust','bat':'Rust','gson':'Java','lombok':'Java','rubocop':'Ruby','framework':'PHP','preact':'JS'}
rows=[]; snaps=[]; loads=collections.defaultdict(list); spawns=[]; boots=[]; r2f=[]
for f in sorted(f for f in glob.glob(R+'*.json') if not f.endswith('rows.json')):
    r=json.load(open(f)); n=r['name']
    bundle='eval' if n.endswith('-eval') else ('rl' if re.search(r'_\d+$',n) else 'ml')
    lang='Python' if bundle!='ml' else next(v for k,v in LANG.items() if k in n)
    live={c['index']:c for c in r['live']}; live2={c['index']:c for c in r['live2']}
    kinds={c['index']:c['kind'] for c in r['commands']}
    boots.append(r['boot_s'])
    for p,lab in r['points'].items():
        p=int(p); s=r['snapshots'][str(p)]
        runs=[x for x in r['restores'] if x['point']==p and 'error' not in x]
        errs=[x for x in r['restores'] if x['point']==p and 'error' in x]
        snaps.append(dict(trace=n,label=lab,bundle=bundle,rss=s['rss_mib'],create=s['create_s'],upper=s['upper_gib'],errs=len(errs)))
        for x in runs:
            loads[x['condition']].append(x['load_s']*1e3); spawns.append(x['spawn_s']*1e3); r2f.append(x['resume_to_first_s'])
        for off in range(r['follow']):
            i=p+off
            if i not in live: continue
            it=dict(trace=n,bundle=bundle,lang=lang,label=lab,off=off,kind=kinds[i],l1=live[i]['s'],l2=live2[i]['s'],
                    live=(live[i]['s']+live2[i]['s'])/2, net=max(live[i].get('net_bytes',0),live2[i].get('net_bytes',0))/2**20,
                    live_minflt=live[i].get('minflt',0), snap_rss=s['rss_mib'])
            for c in ('warm','cold'):
                got=[k for x in runs if x['condition']==c for k in x['commands'] if k['index']==i]
                it[c]=med([k['s'] for k in got]); it[c+'_all']=[k['s'] for k in got]
                it[c+'_minflt']=med([k.get('minflt',0) for k in got]); it[c+'_majflt']=med([k.get('majflt',0) for k in got])
                rb=[k['read_bytes']/2**20 for k in got if 'read_bytes' in k]; it[c+'_read']=med(rb)
                it[c+'_rss']=med([k.get('rss_end_mib',0) for k in got]); it[c+'_cpu']=med([k.get('cpu_s',0) for k in got])
            it['live_cpu']=(live[i].get('cpu_s',0)+live2[i].get('cpu_s',0))/2
            rows.append(it)
json.dump(rows,open(R+'rows.json','w'))
print('rows',len(rows),'traces',len(boots),'restore errors',sum(s['errs'] for s in snaps))
print('boot s median',round(med(boots),3),'load ms warm med/p90',round(med(loads['warm']),1),round(pq(loads['warm'],.9),1),'cold',round(med(loads['cold']),1),round(pq(loads['cold'],.9),1),'spawn ms',round(med(spawns),1),'resume->first cmd s',round(med(r2f),2))
print('snapshot create s med',round(med([s['create'] for s in snaps]),2),'max',round(max(s['create'] for s in snaps),2))
for lab in ('fresh','heavy','light'):
    v=[s['rss'] for s in snaps if s['label']==lab]; print('resident MiB at snapshot',lab,'n',len(v),'med',round(med(v)),'min',round(min(v)),'max',round(max(v)))
# noise of live
sp=[abs(r['l1']-r['l2'])/r['live'] for r in rows if r['live']>0.05]; print('live spread (cmds>50ms): median',round(med(sp)*100,1),'% p90',round(pq(sp,.9)*100,1),'%  n',len(sp))
spa=[abs(r['l1']-r['l2'])*1e3 for r in rows if r['live']<=0.05]; print('live spread abs (cmds<=50ms): median ms',round(med(spa),2),'p90',round(pq(spa,.9),2))
nn=[r for r in rows if r['net']>0.05]; print('network-using commands',len(nn),[(r['trace'][:14],r['kind'],round(r['live'],2),round(r['net'],1)) for r in nn])
def line(t,items):
    if not items: return
    we=[(i['warm']-i['live'])*1e3 for i in items]; ce=[(i['cold']-i['live'])*1e3 for i in items]
    print(f"{t:34s} n={len(items):3d} live_med={med([i['live'] for i in items]):7.3f} warm+ms med={med(we):6.0f} p90={pq(we,.9):6.0f} cold+ms med={med(ce):6.0f} p90={pq(ce,.9):6.0f} | ratio warm={med([i['warm']/i['live'] for i in items]):.2f} cold={med([i['cold']/i['live'] for i in items]):.2f} | sum live={sum(i['live'] for i in items):7.1f} warm={sum(i['warm'] for i in items):7.1f} cold={sum(i['cold'] for i in items):7.1f}")
loc=[r for r in rows if r['net']<=0.05]
print('\n-- excluding network-using commands --')
for lab in ('fresh','heavy','light'):
    line(lab+' first',[r for r in loc if r['label']==lab and r['off']==0])
    line(lab+' second',[r for r in loc if r['label']==lab and r['off']==1])
    line(lab+' 3rd-4th',[r for r in loc if r['label']==lab and r['off']>=2])
print()
for first,name in ((True,'first'),(False,'later')):
    for k in ['test','build','install','run','edit','git','explore','other']:
        line(f'{k} {name}',[r for r in loc if r['kind']==k and (r['off']==0)==first])
print()
for b in ('ml','rl','eval'):
    line(b+' first',[r for r in loc if r['bundle']==b and r['off']==0]); line(b+' later',[r for r in loc if r['bundle']==b and r['off']>0])
print()
for lg in sorted(set(r['lang'] for r in rows)):
    line(lg+' first',[r for r in loc if r['lang']==lg and r['off']==0])
# by live duration bucket, first command
print()
for lo,hi in ((0,0.01),(0.01,0.1),(0.1,1),(1,10),(10,1e9)):
    line(f'first, live {lo}-{hi}s',[r for r in loc if r['off']==0 and lo<=r['live']<hi])
    line(f'later, live {lo}-{hi}s',[r for r in loc if r['off']>0 and lo<=r['live']<hi])

print('heavy-point first commands (all, incl. network):')
print('trace | lang | kind | live | warm | cold | warm+ms | cold+ms | snapRSS | warm minflt-live | cold majflt | cold readMiB | net')
for r in sorted([r for r in rows if r['label']=='heavy' and r['off']==0], key=lambda r:r['live']):
    print(f"{r['trace'][:30]:30s} {r['lang']:6s} {r['kind']:7s} {r['live']:7.3f} {r['warm']:7.3f} {r['cold']:7.3f} {1e3*(r['warm']-r['live']):6.0f} {1e3*(r['cold']-r['live']):6.0f} {r['snap_rss']:5.0f} {r['warm_minflt']-r['live_minflt']:7.0f} {r['cold_majflt']:6.0f} {r['cold_read'] if r['cold_read']==r['cold_read'] else -1:6.0f} {r['net']:.1f}")
print('\nlargest cold extra among later commands:')
for r in sorted([r for r in loc if r['off']>0], key=lambda r:-(r['cold']-r['live']))[:8]:
    print(f"{r['trace'][:30]:30s} {r['label']} +{r['off']} {r['kind']:7s} live {r['live']:.3f} warm {r['warm']:.3f} cold {r['cold']:.3f} read {r['cold_read']:.0f}")
# per-fault / per-MiB cost
xs=[(r['warm_minflt']-r['live_minflt'], (r['warm']-r['live'])*1e3) for r in loc if r['off']==0]
tot_f=sum(x for x,_ in xs); tot_ms=sum(y for _,y in xs)
print('\nwarm, first commands: extra minor faults total',round(tot_f),'extra ms total',round(tot_ms),'=> us per extra fault',round(1e3*tot_ms/tot_f,2))
xs=[(r['cold_read'], (r['cold']-r['live'])*1e3, r['cold_majflt']) for r in loc if r['off']==0 and r['cold_read']==r['cold_read']]
print('cold, first commands: MiB read total',round(sum(x for x,_,_ in xs)),'extra ms total',round(sum(y for _,y,_ in xs)),'=> ms per MiB',round(sum(y for _,y,_ in xs)/sum(x for x,_,_ in xs),2),'major faults total',round(sum(z for _,_,z in xs)), 'KiB per major fault', round(1024*sum(x for x,_,_ in xs)/max(1,sum(z for _,_,z in xs))))
# touched share: restored RSS after command window vs resident at snapshot
for lab in ('fresh','heavy','light'):
    a=[r for r in rows if r['label']==lab and r['off']==0]; b=[r for r in rows if r['label']==lab and r['off']==3]
    print(lab,'snap RSS med',round(med([r['snap_rss'] for r in a])),'restored RSS after 1st cmd: warm',round(med([r['warm_rss'] for r in a])),'cold',round(med([r['cold_rss'] for r in a])),'| after 4th: warm',round(med([r['warm_rss'] for r in b])) if b else '-', '| frac after 1st (med)',round(med([r['warm_rss']/r['snap_rss'] for r in a]),2),'after 4th',round(med([r['warm_rss']/r['snap_rss'] for r in b]),2) if b else '-')
# window totals per point (4 commands), non-network windows only
w=collections.defaultdict(list)
for r in rows: w[(r['trace'],r['label'])].append(r)
for lab in ('fresh','heavy','light'):
    ws=[v for (t,l),v in w.items() if l==lab and all(x['net']<=0.05 for x in v)]
    L=[sum(x['live'] for x in v) for v in ws]; W=[sum(x['warm'] for x in v) for v in ws]; C=[sum(x['cold'] for x in v) for v in ws]
    print(lab,'windows',len(ws),'window live med s',round(med(L),3),'warm extra ms med',round(med([1e3*(a-b) for a,b in zip(W,L)])),'p90',round(pq([1e3*(a-b) for a,b in zip(W,L)],.9)),'cold extra ms med',round(med([1e3*(a-b) for a,b in zip(C,L)])),'p90',round(pq([1e3*(a-b) for a,b in zip(C,L)],.9)),'max',round(max(1e3*(a-b) for a,b in zip(C,L))))
print('\nnetwork-using commands:')
for r in rows:
    if r['net']>0.05: print(f"{r['trace'][:28]:28s} {r['label']} +{r['off']} {r['kind']:7s} live {r['l1']:.2f}/{r['l2']:.2f} warm {['%.2f'%x for x in r['warm_all']]} cold {['%.2f'%x for x in r['cold_all']]} net {r['net']:.1f}")
# warm variability across reps for heavy first
print('\nrep spread heavy first (warm):',[ (r['trace'][:10], ['%.3f'%x for x in r['warm_all']]) for r in rows if r['label']=='heavy' and r['off']==0][:8])
# guest CPU: is extra time CPU or wait?
a=[r for r in loc if r['label']=='heavy' and r['off']==0]
print('heavy first: sum live cpu',round(sum(r['live_cpu'] for r in a),2),'warm cpu',round(sum(r['warm_cpu'] for r in a),2),'cold cpu',round(sum(r['cold_cpu'] for r in a),2),'| sum wall live',round(sum(r['live'] for r in a),2),'warm',round(sum(r['warm'] for r in a),2),'cold',round(sum(r['cold'] for r in a),2))

# was the memory file where the condition says it was?
cached = collections.defaultdict(list)
for f in sorted(f for f in glob.glob(R+'*.json') if not f.endswith('rows.json')):
    for x in json.load(open(f))['restores']:
        cached[x['condition']].append((x['mem_cached'], x.get('mem_cached_after', float('nan'))))
for c, v in cached.items():
    print('memory file in page cache,', c, ': before load median', round(med([a for a, _ in v]), 3), 'max', round(max(a for a, _ in v), 3),
          '| after the commands median', round(med([b for _, b in v]), 3))
