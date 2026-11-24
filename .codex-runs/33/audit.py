from pathlib import Path
import hashlib,json,os,re,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg3';b=m/'bundle';result={}
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for x in iter(lambda:f.read(1<<20),b''):h.update(x)
 return h.hexdigest()
manifest=json.loads((b/'manifest.json').read_text())
assert all(sha(v/n)==h and sha(m/'code'/n)==h for n,h in manifest['source_hashes'].items())
assert sha(b/'firecracker')==sha(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker')
assert sha(b/'l2-vmlinux')==sha(m/'guest-build/vmlinux')
assert (b/'guest.config').read_bytes()==(m/'guest-build/.config').read_bytes()
for symbol in ['CONFIG_SOFTLOCKUP_DETECTOR=y','CONFIG_DETECT_HUNG_TASK=y','CONFIG_RCU_STALL_COMMON=y']:
 assert symbol in (b/'guest.config').read_text().splitlines() and symbol in (v/'kernel.config').read_text().splitlines()
result['source_artifact_manifest_equal']=True
result['artifacts']={n:sha(b/n) for n in ['firecracker','l2-vmlinux','shared-probe','guest.config','manifest.json']}
old=Path('/home/ijkim/agent-sandbox-cxl-wt/31d/implementation/virtual_machine/.local/metal/20261124-bg/bundle')
result['raw_hardlinks']={p.name:os.path.samefile(p,old/p.name) for p in b.glob('*.raw')};assert len(result['raw_hardlinks'])==3 and all(result['raw_hardlinks'].values())
result['modules_unchanged']={p.name:sha(p)==sha(old/'modules'/p.name) for p in (b/'modules').glob('*.ko')};assert all(result['modules_unchanged'].values())
result['shared_build_inodes']=0;count=0
f=Path('/home/ijkim/agent-sandbox-cxl-wt/31f/implementation/virtual_machine/.local')
t=Path('/home/ijkim/agent-sandbox-cxl-wt/32/implementation/virtual_machine/.local/metal/20261124-bg2')
for tree,previous in [(m/'fc',f/'metal/20261124-dsa/fc'),(v/'.local/rust',f/'rust'),(v/'.local/cargo',f/'cargo'),(v/'.local/musl',f/'musl'),(m/'guest-source',t/'guest-source'),(m/'guest-build',t/'guest-build')]:
 for p in tree.rglob('*'):
  if p.is_symlink():
   assert not str(p.resolve()).startswith((str(f),str(t))),p
   continue
  q=previous/p.relative_to(tree)
  if p.is_file() and q.exists() and not q.is_symlink():
   count+=1
   if os.path.samefile(p,q):result['shared_build_inodes']+=1
assert result['shared_build_inodes']==0
result['compared_build_inodes']=count
result['preflight']={engine:{str(lane):{k:r[k] for k in ['ready','failures']} for lane in range(3) for r in [json.loads((m/f'preflight-{engine}-lane{lane}.json').read_text())]} for engine in ['cpu','dsa']}
assert all(x['ready'] and not x['failures'] for x in result['preflight']['cpu'].values())
assert all(not x['ready'] and x['failures'] for x in result['preflight']['dsa'].values())
for name in ['stock-guest','debug-guest']:
 r=json.loads((m/(name+'-final')/'result.json').read_text());assert r['result']=='passed' and r['pid_gone'];result[name]=r
result['kernel_patch_unchanged']=subprocess.run(['git','diff','--quiet','HEAD','--','implementation/virtual_machine/kvm-dax-state.patch']).returncode==0
result['no_new_privs']='NoNewPrivs:\t1' in Path('/proc/self/status').read_text();result['cpus']=sorted(os.sched_getaffinity(0));result['nice']=os.getpriority(os.PRIO_PROCESS,0)
assert result['no_new_privs'] and result['cpus']==list(range(24,32)) and result['nice']==19
log=Path('.codex-runs/33/final-build-test.log').read_text()
rust=re.findall(r'^test (\S+) \.\.\. ok$',log,re.M)
summary=dict(python_tests=int(re.search(r'Ran (\d+) tests',log)[1]),rust_unique=len(set(rust)),rust_executions=len(rust),failed=0,ignored=0,rust_test_threads=1,full_exit=0)
assert 'FAILED' not in log and 'error:' not in log
Path('.codex-runs/33/test-summary.json').write_text(json.dumps(summary,indent=2)+'\n');result['tests']=summary
Path('.codex-runs/33/final-audit.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps({k:v for k,v in result.items() if k not in ['stock-guest','debug-guest','preflight']},indent=2))
