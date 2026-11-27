#!/usr/bin/env bash
# Claude's physical test entry. One controller owns both host changes and cleanup.
set -euo pipefail
stage=$1
shift
case $stage in guest|pool|method1|method2|two-host) ;; *) exit 2 ;; esac
test "$(id -u)" = 0
repo=$(cd "$(dirname "$0")/../.." && pwd)
bundle=${E2_BUNDLE:-/Serverless/agent-sandbox-cxl/wt47/47d/bundle}
remote_bundle=${E2_PEER_BUNDLE:-/home/ijkim/agent-sandbox-cxl-metal/47d/bundle}
peer=bud04
root="/Serverless/agent-sandbox-cxl/wt47/47d/runs/$(date -u +%Y%m%dT%H%M%SZ)-$$-$stage"
remote_root="$(dirname "$remote_bundle")/runs/${root##*/}"
locks=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
exec 9>"$locks/lab.lock"; flock -x 9
exec 8>"$locks/quiet.lock"; flock -x 8
N=(nice -n 19 taskset -c 20-31 numactl --membind=0)
peer_shell() {
    local cmd
    printf -v cmd '%q ' sudo -n nice -n 19 taskset -c 20-31 numactl --membind=0 bash -se -- "$@"
    runuser -u ijkim -- ssh -T -o BatchMode=yes bud04 "$cmd"
}
mkdir -p "$root"
roles=(A)
if [[ $stage = two-host ]]; then
    roles+=(B)
    # Keep the peer's local shared locks on a dedicated SSH session until restore.
    printf -v lock_cmd '%q ' sudo -n bash -c 'set -eu; exec 9>"$1/lab.lock"; flock -xn 9; exec 8>"$1/quiet.lock"; flock -xn 8; echo LOCKED; cat >/dev/null' bash "$locks"
    coproc PEER_LOCK { runuser -u ijkim -- ssh -T -o BatchMode=yes bud04 "$lock_cmd"; }
    read -r -t 20 locked <&"${PEER_LOCK[0]}"
    test "$locked" = LOCKED
fi

