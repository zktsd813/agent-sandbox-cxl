"""Pack the standalone metal.py suite from the built binaries and trace payloads."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def pack(bundle, output, assets, heavy_plan, probe, busybox):
    guest = Path(__file__).resolve().parents[1] / 'guest'
    manifest = json.loads((assets / 'manifest.json').read_text())
    output.mkdir(parents=True, exist_ok=True)
    for name in ('firecracker', 'guest.config', 'metal-probe'):
        shutil.copy2(bundle / name, output / name)
    shutil.copy2(bundle / 'vmlinux', output / 'l2-vmlinux')
    shutil.copy2(heavy_plan, output / 'heavy.json')
    release = '6.6.0-rc6-roam-20261128'
    shutil.copytree(bundle / 'modules' / release, output / 'modules', dirs_exist_ok=True)
    applets = subprocess.check_output([busybox, '--list'], text=True).splitlines()
    for name, trace in manifest['traces'].items():
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
            raise ValueError(f'invalid trace name {name!r}')
        image = assets / (name + '.raw')
        if not image.is_file():
            image = Path(trace['source_image'])
        image = image.resolve(strict=True)
        disk = output / (name + '.raw')
        if disk.is_symlink() and disk.resolve() != image:
            raise ValueError(f'conflicting rootfs at {disk}')
        if not disk.exists():
            disk.symlink_to(image)
        archive = name + '-initramfs.cpio'
        with tempfile.TemporaryDirectory(dir=output) as temporary:
            root = Path(temporary)
            for path in ('bin', 'dev', 'proc', 'sys', 'lab'):
                (root / path).mkdir()
            with (assets / archive).open('rb') as stream:
                subprocess.run(['cpio', '-id', '--quiet', '--no-absolute-filenames', 'lab/trace*'],
                               cwd=root, stdin=stream, check=True)
            shutil.copy2(busybox, root / 'bin/busybox')
            for applet in applets:
                if applet != 'busybox':
                    (root / 'bin' / applet).symlink_to('busybox')
            shutil.copy2(guest / 'metal-init.sh', root / 'init')
            (root / 'init').chmod(0o755)
            shutil.copy2(guest / 'swe-handoff-guest-run.sh', root / 'lab/swe-handoff-guest-run.sh')
            shutil.copy2(probe, root / 'lab/metal-guest')
            paths = ['.', *sorted(str(path.relative_to(root)) for path in root.rglob('*'))]
            staging = output / (archive + '.new')
            with staging.open('wb') as stream:
                subprocess.run(['cpio', '--quiet', '--null', '-o', '-H', 'newc', '--owner=0:0'],
                               cwd=root, input=('\0'.join(paths) + '\0').encode(), stdout=stream, check=True)
            staging.replace(output / archive)
        trace.update(image_path=disk.name, initramfs_path=archive)
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    pack(*map(Path, sys.argv[1:]))
