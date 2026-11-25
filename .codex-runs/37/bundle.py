"""Reuse bg5 assets; change FC, diagnostic initramfs files and debug KVM pair only."""
from pathlib import Path
import hashlib,json,os,shutil,subprocess,sys,tempfile
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261125-bg6';b=m/'bundle';code=m/'code'
old=Path('/home/ijkim/agent-sandbox-cxl-wt/36/implementation/virtual_machine/.local/metal/20261124-bg5')
cache={}
def sha(p):
 st=p.stat();key=(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)
 if key not in cache:
  h=hashlib.sha256()
  with p.open('rb') as f:
   for data in iter(lambda:f.read(1<<20),b''):h.update(data)
  cache[key]=h.hexdigest()
 return cache[key]
if not b.exists():
 b.mkdir()
 for p in (old/'bundle').rglob('*'):
  q=b/p.relative_to(old/'bundle')
  if p.is_dir():q.mkdir(exist_ok=True)
  elif p.suffix=='.raw':os.link(p,q)
  else:shutil.copy2(p,q)
if not code.exists():shutil.copytree(old/'code',code)
for p in code.rglob('*'):
 if p.is_file():shutil.copy2(v/p.relative_to(code),p)
shutil.copy2(v/'test_metal_disk.py',code/'test_metal_disk.py')
# Preserve all cpio input mtimes, content and modes except the revised controller.
sys.path.insert(0,str(v));import lab
stamp=m/'guest-script.sha256'
if not stamp.exists() or stamp.read_text().strip()!=sha(v/'swe-handoff-guest-run.sh'):
 for p in sorted((old/'bundle').glob('*-initramfs.cpio')):
  with tempfile.TemporaryDirectory(dir=m,prefix='initrd-') as tmp:
   tree=Path(tmp)
   with p.open('rb') as stream:
    subprocess.run(['cpio','-idm','--quiet','--no-absolute-filenames','--no-preserve-owner'],cwd=tree,stdin=stream,check=True)
   shutil.copy2(v/'swe-handoff-guest-run.sh',tree/'lab/swe-handoff-guest-run.sh')
   for applet in ['ls','find','sort','head','wc','sha256sum','dmesg']:
    assert (tree/'bin'/applet).exists(),applet
   lab.pack_initramfs(tree,b/p.name)
 stamp.write_text(sha(v/'swe-handoff-guest-run.sh')+'\n')
for name in ['kvm.ko','kvm-intel.ko']:
 shutil.copy2(v/'.local/37-kvm/modules'/name,b/'modules'/name)
(b/'modules/SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.name}\n' for p in sorted((b/'modules').glob('*.ko'))))
if '--finish' not in sys.argv:
 print('Prepared bg6 assets/code; final binary and manifest await release build.');raise SystemExit
shutil.copy2(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker',b/'firecracker')
manifest=json.loads((old/'bundle/manifest.json').read_text())
manifest['base_inputs_37']={name:sha(old/'bundle'/name) for name in ['firecracker','manifest.json']}
manifest['source_hashes']={name:sha(v/name) for name in manifest['source_hashes']}
for name in ['build.sh','metal_report.py','kvm-dax-source.json','test_metal_disk.py']:manifest['source_hashes'][name]=sha(v/name)
manifest['artifacts']={str(p.relative_to(b)):sha(p) for p in sorted(b.rglob('*')) if p.is_file() and p.name not in ['manifest.json','SHA256SUMS']}
manifest['inputs']={name:{'path':str(b/name),'sha256':sha(b/name)} for name in manifest['inputs']}
manifest['experiment']='37: async drain completion barrier; hashes-only EPT/HVA, guest disk and block request diagnostics'
manifest['rebuild']='Firecracker musl release, read-only debug KVM ioctl modules, guest controller initramfs; guest kernel/config/probes/raw unchanged from 36.'
manifest['code_commit']=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
manifest['experiment']='37 diagnose guest disk corruption after DSA promotion; verify EPT/HVA and complete async drains'
manifest['rebuild']='Firecracker, KVM debug ioctl module pair and guest controller initramfs updated; guest kernel/config, probes and read-only raw reused byte-identical'
manifest.pop('merge_parents',None)
manifest['base_commit']='ec72110'
manifest['code_state']='37 worktree; exact production sources identified by source_hashes and committed firecracker.patch/kvm-dax-state.patch'
manifest['source_manifest_sha256']=sha(old/'bundle/manifest.json')
manifest['debug_abi']='KVM_EPT_LEAF_QUERY 0xd018aefd: 4120 bytes, CAP_SYS_ADMIN, read-only per-vCPU current-root leaf PFNs; absent=UINT64_MAX'
manifest['module_audit']=json.loads(Path('.codex-runs/37/module-evidence.json').read_text())
manifest['busybox_required_applets']=sorted(set(manifest['busybox_required_applets'])|{'ls','find','sort','head','wc'})
(b/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
(b/'SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.relative_to(b)}\n' for p in sorted(b.rglob('*')) if p.is_file() and p.name!='SHA256SUMS'))
files=[p for tree in [code,b] for p in tree.rglob('*') if p.is_file()]
(m/'deployment-SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.relative_to(m)}\n' for p in sorted(files)))
Path('.codex-runs/37/deployment-SHA256SUMS').write_bytes((m/'deployment-SHA256SUMS').read_bytes())
reuse={str(p.relative_to(b)):dict(sha256=sha(p),same_as_36=sha(p)==sha(old/'bundle'/p.relative_to(b)),hardlink=os.path.samefile(p,old/'bundle'/p.relative_to(b))) for p in b.rglob('*') if p.is_file()}
assert all(x['hardlink'] for name,x in reuse.items() if name.endswith('.raw'))
changed=[name for name,x in sorted(reuse.items()) if not x['same_as_36']]
expected={'SHA256SUMS','firecracker','manifest.json','modules/SHA256SUMS','modules/kvm-intel.ko','modules/kvm.ko'}|{p.name for p in (old/'bundle').glob('*-initramfs.cpio')}
assert set(changed)==expected,changed
Path('.codex-runs/37/bundle-reuse.json').write_text(json.dumps(reuse,indent=2)+'\n')
print(f'Bundle ready: {len(reuse)} assets, {len(files)} deployment hashes; changed={changed}')
