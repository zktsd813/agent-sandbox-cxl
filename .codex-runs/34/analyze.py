"""Collect 34 copy evidence, and reject fallback-only or failed DSA runs."""
import argparse,json
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('--check',action='store_true');a=p.parse_args()
markers=['METAL_DSA_SUBMIT_JSON','METAL_DSA_COMPLETE_JSON','METAL_STAGING_ARENA_JSON',
         'METAL_PROMOTION_COPY_JSON','METAL_BGPROMOTE_MISMATCH','EPT_BGPROMOTE_JSON']
rows={m:[] for m in markers};failures=[];cases=[]
for log in sorted(a.run.rglob('*final-vmm-log*')):
 for line in log.read_text(errors='replace').splitlines():
  for marker in markers:
   if marker+' ' in line:
    rows[marker].append(dict(file=str(log),**json.loads(line.split(marker+' ',1)[1])));break
for path in sorted(a.run.rglob('report.json')):
 r=json.loads(path.read_text());args=r.get('arguments',{})
 if not args:continue
 stopped=args.get('promote_node0',False) and not args.get('bg_promote',False)
 receipts=([h['promotion']['receipt'] for h in r.get('transitions',[]) if 'promotion' in h] if stopped else
           [h['bg_promotion'] for h in r.get('transitions',[]) if 'bg_promotion' in h])
 case=dict(file=str(path),result=r.get('result'),engine=args.get('copy_engine','cpu'),mode='stopped' if stopped else 'background',hops=len(receipts),
           fallbacks=sum(x.get('dsa_fallbacks',0) for x in receipts))
 cases.append(case)
 if r.get('result')!='passed':failures.append(str(path)+': '+str(r.get('error','not passed')))
 if case['engine']=='dsa' and (not receipts or any(x.get('engine')!='dsa' or x.get('dsa_fallbacks')!=0 for x in receipts)):
  failures.append(str(path)+': DSA receipt absent or CPU fallback')
if (a.run/'suite.json').exists():
 suite=json.loads((a.run/'suite.json').read_text())
 if suite.get('result')!='passed':failures.append('suite did not pass')
if not cases:failures.append('no trial reports')
if rows['METAL_BGPROMOTE_MISMATCH']:failures.append('paused DRAM/CXL mismatch')
summary=dict(run=str(a.run),cases=cases,failures=failures,arenas=rows['METAL_STAGING_ARENA_JSON'],
 dsa_batches=len(rows['METAL_DSA_COMPLETE_JSON']),dsa_drained_batches=sum(r['drained'] for r in rows['METAL_DSA_COMPLETE_JSON']),
 copy_samples=len(rows['METAL_PROMOTION_COPY_JSON']),
 unequal_pages_while_running=sum(len(r['unequal_pages_at_return']) for r in rows['METAL_PROMOTION_COPY_JSON']),
 mismatches=rows['METAL_BGPROMOTE_MISMATCH'])
print(json.dumps(summary,indent=2))
if a.check and failures:raise SystemExit(1)
