#!/usr/bin/env bash
# Root operator only. --stub exercises orchestration without devices or sysfs writes.
set -Eeuo pipefail
SMOKE_ARGS=("$@")
PV_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
SMOKE_KERNEL=/home/ijkim/agent-sandbox-cxl-wt/39a/.local/39a/out/bzImage
CONFIG=/home/ijkim/agent-sandbox-cxl-wt/31e/experiments/dsa-bench/configure.py
LOCK_DIR=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
OUT=
STUB=0
FAIL_MODE=
while (($#)); do
  case "$1" in
    --stub) STUB=1; shift ;;
    --out) OUT=$2; shift 2 ;;
    --kernel) SMOKE_KERNEL=$2; shift 2 ;;
    --stub-fail) FAIL_MODE=$2; shift 2 ;;
    *) echo "usage: $0 [--stub [--stub-fail setup|dsa|cpu|off|reset|term]] --out NEW_DIR [--kernel bzImage]" >&2; exit 2 ;;
  esac
done
[[ -n "$OUT" && ( -z "$FAIL_MODE" || "$STUB" == 1 ) ]] || exit 2
case "$FAIL_MODE" in ""|setup|dsa|cpu|off|reset|term) ;; *) exit 2 ;; esac
# Re-exec once so setup, builds, QEMU, daemon and cleanup inherit the limits.
if [[ ${PV_SMOKE_LIMITED:-0} != 1 ]]; then
  exec env PV_SMOKE_LIMITED=1 nice -n 19 taskset -c 24-31 numactl --membind=0 \
    bash "$0" "${SMOKE_ARGS[@]}"
fi
[[ "$STUB" == 1 || $EUID == 0 ]] || { echo 'root operator required (or --stub)' >&2; exit 1; }
umask 077
mkdir -- "$OUT"
OUT=$(cd -- "$OUT" && pwd)
STATE=$OUT/dsa0-state.json
STAGE=preflight
CHILD=
LOCKED_LAB=0
LOCKED_QUIET=0
RESET_OK=1
CONFIG_ATTEMPTED=0
if [[ "$STUB" == 1 ]]; then
  LOCK_DIR=$OUT/stub-locks
  mkdir "$LOCK_DIR"
fi
record_argv() {
  python3 - "$1" "${@:2}" <<'PY'
import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:], indent=2) + '\n')
PY
}
configure() {
  local action=$1
  local -a command=(python3 "$CONFIG" "$action" --state-file "$STATE")
  [[ "$action" != setup ]] || command+=(--wqs 1 --engines 4)
  record_argv "$OUT/$action-argv.json" "${command[@]}"
  if [[ "$STUB" == 1 ]]; then
    echo "$action" >> "$OUT/stub-events.txt"
    if [[ "$action" == setup ]]; then
      echo '{"stub":true}' > "$STATE"
    fi
    [[ "$FAIL_MODE" != "$action" ]] || return 23
    [[ "$action" != reset ]] || rm -- "$STATE"
  else
    "${command[@]}" > "$OUT/$action.json" 2> "$OUT/$action.stderr"
  fi
}
cleanup() {
  local rc=$?
  trap - EXIT INT TERM
  set +e
  if [[ -n "$CHILD" ]]; then
    kill -TERM "$CHILD" 2>/dev/null
    wait "$CHILD" # Python forwards termination and waits for daemon drain.
    CHILD=
  fi
  if [[ "$CONFIG_ATTEMPTED" == 1 && -f "$STATE" ]]; then
    configure reset || { RESET_OK=0; rc=1; }
  fi
  # Snapshot survives reset failure. Both locks are released on every handled exit.
  if [[ "$LOCKED_QUIET" == 1 ]]; then flock -u 8; exec 8>&-; fi
  if [[ "$LOCKED_LAB" == 1 ]]; then flock -u 9; exec 9>&-; fi
  python3 - "$OUT" "$rc" "$STAGE" "$STUB" "$RESET_OK" "$CONFIG_ATTEMPTED" <<'PY'
import json, sys
from pathlib import Path
out, rc, stage, stub, reset, attempted = sys.argv[1:]
root = Path(out)
runs = {}
for mode in ('dsa', 'cpu', 'off'):
    path = root / mode / 'result.json'
    if path.exists():
        try:
            runs[mode] = json.loads(path.read_text())
        except (OSError, ValueError) as error:
            runs[mode] = dict(passed=False, error=str(error))
passed = int(rc) == 0 and reset == '1' and len(runs) == 3 and all(r.get('passed') for r in runs.values())
result = dict(passed=passed, exit_code=int(rc), stage=stage, stub=stub == '1',
              reset_ok=reset == '1', setup_attempted=attempted == '1',
              snapshot_retained=(root / 'dsa0-state.json').exists(), locks_released=True, runs=runs)
temporary = root / 'result.json.tmp'
temporary.write_text(json.dumps(result, indent=2) + '\n')
temporary.replace(root / 'result.json')
print(json.dumps(result))
PY
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# Shared convention: lab first, quiet second, held through setup, all runs and reset.
STAGE=locks
exec 9>>"$LOCK_DIR/lab.lock"
flock -x 9
LOCKED_LAB=1
exec 8>>"$LOCK_DIR/quiet.lock"
flock -x 8
LOCKED_QUIET=1
STAGE=preflight
if [[ "$STUB" != 1 ]]; then
  [[ -r "$SMOKE_KERNEL" ]] || { echo 'missing 39a kernel' >&2; exit 1; }
  # Read-only verification: node2 has online kmem; never online memory here.
  python3 - "$OUT/node2.json" <<'PY'
import json, sys
from pathlib import Path
node = Path('/sys/devices/system/node/node2')
info = node.joinpath('meminfo').read_text()
fields = {line.split()[2].rstrip(':'): int(line.split()[3]) for line in info.splitlines()}
blocks = {p.parent.name: p.read_text().strip() for p in node.glob('memory*/state')}
kmem = [str(p) for p in Path('/sys/bus/dax/drivers/kmem').glob('dax*')
        if (p / 'target_node').read_text().strip() == '2']
result = dict(meminfo_kib=fields, memory_blocks=blocks, kmem_devices=kmem)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + '\n')
if not kmem or not blocks or not any(s == 'online' for s in blocks.values()) or fields['MemFree'] < 2304 * 1024:
    raise SystemExit('host node2 requires online kmem and >=2304 MiB free; no changes made')
