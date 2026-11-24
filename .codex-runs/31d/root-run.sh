#!/usr/bin/env bash
# Claude/operator root shell only. Codex did not execute this file.
set -euo pipefail
cd /home/ijkim/agent-sandbox-cxl-wt/31d
V=$PWD/implementation/virtual_machine
M=$V/.local/metal/20261124-bg
R=/home/ijkim/agent-sandbox-cxl-metal/bg-20261124
N=(nice -n 19 numactl --cpunodebind=0 --membind=0)
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n' --remote-root "$R")

# All other sessions must finish and clean up their own VMs/consumers first.
# Verify the delivered bytes, then replace bud04 KVM only with zero refcounts.
runuser -u ijkim -- ssh bud04 'sudo -n bash -se' <<'REMOTE'
set -euo pipefail
R=/home/ijkim/agent-sandbox-cxl-metal/bg-20261124
cd "$R"
nice -n 19 numactl --cpunodebind=0 --membind=0 sha256sum --check deployment-SHA256SUMS
D=$R/bundle/modules
N=(nice -n 19 numactl --cpunodebind=0 --membind=0)
(cd "$D" && sha256sum --check SHA256SUMS)
test ! -d /sys/module/kvm_amd
test ! -d /sys/module/pool_memory_module
test "$(ls /sys/module/kvm/holders)" = kvm_intel
test "$(cat /sys/module/kvm_intel/refcnt)" -eq 0
"${N[@]}" rmmod kvm_intel
test "$(cat /sys/module/kvm/refcnt)" -eq 0
"${N[@]}" rmmod kvm
"${N[@]}" insmod "$D/kvm.ko" nx_huge_pages=0 enable_pmu=0 dax_nested_root_sync=0
"${N[@]}" insmod "$D/kvm-intel.ko" nested=0 pml=1 enable_apicv=0 flexpriority=0 preemption_timer=0
test "$(cat /sys/module/kvm/srcversion)" = 44646337589B12282F5B5B5
test "$(cat /sys/module/kvm_intel/srcversion)" = 390AC658FAB3461BDC5A951
mountpoint -q /sys/kernel/debug
REMOTE

# bud05 KVM replacement.
(cd "$M" && "${N[@]}" sha256sum --check deployment-SHA256SUMS)
D=$M/bundle/modules
(cd "$D" && sha256sum --check SHA256SUMS)
test ! -d /sys/module/kvm_amd
test ! -d /sys/module/pool_memory_module
test "$(ls /sys/module/kvm/holders)" = kvm_intel
test "$(cat /sys/module/kvm_intel/refcnt)" -eq 0
"${N[@]}" rmmod kvm_intel
test "$(cat /sys/module/kvm/refcnt)" -eq 0
"${N[@]}" rmmod kvm
"${N[@]}" insmod "$D/kvm.ko" nx_huge_pages=0 enable_pmu=0 dax_nested_root_sync=0
"${N[@]}" insmod "$D/kvm-intel.ko" nested=0 pml=1 enable_apicv=0 flexpriority=0 preemption_timer=0
test "$(cat /sys/module/kvm/srcversion)" = 44646337589B12282F5B5B5
test "$(cat /sys/module/kvm_intel/srcversion)" = 390AC658FAB3461BDC5A951
mountpoint -q /sys/kernel/debug
ulimit -l unlimited

for lane in 0 1 2; do
  "${N[@]}" runuser -u ijkim -- python3 "$V/metal.py" preflight --lane "$lane" \
    --peer bud04 --remote-root "$R" --bundle "$M/bundle" \
    --output "$M/operator-preflight-lane${lane}.json"
done
# Two correctness cases, 25 round trips each, distributed across 3 lane queues.
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 1 2 "${H[@]}" \
  --bundle "$M/bundle" --only '^numa-bg-correct-' \
  --output "$M/bg-correct-01" > "$M/bg-correct-01.log" 2>&1
# Eight timing cases; lane0 only, background/stopped/background/stopped.
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 "${H[@]}" \
  --bundle "$M/bundle" --only '^numa-bg-time-' \
  --output "$M/bg-time-01" > "$M/bg-time-01.log" 2>&1
# SWE: compare stopped promotion and background promotion on the same trace.
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 "${H[@]}" \
  --bundle "$M/bundle" --only '^(numa-bg-swe-n1024|numa-swe-n1024)$' \
  --output "$M/bg-swe-01" > "$M/bg-swe-01.log" 2>&1
"${N[@]}" python3 "$V/metal_report.py" "$M/bg-correct-01" "$M/bg-time-01" "$M/bg-swe-01" \
  --json "$M/bg-all.json" --markdown "$M/bg-all.md" > "$M/bg-all.log"
