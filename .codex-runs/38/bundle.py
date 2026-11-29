"""Reuse 36 inputs; rebuild only Firecracker and the DSA flush probe."""
from pathlib import Path
import json,os,shutil,subprocess,sys
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261125-bg7'
old=Path('/home/ijkim/agent-sandbox-cxl-wt/36/implementation/virtual_machine/.local/metal/20261124-bg5')
b=m/'bundle';code=m/'code'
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
if '--finish' not in sys.argv:
 print('Prepared 36 bundle inputs and current code; final binaries await test/build.');raise SystemExit
shutil.copy2(m/'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker',b/'firecracker')
subprocess.run(['gcc','-O2','-Wall','-Wextra','-Werror','-static',str(v/'metal_probe.c'),'-o',str(b/'metal-probe')],check=True)
manifest=json.loads((old/'bundle/manifest.json').read_text())
manifest['experiment']='38 CPU core-seconds, DSA demotion/flush and sleep completion wait'
manifest['code_commit']=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
manifest['base_38']='ec72110'
manifest['artifacts'] = sorted(str(p.relative_to(b)) for p in b.rglob('*') if p.is_file() and p.name != 'manifest.json')
(b/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
print(b)
