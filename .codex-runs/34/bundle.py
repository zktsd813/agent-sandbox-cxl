"""Reuse 33 assets; regenerate only Firecracker, manifest and checksum files."""
from pathlib import Path
import hashlib,json,os,shutil,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg4';old=Path('/home/ijkim/agent-sandbox-cxl-wt/33/implementation/virtual_machine/.local/metal/20261124-bg3')
b=m/'bundle';code=m/'code'
cache={}
def sha(p):
 stat=p.stat();key=(stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns)
 if key in cache:return cache[key]
 h=hashlib.sha256()
 with p.open('rb') as f:
  for data in iter(lambda:f.read(1<<20),b''):h.update(data)
 cache[key]=h.hexdigest();return cache[key]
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
# Finalize after release build is complete.
if '--finish' not in __import__('sys').argv:
 print('Prepared unchanged bundle assets and current code; binary/manifest await final build.');raise SystemExit
shutil.copy2(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker',b/'firecracker')
manifest=json.loads((old/'bundle/manifest.json').read_text())
manifest['base_inputs_34']={n:sha(old/'bundle'/n) for n in ['firecracker','manifest.json']}
manifest['source_hashes']={n:sha(v/n) for n in manifest['source_hashes']}
manifest['artifacts']={str(p.relative_to(b)):sha(p) for p in sorted(b.rglob('*')) if p.is_file() and p.name not in ['manifest.json','SHA256SUMS']}
manifest['inputs']={n:{'path':str(b/n),'sha256':sha(b/n)} for n in manifest['inputs']}
manifest['experiment']='34 fixed promotion arena and DSA mismatch diagnostics'
manifest['rebuild']='Only Firecracker rebuilt from 33 + 34 patch. Guest kernel/config, initramfs, probes, KVM and raw reused byte-identical.'
manifest['code_commit']=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
manifest['code_state']='34 source changes identified by source_hashes; see local codex34-dsa-mismatch commit'
manifest['source_manifest_sha256']=sha(old/'bundle/manifest.json')
(b/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
(b/'SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.relative_to(b)}\n' for p in sorted(b.rglob('*')) if p.is_file() and p.name!='SHA256SUMS'))
files=[p for tree in [code,b] for p in tree.rglob('*') if p.is_file()]
(m/'deployment-SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.relative_to(m)}\n' for p in sorted(files)))
Path('.codex-runs/34/deployment-SHA256SUMS').write_bytes((m/'deployment-SHA256SUMS').read_bytes())
reuse={str(p.relative_to(b)):dict(sha256=sha(p),same_as_33=sha(p)==sha(old/'bundle'/p.relative_to(b)),hardlink=os.path.samefile(p,old/'bundle'/p.relative_to(b))) for p in b.rglob('*') if p.is_file()}
assert all(x['hardlink'] for n,x in reuse.items() if n.endswith('.raw'))
assert [n for n,x in sorted(reuse.items()) if not x['same_as_33']]==['SHA256SUMS','firecracker','manifest.json']
Path('.codex-runs/34/bundle-reuse.json').write_text(json.dumps(reuse,indent=2)+'\n')
print(f'Bundle ready: {len(reuse)} assets, {len(files)} deployment hashes; only 3 assets changed.')
