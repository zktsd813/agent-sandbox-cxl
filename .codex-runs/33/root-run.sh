#!/usr/bin/env bash
# Operator root shell only. Prepared by Codex; never executed by Codex.
set -euo pipefail
cd /home/ijkim/agent-sandbox-cxl-wt/33
V=$PWD/implementation/virtual_machine
M=$V/.local/metal/20261124-bg3
R=/home/ijkim/agent-sandbox-cxl-metal/bg3-20261124
N=(nice -n 19 numactl --physcpubind=24-31 --membind=0)
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n' --remote-root "$R")
test "$(id -u)" -eq 0
# Keep both locks through setup, every suite, reporting and final restoration.
exec 9>/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/lab.lock
flock -x 9
exec 8>/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock
flock -x 8
stamp=$(date -u +%Y%m%dT%H%M%SZ)-$$
S=$M/operator-$stamp
RS=$R/operator-$stamp
mkdir "$S"
sshroot() { runuser -u ijkim -- ssh bud04 sudo -n bash -se -- "$@"; }

# These functions run on each host. Capture stock identity and parameters before
# the first unload; a marker is written before mutation, including partial swaps.
host_capture() {
    local state=$1 name path
    mkdir -p "$state"
    for name in kvm kvm_intel; do
        test "$(cat /sys/module/$name/srcversion)" = "$(modinfo -F srcversion "$name")"
        cat /sys/module/$name/srcversion > "$state/$name.stock-srcversion"
        : > "$state/$name.parameters"
        for path in /sys/module/$name/parameters/*; do
            printf '%s=%s\n' "${path##*/}" "$(cat "$path")" >> "$state/$name.parameters"
        done
    done
    test ! -d /sys/module/kvm_amd
    test ! -d /sys/module/pool_memory_module
    test "$(ls /sys/module/kvm/holders)" = kvm_intel
    test "$(cat /sys/module/kvm_intel/refcnt)" -eq 0
}
host_patch() {
    local state=$1 modules=$2
    (cd "$modules" && sha256sum --check SHA256SUMS)
    test "$(modinfo -F srcversion "$modules/kvm.ko")" = 44646337589B12282F5B5B5
    touch "$state/kvm-touched"
    rmmod kvm_intel
    test "$(cat /sys/module/kvm/refcnt)" -eq 0
    rmmod kvm
    insmod "$modules/kvm.ko" nx_huge_pages=0 enable_pmu=0 dax_nested_root_sync=0
    insmod "$modules/kvm-intel.ko" nested=0 pml=1 enable_apicv=0 flexpriority=0 preemption_timer=0
    test "$(cat /sys/module/kvm/srcversion)" = 44646337589B12282F5B5B5
    test "$(cat /sys/module/kvm_intel/srcversion)" = 390AC658FAB3461BDC5A951
    mountpoint -q /sys/kernel/debug
}
host_restore() {
    local state=$1 name
    local -a params
    test -e "$state/kvm-touched" || return 0
    if test -d /sys/module/kvm_intel; then
        test "$(cat /sys/module/kvm_intel/refcnt)" -eq 0 || return 1
        rmmod kvm_intel || return 1
    fi
    if test -d /sys/module/kvm; then
        test "$(cat /sys/module/kvm/refcnt)" -eq 0 || return 1
        rmmod kvm || return 1
    fi
    for name in kvm kvm_intel; do
        mapfile -t params < "$state/$name.parameters"
        modprobe "$name" "${params[@]}" || return 1
        test "$(cat /sys/module/$name/srcversion)" = "$(cat "$state/$name.stock-srcversion")" || return 1
    done
    rm "$state/kvm-touched"
}
functions=$(declare -f host_capture host_patch host_restore)
local_dsa=/home/ijkim/agent-sandbox-cxl-wt/31e/experiments/dsa-bench/configure.py
remote_dsa=/home/ijkim/agent-sandbox-cxl-metal/dsa-20261124/configure.py
outputs=()
reports() {
    local -a existing=()
    local out
    for out in "${outputs[@]}"; do test ! -f "$out/suite.json" || existing+=("$out"); done
    if ((${#existing[@]})); then
        "${N[@]}" python3 "$V/metal_report.py" "${existing[@]}" --json "$S/report.json" --markdown "$S/report.md" > "$S/report.log" 2>&1
        for out in "${existing[@]}"; do
            "${N[@]}" python3 .codex-runs/32/analyze.py "$out" > "$out-diagnostics.json"
        done
    fi
}
cleanup() {
    local rc=$? failed=0
    trap - EXIT INT TERM HUP
    set +e
    reports || failed=1
    # Both DSA resets and both KVM restores are attempted even after a failure.
    if test -f "$S/dsa-state.json"; then
        "${N[@]}" python3 "$local_dsa" reset --state-file "$S/dsa-state.json" > "$S/dsa-reset.log" 2>&1 || failed=1
    fi
    sshroot "$RS" "$remote_dsa" <<'REMOTE' > "$S/remote-dsa-reset.log" 2>&1
set -euo pipefail
if test -f "$1/dsa-state.json"; then
  nice -n 19 numactl --physcpubind=24-31 --membind=0 python3 "$2" reset --state-file "$1/dsa-state.json"
fi
REMOTE
    test $? -eq 0 || failed=1
    "${N[@]}" bash -se -- "$S" <<< "$functions"$'\nhost_restore "$1"' > "$S/kvm-restore.log" 2>&1 || failed=1
    sshroot "$RS" <<< "$functions"$'\nhost_restore "$1"' > "$S/remote-kvm-restore.log" 2>&1 || failed=1
    flock -u 8
    flock -u 9
    if ((failed)); then printf 'Restoration/reporting failed; inspect %s and remote %s\n' "$S" "$RS" >&2; rc=1; fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

# 1. Locks already held. Verify complete deliveries on both hosts.
(cd "$M" && "${N[@]}" sha256sum --check deployment-SHA256SUMS) > "$S/sha256.log"
sshroot "$R" <<'REMOTE' > "$S/remote-sha256.log"
set -euo pipefail
cd "$1"
nice -n 19 numactl --physcpubind=24-31 --membind=0 sha256sum --check deployment-SHA256SUMS
REMOTE
# 2. Replace both stock KVMs with the identical 31d module pair.
"${N[@]}" bash -se -- "$S" "$M/bundle/modules" <<< "$functions"$'\nhost_capture "$1"\nhost_patch "$1" "$2"' > "$S/kvm-setup.log" 2>&1
sshroot "$RS" "$R/bundle/modules" <<< "$functions"$'\nhost_capture "$1"\nhost_patch "$1" "$2"' > "$S/remote-kvm-setup.log" 2>&1
# 3. Configure dedicated user DSA queues on both hosts. State belongs to this run.
"${N[@]}" python3 "$local_dsa" setup --wqs 4 --engines 4 --state-file "$S/dsa-state.json" > "$S/dsa-setup.log"
sshroot "$RS" "$remote_dsa" <<'REMOTE' > "$S/remote-dsa-setup.log"
set -euo pipefail
nice -n 19 numactl --physcpubind=24-31 --membind=0 python3 "$2" setup --wqs 4 --engines 4 --state-file "$1/dsa-state.json"
REMOTE
ulimit -l unlimited
for lane in 0 1 2; do
  "${N[@]}" runuser -u ijkim -- python3 "$V/metal.py" preflight --lane "$lane" --copy-engine dsa \
    --peer bud04 --remote-root "$R" --bundle "$M/bundle" --output "$S/preflight-lane$lane.json" > "$S/preflight-lane$lane.log"
done
run_suite() {
    local label=$1 lanes=$2 pattern=$3
    shift 3
    local out=$M/$stamp-$label
    outputs+=("$out")
    # The runner records receipts and cleans only its owned PID identities.
    "${N[@]}" python3 "$V/metal.py" suite --lanes $lanes "${H[@]}" --bundle "$M/bundle" \
        --only "$pattern" --output "$out" "$@" > "$out.log" 2>&1
}
# 4. Three correctness cases distributed over lanes 0–2; complete cases are
# 50 round trips (100 transfers), cancel is 25. All hashes on and detectors on.
run_suite correct '0 1 2' '^numa-bg-correct-(complete|cancel|complete-dsa)$' --guest-debug
# 5. 12 timing cases: n1024 cpu/dsa and n256 cpu, background/stopped, x2.
run_suite time '0' '^numa-bg-time-(n1024(-dsa)?|n256)-(background|stopped)-[12]$'
# 6. Exact recorded SWE commands, hashes on, lane0.
run_suite swe '0' '^(numa-swe-n1024|numa-bg-swe-n1024(-dsa)?)$'
# 7. Reports (also attempted from trap after any failed suite).
reports
# 8. EXIT trap resets both DSA devices, restores both stock KVMs, releases locks.
