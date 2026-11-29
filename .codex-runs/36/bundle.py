"""Reuse 34 assets; regenerate only Firecracker and the manifest."""
from pathlib import Path
import json,os,shutil,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg5';old=Path('/home/ijkim/agent-sandbox-cxl-wt/34/implementation/virtual_machine/.local/metal/20261124-bg4')
b=m/'bundle';code=m/'code'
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
# Finalize after release build is complete.
if '--finish' not in __import__('sys').argv:
 print('Prepared unchanged bundle assets and current code; binary/manifest await final build.');raise SystemExit
shutil.copy2(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker',b/'firecracker')
manifest=json.loads((old/'bundle/manifest.json').read_text())
manifest['experiment']='36 fixed DSA staging arena and diagnostics + serial resume kick and UART diagnostics'
manifest['code_commit']=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
manifest['artifacts'] = sorted(str(p.relative_to(b)) for p in b.rglob('*') if p.is_file() and p.name != 'manifest.json')
(b/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
print(b)
