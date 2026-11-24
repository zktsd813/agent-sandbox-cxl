from pathlib import Path
import hashlib,json,os,re,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg';e=Path('.codex-runs/31d')
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for x in iter(lambda:f.read(1<<20),b''):h.update(x)
 return h.hexdigest()
log=(e/'build-test.log').read_text();names=re.findall(r'^test (\S+) \.\.\. ok$',log,re.M)
assert 'FAILED (' not in log and 'test result: FAILED' not in log
result={'tests':dict(python=int(re.search(r'Ran (\d+) tests',log)[1]),rust_executions=len(names),rust_unique=len(set(names)),failed=0,full_exit=0),
 'artifacts':{str(p.relative_to(m/'bundle')):sha(p) for p in [m/'bundle/firecracker',*(m/'bundle/modules').glob('*.ko')]},
 'source_hashes':{n:sha(v/n) for n in ['firecracker.patch','kvm-dax-state.patch','shared_probe.c']}}
manifest=json.loads((m/'bundle/manifest.json').read_text())
assert all(sha(v/n)==h for n,h in manifest['source_hashes'].items())
assert all(sha(m/'bundle'/n)==h for n,h in manifest['artifacts'].items())
result['manifest_sources_artifacts_match']=True
roundtrip=json.loads((e/'patch-check.json').read_text())
assert all(sha(Path(r['source'])/n)==h for r in roundtrip.values() for n,h in r['files'].items())
result['patch_roundtrip_final_sources_match']=True
pairs=[('rust','30e','rust'),('cargo','30e','cargo'),('musl','30e','musl'),('build07-linux','30e','build07-linux'),('metal/20261124-bg/fc','31a','metal/20261124-merged2/fc'),('metal/20261124-bg/guest-build','31c','metal/20261124-numa/guest-build')]
count=0;shared=[]
for target,worktree,source in pairs:
 old=Path('/home/ijkim/agent-sandbox-cxl-wt')/worktree/'implementation/virtual_machine/.local'/source
 for parent,dirs,files in os.walk(v/'.local'/target):
  for name in files:
   p=Path(parent)/name;q=old/p.relative_to(v/'.local'/target)
   if not p.is_symlink() and p.is_file() and not q.is_symlink() and q.is_file():
    count+=1
    if os.path.samefile(p,q):shared.append(str(p))
assert not shared
result['build_material_copy']={'regular_pairs':count,'shared_inodes':shared}
result['fc_version']=subprocess.check_output([m/'bundle/firecracker','--version'],text=True)
result['file']=subprocess.check_output(['file',m/'bundle/firecracker'],text=True)
result['proc_status']=[l for l in Path('/proc/self/status').read_text().splitlines() if l.startswith(('NoNewPrivs:','Cpus_allowed_list:','Mems_allowed_list:'))]
result['numa_policy']=subprocess.check_output(['numactl','--show'],text=True).splitlines()
result['nice']=os.getpriority(os.PRIO_PROCESS,0)
(e/'checks-summary.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2))
