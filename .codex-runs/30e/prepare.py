from pathlib import Path
import re, subprocess, shutil, hashlib, json
root=Path.cwd(); v=root/'implementation/virtual_machine'; local=v/'.local'; out=local/'metal/20261124-numa';out.mkdir(exist_ok=True)
def show(ref,name):return subprocess.check_output(['git','show',ref+':implementation/virtual_machine/'+name])
fc=local/'metal/20261124-merged2/fc'
base=show('3181d9f','firecracker.patch');c=show('codex30c-fc-pool','firecracker.patch');a=show('codex30a-acpi','firecracker.patch')
assert a.endswith(base)
(out/'base.patch').write_bytes(base);(out/'30c.patch').write_bytes(c);(out/'30a-acpi.patch').write_bytes(a[:-len(base)])
def patch(file,*args):subprocess.run(['patch','--fuzz=0','-p1','-d',str(fc),'-i',str(file),*args],check=True)
patch(out/'base.patch','--reverse')
# Save the pristine patch targets only; all upstream differences derive from this tree.
paths=re.findall(rb'^\+\+\+ b/(\S+)',a+c,re.M); names=sorted(set(p.decode() for p in paths))
clean=out/'patch-base';clean.mkdir(exist_ok=True)
for name in names:
 p=fc/name
 if p.exists():
  dest=clean/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,dest)
patch(out/'30c.patch');patch(out/'30a-acpi.patch')
parts=[]
for name in names:
 old=clean/name;new=fc/name
 args=['diff','-u','--label','a/'+name if old.exists() else '/dev/null','--label','b/'+name,str(old) if old.exists() else '/dev/null',str(new)]
 p=subprocess.run(args,stdout=subprocess.PIPE);assert p.returncode in (0,1);parts.append(p.stdout)
(v/'firecracker.patch').write_bytes(b''.join(parts))
patch(v/'firecracker.patch','--reverse');patch(v/'firecracker.patch','--dry-run');patch(v/'firecracker.patch');patch(v/'firecracker.patch','--reverse','--dry-run')
print('C then ACPI delta regenerated; apply/reverse/apply dry run fuzz0 OK')
