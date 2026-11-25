#!/usr/bin/env bash
# Operator root shell only. Prepared by Codex; never executed by Codex.
set -euo pipefail
cd /home/ijkim/agent-sandbox-cxl-wt/38
V=$PWD/implementation/virtual_machine
M=$V/.local/metal/20261125-bg7
R=/home/ijkim/agent-sandbox-cxl-metal/bg7-20261125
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
chown ijkim:ijkim "$S"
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
    local state=$1 name line key want got
    test -e "$state/kvm-touched" || return 0
    if test -d /sys/module/kvm_intel; then
        test "$(cat /sys/module/kvm_intel/refcnt)" -eq 0 || return 1
        rmmod kvm_intel || return 1
    fi
    if test -d /sys/module/kvm; then
        test "$(cat /sys/module/kvm/refcnt)" -eq 0 || return 1
        rmmod kvm || return 1
    fi
    # Stock modules with default parameters (saved values may hold spaces, e.g.
    # vmentry_l1d_flush=not required, which modprobe rejects). Compare afterwards.
    for name in kvm kvm_intel; do
        modprobe "$name" || return 1
        test "$(cat /sys/module/$name/srcversion)" = "$(cat "$state/$name.stock-srcversion")" || return 1
        while IFS= read -r line; do
            key=${line%%=*}; want=${line#*=}
            got=$(cat /sys/module/$name/parameters/$key 2>/dev/null || echo MISSING)
            test "$got" = "$want" || echo "param differs after restore: $name.$key=$got (was $want)"
        done < "$state/$name.parameters"
    done
    rm "$state/kvm-touched"
}
functions=$(declare -f host_capture host_patch host_restore)
local_dsa=/home/ijkim/agent-sandbox-cxl-wt/31e/experiments/dsa-bench/configure.py
remote_dsa=/home/ijkim/agent-sandbox-cxl-metal/dsa-20261124/configure.py
outputs=()
suite_failed=0
# Change ownership only on this run's outputs, never on bundle/raw inputs.
make_writable() {
    local out path failed=0
    chown -R ijkim:ijkim "$S" || failed=1
    for out in "${outputs[@]}"; do
        if test -d "$out"; then chown -R ijkim:ijkim "$out" || failed=1; fi
        for path in "$out.log" "$out-diagnostics.json" "$out-copy-diagnostics.json"; do
            if test -f "$path"; then chown ijkim:ijkim "$path" || failed=1; fi
        done
    done
    sshroot "$RS" "$R/runs/20261125-bg7" "$stamp" <<'REMOTE'
set -euo pipefail
if test -d "$1"; then chown -R ijkim:ijkim "$1"; fi
for out in "$2/$3"-*; do
    if test -d "$out"; then chown -R ijkim:ijkim "$out"; fi
done
REMOTE
    test $? -eq 0 || failed=1
    return "$failed"
}
reports() {
    local -a existing=()
    local out failed=0
    for out in "${outputs[@]}"; do test ! -f "$out/suite.json" || existing+=("$out"); done
    if ((${#existing[@]})); then
        "${N[@]}" python3 "$V/metal_report.py" "${existing[@]}" --json "$S/report.json" --markdown "$S/report.md" --check-cpu-saving > "$S/report.log" 2>&1 || failed=1
        for out in "${existing[@]}"; do
            "${N[@]}" python3 .codex-runs/32/analyze.py "$out" > "$out-diagnostics.json" || failed=1
            "${N[@]}" python3 .codex-runs/34/analyze.py "$out" --check > "$out-copy-diagnostics.json" || failed=1
        done
    fi
    return "$failed"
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
    make_writable || failed=1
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
for lane in 0 1; do
  "${N[@]}" runuser -u ijkim -- python3 "$V/metal.py" preflight --lane "$lane" --copy-engine dsa \
    --peer bud04 --remote-root "$R" --bundle "$M/bundle" --output "$S/preflight-lane$lane.json" > "$S/preflight-lane$lane.log" 2>&1 \
    || echo "preflight lane$lane rc=$?" >> "$S/suite-rc.log"
done
run_suite() {
    local label=$1 lanes=$2 pattern=$3
    shift 3
    local out=$M/$stamp-$label
    outputs+=("$out")
    # The runner records receipts and cleans only its owned PID identities.
    "${N[@]}" python3 "$V/metal.py" suite --lanes $lanes "${H[@]}" --bundle "$M/bundle" \
        --only "$pattern" --output "$out" "$@" > "$out.log" 2>&1 || {
        printf 'suite %s rc=%s\n' "$label" "$?" >> "$S/suite-rc.log"
        suite_failed=1
    }
    make_writable || suite_failed=1
    printf 'suite %s done %s\n' "$label" "$(date -u +%T)" >> "$S/suite-rc.log"
}
# 4. Dedicated DSA flush visibility probe, on lane1's idle DAX/WQ only.
# A writes+CLWB; B retains old clean lines; omission must show old values;
# DSA Cache Flush must reveal only the new peer values. No CPU inv after DMA.
"${N[@]}" python3 "$V/metal.py" idle --devices /dev/dax60.0 /dev/dax61.0
sshroot <<'REMOTE'
nice -n 19 numactl --physcpubind=24-31 --membind=0 python3 /home/ijkim/agent-sandbox-cxl-metal/bg7-20261125/code/metal.py idle --devices /dev/dax60.0 /dev/dax61.0
REMOTE
"${N[@]}" python3 "$V/metal.py" probe "${H[@]}" --bundle "$M/bundle" \
    --probe-device /dev/dax60.0 --probe-offset 0 --probe-bytes 4096 \
    --dsa-flush-probe --probe-wq /dev/dsa/wq0.1 --probe-cpus 24,25 \
    --output "$S/dsa-flush-probe.json" > "$S/dsa-flush-probe.log" 2>&1 || {
    echo "DSA flush probe failed rc=$?" >> "$S/suite-rc.log"; suite_failed=1;
}
# 5. Correctness, lane1: 50 iterations = 100 directed hops, hashes/debug on.
run_suite correct-cpu-saving-lane1 '1' '^numa-bg-correct-cpu-saving$' --guest-debug
# 6. Timing, lane0: each 25 iterations = 50 directed hops, hashes/debug off.
run_suite time-arm1-cpu5 '0' '^numa-bg-time-cpu-saving-arm1$'
run_suite time-arm2-cpu1 '0' '^numa-bg-time-cpu-saving-arm2$'
run_suite time-arm3-dsa-sleep '0' '^numa-bg-time-cpu-saving-arm3$'
run_suite time-arm4-dsa-spin '0' '^numa-bg-time-cpu-saving-arm4$'
# 7. EXIT trap reports core-seconds, wall stages, VM stops, guest benchmark loss;
# resets both DSA devices, restores stock KVM using plain modprobe, unlocks.
test "$suite_failed" -eq 0
