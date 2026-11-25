"""Final source/binary/bundle, private inode and resource-policy audit."""
from pathlib import Path
import hashlib,json,os,re,subprocess,sys
repo=Path.cwd();v=repo/'implementation/virtual_machine';m=v/'.local/metal/20261125-bg6';here=repo/'.codex-runs/37'
old=Path('/home/ijkim/agent-sandbox-cxl-wt/36/implementation/virtual_machine/.local')
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
assert subprocess.check_output(['git','branch','--show-current'],text=True).strip()=='codex37-dsa-corrupt'
subprocess.run(['git','merge-base','--is-ancestor','ec72110','HEAD'],check=True)
assert (here/'build-test.exit').read_text().strip()=='0'
assert (here/'firecracker-build.exit').read_text().strip()=='0'
log=(here/'build-test.log').read_text();names=re.findall(r'^test (\S+) \.\.\. ok$',log,re.M)
tests=dict(python=int(re.search(r'Ran (\d+) tests',log)[1]),rust_executions=len(names),rust_unique=len(set(names)),rust_failed=len(re.findall(r'test result: FAILED',log)),tests=sorted(set(names)),full_exit=0)
assert tests['rust_failed']==0
for part in ['test_drain_retries_interrupted_wait_with_partial_cq','test_drain_real_reads_publish_all_cqes_before_return','test_prepare_save_read_publishes_data_dirty_bit_and_used_ring','ept_leaf_proof_checks_every_present_pfn_and_rejects_hidden_pagemap']:
 assert any(n.endswith('::'+part) for n in names),part
(here/'test-summary.json').write_text(json.dumps(tests,indent=2)+'\n')
manifest=json.loads((m/'bundle/manifest.json').read_text())
assert all(sha(v/name)==value for name,value in manifest['source_hashes'].items())
code=[p for p in (m/'code').rglob('*') if p.is_file()]
assert all(sha(p)==sha(v/p.relative_to(m/'code')) for p in code)
patches=json.loads((here/'patch-check.json').read_text())
for label,source in [('fc',m/'fc'),('kvm',v/'.local/37-kvm/source')]:
 assert all(sha(source/name)==value for name,value in patches[label]['files'].items()),label
binary=m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker'
assert sha(binary)==sha(m/'bundle/firecracker')
blob=binary.read_bytes()
for marker in [b'METAL_EPT_HVA_CHECK_JSON',b'METAL_EPT_HVA_MISMATCH',b'METAL_BLOCK_IO_JSON',b'METAL_BLOCK_DRAIN_RETRY_JSON']:
 assert marker in blob,marker
for p in (m/'bundle').glob('*-initramfs.cpio'):
 with p.open('rb') as stream:
  result=subprocess.run(['cpio','-i','--to-stdout','--quiet','lab/swe-handoff-guest-run.sh'],stdin=stream,capture_output=True,check=True)
 assert result.stdout==(v/'swe-handoff-guest-run.sh').read_bytes(),p.name
pairs=0;shared=[];foreign=[]
for before,after in [(old/'rust',v/'.local/rust'),(old/'cargo',v/'.local/cargo'),(old/'musl',v/'.local/musl'),(old/'metal/20261124-bg5/fc',m/'fc')]:
 for p in before.rglob('*'):
  q=after/p.relative_to(before)
  if p.is_file() and not p.is_symlink() and q.is_file() and not q.is_symlink():
   pairs+=1
   if os.path.samefile(p,q):shared.append(str(q))
 for q in after.rglob('*'):
  if q.is_symlink() and q.exists() and '/agent-sandbox-cxl-wt/' in str(q.resolve()) and not str(q.resolve()).startswith(str(repo)+'/'):
   foreign.append(str(q))
assert not shared and not foreign,(shared,foreign)
sys.path.insert(0,str(v));import metal_build
modules=metal_build.audit(v/'.local/37-kvm')
assert modules==json.loads((here/'module-evidence.json').read_text())
root=(here/'root-run.sh').read_text()
assert all(info['srcversion'] in root for info in modules.values())
for name in modules:
 assert sha(v/'.local/37-kvm/modules'/name)==sha(m/'bundle/modules'/name)
subprocess.run(['bash','-n',str(here/'root-run.sh')],check=True)
result=dict(branch='codex37-dsa-corrupt',base='ec72110',code_commit=manifest['code_commit'],binary_sha256=sha(binary),manifest_sha256=sha(m/'bundle/manifest.json'),
 fc_patch_sha256=sha(v/'firecracker.patch'),kvm_patch_sha256=sha(v/'kvm-dax-state.patch'),code_files=len(code),bundle_files=sum(p.is_file() for p in (m/'bundle').rglob('*')),
 private_copy=dict(regular_pairs=pairs,shared_inodes=shared,foreign_material_symlinks=foreign),modules=modules,
 tests={k:value for k,value in tests.items() if k!='tests'},nice=os.getpriority(os.PRIO_PROCESS,0),
 proc_status=[line for line in Path('/proc/self/status').read_text().splitlines() if line.startswith(('NoNewPrivs:','Cpus_allowed_list:','Mems_allowed_list:'))],
 numa_policy=subprocess.run(['numactl','--show'],capture_output=True,text=True,check=True).stdout.splitlines())
assert result['nice']==19
(here/'final-audit.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps(result,indent=2))
