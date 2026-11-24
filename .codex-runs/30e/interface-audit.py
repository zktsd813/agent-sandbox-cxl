from pathlib import Path
import json,re
v=Path('implementation/virtual_machine');fc=v/'.local/metal/20261124-merged2/fc/src';out=Path('.codex-runs/30e')
fcfiles=[p for p in fc.rglob('*.rs') if '/build/' not in str(p)]
producer=[v/'metal.py'];consumer=[v/'metal.py',v/'metal_report.py']
def matches(paths,needle):
 return [f'{p}:{i}:{line.strip()}' for p in paths for i,line in enumerate(p.read_text().splitlines(),1) if needle in line]
rows=[]
for needle in ['FC_GUEST_NODE0_BYTES','FC_GUEST_SLIT_REMOTE','FC_CXL_WINDOW_BYTES','FC_POOL_FREE','FC_POOL_STATE','FC_EPT_FAIL','homes-tamper']:
 rows.append(dict(kind='env',name=needle,driver=matches(producer,needle),implementation=matches(fcfiles,needle)))
for needle in ['EPT_TIER_JSON','map_homes','homes','map_calls','premapped','pool-state.json','METAL_HOMES_REJECT','GUEST_NUMA_JSON']:
 # homes occurs widely; retain precise code locations in the machine-readable evidence.
 producers=fcfiles if needle not in ['GUEST_NUMA_JSON','pool-state.json'] else [v/'shared_probe.c',v/'swe-handoff-l2-init.sh'] if needle=='GUEST_NUMA_JSON' else [v/'metal.py']
 rows.append(dict(kind='receipt',name=needle,driver=matches(consumer,needle),implementation=matches(producers,needle)))
assert all(r['driver'] and r['implementation'] for r in rows)
(out/'interface-grep.json').write_text(json.dumps(rows,indent=2)+'\n')
print('paired',len(rows),'interface tokens')
