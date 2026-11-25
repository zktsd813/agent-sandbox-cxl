"""Regenerate full FC/KVM patches from private sources; prove fuzz=0 round trips."""
from pathlib import Path
import hashlib,json,re,shutil,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261125-bg6';here=Path('.codex-runs/37')
old=Path('/home/ijkim/agent-sandbox-cxl-wt/36/implementation/virtual_machine/.local/metal/20261124-bg5')
summary={}
for label,source,pristine,patch in [
    ('fc',m/'fc',m/'fc-pristine',v/'firecracker.patch'),
    ('kvm',v/'.local/37-kvm/source',v/'.local/37-kvm/pristine',v/'kvm-dax-state.patch')]:
    names=set(re.findall(r'^\+\+\+ b/(\S+)',patch.read_text(),re.M))
    if label=='fc':
        names.update('src/vmm/src/'+n for n in ['io_uring/mod.rs','io_uring/queue/completion.rs','devices/virtio/block/virtio/io/async_io.rs'])
        if not pristine.exists():shutil.copytree(old/'fc-pristine',pristine)
        for n in names:
            if n in {'src/vmm/src/'+n for n in ['io_uring/mod.rs','io_uring/queue/completion.rs','devices/virtio/block/virtio/io/async_io.rs']}:
                dst=pristine/n;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(old/'fc'/n,dst)
    parts=[]
    for n in sorted(names):
        a=pristine/n;b=source/n
        r=subprocess.run(['diff','-U0' if label=='kvm' else '-u','--label','a/'+n if a.exists() else '/dev/null','--label','b/'+n,str(a) if a.exists() else '/dev/null',str(b)],capture_output=True)
        assert r.returncode in (0,1)
        if r.stdout:parts.append((f'diff --git a/{n} b/{n}\n'.encode() if label=='kvm' else b'')+r.stdout)
    patch.write_bytes(b''.join(parts).replace(b'\n \n',b'\n\n'))
    scratch=m/(label+'-roundtrip');shutil.rmtree(scratch,ignore_errors=True);shutil.copytree(pristine,scratch)
    logs=[]
    for flags in [('--dry-run',),(),('--reverse','--dry-run'),('--reverse',),()]:
        r=subprocess.run(['patch','--fuzz=0','-p1','-d',str(scratch),'-i',str(patch),*flags],capture_output=True,text=True)
        logs.append(r.stdout+r.stderr);assert r.returncode==0,(label,flags,r.stdout,r.stderr)
    assert all((scratch/n).read_bytes()==(source/n).read_bytes() for n in names)
    hashes={n:hashlib.sha256((source/n).read_bytes()).hexdigest() for n in sorted(names)}
    summary[label]=dict(files=hashes,fuzz=0,apply_reverse_apply=True,byte_equal=True,patch_sha256=hashlib.sha256(patch.read_bytes()).hexdigest())
    (here/(label+'-patch.log')).write_text(''.join(logs))
    if label=='kvm':
        manifest=json.loads((v/'kvm-dax-source.json').read_text())
        for n,h in hashes.items():manifest['files'][n]['patched_sha256']=h
        (v/'kvm-dax-source.json').write_text(json.dumps(manifest,indent=2)+'\n')
(here/'patch-check.json').write_text(json.dumps(summary,indent=2)+'\n')
print('FC/KVM patch apply/reverse/apply passed with exact source bytes')
