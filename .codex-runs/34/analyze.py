"""Summarize DSA copy batches and guest command outcomes."""
import argparse,json
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('run',type=Path);a=p.parse_args()
markers=['METAL_DSA_SUBMIT_JSON','METAL_DSA_COMPLETE_JSON','METAL_STAGING_ARENA_JSON',
         'EPT_BGPROMOTE_JSON']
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
if (a.run/'suite.json').exists():
 suite=json.loads((a.run/'suite.json').read_text())
 if suite.get('result')!='passed':failures.append('suite did not pass')
summary=dict(run=str(a.run),cases=cases,failures=failures,arenas=rows['METAL_STAGING_ARENA_JSON'],
 dsa_batches=len(rows['METAL_DSA_COMPLETE_JSON']),dsa_drained_batches=sum(r['drained'] for r in rows['METAL_DSA_COMPLETE_JSON']))
print(json.dumps(summary,indent=2))
