"""Exercise new analyzer verdicts, including historical guest EXT4 corruption."""
from pathlib import Path
import importlib.util,json,subprocess,tempfile
here=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('corrupt_analysis',here/'analyze.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
rows=[]
with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp)
 good=dict(equal=True,first_ok=True,files=1,ext4_errors=0,retry_equal=None)
 report=dict(result='passed',arguments=dict(workload=None,hashes=True,node0_mib=1024,bg_promote=True),transitions=[{}],disk_checks=[dict(receipt=dict(good)) for _ in range(3)])
 log=root/'0001-final-vmm-log.bin'
 proof='\n'.join('METAL_EPT_HVA_CHECK_JSON '+json.dumps(dict(phase=phase,chunks=512,present=512,absent=523776,equal=True)) for phase in ['before_demotion','after_background_promotion'])+'\n'
 for fault in ['none','ext4','disk-recovered','ept-mismatch','missing-ept','missing-disk']:
  r=json.loads(json.dumps(report));text=proof
  (root/'0002-final-guest-log.bin').write_text('EXT4-fs error (device vda): iget checksum invalid\n' if fault=='ext4' else '')
  if fault=='disk-recovered':r['disk_checks'][-1]['receipt'].update(equal=False,retry_equal=True)
  if fault=='ept-mismatch':text+='METAL_EPT_HVA_MISMATCH {"gpa":4096,"ept_pfn":2,"hva_pfn":3,"chunk":0,"home":0}\n'
  if fault=='missing-ept':text=''
  if fault=='missing-disk':r['disk_checks']=[]
  log.write_text(text);(root/'report.json').write_text(json.dumps(r))
  result=module.analyze(root)
  assert bool(result['failures'])==(fault!='none'),(fault,result)
  rows.append(dict(fault=fault,passed=not result['failures'],failures=result['failures']))
old=Path('/home/ijkim/agent-sandbox-cxl-wt/36/implementation/virtual_machine/.local/metal/20261124-bg5')
for engine in ['dsa','cpu']:
 root=old/f'20261124T095357Z-226923-swe-{engine}'
 result=module.analyze(root)
 (here/f'prior-{engine}-diagnostics.json').write_text(json.dumps(result,indent=2)+'\n')
 assert len(result['ext4_messages'])==(7 if engine=='dsa' else 0),(engine,len(result['ext4_messages']))
 rows.append(dict(historical_engine=engine,ext4_messages=len(result['ext4_messages']),new_proofs_absent=True))
(here/'analyzer-check.json').write_text(json.dumps(rows,indent=2)+'\n')
print('Analyzer fixtures and historical EXT4 counts (DSA7/CPU0) passed')
