"""Run packaged guest disk functions under its static BusyBox, without a VM."""
from pathlib import Path
import json,subprocess,tempfile
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261125-bg6'
with tempfile.TemporaryDirectory(dir=m,prefix='guest-check-') as tmp:
 tree=Path(tmp)
 with (m/'bundle/gin-gonic__gin-3741-initramfs.cpio').open('rb') as f:
  subprocess.run(['cpio','-idm','--quiet','--no-preserve-owner'],cwd=tree,stdin=f,check=True)
 script=(tree/'lab/swe-handoff-guest-run.sh').read_text()
 assert script==(v/'swe-handoff-guest-run.sh').read_text()
 start=script.index('disk_prepare() {');end=script.index('ext4_count()')
 functions=script[start:end].replace('/ram/disk-proof','$FIXTURE/proof').replace('/lower/','$FIXTURE/lower/')
 for relative in ['usr/local/go/bin/go','root/go/pkg/mod/a.go','root/.cache/go-build/small-a','testbed/go.mod']:
  p=tree/'fixture/lower'/relative;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('known data\n')
 big=tree/'fixture/lower/root/go/pkg/mod/large';big.write_bytes(b'x'*(1025*1024))
 fixture=tree/'fixture';(fixture/'results').mkdir()
 body=functions+'\nFIXTURE=$1; R=$1/results; disk_prepare; disk_snapshot "$R/check"; wc -l < "$D/files"\n'
 proc=subprocess.run([str(tree/'bin/sh'),'-c',body,'guest-test',str(fixture)],env={'PATH':str(tree/'bin')},capture_output=True,text=True)
 assert proc.returncode==0,proc.stderr
 files=(fixture/'proof/files').read_text().splitlines()
 assert len(files)==4 and str(big) not in files,files
 metadata=(fixture/'results/check.metadata').read_text();assert 'large' in metadata
 result=dict(interpreter='packaged static BusyBox',files=len(files),bounded_content_sample=True,large_file_metadata_included=True,guest_script_equal=True)
Path('.codex-runs/37/guest-script-check.json').write_text(json.dumps(result,indent=2)+'\n')
print('Packaged BusyBox disk_prepare/disk_snapshot passed')
