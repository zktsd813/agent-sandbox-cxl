from pathlib import Path
import hashlib,json,shutil,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg';remote='bud04:/home/ijkim/agent-sandbox-cxl-metal/bg-20261124/'
code=m/'code';code.mkdir(exist_ok=True)
for name in subprocess.check_output(['git','ls-files','implementation/virtual_machine'],text=True).splitlines():
 p=Path(name).resolve();target=code/p.relative_to(v);target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,target)
subprocess.run(['rsync','-a',str(code),remote],check=True)
# Existing remote raw images were reused inside bud04; never transfer/rewrite them.
subprocess.run(['rsync','-a','--exclude=*.raw',str(m/'bundle')+'/',remote+'bundle/'],check=True)
subprocess.run(['scp','-q',str(Path('.codex-runs/31d/stock-guest.py').resolve()),remote+'stock-guest.py'],check=True)
rows=[]
for folder in ['code','bundle']:
 for p in sorted((m/folder).rglob('*')):
  if not p.is_file():continue
  h=hashlib.sha256()
  with p.open('rb') as f:
   for x in iter(lambda:f.read(1<<20),b''):h.update(x)
  rows.append(f'{h.hexdigest()}  {p.relative_to(m)}\n')
(m/'deployment-SHA256SUMS').write_text(''.join(rows));shutil.copy2(m/'deployment-SHA256SUMS',Path('.codex-runs/31d/deployment-SHA256SUMS'))
subprocess.run(['scp','-q',str(m/'deployment-SHA256SUMS'),remote+'deployment-SHA256SUMS'],check=True)
subprocess.run(['ssh','-o','BatchMode=yes','bud04','cd /home/ijkim/agent-sandbox-cxl-metal/bg-20261124 && nice -n 19 numactl --physcpubind=24-31 --membind=0 sha256sum --check deployment-SHA256SUMS'],check=True)
print('verified',len(rows),'files')
