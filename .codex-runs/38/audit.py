"""Audit the delivered CPU-saving source, unchanged protected code and artifacts."""
from pathlib import Path
import hashlib,json,os,re,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261125-bg7';fc=m/'fc'
old=Path('/home/ijkim/agent-sandbox-cxl-wt/36/implementation/virtual_machine/.local/metal/20261124-bg5')
runs=Path('.codex-runs/38');cache={}
def sha(p):
 stat=p.stat();key=(stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns)
 if key not in cache:
  h=hashlib.sha256()
  with p.open('rb') as f:
   for data in iter(lambda:f.read(1<<20),b''):h.update(data)
  cache[key]=h.hexdigest()
 return cache[key]
changed=[]
for p in (fc/'src').rglob('*'):
 if p.is_file():
  q=old/'fc'/p.relative_to(fc)
  if not q.exists() or sha(p)!=sha(q):changed.append(str(p.relative_to(fc)))
expected=['cpu_time.rs','cxl_ram.rs','dsa.rs','ept_adopt.rs','ept_tier.rs','lib.rs','noncoherent.rs','persist.rs']
assert sorted(changed)==['src/vmm/src/'+n for n in expected],changed
assert subprocess.run(['git','diff','--quiet','HEAD','--','implementation/virtual_machine/kvm-dax-state.patch']).returncode==0
protected=[]
for folder in ['src/vmm/src/devices/virtio/block']:
 for p in (fc/folder).rglob('*'):
  if p.is_file():assert sha(p)==sha(old/'fc'/p.relative_to(fc));protected.append(str(p.relative_to(fc)))
for name in ['shared_probe.c','guest-init.sh','swe-handoff-guest-run.sh']:
 assert sha(v/name)==sha(old/'code'/name);protected.append(name)
s=(fc/'src/vmm/src/ept_tier.rs').read_text();s=s[s.index('pub(crate) fn bg_promote_event'):]
order=['self.pause_vm_inner()','crate::noncoherent::collect(vm)','chunk.install(','kernel(vm,chunk.chunk,1,false)','chunk.verify_copy()','chunk.commit()','self.resume_vm()']
positions=[s.index(k) for k in order];assert positions==sorted(positions)
manifest=json.loads((m/'bundle/manifest.json').read_text())
assert all(sha(v/name)==sha(m/'code'/name)==digest for name,digest in manifest['source_hashes'].items())
assert manifest['fc_source_hashes']=={name:sha(fc/name) for name in changed}
assert sha(m/'bundle/firecracker')==sha(fc/'build/cargo_target/x86_64-unknown-linux-musl/release/firecracker')
assert all((m/'fc-roundtrip'/name).read_bytes()==(fc/name).read_bytes() for name in re.findall(r'^\+\+\+ b/(\S+)',(v/'firecracker.patch').read_text(),re.M))
checks={}
for label in ['local','remote']:
 lines=(runs/f'{label}-sha256-check.log').read_text().splitlines()
 assert len(lines)==74 and all(line.endswith(': OK') for line in lines),(label,len(lines),lines[-2:])
 checks[label]=len(lines)
resources=dict(cpus=sorted(os.sched_getaffinity(0)),nice=os.getpriority(os.PRIO_PROCESS,0),no_new_privs='NoNewPrivs:\t1' in Path('/proc/self/status').read_text(),anonymous_policy=[line for line in Path('/proc/self/numa_maps').read_text().splitlines() if 'heap' in line or 'stack' in line])
assert resources['cpus']==list(range(24,32)) and resources['nice']==19 and resources['no_new_privs'],resources
assert any('bind:0' in line for line in resources['anonymous_policy']),resources
result=dict(base='ec72110',branch=subprocess.check_output(['git','branch','--show-current'],text=True).strip(),changed_fc_source={name:sha(fc/name) for name in changed},protected_files_unchanged=protected,bg_commit_order=order,kvm_patch_unchanged=True,source_patch_binary_manifest_equal=True,sha256_checks=checks,resources=resources,private_copy=json.loads((runs/'private-audit.json').read_text()),tests=json.loads((runs/'test-summary.json').read_text()),artifacts={name:sha(m/'bundle'/name) for name in ['firecracker','metal-probe','manifest.json']})
(runs/'final-audit.json').write_text(json.dumps(result,indent=2)+'\n')
print('Audit passed:',len(changed),'source changes;',len(protected),'protected files unchanged; 74+74 SHA256; private inodes; pinned bind0 nice19 NoNewPrivs1')
