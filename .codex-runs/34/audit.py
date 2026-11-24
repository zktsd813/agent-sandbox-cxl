"""Audit private build material, final patch/source, tests and bundle identities."""
from pathlib import Path
import hashlib,json,os,re,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg4';old=Path('/home/ijkim/agent-sandbox-cxl-wt/33/implementation/virtual_machine/.local');b=m/'bundle'
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
r={};compared=0;shared=[];symlinks=[]
for tree,previous in [(m/'fc',old/'metal/20261124-bg3/fc'),*((v/'.local'/n,old/n) for n in ['rust','cargo','musl'])]:
 for p in tree.rglob('*'):
  if p.is_symlink():
   if str(p.resolve()).startswith(str(old)):symlinks.append(str(p))
  elif p.is_file():
   q=previous/p.relative_to(tree)
   if q.is_file() and not q.is_symlink():
    compared+=1
    if os.path.samefile(p,q):shared.append(str(p))
assert not shared and not symlinks,(shared,symlinks)
r.update(compared_build_files=compared,shared_build_inodes=len(shared),symlinks_to_33=len(symlinks))
names=re.findall(r'^\+\+\+ b/(\S+)',(v/'firecracker.patch').read_text(),re.M)
assert all((m/'fc-roundtrip'/n).read_bytes()==(m/'fc'/n).read_bytes() for n in names)
r['changed_fc_files']=[n for n in names if (m/'fc'/n).read_bytes()!=(old/'metal/20261124-bg3/fc'/n).read_bytes()]
assert r['changed_fc_files']==['src/vmm/src/cxl_ram.rs','src/vmm/src/dsa.rs','src/vmm/src/ept_tier.rs']
r['actual_fc_source_sha256']={n:sha(m/'fc'/n) for n in r['changed_fc_files']}
manifest=json.loads((b/'manifest.json').read_text())
assert all(sha(v/n)==h==sha(m/'code'/n) for n,h in manifest['source_hashes'].items())
assert sha(b/'firecracker')==sha(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker')
r['source_patch_binary_manifest_equal']=True
r['artifacts']={n:sha(b/n) for n in ['firecracker','manifest.json','l2-vmlinux','shared-probe']}
r['local_raw_hardlinks']={p.name:os.path.samefile(p,old/'metal/20261124-bg3/bundle'/p.name) for p in b.glob('*.raw')}
assert len(r['local_raw_hardlinks'])==3 and all(r['local_raw_hardlinks'].values())
for label in ['local','remote']:
 lines=Path(f'.codex-runs/34/{label}-sha256-check.log').read_text().splitlines()
 assert len(lines)==74 and all(x.endswith(': OK') for x in lines),(label,lines[-5:])
 r[label+'_deployment_sha256_checks']=len(lines)
assert subprocess.run(['git','diff','--quiet','HEAD','--','implementation/virtual_machine/kvm-dax-state.patch']).returncode==0
r['host_kernel_patch_unchanged']=True
r['no_new_privs']='NoNewPrivs:\t1' in Path('/proc/self/status').read_text();r['cpus']=sorted(os.sched_getaffinity(0));r['nice']=os.getpriority(os.PRIO_PROCESS,0)
assert r['no_new_privs'] and r['cpus']==list(range(24,32)) and r['nice']==19
r['tests']=json.loads(Path('.codex-runs/34/test-summary.json').read_text())
assert r['tests']['full_exit']==0 and Path('.codex-runs/34/build-exit-code').read_text().strip()=='0'
r['patch_roundtrip']=json.loads(Path('.codex-runs/34/patch-check.json').read_text())
Path('.codex-runs/34/final-audit.json').write_text(json.dumps(r,indent=2)+'\n');print(json.dumps(r,indent=2))
