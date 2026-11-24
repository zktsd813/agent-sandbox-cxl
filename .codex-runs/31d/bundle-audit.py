from pathlib import Path
import hashlib,json,os,shutil,subprocess,tempfile
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg';b=m/'bundle';old=Path('/home/ijkim/agent-sandbox-cxl-wt/30e/implementation/virtual_machine/.local/metal/20261124-numa/bundle')
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for x in iter(lambda:f.read(1<<20),b''):h.update(x)
 return h.hexdigest()
for p in b.glob('*.raw'):
 if p.is_symlink():p.unlink();os.link(old/p.name,p)
manifest=json.loads((b/'manifest.json').read_text());manifest['reference_images']=False
manifest['readonly_raw_reuse']='unchanged raw images hardlinked from read-only 30e bundle; Metal.boot drives is_read_only=True'
manifest['source_hashes']={n:sha(v/n) for n in manifest['source_hashes']}
manifest['artifacts']={str(p.relative_to(b)):sha(p) for p in sorted(b.rglob('*')) if p.is_file() and p.name not in ['manifest.json','SHA256SUMS']}
(b/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
(b/'SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.relative_to(b)}\n' for p in sorted(b.rglob('*')) if p.is_file() and p.name!='SHA256SUMS'))
rows=[]
for p in sorted(b.rglob('*')):
 if not p.is_file():continue
 q=old/p.relative_to(b);new=sha(p);previous=sha(q) if q.exists() else None;same=previous==new
 if same and p.suffix!='.raw':shutil.copy2(q,p)
 rows.append(dict(file=str(p.relative_to(b)),previous_sha256=previous,sha256=new,reused_byte_identical=same,source=str(q) if same else None,hardlink=same and os.path.samefile(q,p)))
(m/'bundle-reuse.json').write_text(json.dumps(rows,indent=2)+'\n')
archives=[]
for p in b.glob('*-initramfs.cpio'):
 with tempfile.TemporaryDirectory(dir=m) as d:
  with p.open('rb') as f:subprocess.run(['cpio','-id','--quiet','--no-absolute-filenames'],cwd=d,stdin=f,check=True)
  for source,dest in [(b/'shared-probe','lab/shared-probe'),(v/'swe-handoff-l2-init.sh','init'),(v/'swe-handoff-guest-run.sh','lab/swe-handoff-guest-run.sh')]:assert source.read_bytes()==(Path(d)/dest).read_bytes()
  archives.append(dict(archive=p.name,sha256=sha(p),contents_verified=True))
Path('.codex-runs/31d/guest-evidence.json').write_text(json.dumps(archives,indent=2)+'\n')
shutil.copy2(m/'bundle-reuse.json',Path('.codex-runs/31d/bundle-reuse.json'))
print(json.dumps(dict(files=len(rows),reused=[r['file'] for r in rows if r['reused_byte_identical']],changed=[r['file'] for r in rows if not r['reused_byte_identical']]),indent=2))
