"""Regenerate only the three owned FC sections; check the complete patch round trip."""
from pathlib import Path
import hashlib
import json
import re
import shutil
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
source = root/'.local/35/fc'
prior = Path('/home/ijkim/agent-sandbox-cxl-wt/33/implementation/virtual_machine/.local/metal/20261124-bg3')
patch = root/'implementation/virtual_machine/firecracker.patch'
owned = ['src/vmm/src/devices/legacy/mod.rs', 'src/vmm/src/devices/legacy/serial.rs', 'src/vmm/src/lib.rs']
base = subprocess.check_output(['git', 'show', '3ac2786:implementation/virtual_machine/firecracker.patch'], cwd=root)
matches = list(re.finditer(rb'^--- (?:a/[^\n]+|/dev/null)\n\+\+\+ b/([^\n]+)\n', base, re.M))
sections = {m[1].decode(): base[m.start():matches[i+1].start() if i+1 < len(matches) else len(base)]
            for i, m in enumerate(matches)}
with tempfile.TemporaryDirectory(prefix='patch-check-', dir=root/'.local/35') as tmp:
    pristine = Path(tmp)/'pristine'
    shutil.copytree(prior/'fc-pristine', pristine)
    for name in owned:
        old = pristine/name
        if not old.exists():
            old.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(prior/'fc'/name, old)
        diff = subprocess.run(['diff', '-u', '--label', 'a/'+name, '--label', 'b/'+name,
                               str(old), str(source/name)], capture_output=True)
        assert diff.returncode == 1
        sections[name] = diff.stdout.replace(b'\n \n', b'\n\n')
    patch.write_bytes(b''.join(sections[name] for name in sorted(sections)))
    scratch = Path(tmp)/'roundtrip'
    shutil.copytree(pristine, scratch)
    log = []
    for flags in [('--dry-run',), (), ('--reverse', '--dry-run'), ('--reverse',), ()]:
        run = subprocess.run(['patch', '--fuzz=0', '-p1', '-d', str(scratch), '-i', str(patch), *flags],
                             capture_output=True, text=True)
        log.append(run.stdout+run.stderr)
        assert run.returncode == 0, log[-1]
    assert all((scratch/name).read_bytes() == (source/name).read_bytes() for name in sections)
changed = []
for file in (source/'src').rglob('*'):
    if file.is_file():
        name = str(file.relative_to(source))
        if not (prior/'fc'/name).exists() or file.read_bytes() != (prior/'fc'/name).read_bytes():
            changed.append(name)
assert sorted(changed) == sorted(owned), changed
shared = [str(p.relative_to(source)) for p in source.rglob('*')
          if p.is_file() and (prior/'fc'/p.relative_to(source)).exists()
          and p.stat().st_ino == (prior/'fc'/p.relative_to(source)).stat().st_ino]
assert not shared, shared
(root/'.codex-runs/35/patch-check.log').write_text(''.join(log))
(root/'.codex-runs/35/patch-check.json').write_text(json.dumps({
    'files': len(sections), 'fuzz': 0, 'apply_reverse_apply': True, 'byte_equal': True,
    'changed_source_files': sorted(changed), 'shared_inodes_with_33_fc': shared,
    'unowned_patch_sections_byte_identical': True,
    'patch_sha256': hashlib.sha256(patch.read_bytes()).hexdigest()}, indent=2)+'\n')
