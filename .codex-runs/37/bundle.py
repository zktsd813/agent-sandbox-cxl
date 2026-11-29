"""Reuse bg5 assets; change FC, diagnostic initramfs files and debug KVM pair only."""
from pathlib import Path
import json,os,shutil,subprocess,sys,tempfile
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261125-bg6';b=m/'bundle';code=m/'code'
old=Path('/home/ijkim/agent-sandbox-cxl-wt/36/implementation/virtual_machine/.local/metal/20261124-bg5')
cache={}
if not b.exists():
 b.mkdir()
 for p in (old/'bundle').rglob('*'):
  q=b/p.relative_to(old/'bundle')
  if p.is_dir():q.mkdir(exist_ok=True)
  elif p.suffix=='.raw':os.link(p,q)
  else:shutil.copy2(p,q)
if not code.exists():shutil.copytree(old/'code',code)
for p in code.rglob('*'):
 if p.is_file():
  source=v/p.relative_to(code)
  if source.is_file():shutil.copy2(source,p)
  else:p.unlink()
# Preserve all cpio input mtimes, content and modes except the revised controller.
sys.path.insert(0,str(v));import lab
for p in sorted((old/'bundle').glob('*-initramfs.cpio')):
 with tempfile.TemporaryDirectory(dir=m,prefix='initrd-') as tmp:
  tree=Path(tmp)
  with p.open('rb') as stream:
   subprocess.run(['cpio','-idm','--quiet','--no-absolute-filenames','--no-preserve-owner'],cwd=tree,stdin=stream,check=True)
  shutil.copy2(v/'swe-handoff-guest-run.sh',tree/'lab/swe-handoff-guest-run.sh')
  lab.pack_initramfs(tree,b/p.name)
for name in ['kvm.ko','kvm-intel.ko']:
 shutil.copy2(v/'.local/37-kvm/modules'/name,b/'modules'/name)
if '--finish' not in sys.argv:
 print('Prepared bg6 assets/code; final binary and manifest await release build.');raise SystemExit
shutil.copy2(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker',b/'firecracker')
manifest=json.loads((old/'bundle/manifest.json').read_text())
manifest.pop("source_hashes", None)
manifest['code_commit']=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
manifest['experiment']='37 diagnose guest disk corruption after DSA promotion; collect block I/O timing'
manifest.pop('merge_parents',None)
manifest['base_commit']='ec72110'
manifest['busybox_required_applets']=sorted(set(manifest['busybox_required_applets'])|{'ls','find','sort','head','wc'})
manifest['artifacts'] = sorted(str(p.relative_to(b)) for p in b.rglob('*') if p.is_file() and p.name != 'manifest.json')
(b/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
print(b)
