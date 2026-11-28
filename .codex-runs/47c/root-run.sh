#!/usr/bin/env bash
# bud05 operator entrypoint. Hold both host locks through the last WQ drain and restore.
set -euo pipefail
args=("$@")
cpus=${E2_CPUS:-}
cxl_mib=768
seed=47
while (($#)); do
    case "$1" in
        --cpus) cpus=$2; shift 2 ;;
        --cxl-mib) cxl_mib=$2; shift 2 ;;
        --seed) seed=$2; shift 2 ;;
        --help|-h) echo "root-run.sh [--cpus LIST] [--cxl-mib 768] [--seed 47]"; exit 0 ;;
        *) echo "unknown argument $1" >&2; exit 2 ;;
    esac
done
root=$(cd "$(dirname "$0")/../.." && pwd)
cpus=$(E2_CPUS="$cpus" python3 -B "$root/implementation/virtual_machine/e2_cpus.py")
if [[ ${FLEET47_LOCKED:-0} != 1 ]]; then
    [[ $EUID == 0 ]] || { echo "run from a root shell on bud05" >&2; exit 1; }
    exec nice -n 19 taskset -c "$cpus" numactl --membind=0 \
        flock -x /home/ijkim/agent-sandbox-cxl-latest/.codex-runs/lab.lock \
        flock -x /home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock \
        env FLEET47_LOCKED=1 bash "$0" "${args[@]}"
fi
pv=$root/experiments/pv-demote
big=/Serverless/agent-sandbox-cxl/wt47/47c
campaign=$big/runs/$(date -u +%Y%m%dT%H%M%SZ)-$$
configure=$root/implementation/virtual_machine/e2pool/configure.py
state=$campaign/dsa-state.json
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
mkdir -p "$big/runs"
mkdir "$campaign"
active=
initial_dsa=
cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    set +e
    if [[ -n "$active" ]]; then
        kill -TERM "$active" 2>/dev/null
        wait "$active"
    fi
    if [[ -f "$state" ]]; then
        python3 "$configure" reset --state-file "$state" >"$campaign/dsa-reset.log" 2>&1 || rc=1
    fi
    if [[ -n "$initial_dsa" ]]; then
        [[ $(cat /sys/bus/dsa/devices/dsa0/state) == "$initial_dsa" &&
           $(cat /sys/bus/dsa/devices/wq0.0/clients) == 0 ]] || rc=1
        if pgrep -x 'firecracker|qemu-system-x86|pvcopyd|pvcopyd-fleet' >/dev/null; then rc=1; fi
    fi
    {
        echo "exit=$rc"
        cat /sys/bus/dsa/devices/{dsa0,wq0.0}/state
        cat /sys/bus/dsa/devices/wq0.0/clients
        pgrep -a -x 'qemu-system-x86|pvcopyd|pvcopyd-fleet' || true
    } > "$campaign/after.txt"
    echo "$campaign"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# The lab hostname is ubuntu on bud05. Verify its address as well as the local topology.
if [[ "$(hostname -s)" != bud05 && " $(hostname -I) " != *" 143.248.188.122 "* ]]; then
    echo "bud05 required" >&2
    exit 1
fi
[[ -r /dev/kvm && -w /dev/kvm && -r /dev/vhost-vsock && -w /dev/vhost-vsock ]]
if pgrep -a -x 'firecracker|qemu-system-x86|pvcopyd|pvcopyd-fleet'; then
    echo "another VM or copy daemon is active" >&2
    exit 1
fi
initial_dsa=$(cat /sys/bus/dsa/devices/dsa0/state)
{
    hostname -I
    uname -a
    git -C "$root" rev-parse HEAD
    cat /sys/module/{kvm,kvm_intel}/srcversion
    cat /sys/devices/system/node/node{0,2}/meminfo
    cat /sys/bus/dsa/devices/{dsa0,wq0.0}/state
    cat /sys/bus/dsa/devices/wq0.0/{clients,mode}
} > "$campaign/before.txt"
mkdir -p "$big/build"
if [[ ! -e "$pv/.local" ]]; then ln -s "$big/build" "$pv/.local"; fi
make -C "$pv" -j3 fleet >"$campaign/build.log" 2>&1
python3 "$pv/fleetvm.py" --cpus "$cpus" --list-traces > "$campaign/prepared-traces.json"
# Reuse an idle configured dedicated queue, or restore the original disabled dsa0 on exit.
if [[ $initial_dsa == disabled ]]; then
    python3 "$configure" setup --wqs 1 --engines 4 --state-file "$state" > "$campaign/dsa-setup.log" 2>&1
fi
[[ $(cat /sys/bus/dsa/devices/wq0.0/mode) == dedicated &&
   $(cat /sys/bus/dsa/devices/wq0.0/state) == enabled &&
   $(cat /sys/bus/dsa/devices/wq0.0/clients) == 0 && -w /dev/dsa/wq0.0 ]]

run_condition() {
    local k=$1 mode=$2 name=$3
    shift 3
    python3 "$pv/fleetvm.py" --k "$k" --mode "$mode" --cpus "$cpus" --cxl-mib "$cxl_mib" \
        --seed "$seed" --locks-held --out "$campaign/$name" "$@" >"$campaign/$name.log" 2>&1 &
    active=$!
    local rc=0
    wait "$active" || rc=$?
    active=
    ((rc == 0)) || { cat "$campaign/$name.log" >&2; return "$rc"; }
}
for k in 1 4 8; do
    run_condition "$k" dram "k$k-dram"
    run_condition "$k" shared "k$k-shared-off"
done
run_condition 8 legacy k8-private
run_condition 8 shared k8-shared-on --tuned
python3 "$pv/fleetreport.py" "$campaign" --out "$campaign/analysis" >"$campaign/analysis.jsonl"
