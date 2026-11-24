"""Summarize real bg2 runner logs, including failed hops absent from report.transitions."""
from pathlib import Path
import argparse,json,statistics
p=argparse.ArgumentParser();p.add_argument('run',type=Path);a=p.parse_args()
rows={m:[] for m in ['EPT_BGPROMOTE_BATCH_JSON','METAL_BGPROMOTE_VERIFY_JSON','METAL_BGPROMOTE_MISMATCH','VCPU_DIAGNOSTICS_JSON','EPT_TIER_JSON']}
for log in sorted(a.run.rglob('*final-vmm-log*')):
 for line in log.read_text(errors='replace').splitlines():
  for marker in rows:
   if marker+' ' in line:
    rows[marker].append(dict(file=str(log),**json.loads(line.split(marker+' ',1)[1])));break
batches=rows['EPT_BGPROMOTE_BATCH_JSON'];before=sum(r['previous_recopy_pages'] for r in batches);after=sum(r['recopy_pages'] for r in batches)
summary={'run':str(a.run),'reports':[dict(file=str(p),result=(r:=json.loads(p.read_text())).get('result'),error=r.get('error'),hops=len(r.get('transitions',[]))) for p in sorted(a.run.rglob('report.json'))],
 'batch_count':len(batches),'old_recopy_pages_on_same_harvest':before,'fresh_recopy_pages':after,
 'recopy_reduction_fraction':1-after/before if before else None,'verified_chunks':sum(len(r['chunks']) for r in rows['METAL_BGPROMOTE_VERIFY_JSON']),
 'mismatches':rows['METAL_BGPROMOTE_MISMATCH'],'diagnostics':rows['VCPU_DIAGNOSTICS_JSON'],
 'direct_fill':{key:sum(r.get(key,0) for r in rows['EPT_TIER_JSON']) for key in ['direct_fill_success','direct_fill_fallback_einval','direct_fill_fallback_eagain','direct_fill_eagain_retries']}}
if batches:summary['batch_median_ns']={key:statistics.median(r[key] for r in batches) for key in ['pause_ns','collect_ns','install_ns','kvm_ns','verify_ns','commit_ns']}
print(json.dumps(summary,indent=2))
