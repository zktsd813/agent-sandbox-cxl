"""Regenerate the existing FC patch from private source and test a fuzz=0 round trip."""
from pathlib import Path
import hashlib,re,subprocess,shutil,json
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261125-bg7';fc=m/'fc';patch=v/'firecracker.patch'
pristine=Path('/home/ijkim/agent-sandbox-cxl-wt/36/implementation/virtual_machine/.local/metal/20261124-bg5/fc-pristine')
names=set(re.findall(r'^\+\+\+ b/(\S+)',patch.read_text(),re.M));parts=[];names.add('src/vmm/src/cpu_time.rs')
# The prior patch did not touch serial.rs, so its pristine copy lives in 33/fc.
pristine_local=m/'fc-pristine';shutil.rmtree(pristine_local,ignore_errors=True);shutil.copytree(pristine,pristine_local)
for n in names:
 if not (pristine_local/n).exists() and re.search(r'^--- a/'+re.escape(n)+r'\n',patch.read_text(),re.M):
  (pristine_local/n).parent.mkdir(parents=True,exist_ok=True);shutil.copy2(pristine.parent/'fc'/n,pristine_local/n)
pristine=pristine_local
for n in sorted(names):
 a=pristine/n;b=fc/n
 r=subprocess.run(['diff','-u','--label','a/'+n if a.exists() else '/dev/null','--label','b/'+n,str(a) if a.exists() else '/dev/null',str(b)],capture_output=True)
 assert r.returncode in (0,1);parts.append(r.stdout)
patch.write_bytes(b''.join(parts).replace(b'\n \n',b'\n\n'))
scratch=m/'fc-roundtrip';shutil.rmtree(scratch,ignore_errors=True);shutil.copytree(pristine,scratch)
log=[]
for flags in [('--dry-run',),(),('--reverse','--dry-run'),('--reverse',),()]:
 r=subprocess.run(['patch','--fuzz=0','-p1','-d',str(scratch),'-i',str(patch),*flags],text=True,capture_output=True)
 log.append(r.stdout+r.stderr);assert r.returncode==0,(flags,r.stdout,r.stderr)
assert all((scratch/n).read_bytes()==(fc/n).read_bytes() for n in names)
Path('.codex-runs/38/fc-patch.log').write_text(''.join(log))
Path('.codex-runs/38/patch-check.json').write_text(json.dumps({'files':len(names),'fuzz':0,'apply_reverse_apply':True,'byte_equal':True,'patch_sha256':hashlib.sha256(patch.read_bytes()).hexdigest()},indent=2)+'\n')
print(f'{len(names)}-file patch round trip passed')
