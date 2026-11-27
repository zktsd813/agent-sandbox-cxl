#!/usr/bin/env bash
# Claude's physical test entry. One controller owns both host changes and cleanup.
set -euo pipefail
if [[ ${1:-} != --bound ]]; then
    exec nice -n 19 taskset -c 9-12,73-76 numactl --membind=0 bash "$0" --bound "$@"
fi
shift
stage=$1
shift
case $stage in merge|guest|pool|method1|method2|two-host) ;; *) exit 2 ;; esac
test "$(id -u)" = 0
[[ $(hostname -s) == bud05 || " $(hostname -I) " == *" 143.248.188.122 "* ]]
export PYTHONDONTWRITEBYTECODE=1
repo=$(cd "$(dirname "$0")/../.." && pwd)
bundle=${E2_BUNDLE:-/Serverless/agent-sandbox-cxl/wt47/47d/bundle}
remote_bundle=${E2_PEER_BUNDLE:-/home/ijkim/agent-sandbox-cxl-metal/47d/bundle}
root="/Serverless/agent-sandbox-cxl/wt47/47d/runs/$(date -u +%Y%m%dT%H%M%SZ)-$$-$stage"
remote_root="$(dirname "$remote_bundle")/runs/${root##*/}"
locks=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
exec 9<"$locks/lab.lock"; flock -x 9
exec 8<"$locks/quiet.lock"; flock -x 8
N=(nice -n 19 taskset -c 9-12,73-76 numactl --membind=0)
peer_shell() {
    local cmd
    printf -v cmd '%q ' sudo -n nice -n 19 taskset -c 9-12,73-76 numactl --membind=0 bash -se -- "$@"
    runuser -u ijkim -- ssh -T -o BatchMode=yes bud04 "$cmd"
}
args=(--stage "$stage" --bundle "$bundle" --out "$root" --peer-bundle "$remote_bundle" --peer-out "$remote_root")
for arg in "$@"; do
    case ${arg%%=*} in --stage|--bundle|--out|--peer-bundle|--peer-out|--describe) exit 2 ;; esac
done
shape=$("${N[@]}" python3 "$repo/harness/trace-replay/experiment.py" fc-e2 "${args[@]}" "$@" --describe)
read -r vms pool_mib <<< "$shape"
mkdir -p "$root"
printf 'Stage %s, results %s\n' "$stage" "$root"
roles=(A)
if [[ $stage = two-host ]]; then roles+=(B); fi
peer_locked=0
if [[ $stage != guest && $stage != merge ]]; then
    # Keep the peer's local shared locks on a dedicated SSH session until restore.
    printf -v lock_cmd '%q ' sudo -n nice -n 19 taskset -c 9-12,73-76 numactl --membind=0 bash -c 'set -eu; exec 9<"$1/lab.lock"; flock -xn 9; exec 8<"$1/quiet.lock"; flock -xn 8; echo LOCKED; cat >/dev/null' bash "$locks"
    coproc PEER_LOCK { runuser -u ijkim -- ssh -T -o BatchMode=yes bud04 "$lock_cmd"; }
    read -r -t 20 locked <&"${PEER_LOCK[0]}"
    test "$locked" = LOCKED
    peer_locked=1
    peer_lock_input=${PEER_LOCK[1]}
    peer_lock_pid=$PEER_LOCK_PID
fi

