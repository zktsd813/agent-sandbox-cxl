#!/usr/bin/env python3
"""Package trace assets for EPT worker boot and CXL promotion.

Inputs remain read-only. The output directory must be new. Original command
bytes, environment and image paths come from trace_prepare.py's manifest.
"""
import argparse
import copy
import json
from pathlib import Path
import shutil
import shlex
import subprocess
import tempfile

import lab

HERE = Path(__file__).resolve().parent


def run(argv, **kwargs):
    return subprocess.run([str(x) for x in argv], check=True, **kwargs)


def unpack(archive, directory):
    directory.mkdir()
    directory.chmod(0o755)
    with archive.open('rb') as stream:
        run(['cpio', '-id', '--quiet', '--no-absolute-filenames'], cwd=directory, stdin=stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trace-assets', type=Path, required=True)
    parser.add_argument('--link-storage', action='store_true', help='Reference the read-only storage template without copying it')
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--firecracker', type=Path, required=True)
    parser.add_argument('--guest-kernel', type=Path, required=True)
    parser.add_argument('--guest-config', type=Path, required=True)
    parser.add_argument('--mapper-module', type=Path, required=True)
    parser.add_argument('--kvm-module-dir', type=Path, required=True)
    parser.add_argument('--l1-kernel', type=Path, required=True)
    parser.add_argument('--shared-probe', type=Path)
    parser.add_argument('--l1-config', type=Path, help='Require built-in NFS server support and record the L1 config')
    args = parser.parse_args()
    if args.l1_config and 'CONFIG_NFSD=y' not in args.l1_config.read_text().splitlines():
        raise ValueError('L1 needs built-in CONFIG_NFSD=y for the NFS fixture')
    base = args.trace_assets.resolve(strict=True)
    dest = args.assets.resolve()
    if dest.exists():
        raise FileExistsError(dest)
    manifest = copy.deepcopy(json.loads((base/'manifest.json').read_text()))
    dest.mkdir(parents=True)
    for path in base.iterdir():
        if path.name == 'storage.raw' and args.link_storage:
            (dest/path.name).symlink_to(path.resolve())
        elif path.name != 'manifest.json':
            run(['cp', '-a', '--sparse=always', '--reflink=auto', path, dest/path.name])
    replacements = {'firecracker': args.firecracker, 'l2-vmlinux': args.guest_kernel,
                    'l1-kernel': args.l1_kernel, 'pool_memory_module.ko': args.mapper_module}
    for name, source in replacements.items():
        shutil.copy2(source, dest/name)
    if args.l1_config:
        shutil.copy2(args.l1_config, dest/'l1-kernel.config')
    shutil.copy2(args.guest_config, dest/'l2-handoff.config')
    commands = {}
    for source, binary in (('resident_control.c', 'resident-control'), ('control_rpc.c', 'control-rpc')):
        commands[binary] = ['gcc', '-O2', '-Wall', '-Wextra', '-Werror', '-static', HERE/source, '-o', dest/binary]
        run(commands[binary])
    if args.shared_probe:
        shutil.copy2(args.shared_probe, dest/'shared-probe')
    with tempfile.TemporaryDirectory(prefix='swe-handoff-build-', dir=dest) as tmp:
        temporary = Path(tmp)
        host = temporary/'l1'
        unpack(base/'l1-initramfs.cpio', host)
        shutil.copy2(HERE/'guest-init.sh',host/'init')
        (host/'init').chmod(0o755)
        for name in ('firecracker', 'l2-vmlinux', 'pool_memory_module.ko',
                     'resident-control', 'control-rpc'):
            shutil.copy2(dest/name, host/'lab'/name)
        shutil.copy2(dest/'shared-probe', host/'lab/shared-probe')
        shutil.copy2(HERE/'guest-init.sh', host/'init')
        (host/'init').chmod(0o755)
        modules = {}
        for name in ('kvm.ko', 'kvm-intel.ko'):
            source = args.kvm_module_dir/name
            shutil.copy2(source, host/'modules'/name)
            modules[name] = str(source.resolve())
        for name, trace in manifest['traces'].items():
            guest = temporary/name
            archive = name+'-initramfs.cpio'
            unpack(base/archive, guest)
            shutil.copy2(dest/'shared-probe', guest/'lab/shared-probe')
            shutil.copy2(HERE/'swe-handoff-l2-init.sh', guest/'init')
            (guest/'init').chmod(0o755)
            shutil.copy2(HERE/'swe-handoff-guest-run.sh', guest/'lab/swe-handoff-guest-run.sh')
            lab.pack_initramfs(guest, dest/archive)
            shutil.copy2(dest/archive, host/'lab'/archive)
            trace['initramfs_path'] = str(dest/archive)
        lab.pack_initramfs(host, dest/'l1-initramfs.cpio')
    manifest.update(schema='cxl-swe-handoff-fixture-v1', base_assets=str(base))
    manifest['inputs'].update({key: {'path': str(path.resolve())}
        for key, path in (('firecracker', args.firecracker), ('l1_kernel', args.l1_kernel), ('l2_kernel', args.guest_kernel))})
    manifest['inputs']['kvm_modules'] = modules
    if args.shared_probe:
        if 'probe_source' in manifest['inputs']:
            manifest['inputs']['base_probe_source'] = manifest['inputs'].pop('probe_source')
        manifest['inputs']['shared_probe_binary'] = {
            'path': str(args.shared_probe.resolve())}
    manifest['handoff'] = {'inputs': {name: {'path': str(path.resolve())}
                                     for name, path in replacements.items()}}
    manifest['resident_control'] = {'build_argv': [str(x) for x in commands['resident-control']]}
    manifest['control_rpc'] = {'operations': [1, 2, 3, 4]}
    manifest['artifacts'] = sorted(p.name for p in dest.iterdir() if p.is_file())
    lab.save_json(dest/'manifest.json', manifest)
    print(json.dumps({'assets': str(dest), 'traces': list(manifest['traces'])}))


if __name__ == '__main__':
    main()
