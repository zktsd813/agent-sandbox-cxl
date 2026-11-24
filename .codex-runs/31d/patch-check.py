from pathlib import Path
import hashlib,json,re,shutil,subprocess
v=Path('implementation/virtual_machine').resolve();e=Path('.codex-runs/31d').resolve()
result={}
for label,patch,src,original in [
 ('fc',v/'firecracker.patch',v/'.local/metal/20261124-bg/fc',v/'.local/metal/20261124-bg/fc'),
 ('kvm',v/'kvm-dax-state.patch',v/'.local/31d-kvm/source',v/'.local/31d-kvm/source')]:
 names=re.findall(r'^\+\+\+ b/(\S+)',patch.read_text(),re.M)
 clean=v/'.local/metal/20261124-bg'/f'{label}-pristine';shutil.rmtree(clean,ignore_errors=True);clean.mkdir()
 for name in names:
  p=clean/name;p.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(original/name,p)
 def run(tree,*flags):
  p=subprocess.run(['patch','--fuzz=0','-p1','-d',str(tree),'-i',str(patch),*flags],text=True,capture_output=True)
  with (e/f'{label}-patch.log').open('a') as f:f.write(p.stdout+p.stderr)
  assert p.returncode==0,(label,p.stdout,p.stderr)
 run(clean,'--reverse')
 diff=[]
 for name in names:
  a=clean/name;b=src/name
  p=subprocess.run(['diff','-U0' if label=='kvm' else '-u','--label','a/'+name if a.exists() else '/dev/null','--label','b/'+name,str(a) if a.exists() else '/dev/null',str(b)],capture_output=True)
  assert p.returncode in (0,1);diff.append((f'diff --git a/{name} b/{name}\n'.encode() if label=='kvm' and p.stdout else b'')+p.stdout)
 patch.write_bytes(b''.join(diff).replace(b'\n \n',b'\n\n'))
 # The real build source is returned to pristine, then apply/reverse/apply.
 hashes={name:hashlib.sha256((src/name).read_bytes()).hexdigest() for name in names}
 for flags in [('--reverse','--dry-run'),('--reverse',),('--dry-run',),(),('--reverse',),(),('--reverse','--dry-run')]:run(src,*flags)
 assert all(hashlib.sha256((src/n).read_bytes()).hexdigest()==h for n,h in hashes.items())
 result[label]={'source':str(src),'files':hashes,'sequence':'reverse dry-run/reverse/apply dry-run/apply/reverse/apply/reverse dry-run; fuzz=0'}
 if label=='kvm':
  manifest=json.loads((v/'kvm-dax-source.json').read_text())
  assert all(hashes[n]==i['patched_sha256'] for n,i in manifest['files'].items())
(e/'patch-check.json').write_text(json.dumps(result,indent=2)+'\n')
