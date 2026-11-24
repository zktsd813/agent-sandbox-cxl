from pathlib import Path
import hashlib,json,os,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg2';b=m/'bundle';old=v.parents[1].parent/'31d/implementation/virtual_machine/.local';result={}
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for x in iter(lambda:f.read(1<<20),b''):h.update(x)
 return h.hexdigest()
manifest=json.loads((b/'manifest.json').read_text())
assert all(sha(v/n)==h for n,h in manifest['source_hashes'].items())
assert all(sha(m/'code'/n)==h for n,h in manifest['source_hashes'].items())
assert sha(b/'firecracker')==sha(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker')
result['source_artifact_manifest_equal']=True;result['firecracker_sha256']=sha(b/'firecracker');result['guest_kernel_sha256']=sha(b/'l2-vmlinux')
result['modules_unchanged']={p.name:sha(p)==sha(old/'metal/20261124-bg/bundle/modules'/p.name) for p in (b/'modules').glob('*.ko')};assert all(result['modules_unchanged'].values())
result['raw_hardlinks']={p.name:os.path.samefile(p,old/'metal/20261124-bg/bundle'/p.name) for p in b.glob('*.raw')};assert len(result['raw_hardlinks'])==3 and all(result['raw_hardlinks'].values())
result['shared_build_inodes']=0;count=0
for tree,previous in [(m/'fc',old/'metal/20261124-bg/fc'),(v/'.local/rust',old/'rust'),(v/'.local/cargo',old/'cargo'),(v/'.local/musl',old/'musl')]:
 for p in tree.rglob('*'):
  q=previous/p.relative_to(tree)
  if not p.is_symlink() and p.is_file() and q.exists() and not q.is_symlink():
   count+=1
   if os.path.samefile(p,q):result['shared_build_inodes']+=1
assert result['shared_build_inodes']==0
result['compared_build_inodes']=count
result['preflight']={str(lane):{k:r[k] for k in ['ready','failures']} for lane in range(3) for r in [json.loads((m/f'preflight-lane{lane}.json').read_text())]}
assert all(x['ready'] and not x['failures'] for x in result['preflight'].values())
result['kernel_patch_unchanged']=subprocess.run(['git','diff','--quiet','--','implementation/virtual_machine/kvm-dax-state.patch']).returncode==0
result['no_new_privs']='NoNewPrivs:\t1' in Path('/proc/self/status').read_text();result['cpus']=sorted(os.sched_getaffinity(0));result['nice']=os.getpriority(os.PRIO_PROCESS,0)
assert result['no_new_privs'] and result['cpus']==list(range(24,32)) and result['nice']==19
Path('.codex-runs/32/final-audit.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2))
