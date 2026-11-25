"""Reuse 36 inputs; rebuild only Firecracker and the DSA flush probe."""
from pathlib import Path
import hashlib,json,os,shutil,subprocess,sys
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261125-bg7'
old=Path('/home/ijkim/agent-sandbox-cxl-wt/36/implementation/virtual_machine/.local/metal/20261124-bg5')
b=m/'bundle';code=m/'code';cache={}
def sha(p):
 stat=p.stat();key=(stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns)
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
if '--finish' not in sys.argv:
 print('Prepared 36 bundle inputs and current code; final binaries await test/build.');raise SystemExit
shutil.copy2(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker',b/'firecracker')
subprocess.run(['gcc','-O2','-Wall','-Wextra','-Werror','-static',str(v/'metal_probe.c'),'-o',str(b/'metal-probe')],check=True)
manifest=json.loads((old/'bundle/manifest.json').read_text())
manifest['base_inputs_38']={n:sha(old/'bundle'/n) for n in ['firecracker','metal-probe','manifest.json']}
manifest['source_hashes']={str(p.relative_to(code)):sha(p) for p in sorted(code.rglob('*')) if p.is_file()}
manifest['artifacts']={str(p.relative_to(b)):sha(p) for p in sorted(b.rglob('*')) if p.is_file() and p.name not in ['manifest.json','SHA256SUMS']}
manifest['inputs']={n:{'path':str(b/n),'sha256':sha(b/n)} for n in manifest['inputs']}
manifest['experiment']='38 CPU core-seconds, DSA demotion/flush and sleep completion wait'
manifest['rebuild']='Only Firecracker and metal-probe rebuilt; guest kernel/initrd, KVM, page-hash and raw reused from 36.'
manifest['code_commit']=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
manifest['code_state']='38 working tree when bundled; exact code/source and binary hashes identify this delivery; see codex38-cpu-saving local commit'
manifest['source_manifest_sha256']=sha(old/'bundle/manifest.json')
manifest['base_38']='ec72110'
manifest['fc_source_hashes']={str(p.relative_to(m/'fc')):sha(p) for p in sorted((m/'fc/src/vmm/src').rglob('*.rs')) if not (old/'fc'/p.relative_to(m/'fc')).exists() or sha(p)!=sha(old/'fc'/p.relative_to(m/'fc'))}
(b/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
(b/'SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.relative_to(b)}\n' for p in sorted(b.rglob('*')) if p.is_file() and p.name!='SHA256SUMS'))
files=[p for tree in [code,b] for p in tree.rglob('*') if p.is_file()]
checks=''.join(f'{sha(p)}  {p.relative_to(m)}\n' for p in sorted(files))
(m/'deployment-SHA256SUMS').write_text(checks);Path('.codex-runs/38/deployment-SHA256SUMS').write_text(checks)
reuse={str(p.relative_to(b)):dict(sha256=sha(p),same_as_36=sha(p)==sha(old/'bundle'/p.relative_to(b)),hardlink=os.path.samefile(p,old/'bundle'/p.relative_to(b))) for p in b.rglob('*') if p.is_file()}
assert all(x['hardlink'] for n,x in reuse.items() if n.endswith('.raw'))
changed=[n for n,x in sorted(reuse.items()) if not x['same_as_36']]
assert changed==['SHA256SUMS','firecracker','manifest.json','metal-probe'],changed
Path('.codex-runs/38/bundle-reuse.json').write_text(json.dumps(reuse,indent=2)+'\n')
print('Bundle ready:',len(reuse),'assets;',len(files),'deployment hashes; changed:',changed)
