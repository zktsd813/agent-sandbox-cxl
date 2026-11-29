"""Pack the new init and host helpers with an existing workload bundle."""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

repo = Path(__file__).resolve().parents[2]
p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--base-bundle', type=Path, required=True)
p.add_argument('--bundle', type=Path, default=Path('/Serverless/agent-sandbox-cxl/wt48/56/bundle'))
a = p.parse_args()
a.bundle.mkdir(exist_ok=True, parents=True)
with tempfile.TemporaryDirectory(prefix='initrd-', dir=a.bundle.parent) as tmp:
    root = Path(tmp)
    with (a.base_bundle/'initramfs.cpio').open('rb') as stream:
        subprocess.run(['cpio', '-idmu', '--quiet', '--no-absolute-filenames'], cwd=root, stdin=stream, check=True)
    shutil.copy2(repo/'implementation/virtual_machine/guest-e2-init.sh', root/'init')
    files = subprocess.run(['find', '.', '-print0'], cwd=root, stdout=subprocess.PIPE, check=True)
    with (a.bundle/'initramfs.cpio.new').open('wb') as stream:
        subprocess.run(['cpio', '--null', '-o', '-H', 'newc', '--quiet'], cwd=root, input=files.stdout, stdout=stream, check=True)
    (a.bundle/'initramfs.cpio.new').replace(a.bundle/'initramfs.cpio')
for source in a.base_bundle.iterdir():
    target = a.bundle/source.name
    if source.suffix == '.ext4' and not target.exists(): target.symlink_to(source.resolve())
for name in ('bundle-manifests.json', 'metal-probe'):
    source = a.base_bundle/name
    if source.is_file(): shutil.copy2(source, a.bundle/name)
if (a.base_bundle/'modules').is_dir():
    shutil.copytree(a.base_bundle/'modules', a.bundle/'modules', dirs_exist_ok=True, ignore=shutil.ignore_patterns('SHA256SUMS'))
for name in ('e2_host', 'e2_start', 'e2_cpus', 'e2_lanes', 'metal', 'handoff_bench', 'lab', 'nfs_bench', 'experiment_sources'):
    shutil.copy2(repo/f'implementation/virtual_machine/{name}.py', a.bundle/f'{name}.py')
shutil.copy2(repo/'implementation/virtual_machine/e2pool/configure.py', a.bundle/'configure.py')
print(a.bundle)
