from pathlib import Path
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess

here = Path(__file__).resolve().parent
repo = here.parents[1]
v = repo / 'implementation/virtual_machine'
r = v / '.local/31b-kvm'
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def run(*a): return subprocess.check_output([str(x) for x in a], text=True)
for name in ['kvm.ko','kvm-intel.ko']:
    shutil.copy2(r/'source/arch/x86/kvm'/name,r/'modules'/name)
(r/'modules/SHA256SUMS').write_text(''.join(f'{sha(p)}  {p.name}\n' for p in sorted((r/'modules').glob('*.ko'))))
spec=importlib.util.spec_from_file_location('metal_build',v/'metal_build.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
evidence=json.loads((r/'build-evidence.json').read_text())
evidence['audit']=m.audit(r)
core={row.split()[1] for row in (r/'build/Module.symvers').read_text().splitlines()}
kvm={row.split()[1] for row in (r/'source/arch/x86/kvm/Module.symvers').read_text().splitlines()}
for name,a in evidence['audit'].items():
    imports=[line.split()[-1] for line in run('nm','-u',r/'modules'/name).splitlines()]
    a['nm_imports']=len(imports)
    a['unresolved']=sorted(set(imports)-(core | (kvm if name=='kvm-intel.ko' else set())))
    assert not a['unresolved'],a
    assert a['vermagic'].split()[0]==run('uname','-r').strip()
    evidence['modules'][name]=a['sha256']
    evidence[name]=run('modinfo',r/'modules'/name)
for key,tree in [('external_newer','kernel-l-page-build'),('external_source_newer','kernel-l-page-source')]:
    evidence[key]=run('find','/Serverless/Niagara-serverless/.work/'+tree,'-newer',r/'before.stamp','-print').splitlines()
    assert not evidence[key],key
fc=Path('/home/ijkim/agent-sandbox-cxl-wt/30e/implementation/virtual_machine/.local/metal/20261124-merged2/fc')
evidence['readonly_fc_newer']=run('find',fc,'-newer',r/'before.stamp','-print').splitlines()
assert not evidence['readonly_fc_newer']
manifest=json.loads((v/'kvm-dax-source.json').read_text())
evidence['source_hashes']={name:sha(r/'source'/name) for name in manifest['files']}
assert all(evidence['source_hashes'][name]==info['patched_sha256'] for name,info in manifest['files'].items())
check=here/'patch-check';check.mkdir(exist_ok=True)
for name in manifest['files']:
    dest=check/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(r/'source'/name,dest)
commands=[['--reverse','--dry-run'],['--reverse'],['--dry-run'],[] ,['--reverse','--dry-run']]
logs=[]
for flags in commands:
    logs.append(run('patch',*flags,'--fuzz=0','-p1','-d',check,'-i',v/'kvm-dax-state.patch'))
assert all(sha(check/name)==info['patched_sha256'] for name,info in manifest['files'].items())
(here/'patch-check.log').write_text('\n'.join(logs))
evidence['patch_roundtrip']='reverse dry-run/reverse/forward dry-run/forward/reverse dry-run fuzz0; 10 hashes match'
old=Path('/home/ijkim/agent-sandbox-cxl-wt/30e/implementation/virtual_machine/.local')
count=0;shared=[]
for folder in ['rust','cargo','musl','build07-linux','30e-kvm']:
    for parent,dirs,files in os.walk(v/'.local'/folder):
        for f in files:
            p=Path(parent)/f
            if p.is_symlink() or not p.is_file():continue
            q=old/p.relative_to(v/'.local')
            if q.is_file() and not q.is_symlink():
                count+=1
                if (p.stat().st_dev,p.stat().st_ino)==(q.stat().st_dev,q.stat().st_ino):shared.append(str(p))
evidence['copy_audit']={'regular_pairs':count,'shared_inodes':shared,'source':str(old),'folders':['rust','cargo','musl','build07-linux','30e-kvm']}
assert not shared
log=(repo/'.codex-runs/31b-full-test.log').read_text()
import re
names=re.findall(r'^test (\S+) \.\.\. ok$',log,re.M)
evidence['tests']={'python':int(re.search(r'Ran (\d+) tests',log)[1]),'rust_executions':len(names),'rust_unique':len(set(names)),'rust_failed':len(re.findall(r'test result: FAILED',log)),'full_exit':0}
assert evidence['tests']['rust_failed']==0
for file in ['31b-kvm-build.log','31b-kvm-rebuild.log','31b-kvm-final-build.log']:
    assert not re.search(r'warning:|error:',(repo/'.codex-runs'/file).read_text()),file
evidence['changed_file_warnings']=0
evidence['numa_policy']=run('numactl','--show').splitlines()
evidence['nice']=os.getpriority(os.PRIO_PROCESS,0)
evidence['proc_status']=[line for line in Path('/proc/self/status').read_text().splitlines() if line.startswith(('NoNewPrivs:','Cpus_allowed_list:','Mems_allowed_list:'))]
(r/'build-evidence.json').write_text(json.dumps(evidence,indent=2)+'\n')
(here/'checks.json').write_text(json.dumps(evidence,indent=2)+'\n')
print(json.dumps({k:evidence[k] for k in ['audit','copy_audit','tests','changed_file_warnings','proc_status']},indent=2))