precheck() {
    local b=$1 stage=$2 vms=$5 capacity=$6 m p
    (cd "$b" && sha256sum --strict -c SHA256SUMS >&2)
    (cd "$b" && awk '$2 !~ /^.\/modules\// {print}' SHA256SUMS | sort -k2)
    command -v setpriv >/dev/null
    if [[ $4 = B ]]; then
        [[ $(hostname -s) = bud04 || " $(hostname -I) " = *" 143.248.188.22 "* ]]
    fi
    if [[ $(uname -r) = 6.6.0-rc6-niagara-lreclaim-20260923 ]]; then
        test "$(modinfo -F srcversion "$b/modules/kvm.ko")" = ED8EBE69C1E4C566F4B53E5
        test "$(modinfo -F srcversion "$b/modules/kvm-intel.ko")" = 390AC658FAB3461BDC5A951
    fi
    for m in kvm kvm_intel; do
        p="$b/modules/${m/_/-}.ko"
        test "$(modinfo -F vermagic "$p")" = "$(modinfo -F vermagic "$m")"
        test -n "$(modinfo -F srcversion "$m")"
        test "$(cat "/sys/module/$m/srcversion")" = "$(modinfo -F srcversion "$m")"
    done
    test "$(modinfo -F srcversion kvm)" != "$(modinfo -F srcversion "$b/modules/kvm.ko")"
    test -s "/boot/config-$(uname -r)"
    sha256sum "/boot/config-$(uname -r)" "$(modinfo -n kvm)" >&2
    test "$(cat /sys/module/kvm/refcnt)" = 1
    test "$(cat /sys/module/kvm_intel/refcnt)" = 0
    test "$(ls /sys/module/kvm/holders)" = kvm_intel
    test ! -d /sys/module/kvm_amd
    test ! -d /sys/module/pool_memory_module
    test ! -d /sys/module/e2pool
    mountpoint -q /sys/kernel/debug
    if [[ $stage = two-host ]]; then
        awk -F: '/^(vendor_id|cpu family|model[[:space:]]*:|stepping|microcode)/ {print $1,$2}' /proc/cpuinfo | sort -u
        cat /sys/devices/system/cpu/smt/active
        for m in 9 10 11 12 73 74 75 76; do
            cat "/sys/devices/system/cpu/cpu$m/topology/"{physical_package_id,core_id}
        done
    fi
    test "$(modinfo -F vermagic "$b/modules/e2pool.ko")" = "$(modinfo -F vermagic kvm)"
    if [[ $stage != guest && $stage != merge ]]; then
        python3 -B "$b/configure.py" setup --dry-run --wqs 1 --engines 1 --state-file "$3/dsa.json" >&2
        python3 -B "$b/metal.py" idle --devices /dev/dax62.0 /dev/dax63.0 >&2
        for m in dax62.0 dax63.0; do
            test "$(cat /sys/bus/dax/devices/$m/align)" = 4096
            cat /sys/bus/dax/devices/$m/{resource,size}
        done
        test "$(( $(cat /sys/bus/dax/devices/dax62.0/size) ))" -ge "$(( capacity << 20 ))"
        test "$(( $(cat /sys/bus/dax/devices/dax63.0/size) ))" -ge "$(( vms * 80 << 20 ))"
        test "$(( $(cat /sys/bus/dax/devices/dax63.0/resource) % (16<<20) ))" = 0
        sha256sum /sys/firmware/acpi/tables/CEDT >&2
        python3 - <<'CEDT'
from pathlib import Path
import struct
data=Path('/sys/firmware/acpi/tables/CEDT').read_bytes()
assert data[:4]==b'CEDT' and len(data)==int.from_bytes(data[4:8],'little') and sum(data)%256==0
pos=36
windows=[]
while pos<len(data):
    kind,_,length=struct.unpack_from('<BBH',data,pos)
    assert 4<=length<=len(data)-pos
    if kind==1: windows.append(struct.unpack_from('<QQ',data,pos+8))
    pos+=length
assert pos==len(data)
print('CEDT',sorted(windows))
CEDT
        tr ' ' '\n' < /proc/cmdline | grep '^memmap='
    fi
}
setup() {
    local state=$1 b=$2 stage=$3 role=$4 capacity=$6 m p base bytes pages first count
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
    if [[ $stage != guest && $stage != merge ]]; then
        base=$(cat /sys/bus/dax/devices/dax62.0/resource)
        bytes=$((capacity << 20))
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
                [[ $(cat "/sys/module/$m/parameters/$p") = "${line#*=}" ]] || { echo "restored parameter differs $m.$p" >&2; rc=1; }
            done < "$state/$m.parameters"
        done
        test "$(cat /sys/module/kvm/refcnt)" = 1 || rc=1
        test "$(cat /sys/module/kvm_intel/refcnt)" = 0 || rc=1
        test "$(ls /sys/module/kvm/holders)" = kvm_intel || rc=1
        if ((rc==0)); then
            rm "$state/kvm-touched"
            local dsa=unused
            if [[ -f $state/pool-touched ]]; then dsa=$(cat /sys/bus/dsa/devices/dsa0/state); fi
            echo "RESTORED role=${4:-A} kvm=$(cat /sys/module/kvm/srcversion) refcnt=1,0 dsa=$dsa"
        fi
    fi
    if [[ -d $state && ${4:-A} = B ]]; then chown -R ijkim:ijkim "${state%/state}" || rc=1; fi
    return "$rc"
}
maintain() {
    local b=$1 stage=$2 state=$3 role=$4 vms=$5 capacity=$6 action=$7 seed=$8
    local mib=$((1<<20)) vm off bytes left op dev
    [[ $stage != guest && $stage != merge ]] || return 0
    case $action in
        invalidate)
            for ((off=0; off<(capacity<<20); off+=64*mib)); do
                left=$(( (capacity<<20)-off )); bytes=$(( left<64*mib ? left : 64*mib ))
                printf 'inv\nquit\n' | "$b/metal-probe" /dev/dax62.0 "$off" "$bytes"
            done
            op=$'inv\nquit';;
        prepare) op=$'zero\nwb\nquit';;
        peer-read)
            for dev in /dev/dax62.0 /dev/dax63.0; do
                printf 'inv\nread\nquit\n' | "$b/metal-probe" "$dev" 0 4096 |
                    python3 -c 'import sys,json; assert any(r.get("errors")==0 and r.get("value")==int(sys.argv[1]) for r in map(json.loads,sys.stdin))' "$seed"
            done
            return;;
        peer-write)
            for dev in /dev/dax62.0 /dev/dax63.0; do
                printf 'fill %s\nwb\nquit\n' "$seed" | "$b/metal-probe" "$dev" 0 4096
            done
            return;;
        refresh) op=$'inv\nquit';;
        *) return 1;;
    esac
    for ((vm=0; vm<vms; vm++)); do
        off=$((vm*80*mib))
        printf '%s\n' "$op" | "$b/metal-probe" /dev/dax63.0 "$off" "$((16*mib))"
        printf '%s\n' "$op" | "$b/metal-probe" /dev/dax63.0 "$((off+16*mib))" "$((64*mib))"
    done
}
functions=$(declare -f precheck setup restore maintain)
on_host() {
    local role=$1 op=$2 action=${3:-}
    local invoke
    case $op in
        setup|restore) invoke="$op"' "$3" "$1" "$2" "$4" "$5" "$6"' ;;
        *) invoke="$op"' "$@"' ;;
    esac
    local code=$'set -eo pipefail\n'"$functions"$'\n'"$invoke"
    if [[ $role = A ]]; then
        "${N[@]}" bash -se -- "$bundle" "$stage" "$root/state" "$role" "$vms" "$pool_mib" "$action" "$seed" <<< "$code"
    else
        peer_shell "$remote_bundle" "$stage" "$remote_root/state" "$role" "$vms" "$pool_mib" "$action" "$seed" <<< "$code"
    fi
}
seed=$(( (RANDOM<<16) | RANDOM | 1 ))
cleanup() {
    local rc=$? role
    trap - EXIT HUP INT TERM
    set +e
    for role in "${roles[@]}"; do
        on_host "$role" restore >"$root/restore-$role.log" 2>&1 || rc=1
    done
    if ((peer_locked)); then
        exec {peer_lock_input}>&-
        wait "$peer_lock_pid" || rc=1
    fi
    chown -R ijkim:ijkim "$root" || rc=1
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
if ((peer_locked)) && [[ $stage != two-host ]]; then
    # Both physical hosts can see these CXL bytes. A one-host VM run only reads
    # the peer's idle state and holds its existing lock fds. It needs no peer bundle.
    peer_shell <<'PEER_IDLE'
set -eu
[[ $(hostname -s) = bud04 || " $(hostname -I) " = *" 143.248.188.22 "* ]]
test ! -d /sys/module/e2pool
for dev in /dev/dax62.0 /dev/dax63.0; do
    test -c "$dev"
    rc=0; output=$(fuser -v "$dev" 2>&1) || rc=$?
    test "$rc" = 1 && test -z "$output" || { echo "peer DAX busy or unreadable: $dev $output" >&2; exit 1; }
done
PEER_IDLE
fi
for role in "${roles[@]}"; do on_host "$role" precheck >"$root/geometry-$role"; done
if [[ $stage = two-host ]]; then cmp "$root/geometry-A" "$root/geometry-B"; fi
if [[ $stage != guest && $stage != merge ]]; then
    for role in "${roles[@]}"; do on_host "$role" maintain invalidate >"$root/invalidate-$role.log"; done
    if [[ $stage = two-host ]]; then
        on_host A maintain peer-write >"$root/canary-write.log"
        on_host B maintain peer-read >"$root/canary-read.log"
    fi
    on_host A maintain prepare >"$root/initialize.log"
    if [[ $stage = two-host ]]; then on_host B maintain refresh >"$root/refresh.log"; fi
fi
for role in "${roles[@]}"; do on_host "$role" setup >"$root/setup-$role.log" 2>&1; done
ulimit -l unlimited
"${N[@]}" python3 "$repo/harness/trace-replay/experiment.py" fc-e2 "${args[@]}" "$@"
