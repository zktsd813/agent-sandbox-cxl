#!/usr/bin/env python3
"""Build modules against a private snapshot of the running kernel build tree.

Invoke under NUMA0, nice 19 and shared quiet.lock. Never runs make in Niagara.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

HERE = Path(__file__).resolve().parent

def run(*argv, **kw):
    subprocess.run([str(x) for x in argv], check=True, **kw)

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for data in iter(lambda:stream.read(1024**2),b''):h.update(data)
    return h.hexdigest()

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--source', type=Path, default=HERE/'.local/linux')
    p.add_argument('--host-source', type=Path, default=Path('/Serverless/Niagara-serverless/.work/kernel-l-page-source'))
    p.add_argument('--host-build', type=Path, default=Path('/Serverless/Niagara-serverless/.work/kernel-l-page-build'))
    p.add_argument('--package', action='store_true')
    p.add_argument('--guest-build', type=Path)
    p.add_argument('--reference-images', action='store_true', help='package with symlinks to read-only base-assets raw images')
    p.add_argument('--fc-source', type=Path)
    p.add_argument('--modules', type=Path)
    p.add_argument('--kvm-header', type=Path, help='kvm_dax.h for the guest probe (default: modules sibling source tree)')
    p.add_argument('--base-assets', type=Path, default=HERE/'.local/assets07-trace')
    a = p.parse_args()
    if a.package:
        package(a); return
    out = a.output.resolve(); out.mkdir(parents=True, exist_ok=False)
    stamp = out/'before.stamp'; stamp.touch()
    evidence = {'base': {}, 'original_local': {}, 'external_before':subprocess.check_output(['find',str(a.host_build),'-newer',str(stamp),'-print'],text=True).splitlines()}
    evidence['external_source_before']=subprocess.check_output(['find',str(a.host_source),'-newer',str(stamp),'-print'],text=True).splitlines()
    assert not evidence['external_before'] and not evidence['external_source_before']
    src, build = out/'source', out/'build'
    try:
        run('cp', '-a', '--reflink=auto', a.source.resolve(), src)
        # The cached source contains pre-cleanup edits outside the current patch.
        # Restore KVM and its headers from the verified DCD import in our cache.
        archive = subprocess.Popen(['git','-C',str(HERE/'.local/build07-linux'),'archive',
            '28ec38566cdda02c9854918b4baea85ee104c4d1','virt/kvm','arch/x86/kvm',
            'arch/x86/include/asm/kvm_host.h','include/linux/kvm_host.h'],stdout=subprocess.PIPE)
        run('tar','-x','-C',src,stdin=archive.stdout)
        archive.stdout.close(); assert archive.wait()==0
        # KVM source is our DCD import; core type layouts must match this host.
        # Niagara extends mm_struct/vm_area_struct outside the eight KVM files.
        for name in ['include', 'arch/x86/include']:
            shutil.rmtree(src/name)
            run('cp', '-a', '--reflink=auto', a.host_source/name, src/name)
        evidence['core_header_origin'] = str(a.host_source)
        evidence['core_header_sha256'] = {name:sha(src/name) for name in
            ['include/linux/mm.h','include/linux/mm_types.h','include/linux/rmap.h','include/linux/vmalloc.h','include/linux/pseudo_mm.h']}
        for name, info in json.loads((HERE/'kvm-dax-source.json').read_text())['files'].items():
            dest = src/name
            if 'base_sha256' in info:
                assert sha(a.host_source/name) == info['base_sha256'], name
                evidence['base'][name] = sha(a.host_source/name)
                evidence['original_local'][name] = sha(dest)
                shutil.copy2(a.host_source/name, dest)
                assert sha(dest) == info['base_sha256']
            elif dest.exists():
                dest.unlink()
        run('patch', '--dry-run', '--fuzz=0', '-p1', '-d', src, '-i', HERE/'kvm-dax-state.patch')
        run('patch', '--fuzz=0', '-p1', '-d', src, '-i', HERE/'kvm-dax-state.patch')
        build.mkdir()
        for name in ['include', 'arch/x86/include', 'scripts', 'tools/objtool']:
            target = build/name; target.parent.mkdir(parents=True, exist_ok=True)
            run('cp', '-aL', '--reflink=auto', a.host_build/name, target)
        for name in ['.config', 'Module.symvers']:
            shutil.copy2(a.host_build/name, build/name)
        # Out-of-tree Kbuild reads this private source and generated headers only.
        (build/'Makefile').write_text(f'include {src}/Makefile\n')
        (build/'source').symlink_to(src)
        for name, line in [('.config','CONFIG_KVM_EPT_ADOPT=y\n'),
                           ('include/config/auto.conf','CONFIG_KVM_EPT_ADOPT=y\n'),
                           ('include/generated/autoconf.h','#define CONFIG_KVM_EPT_ADOPT 1\n')]:
            with (build/name).open('a') as f: f.write(line)
        # Do not build AMD with the changed layout unless it is explicitly needed.
        run('make', '-C', build, f'M={src}/arch/x86/kvm', 'CONFIG_KVM_AMD=', '-j8', 'modules')
        modules = out/'modules'; modules.mkdir()
        for path in [src/'arch/x86/kvm/kvm.ko', src/'arch/x86/kvm/kvm-intel.ko']:
            shutil.copy2(path, modules/path.name)
        evidence['modules'] = {p.name: sha(p) for p in modules.iterdir()}
        (modules/'SHA256SUMS').write_text(''.join(f'{h}  {n}\n' for n,h in evidence['modules'].items()))
        for path in modules.glob('*.ko'):
            evidence[path.name] = subprocess.check_output(['modinfo',str(path)], text=True)
        evidence['audit'] = audit(out)
        evidence['result'] = 'built'
    finally:
        evidence['external_newer'] = subprocess.check_output(['find',str(a.host_build),'-newer',str(stamp),'-print'],text=True).splitlines()
        evidence['external_source_newer']=subprocess.check_output(['find',str(a.host_source),'-newer',str(stamp),'-print'],text=True).splitlines()
        (out/'build-evidence.json').write_text(json.dumps(evidence,indent=2)+'\n')
        assert not evidence['external_newer'] and not evidence['external_source_newer'], 'External build tree changed; inspect evidence'



def package(a):
    import copy
    import lab
    import tempfile
    assert a.guest_build and a.fc_source and a.modules
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    manifest=copy.deepcopy(json.loads((a.base_assets/'manifest.json').read_text()))
    config=(a.guest_build/'.config').read_text().splitlines()
    for item in ['CONFIG_EXT4_FS=y','CONFIG_OVERLAY_FS=y','CONFIG_TMPFS=y','CONFIG_VIRTIO_BLK=y','CONFIG_DEVMEM=y',
                 'CONFIG_NUMA=y','CONFIG_ACPI_NUMA=y','CONFIG_X86_64_ACPI_NUMA=y']:
        assert item in config,item
    shutil.copy2(a.guest_build/'vmlinux',out/'l2-vmlinux')
    shutil.copy2(a.guest_build/'.config',out/'guest.config')
    shutil.copy2(a.fc_source/'build/cargo_target/x86_64-unknown-linux-musl/release/firecracker',out/'firecracker')
    shutil.copytree(a.modules,out/'modules')
    header=(a.kvm_header or a.modules.parent/'source/include/uapi/linux/kvm_dax.h').resolve()
    assert header.is_file(),header
    for source,binary,flags in [('shared_probe.c','shared-probe',['-static','-pthread',f'-DCXL_KVM_DAX_HEADER="{header}"']),
                                ('page_hash.c','page-hash',['-ldl']),('metal_probe.c','metal-probe',['-static'])]:
        run('gcc','-O2','-Wall','-Wextra','-Werror',HERE/source,'-o',out/binary,*flags)
    shutil.copy2(HERE.parents[1]/'docs/results/trajectory-faults-20261116/heavy.json',out/'heavy.json')
    (out/'traces').mkdir()
    for name,trace in manifest['traces'].items():
        image=(a.base_assets/(name+'.raw')).resolve() if a.reference_images else Path(trace['source_image'])
        assert sha(image)==trace['image_sha256'],name
        if a.reference_images:(out/(name+'.raw')).symlink_to(image)
        else:run('cp','--sparse=always','--reflink=auto',image,out/(name+'.raw'))
        trace_path=a.base_assets/'traces'/(name+'.traj.json')
        assert sha(trace_path)==trace['trace_sha256']
        shutil.copy2(trace_path,out/'traces'/trace_path.name)
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            root=Path(tmp)
            with (a.base_assets/(name+'-initramfs.cpio')).open('rb') as stream:
                run('cpio','-id','--quiet','--no-absolute-filenames',cwd=root,stdin=stream)
            for command in trace['commands']:
                path=root/'lab/trace/cmd'/f"{command['index']:03d}.command"
                assert sha(path)==command['command_sha256']
            shutil.copy2(out/'shared-probe',root/'lab/shared-probe')
            shutil.copy2(HERE/'swe-handoff-l2-init.sh',root/'init');(root/'init').chmod(0o755)
            shutil.copy2(HERE/'swe-handoff-guest-run.sh',root/'lab/swe-handoff-guest-run.sh')
            lab.pack_initramfs(root,out/(name+'-initramfs.cpio'))
        trace['image_path']=name+'.raw';trace['initramfs_path']=name+'-initramfs.cpio'
    shutil.copy2(HERE.parents[1]/'docs/results/trajectory-faults-20261116/heavy.json',out/'heavy.json')
    manifest['base_inputs']=manifest.pop('inputs',{})
    manifest['base_source_hashes']=manifest.pop('source_hashes',{})
    manifest['inputs']={name:{'path':str((out/name).resolve()),'sha256':sha(out/name)} for name in ['firecracker','l2-vmlinux','guest.config']}
    manifest['source_hashes']={name:sha(HERE/name) for name in ['firecracker.patch','kvm-dax-state.patch','shared_probe.c','swe-handoff-l2-init.sh','swe-handoff-guest-run.sh','metal.py','metal_build.py','metal_probe.c']}
    manifest.update(schema='metal-assets-v2',ram_backend='Firecracker linear devdax mmap; no mapper module; packet v2',source_manifest_sha256=sha(a.base_assets/'manifest.json'),
                    guest_numa='GUEST_NUMA_JSON boot record; two reserved 2MiB payloads; command node meminfo; NODE0_BENCH_JSON reserved pass workload',
                    reference_images=a.reference_images,
                    storage='same local readonly virtio-blk image on both physical hosts; no NFS')
    manifest['artifacts']={str(path.relative_to(out)):sha(path) for path in sorted(out.rglob('*')) if path.is_file()}
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    (out/'SHA256SUMS').write_text(''.join(f'{sha(path)}  {path.relative_to(out)}\n' for path in sorted(out.rglob('*')) if path.is_file() and path.name!='SHA256SUMS'))

def audit(r, module_names=('kvm.ko','kvm-intel.ko')):
    import struct
    def versions(path):
     b=path.read_bytes();off=struct.unpack_from('<Q',b,40)[0];size,n,idx=struct.unpack_from('<HHH',b,58)
     sections=[struct.unpack_from('<IIQQQQIIQQ',b,off+i*size) for i in range(n)]
     st=sections[idx];names=b[st[4]:st[4]+st[5]]
     for section in sections:
      name=names[section[0]:].split(b'\0')[0]
      if name==b'__versions':
       data=b[section[4]:section[4]+section[5]]
       return {data[i+8:i+64].split(b'\0')[0].decode():struct.unpack_from('<Q',data,i)[0] for i in range(0,len(data),64)}
     raise ValueError('missing modversions')
    def symvers(path):
     return {row[1]:(int(row[0],16),row[2]) for line in path.read_text().splitlines() if len(row:=line.split())>=3}
    core=symvers(r/'build/Module.symvers');kvm=symvers(r/'source/arch/x86/kvm/Module.symvers')
    result={}
    for name in module_names:
     path=r/'modules'/name;v=versions(path);bad={};new=[]
     for symbol,crc in v.items():
      expected=kvm.get(symbol) if name=='kvm-intel.ko' else None
      if expected is not None:new.append(symbol)
      else:expected=core.get(symbol)
      if expected is None or expected[0]!=crc:bad[symbol]=[crc,expected]
     result[name]=dict(imports=len(v),new_kvm_crc_symbols=len(new),mismatches=bad,vermagic=subprocess.check_output(['modinfo','-F','vermagic',path],text=True).strip(),srcversion=subprocess.check_output(['modinfo','-F','srcversion',path],text=True).strip(),sha256=hashlib.sha256(path.read_bytes()).hexdigest())
     assert not bad,(name,bad)
    return result

if __name__ == '__main__': main()
