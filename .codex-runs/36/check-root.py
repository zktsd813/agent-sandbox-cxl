"""Exercise the actual EXIT cleanup body with shell stubs, no root/device access."""
from pathlib import Path
import json,subprocess,tempfile
source=Path('.codex-runs/36/root-run.sh').read_text()
cleanup=source[source.index('cleanup() {'):source.index('trap cleanup EXIT')]
results=[]
for initial,fail in [(0,''),(7,''),(7,'local-dsa'),(7,'remote-dsa'),(7,'local-kvm'),(7,'remote-kvm'),(7,'reports'),(7,'ownership')]:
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
make_writable() { echo ownership >> "$events"; test "$fail" != ownership; }
flock() { echo "unlock$2" >> "$events"; }
'''
  script=root/'test.sh';script.write_text(stub+cleanup+'trap cleanup EXIT\nexit "$3"\n')
  r=subprocess.run(['bash',str(script),tmp,fail,str(initial)],capture_output=True,text=True)
  events=(root/'events').read_text().splitlines()
  assert events==['reports','local-dsa','remote-dsa','local-kvm','remote-kvm','ownership','unlock8','unlock9'],(r,events)
  assert r.returncode==(1 if fail else initial),(r,fail)
  results.append(dict(initial=initial,injected_cleanup_failure=fail or None,exit=r.returncode,attempted=events))
Path('.codex-runs/36/root-trap-check.json').write_text(json.dumps(dict(scope='actual cleanup body; shell stubs only, no root commands executed',cases=results),indent=2)+'\n')
print('8 cleanup cases passed; no root commands executed')

# Resolve the actual suite patterns through the runner's parser and case builder.
import shlex,sys
sys.path.insert(0,str(Path('implementation/virtual_machine').resolve()))
import metal
rows=[]
commands=[shlex.split(line) for line in source.splitlines() if line.startswith('run_suite ')]
for _,label,lanes,pattern,*extra in commands:
 sys.argv=['metal.py','suite','--lanes',lanes,'--bundle','implementation/virtual_machine/.local/metal/20261124-bg5/bundle','--output','implementation/virtual_machine/.local/metal/20261124-bg5/check','--only',pattern,*extra]
 args=metal.arguments();args.output.mkdir(exist_ok=True)
 selected=metal.select_suite_cases(args.only)
 assert len(selected)==1
 name,changes=selected[0];trial=metal.suite_trial(args,args.output,name,changes,int(lanes))
 rows.append(dict(label=label,lane=int(lanes),name=name,iterations=trial.iterations,hashes=trial.hashes,guest_debug=trial.guest_debug,engine=trial.copy_engine))
assert [r['name'] for r in rows]==['numa-bg-correct-complete-dsa']*2+['numa-bg-correct-cancel','numa-bg-swe-n1024-dsa','numa-bg-swe-n1024']+[f'numa-bg-time-n1024-dsa-{mode}-{n}' for mode in ['background','stopped'] for n in [1,2]]
assert [r['lane'] for r in rows]==[0,2,1]+[0]*6
assert [r['iterations'] for r in rows[:3]]==[50,50,25]
assert all(r['hashes'] and r['guest_debug'] for r in rows[:3])
assert all(r['hashes'] for r in rows[3:5])
assert all(not r['hashes'] and not r['guest_debug'] for r in rows[5:])
import shutil
shutil.rmtree(args.output)
Path('.codex-runs/36/root-case-check.json').write_text(json.dumps(rows,indent=2)+'\n')

# Execute the actual run_suite body and call sequence with every runner failing.
body=source[source.index('run_suite() {'):source.index('# 4. Correctness:')]
with tempfile.TemporaryDirectory() as tmp:
 stub='''set -euo pipefail
M=$1; S=$1; stamp=check; V=unused; H=(); N=(runner); outputs=(); suite_failed=0
runner() { echo call >> "$S/events"; return 9; }
make_writable() { :; }
'''
 script=stub+body+'\n'+'\n'.join(shlex.join(c) for c in commands)+'\ntest "$suite_failed" -eq 0\n'
 r=subprocess.run(['bash','-c',script,'check',tmp],capture_output=True,text=True)
 assert r.returncode==1,(r.returncode,r.stderr)
 assert (Path(tmp)/'events').read_text().splitlines()==['call']*9
Path('.codex-runs/36/root-suite-check.json').write_text(json.dumps(dict(suites=9,all_runner_exits=9,attempted=9,final_exit=1,scope='actual run_suite body and calls; no root/device operations'),indent=2)+'\n')
print('9 suite selections and continuation after all 9 failures passed')

# The 34 analyzer must accept stopped receipts and reject fallback-only evidence.
checks=[]
with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp)
 for mode in ['background','stopped']:
  for fallback in [0,1]:
   receipt=dict(engine='dsa',dsa_fallbacks=fallback)
   hop={'promotion':{'receipt':receipt}} if mode=='stopped' else {'bg_promotion':receipt}
   report=dict(result='passed',arguments=dict(copy_engine='dsa',promote_node0=mode=='stopped',bg_promote=mode=='background'),transitions=[hop])
   (root/'report.json').write_text(json.dumps(report))
   r=subprocess.run([sys.executable,'.codex-runs/34/analyze.py',str(root),'--check'],capture_output=True,text=True)
   assert r.returncode==bool(fallback),(r.returncode,r.stdout,r.stderr)
   checks.append(dict(mode=mode,fallbacks=fallback,exit=r.returncode))
Path('.codex-runs/36/analyzer-check.json').write_text(json.dumps(checks,indent=2)+'\n')
print('34 analyzer accepts background/stopped DSA and rejects fallback fixtures')
