"""Audit private material and the exact 34 + 35 source/patch/bundle combination."""
from pathlib import Path
import hashlib,json,os,re,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg5';b=m/'bundle'
runs=Path('.codex-runs/36');prior=Path('/home/ijkim/agent-sandbox-cxl-wt')
old34=prior/'34/implementation/virtual_machine/.local';old33=prior/'33/implementation/virtual_machine/.local/metal/20261124-bg3/fc'
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for part in iter(lambda:f.read(1<<20),b''):h.update(part)
 return h.hexdigest()
result={};shared=[];links=[];compared=0
for tree,old in [(m/'fc',old34/'metal/20261124-bg4/fc'),*((v/'.local'/n,old34/n) for n in ['rust','cargo','musl'])]:
 for p in tree.rglob('*'):
  if p.is_symlink():
   if str(p.resolve()).startswith(str(prior)) and not p.resolve().is_relative_to(v):links.append(str(p))
  elif p.is_file():
   q=old/p.relative_to(tree)
   if q.is_file() and not q.is_symlink():
    compared+=1
    if os.path.samefile(p,q):shared.append(str(p))
assert not shared and not links,(shared,links)
result.update(compared_build_files=compared,shared_build_inodes=0,material_symlinks_to_other_worktrees=0)
owned34=['src/vmm/src/'+n for n in ['cxl_ram.rs','dsa.rs','ept_tier.rs']]
owned35=['src/vmm/src/'+n for n in ['devices/legacy/mod.rs','devices/legacy/serial.rs','lib.rs']]
changed=[]
for p in (m/'fc/src').rglob('*'):
 if p.is_file():
  name=p.relative_to(m/'fc');q=old33/name
  if not q.exists() or p.read_bytes()!=q.read_bytes():changed.append(str(name))
assert sorted(changed)==sorted(owned34+owned35),changed
for names,old in [(owned34,old34/'metal/20261124-bg4/fc'),(owned35,prior/'35/.local/35/fc')]:
 assert all((m/'fc'/n).read_bytes()==(old/n).read_bytes() for n in names)
result['source_sha256']={n:sha(m/'fc'/n) for n in sorted(changed)}
result['source_equals_34_plus_35']=True
names=re.findall(r'^\+\+\+ b/(\S+)',(v/'firecracker.patch').read_text(),re.M)
assert all((m/'fc-roundtrip'/n).read_bytes()==(m/'fc'/n).read_bytes() for n in names)
manifest=json.loads((b/'manifest.json').read_text())
assert all(sha(v/n)==h==sha(m/'code'/n) for n,h in manifest['source_hashes'].items())
assert all(sha(v/p.relative_to(m/'code'))==sha(p) for p in (m/'code').rglob('*') if p.is_file())
assert sha(b/'firecracker')==sha(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker')
smoke=json.loads((runs/'stock-smoke.json').read_text())
assert smoke['result']=='passed' and smoke['pid_gone'] and not smoke['worker_drain']
assert smoke['binary_sha256']==sha(b/'firecracker')
result['source_patch_binary_manifest_smoke_equal']=True
result['artifacts']={n:sha(b/n) for n in ['firecracker','manifest.json']}
result['artifacts']['firecracker.patch']=sha(v/'firecracker.patch')
result['raw_hardlinks_to_34']={p.name:os.path.samefile(p,old34/'metal/20261124-bg4/bundle'/p.name) for p in b.glob('*.raw')}
assert len(result['raw_hardlinks_to_34'])==3 and all(result['raw_hardlinks_to_34'].values())
for label in ['local','remote']:
 lines=(runs/f'{label}-sha256-check.log').read_text().splitlines()
 assert len(lines)==74 and all(line.endswith(': OK') for line in lines),(label,lines[-5:])
 result[label+'_sha256_checks']=len(lines)
result['tests']=json.loads((runs/'test-summary.json').read_text())
result['patch']=json.loads((runs/'patch-check.json').read_text())
result['no_new_privs']='NoNewPrivs:\t1' in Path('/proc/self/status').read_text()
result['cpus']=sorted(os.sched_getaffinity(0));result['nice']=os.getpriority(os.PRIO_PROCESS,0)
assert result['no_new_privs'] and result['cpus']==list(range(24,32)) and result['nice']==19
assert subprocess.run(['git','diff','--quiet','HEAD','--','implementation/virtual_machine/kvm-dax-state.patch']).returncode==0
result['kernel_patch_unchanged']=True
(runs/'final-audit.json').write_text(json.dumps(result,indent=2)+'\n')
print('Audit passed: private material, exact six source changes, source/patch/binary/manifest/smoke, 74 local + 74 remote SHA256')
