set -euo pipefail
cd /home/ijkim/agent-sandbox-cxl-wt/30e
V=$PWD/implementation/virtual_machine
M=$V/.local/metal/20261124-numa
R=/home/ijkim/agent-sandbox-cxl-metal/numa-20261124
N=(numactl --cpunodebind=0 --membind=0)
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n' --remote-root "$R")

# bud04 KVM 교체: 다른 session/consumer가 있으면 test/rmmod에서 중단.
runuser -u ijkim -- ssh bud04 'sudo -n bash -se' <<'REMOTE'
set -euo pipefail
D=/home/ijkim/agent-sandbox-cxl-metal/numa-20261124/bundle/modules
N=(numactl --cpunodebind=0 --membind=0)
cd "$D"
sha256sum --check SHA256SUMS
test ! -d /sys/module/kvm_amd
test ! -d /sys/module/pool_memory_module
test "$(ls /sys/module/kvm/holders)" = kvm_intel
test "$(cat /sys/module/kvm_intel/refcnt)" -eq 0
"${N[@]}" rmmod kvm_intel
test "$(cat /sys/module/kvm/refcnt)" -eq 0
"${N[@]}" rmmod kvm
"${N[@]}" insmod "$D/kvm.ko" nx_huge_pages=0 enable_pmu=0 dax_nested_root_sync=0
"${N[@]}" insmod "$D/kvm-intel.ko" nested=0 pml=1 enable_apicv=0 flexpriority=0 preemption_timer=0
test "$(cat /sys/module/kvm/srcversion)" = 254342C12F4775C0D698167
test "$(cat /sys/module/kvm_intel/srcversion)" = 390AC658FAB3461BDC5A951
mountpoint -q /sys/kernel/debug
REMOTE

# bud05 KVM 교체.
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
test "$(cat /sys/module/kvm/srcversion)" = 254342C12F4775C0D698167
test "$(cat /sys/module/kvm_intel/srcversion)" = 390AC658FAB3461BDC5A951
mountpoint -q /sys/kernel/debug
ulimit -l unlimited

# 비root 환경 재확인; 실제 root admission/evidence는 suite가 trial마다 만든다.
for lane in 0 1 2; do
  "${N[@]}" runuser -u ijkim -- python3 "$V/metal.py" preflight --lane "$lane" \
    --peer bud04 --remote-root "$R" --bundle "$M/bundle" \
    --output "$M/operator-preflight-lane${lane}.json"
done
# 정확성4개: 두 node dirty, homes-tamper, N0=0 회귀. 세 lane queue 병렬.
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 1 2 "${H[@]}" \
  --bundle "$M/bundle" --only '^numa-(correct|homes|regression)' \
  --output "$M/numa-correct-01" > "$M/numa-correct-01.log" 2>&1
# 시간20개: N0=0/256/1024, dirty node0/node1, lane0 ABAB, hashes/pool-state off.
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 "${H[@]}" \
  --bundle "$M/bundle" --only '^numa-time-' \
  --output "$M/numa-time-01" > "$M/numa-time-01.log" 2>&1
"${N[@]}" python3 "$V/metal_report.py" "$M/numa-correct-01" "$M/numa-time-01" \
  --json "$M/numa-comparison.json" --markdown "$M/numa-comparison.md" > "$M/numa-comparison.log"
