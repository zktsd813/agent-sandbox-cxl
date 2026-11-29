#!/usr/bin/env python3
"""Build modules against a private snapshot of the running kernel build tree.

Invoke under NUMA0, nice 19 and shared quiet.lock. Never runs make in Niagara.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

HERE = Path(__file__).resolve().parent

def run(*argv, **kw):
    subprocess.run([str(x) for x in argv], check=True, **kw)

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
    src, build = out/'source', out/'build'
    run('cp', '-a', '--reflink=auto', a.source.resolve(), src)
    # The cached source contains pre-cleanup edits outside the current patch.
    # Restore KVM and its headers from the DCD import in our cache.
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
    for name in json.loads((HERE/'kvm-dax-source.json').read_text())['files']:
        dest = src/name
        if (a.host_source/name).is_file():
            shutil.copy2(a.host_source/name, dest)
        elif dest.exists():
            dest.unlink()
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


def package(a):
    import copy
    import lab
    import tempfile
    assert a.guest_build and a.fc_source and a.modules
    out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    manifest=copy.deepcopy(json.loads((a.base_assets/'manifest.json').read_text()))
    shutil.copy2(a.guest_build/'vmlinux',out/'l2-vmlinux')
    shutil.copy2(a.guest_build/'.config',out/'guest.config')
    shutil.copy2(a.fc_source/'build/cargo_target/x86_64-unknown-linux-musl/release/firecracker',out/'firecracker')
    shutil.copytree(a.modules,out/'modules')
    header=(a.kvm_header or a.modules.parent/'source/include/uapi/linux/kvm_dax.h').resolve()
    assert header.is_file(),header
    for source,binary,flags in [('shared_probe.c','shared-probe',['-static','-pthread',f'-DCXL_KVM_DAX_HEADER="{header}"']),
                                ('metal_probe.c','metal-probe',['-static'])]:
        run('gcc','-O2','-Wall','-Wextra','-Werror',HERE/source,'-o',out/binary,*flags)
    shutil.copy2(HERE.parents[1]/'docs/results/trajectory-faults-20261116/heavy.json',out/'heavy.json')
    (out/'traces').mkdir()
    for name,trace in manifest['traces'].items():
        image=(a.base_assets/(name+'.raw')).resolve() if a.reference_images else Path(trace['source_image'])
        if a.reference_images:(out/(name+'.raw')).symlink_to(image)
        else:run('cp','--sparse=always','--reflink=auto',image,out/(name+'.raw'))
        trace_path=a.base_assets/'traces'/(name+'.traj.json')
        shutil.copy2(trace_path,out/'traces'/trace_path.name)
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            root=Path(tmp)
            with (a.base_assets/(name+'-initramfs.cpio')).open('rb') as stream:
                run('cpio','-id','--quiet','--no-absolute-filenames',cwd=root,stdin=stream)
            shutil.copy2(out/'shared-probe',root/'lab/shared-probe')
            shutil.copy2(HERE/'swe-handoff-l2-init.sh',root/'init');(root/'init').chmod(0o755)
            shutil.copy2(HERE/'swe-handoff-guest-run.sh',root/'lab/swe-handoff-guest-run.sh')
            lab.pack_initramfs(root,out/(name+'-initramfs.cpio'))
        trace['image_path']=name+'.raw';trace['initramfs_path']=name+'-initramfs.cpio'
    shutil.copy2(HERE.parents[1]/'docs/results/trajectory-faults-20261116/heavy.json',out/'heavy.json')
    manifest['base_inputs']=manifest.pop('inputs',{})
    manifest['inputs']={name:{'path':str((out/name).resolve())} for name in ['firecracker','l2-vmlinux','guest.config']}
    manifest.update(schema='metal-assets-v2',ram_backend='Firecracker linear devdax mmap; no mapper module; packet v2',base_assets=str(a.base_assets),
                    guest_numa='GUEST_NUMA_JSON boot record; two reserved 2MiB payloads; command node meminfo; NODE0_BENCH_JSON reserved pass workload',
                    reference_images=a.reference_images,
                    storage='same local readonly virtio-blk image on both physical hosts; no NFS')
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')


if __name__ == '__main__': main()
