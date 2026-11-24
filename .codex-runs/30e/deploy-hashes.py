from pathlib import Path
import hashlib,subprocess
m=Path('implementation/virtual_machine/.local/metal/20261124-numa').resolve()
rows=[]
for d in ['code','bundle']:
 for p in sorted((m/d).rglob('*')):
  if not p.is_file():continue
  h=hashlib.sha256()
  with p.open('rb') as f:
   for chunk in iter(lambda:f.read(1<<20),b''):h.update(chunk)
  rows.append(f'{h.hexdigest()}  {p.relative_to(m)}\n')
(m/'deployment-SHA256SUMS').write_text(''.join(rows))
subprocess.run(['scp','-q',m/'deployment-SHA256SUMS','bud04:/home/ijkim/agent-sandbox-cxl-metal/numa-20261124/deployment-SHA256SUMS'],check=True)
print(len(rows),'files')
subprocess.run(['ssh','-o','BatchMode=yes','bud04','cd /home/ijkim/agent-sandbox-cxl-metal/numa-20261124 && nice -n 19 numactl --physcpubind=24-31 --membind=0 sha256sum --check deployment-SHA256SUMS'],check=True)
