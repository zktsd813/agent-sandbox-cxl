#!/usr/bin/env bash
# Run on bud05 as root. Keep both lab locks until our VMMs have exited and dsa0 is restored.
set -euo pipefail
umask 022
[[ $EUID == 0 ]] || { echo 'Run as root on bud05.' >&2; exit 1; }
[[ $(hostname -s) == bud05 || " $(hostname -I) " == *" 143.248.188.122 "* ]] || { echo 'Expected bud05.' >&2; exit 1; }
wt=$(cd "$(dirname "$0")/../.." && pwd)
if [[ ${1:-} != --bound ]]; then
    exec python3 -B "$wt/implementation/virtual_machine/e2_cpus.py" bash "$0" --bound
fi
read -r cpus vcpus vmm daemon_cpu < <(python3 -B "$wt/implementation/virtual_machine/e2_cpus.py" --single-vm 8)
pv=$wt/experiments/pv-demote
data=/Serverless/agent-sandbox-cxl/wt47/47a
kernel=$data/out/bzImage
old=/home/ijkim/agent-sandbox-cxl-wt/44/.local
cache=$old/tier44-live/experiments/tier-ratio/.local
config=$wt/implementation/virtual_machine/e2pool/configure.py
locks=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
export PV_DEMOTE_DIR=$pv PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
unset PV_FORCE_ENGINE

exec 9<"$locks/lab.lock"
flock -x 9
exec 8<"$locks/quiet.lock"
flock -x 8
[[ -c /dev/kvm && -c /dev/vhost-vsock && -r $kernel ]]
for mod in kvm kvm_intel; do
    [[ $(cat "/sys/module/$mod/srcversion") == "$(modinfo -F srcversion "$mod")" ]] || { echo "KVM module differs from runs44: $mod" >&2; exit 1; }
done
if pgrep -x 'qemu-system-x86|firecracker' >/dev/null; then echo 'Another VMM is running.' >&2; exit 1; fi
# node 2 is online kmem. The largest node-1 backend (druid) is 4344 MiB.
awk '$3=="MemFree:" && $4>=4344*1024 {ok=1} END {exit !ok}' /sys/devices/system/node/node2/meminfo
grep -qx 2 /sys/bus/dax/drivers/kmem/dax*/target_node
mkdir -p "$data/runs" "$wt/.local"
out=$(mktemp -d "$data/runs/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
live=$(mktemp -d "$wt/.local/47a-kvm-XXXXXX")
state=$out/dsa-state.json
child=
cleanup() {
    local rc=$?
    trap - EXIT INT TERM HUP
    if [[ -n $child ]]; then
        kill -TERM -- "-$child" 2>/dev/null || true
        wait "$child" 2>/dev/null || true
        for _ in {1..50}; do kill -0 -- "-$child" 2>/dev/null || break; sleep .1; done
        kill -KILL -- "-$child" 2>/dev/null || true
    fi
    if [[ -f $state ]]; then python3 "$config" reset --state-file "$state" > "$out/dsa-reset.json" || rc=1; fi
    rm -rf -- "$live"
    chown -hR --reference="$wt" "$out" || rc=1
    echo "$out"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

r=$live/experiments/tier-ratio
mkdir -p "$r/.local"
git init -q "$live"
cp "$old/tier-ref/tier.py" "$r/tier.py"
for version in 42 44 47a; do git -C "$live" apply --whitespace=error "$pv/tier-ratio-$version.patch"; done
ln -s "$wt/experiments/contention" "$live/experiments/contention"
ln -s "$cache/images" "$r/.local/images"
ln -s "$cache/traces" "$r/.local/traces"
cp "$cache"/overlay-initrd.* "$r/.local/"
make -C "$pv" .local/trx3 .local/pvcopyd
sha256sum "$kernel" "$r/tier.py" "$pv/.local/trx3" "$pv/.local/pvcopyd" > "$out/SHA256SUMS"
cat /sys/devices/system/node/node{0,2}/meminfo > "$out/nodes-before.txt"
dsa=/sys/bus/dsa/devices
if [[ $(cat "$dsa/dsa0/state") == disabled ]]; then
    python3 "$config" setup --state-file "$state" --wqs 1 --engines 4 > "$out/dsa-setup.json"
fi
wq=$dsa/wq0.0
[[ -c /dev/dsa/wq0.0 && $(cat "$dsa/dsa0/numa_node") == 0 && $(cat "$wq/state") == enabled &&
   $(cat "$wq/mode") == dedicated && $(cat "$wq/type") == user && $(cat "$wq/clients") == 0 ]] ||
    { echo 'Expected an idle dedicated user WQ on dsa0.' >&2; exit 1; }

for spec in 'sharkdp__bat-562 2048 536' 'gohugoio__hugo-12579 4608 1536' 'apache__druid-15402 5632 1288'; do
    read -r trace total fast <<< "$spec"
    [[ -r $old/runs44/$trace/DRAM/result.json && -r $r/.local/images/$trace-warm/rootfs.ext4 ]]
    for cond in E2 E2-mov; do
        opts=(--kernel-layout)
        if [[ $cond == E2-mov ]]; then opts+=(--node0-movable); fi
        run=$out/$trace/$cond
        setsid taskset -c "$vmm" python3 "$r/tier.py" run "$trace" --kernel "$kernel" --pv-dir "$pv" \
            --vm-mib "$total" --node0-mib "$fast" --vcpu-cpus "$vcpus" --vmm-cpus "$vmm" --pv-cpus "$daemon_cpu" \
            --pv-condition E2 --pv-42 --pv-wait sleep --pv-wq /dev/dsa/wq0.0 --headroom-mib 32 \
            --guest-cid 7471 --pv-port 10471 --host-residency --kvm-stats --no-lock "${opts[@]}" --out "$run" &
        child=$!
        wait "$child"
        child=
        python3 "$pv/node0mov.py" "$out" --out "$out/analysis" --runs44 "$old/runs44" --configured-kernel "$kernel"
    done
done
cat /sys/devices/system/node/node{0,2}/meminfo > "$out/nodes-after.txt"