PY
  # Same stock-KVM/no-other-VMM check as tier-ratio, using read-only metadata.
  python3 - "$OUT/kvm-state.json" <<'PY'
import json, subprocess, sys
from pathlib import Path
mods = {}
for name in ('kvm', 'kvm_intel'):
    loaded = (Path('/sys/module') / name / 'srcversion').read_text().strip()
    installed = subprocess.run(['modinfo', '-F', 'srcversion', name], capture_output=True, text=True, check=True).stdout.strip()
    mods[name] = dict(loaded=loaded, installed=installed)
vmm = subprocess.run(['pgrep', '-x', 'firecracker|qemu-system-x86'], capture_output=True, text=True).stdout.split()
Path(sys.argv[1]).write_text(json.dumps(dict(modules=mods, other_vmms=vmm), indent=2) + '\n')
if any(not m['installed'] or m['loaded'] != m['installed'] for m in mods.values()) or vmm:
    raise SystemExit('requires stock KVM modules and no other VMM; retry later')
PY
  make -C "$PV_DIR" static > "$OUT/build.txt" 2>&1
fi
STAGE=setup
CONFIG_ATTEMPTED=1
configure setup
if [[ "$FAIL_MODE" == term ]]; then kill -TERM "$$"; fi
for mode in dsa cpu off; do
  STAGE=$mode
  engine=$mode
  guest_mode=daemon
  if [[ "$mode" == off ]]; then engine=cpu; guest_mode=disabled; fi
  command=(python3 "$PV_DIR/tcg-check.py" "$guest_mode" --accel kvm --engine "$engine"
           --host-node1 2 --node0-mib 2048 --node1-mib 2048 --workload-mib 384
           --kernel "$SMOKE_KERNEL" --wq /dev/dsa/wq0.0 --cid 4939 --timeout 600 --out "$OUT/$mode")
  record_argv "$OUT/$mode-argv.json" "${command[@]}"
  if [[ "$STUB" == 1 ]]; then
    mkdir "$OUT/$mode"
    echo "$mode" >> "$OUT/stub-events.txt"
    [[ "$FAIL_MODE" != "$mode" ]] || exit 23
    python3 - "$OUT/$mode/result.json" "$mode" <<'PY'
import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps(dict(passed=True, stub=True, mode=sys.argv[2])) + '\n')
PY
  else
    "${command[@]}" > "$OUT/$mode.txt" 2>&1 &
    CHILD=$!
    if wait "$CHILD"; then
      CHILD=
    else
      rc=$?
      CHILD=
      exit "$rc"
    fi
  fi
done
STAGE=complete
