"""Exercise the actual EXIT cleanup body with shell stubs, no root/device access."""
from pathlib import Path
import json,subprocess,tempfile
source=Path('.codex-runs/34/root-run.sh').read_text()
cleanup=source[source.index('cleanup() {'):source.index('trap cleanup EXIT')]
results=[]
for initial,fail in [(0,''),(7,''),(7,'local-dsa'),(7,'remote-dsa'),(7,'local-kvm'),(7,'remote-kvm'),(7,'reports')]:
 with tempfile.TemporaryDirectory() as tmp:
  root=Path(tmp);(root/'dsa-state.json').write_text('{}')
  stub=r'''
set -euo pipefail
S=$1; RS=$1; events=$1/events; fail=$2
N=(record); local_dsa=unused; remote_dsa=unused; functions=unused
record() {
 local label=local-kvm
 test "$1" != python3 || label=local-dsa
 echo "$label" >> "$events"
 test "$fail" != "$label"
}
sshroot() {
 local label=remote-kvm
 test "$#" -ne 2 || label=remote-dsa
 cat >/dev/null
 echo "$label" >> "$events"
 test "$fail" != "$label"
}
reports() { echo reports >> "$events"; test "$fail" != reports; }
flock() { echo "unlock$2" >> "$events"; }
'''
  script=root/'test.sh';script.write_text(stub+cleanup+'trap cleanup EXIT\nexit "$3"\n')
  r=subprocess.run(['bash',str(script),tmp,fail,str(initial)],capture_output=True,text=True)
  events=(root/'events').read_text().splitlines()
  assert events==['reports','local-dsa','remote-dsa','local-kvm','remote-kvm','unlock8','unlock9'],(r,events)
  assert r.returncode==(1 if fail else initial),(r,fail)
  results.append(dict(initial=initial,injected_cleanup_failure=fail or None,exit=r.returncode,attempted=events))
Path('.codex-runs/34/root-trap-check.json').write_text(json.dumps(dict(scope='actual cleanup body; shell stubs only, no root commands executed',cases=results),indent=2)+'\n')
print('7 cleanup cases passed; no root commands executed')
