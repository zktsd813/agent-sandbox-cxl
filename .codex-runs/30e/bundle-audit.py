from pathlib import Path
import hashlib,json,subprocess,tempfile,shutil
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-numa';b=m/'bundle';old=Path('/home/ijkim/agent-sandbox-cxl-wt/29/implementation/virtual_machine/.local/metal/20261124-merged2/bundle')
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for x in iter(lambda:f.read(1<<20),b''):h.update(x)
 return h.hexdigest()
rows=[]
for p in sorted(b.rglob('*')):
 if not p.is_file():continue
 name=p.relative_to(b);q=old/name;new=sha(p);previous=sha(q) if q.exists() else None
 same=previous==new
 if same:shutil.copy2(q,p)
 rows.append(dict(file=str(name),previous_sha256=previous,sha256=new,reused_byte_identical=same,source=str(q) if same else None))
(m/'bundle-reuse.json').write_text(json.dumps(rows,indent=2)+'\n')
# Unchanged kernel/config/raw images/tools/traces must retain the previous bytes.
required=['l2-vmlinux','guest.config','heavy.json','page-hash','metal-probe']+[p.name for p in old.glob('*.raw')]+[str(p.relative_to(old)) for p in (old/'traces').glob('*')]
assert all(next(r for r in rows if r['file']==n)['reused_byte_identical'] for n in required)
archives=[]
for archive in sorted(b.glob('*-initramfs.cpio')):
 with tempfile.TemporaryDirectory(dir=m) as d:
  root=Path(d)
  with archive.open('rb') as f:subprocess.run(['cpio','-id','--quiet','--no-absolute-filenames'],cwd=root,stdin=f,check=True)
  for source,dest in [(b/'shared-probe','lab/shared-probe'),(v/'swe-handoff-l2-init.sh','init'),(v/'swe-handoff-guest-run.sh','lab/swe-handoff-guest-run.sh')]:
   assert source.read_bytes()==(root/dest).read_bytes(),dest
  archives.append(dict(archive=archive.name,sha256=sha(archive),contents_verified=True))
(m/'guest-evidence.json').write_text(json.dumps(archives,indent=2)+'\n')
print(json.dumps(dict(files=len(rows),reused=[r['file'] for r in rows if r['reused_byte_identical']],changed=[r['file'] for r in rows if not r['reused_byte_identical']],guest_archives=archives),indent=2))