precheck() {
    local b=$1 stage=$2 m p
    (cd "$b" && sha256sum -c SHA256SUMS >&2)
    for m in kvm kvm_intel; do
        p="$b/modules/${m/_/-}.ko"
        test "$(modinfo -F vermagic "$p")" = "$(modinfo -F vermagic "$m")"
        test -n "$(modinfo -F srcversion "$m")"
        test "$(cat "/sys/module/$m/srcversion")" = "$(modinfo -F srcversion "$m")"
    done
    test "$(cat /sys/module/kvm/refcnt)" = 1
    test "$(cat /sys/module/kvm_intel/refcnt)" = 0
    test "$(ls /sys/module/kvm/holders)" = kvm_intel
    test ! -d /sys/module/kvm_amd
    test ! -d /sys/module/pool_memory_module
    test ! -d /sys/module/e2pool
    mountpoint -q /sys/kernel/debug
    test "$(modinfo -F vermagic "$b/modules/e2pool.ko")" = "$(modinfo -F vermagic kvm)"
    if [[ $stage != guest ]]; then
        python3 "$b/metal.py" idle --devices /dev/dax62.0 /dev/dax63.0 >&2
        for m in dax62.0 dax63.0; do
            test "$(cat /sys/bus/dax/devices/$m/align)" = 4096
            cat /sys/bus/dax/devices/$m/{resource,size}
        done
        sha256sum /sys/firmware/acpi/tables/CEDT | cut -d' ' -f1
        tr ' ' '\n' < /proc/cmdline | grep '^memmap='
    fi
}
setup() {
    local state=$1 b=$2 stage=$3 role=$4 m p base bytes pages first count
    mkdir -p "$state"
    for m in kvm kvm_intel; do
        cat /sys/module/$m/srcversion > "$state/$m.stock"
        for p in /sys/module/$m/parameters/*; do
            printf '%s=%s\n' "${p##*/}" "$(cat "$p")"
        done > "$state/$m.parameters"
    done
    touch "$state/kvm-touched"
    rmmod kvm_intel
    test "$(cat /sys/module/kvm/refcnt)" = 0
    rmmod kvm
    insmod "$b/modules/kvm.ko" nx_huge_pages=0 enable_pmu=0 dax_nested_root_sync=0
    insmod "$b/modules/kvm-intel.ko" nested=0 pml=1 enable_apicv=0 flexpriority=0 preemption_timer=0
    for m in kvm kvm_intel; do
        test "$(cat /sys/module/$m/srcversion)" = "$(modinfo -F srcversion "$b/modules/${m/_/-}.ko")"
    done
    if [[ $stage != guest ]]; then
        base=$(cat /sys/bus/dax/devices/dax62.0/resource)
        bytes=$(cat /sys/bus/dax/devices/dax62.0/size)
        pages=$((bytes / 4096)); first=0; count=$pages
        if [[ $stage = two-host ]]; then
            count=$((pages/2))
            if [[ $role = B ]]; then first=$count; fi
        fi
        touch "$state/pool-touched"
        insmod "$b/modules/e2pool.ko" base="$base" bytes="$bytes" first="$first" count="$count"
        # One WQ per host, exclusive to the fleet. configure saves state before its first write.
        python3 "$b/configure.py" setup --wqs 1 --engines 1 --state-file "$state/dsa.json"
    fi
}
restore() {
    local state=$1 b=$2 rc=0 m line p
    set +e
    if [[ -f $state/dsa.json ]]; then python3 "$b/configure.py" reset --state-file "$state/dsa.json" || rc=1; fi
    if [[ -f $state/pool-touched && -d /sys/module/e2pool ]]; then rmmod e2pool || rc=1; fi
    if [[ -f $state/kvm-touched ]]; then
        for m in kvm_intel kvm; do
            if [[ -d /sys/module/$m ]]; then
                if [[ $(cat /sys/module/$m/refcnt) = 0 ]]; then rmmod "$m" || rc=1; else rc=1; fi
            fi
        done
        for m in kvm kvm_intel; do
            modprobe "$m" || rc=1
            test "$(cat /sys/module/$m/srcversion)" = "$(cat "$state/$m.stock")" || rc=1
            while IFS= read -r line; do
                p=${line%%=*}
                [[ $(cat "/sys/module/$m/parameters/$p") = "${line#*=}" ]] || echo "restored parameter differs $m.$p" >&2
            done < "$state/$m.parameters"
        done
        if ((rc==0)); then rm "$state/kvm-touched"; fi
    fi
    return "$rc"
}
functions=$(declare -f precheck setup restore)
on_host() {
    local role=$1 op=$2
    local args
    case $op in
        precheck) args=('"$1" "$2"') ;;
        *) args=('"$3" "$1" "$2" "$4"') ;;
    esac
    local code="$functions"$'\n'"$op ${args[0]}"
    if [[ $role = A ]]; then
        "${N[@]}" bash -se -- "$bundle" "$stage" "$root/state" "$role" <<< "$code"
    else
        peer_shell "$remote_bundle" "$stage" "$remote_root/state" "$role" <<< "$code"
    fi
}
cleanup() {
    local rc=$? role
    trap - EXIT HUP INT TERM
    set +e
    for role in "${roles[@]}"; do
        on_host "$role" restore >"$root/restore-$role.log" 2>&1 || rc=1
    done
    if [[ $stage = two-host ]]; then
        exec {peer_lock_input}>&-
        wait "$peer_lock_pid" || rc=1
    fi
    chown -R ijkim:ijkim "$root" || rc=1
    exit "$rc"
}
if [[ $stage = two-host ]]; then peer_lock_input=${PEER_LOCK[1]}; peer_lock_pid=$PEER_LOCK_PID; fi
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
for role in "${roles[@]}"; do on_host "$role" precheck >"$root/geometry-$role"; done
if [[ $stage = two-host ]]; then cmp "$root/geometry-A" "$root/geometry-B"; fi
for role in "${roles[@]}"; do on_host "$role" setup; done
ulimit -l unlimited
"${N[@]}" python3 "$repo/harness/trace-replay/experiment.py" fc-e2 --stage "$stage" \
    --bundle "$bundle" --out "$root" --peer-bundle "$remote_bundle" --peer-out "$remote_root" "$@"
