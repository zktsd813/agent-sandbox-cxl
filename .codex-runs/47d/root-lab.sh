#!/usr/bin/env bash
# Claude's physical test entry. One controller owns both host changes and cleanup.
set -euo pipefail
bound=0
if [[ ${1:-} == --bound ]]; then bound=1; shift; fi
stage=$1
shift
case $stage in merge|guest|pool|method1|method2|two-host|lanes|restore-lanes|scrub) ;; *) exit 2 ;; esac
one_host=0 describe=0
for arg in "$@"; do
    case $arg in
        --one-host) one_host=1 ;;
        --describe) describe=1 ;;
    esac
    case ${arg%%=*} in --stage|--bundle|--out|--peer-bundle|--peer-out) exit 2 ;; esac
done
if ((describe && !one_host)) || { ((one_host)) && [[ $stage != two-host ]]; }; then
    echo 'Use two-host --one-host for local runs and --describe in this wrapper' >&2
    exit 2
fi
if ((!bound && !describe)); then
    exec python3 "$(dirname "$0")/../../implementation/virtual_machine/e2_cpus.py" bash "$0" --bound "$stage" "$@"
fi
export PYTHONDONTWRITEBYTECODE=1
repo=$(cd "$(dirname "$0")/../.." && pwd)
bundle=${E2_BUNDLE:-/Serverless/agent-sandbox-cxl/wt48/48/bundle}
root="${E2_RUNS_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48/runs}/$(date -u +%Y%m%dT%H%M%SZ)-$$-$stage"
shape_stage=$stage
case $stage in lanes|restore-lanes|scrub) shape_stage=pool ;; esac
args=(--stage "$shape_stage" --bundle "$bundle" --out "$root")
if ((describe)); then
    exec python3 -B "$repo/harness/trace-replay/experiment.py" fc-e2 "${args[@]}" "$@"
fi
test "$(id -u)" = 0
# Two-host runs start on bud05 (host A) with bud04 as the peer; a one-host DRAM run may also start on bud04.
if ((one_host)); then [[ $(hostname -s) == bud0[45] || " $(hostname -I) " == *" 143.248.188."@(22|122)" "* ]]; else
    [[ $(hostname -s) == bud05 || " $(hostname -I) " == *" 143.248.188.122 "* ]]; fi
locks=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
exec 9<"$locks/lab.lock"; flock -x 9
exec 8<"$locks/quiet.lock"; flock -x 8
N=(python3 -B "$bundle/e2_cpus.py")
if ((!one_host)); then
    remote_bundle=${E2_PEER_BUNDLE:-/home/ijkim/agent-sandbox-cxl-metal/48/bundle}
    remote_root="$(dirname "$remote_bundle")/runs/${root##*/}"
    args+=(--peer-bundle "$remote_bundle" --peer-out "$remote_root")
    peer_bind=(env "E2_HOST_NODE=${E2_HOST_NODE:-0}" "E2_CPUS=${E2_CPUS:-}" python3 -B "$remote_bundle/e2_cpus.py")
fi
peer_shell() {
    local cmd
    printf -v cmd '%q ' sudo -n "${peer_bind[@]}" bash -se -- "$@"
    runuser -u ijkim -- ssh -T -o BatchMode=yes bud04 "$cmd"
}
if [[ $stage == restore-lanes ]]; then
    [[ $# = 1 && $1 =~ ^[0-9]{8}T[0-9]{6}Z-[0-9]+-(lanes|pool|method[12]|two-host|scrub)$ ]]
    root="${root%/*}/$1"
    remote_root="${remote_root%/*}/$1"
    shift
fi
shape=$("${N[@]}" python3 "$repo/harness/trace-replay/experiment.py" fc-e2 "${args[@]}" "$@" --describe)
if ((one_host)); then
    local_shape=$(python3 -B -c '
import json, sys
p = json.load(sys.stdin)
print(p["vms"], p["pool_mib"], p["hosts"]["A"]["dram_mib"], ",".join(map(str, p["metadata_used_mib"])))
' <<< "$shape")
    read -r vms pool_mib dram_a meta_used <<< "$local_shape"
    pool_a_mib=$pool_mib
else
    read -r vms pool_mib dram_a dram_b pool_a_mib meta_used <<< "$shape"
fi
if ((!one_host)) && [[ -n $pool_a_mib && $pool_mib != 0 ]]; then
    : "${E2_LANE_BASE:=0x3880000000}"
    ((E2_LANE_BASE == 0x3880000000)) || { echo 'main bundle requires region 1 base 0x3880000000' >&2; exit 2; }
fi
if [[ $stage == lanes ]]; then pool_mib=23808; fi
if [[ -n $meta_used ]]; then
    IFS=, read -ra used <<< "$meta_used"
    meta_lanes=${#used[@]}
else
    meta_lanes=$(( (vms + 24) / 25 ))
fi
if ((one_host && pool_mib)); then
    # End within the reserved HPA range even when data alone fills region 1.
    excess=$(( pool_mib + 2048 * meta_lanes - 65536 ))
    if ((excess < 0)); then excess=0; fi
    : "${E2_LANE_BASE:=$((0x3880000000 - (excess << 20)))}"
fi
data= meta= peer_data= peer_meta=
mkdir -p "$root"
printf 'Stage %s, results %s\n' "$stage" "$root"
roles=(A)
lane_roles=(A)
restore_roles=(A)
if ((!one_host)); then
    lane_roles+=(B)
    restore_roles=(B A)
    if [[ $stage = two-host ]]; then roles+=(B); fi
fi
peer_locked=0
if ((!one_host)) && [[ $stage != guest && $stage != merge ]]; then
    # Keep the peer's local shared locks on a dedicated SSH session until restore.
    printf -v lock_cmd '%q ' sudo -n "${peer_bind[@]}" bash -c 'set -eu; exec 9<"$1/lab.lock"; flock -xn 9; exec 8<"$1/quiet.lock"; flock -xn 8; echo LOCKED; cat >/dev/null' bash "$locks"
    coproc PEER_LOCK { runuser -u ijkim -- ssh -T -o BatchMode=yes bud04 "$lock_cmd"; }
    read -r -t 20 locked <&"${PEER_LOCK[0]}"
    test "$locked" = LOCKED
    peer_locked=1
    peer_lock_input=${PEER_LOCK[1]}
    peer_lock_pid=$PEER_LOCK_PID
fi

# Evict the previous run's file cache under the experiment locks.
if [[ ${E2_DROP_CACHES:-0} == 1 && $stage == two-host ]]; then
    sync
    echo 1 > /proc/sys/vm/drop_caches
    if ((peer_locked)); then
        peer_shell <<'CACHE'
sync
echo 1 > /proc/sys/vm/drop_caches
CACHE
    fi
fi

lane_geometry() {
    python3 -B - "$@" <<'GEOMETRY'
from pathlib import Path
import sys
for name in sys.argv[1:]:
    dev=Path('/sys/bus/dax/devices')/name
    def number(path): return int(path.read_text(),0)
    assert (dev/'driver').resolve().name=='device_dax' and number(dev/'align')==4096,name
    base,size=number(dev/'resource'),number(dev/'size')
    ranges=sorted((number(m/'page_offset')*4096,number(m/'start'),number(m/'end')) for m in dev.glob('mapping[0-9]*'))
    pos=0
    for offset,start,end in ranges:
        assert offset==pos and start==base+pos and start<=end,(name,ranges)
        pos+=end+1-start
    assert pos==size and size>0,(name,size,ranges)
    print(hex(base),size)
GEOMETRY
}
module_dir() {
    local mods="$1/modules/$(uname -r)"
    test -s "$mods/kvm.ko" || { echo "missing modules for $(uname -r) in $1" >&2; return 1; }
    printf '%s\n' "$mods"
}
meta_span_mib() {
    local vms=$1 lanes=$2 index=$3 used_csv=$4
    if [[ -n $used_csv ]]; then
        local -a used
        IFS=, read -ra used <<< "$used_csv"
        (( ${#used[@]} == lanes && used[index] > 0 && used[index] <= 2048 )) || return 1
        echo "${used[index]}"
    else
        echo $(( (vms+lanes-1-index)/lanes*80 ))
    fi
}
precheck() {
    local b=$1 stage=$2 vms=$5 capacity=$6 m
    if [[ $4 = B ]]; then
        [[ $(hostname -s) = bud04 || " $(hostname -I) " = *" 143.248.188.22 "* ]]
    fi
    if ((capacity==0)); then return; fi
    test ! -d /sys/module/e2pool
    test ! -d /sys/module/pool_memory_module
    if [[ $stage != guest && $stage != merge ]]; then
        local -a lanes epts devices
        local total=0 base size prev=0 k span
        IFS=, read -ra lanes <<< "${9}"
        IFS=, read -ra epts <<< "${10}"
        devices=("${lanes[@]}" "${epts[@]}")
        test "$(printf '%s\n' "${devices[@]}" | sort -u | wc -l)" -eq "${#devices[@]}"
        python3 -B "$b/metal.py" idle --devices "${devices[@]/#//dev/}" >&2
        lane_geometry "${devices[@]}"
        for m in "${lanes[@]}"; do
            base=$(( $(cat "/sys/bus/dax/devices/$m/resource") ))
            size=$(( $(cat "/sys/bus/dax/devices/$m/size") ))
            ((total==0 || base==prev)) || { echo "discontinuous data lane $m" >&2; return 1; }
            ((total<(capacity<<20) && size>0 && size%(2<<20)==0))
            prev=$((base+size)); total=$((total+size))
        done
        ((total >= (capacity<<20))) || { echo "dedicated data window too small for ${capacity} MiB" >&2; return 1; }
        for k in "${!epts[@]}"; do
            m=${epts[k]}
            span=$(meta_span_mib "$vms" "${#epts[@]}" "$k" "${15:-}")
            (( $(cat "/sys/bus/dax/devices/$m/size") >= span*(1<<20) ))
            (( $(cat "/sys/bus/dax/devices/$m/resource") % (16<<20) == 0 ))
        done
    fi
}
setup() {
    local state=$1 b=$2 stage=$3 role=$4 capacity=$6 m p base bytes pages first count
    local mods engine=$8 scrub_engine=$9
    mkdir -p "$state"
    if ((capacity==0)); then return; fi
    mods=$(module_dir "$b")
    if [[ $stage != scrub ]]; then
        touch "$state/kvm-touched"
        rmmod kvm_intel
        test "$(cat /sys/module/kvm/refcnt)" = 0
        rmmod kvm
        insmod "$mods/kvm.ko" nx_huge_pages=0 enable_pmu=0 dax_nested_root_sync=0
        insmod "$mods/kvm-intel.ko" nested=0 pml=1 enable_apicv=0 flexpriority=0 preemption_timer=0
    fi
    if [[ $stage != guest && $stage != merge ]]; then
        base=$(cat "/sys/bus/dax/devices/${7%%,*}/resource")
        bytes=$((capacity << 20))
        pages=$((bytes / 4096)); first=0; count=$pages
        if [[ $stage = two-host ]]; then
            count=$(( ${10:-$((capacity/2))} * 256 ))
            if [[ $role = B ]]; then first=$count; count=$((pages-first)); fi
        fi
        touch "$state/pool-touched"
        local scrub_bdf= pci
        pci=$(readlink -f /sys/bus/dsa/devices/dsa0 || true)
        if [[ $engine = dsa && "$scrub_engine" = dsa ]] &&
           python3 "$b/configure.py" setup --wqs 2 --scrub-wq --engines 1 --state-file "$state/dsa.json"; then
            scrub_bdf=$(basename "$(dirname "$pci")")
        elif [[ $engine = dsa ]]; then
            test ! -e "$state/dsa.json"  # rollback finished before retry
            if [[ $stage != scrub ]]; then
                python3 "$b/configure.py" setup --wqs 1 --engines 1 --state-file "$state/dsa.json"
            fi
        fi
        insmod "$mods/e2pool.ko" base="$base" bytes="$bytes" first="$first" count="$count" lock_stats=1 scrub_device="$scrub_bdf"
    fi
}
restore() {
    local state=$1 b=$2 rc=0 m line p
    set +e
    if [[ -f $state/pool-touched && -d /sys/module/e2pool ]]; then rmmod e2pool || rc=1; fi
    if [[ -f $state/dsa.json && ! -d /sys/module/e2pool ]]; then python3 "$b/configure.py" reset --state-file "$state/dsa.json" || rc=1; fi
    if [[ -f $state/kvm-touched ]]; then
        for m in kvm_intel kvm; do
            if [[ -d /sys/module/$m ]]; then
                if [[ $(cat /sys/module/$m/refcnt) = 0 ]]; then rmmod "$m" || rc=1; else rc=1; fi
            fi
        done
        for m in kvm kvm_intel; do modprobe "$m" || rc=1; done
        if ((rc==0)); then
            rm "$state/kvm-touched"
            local dsa=unused
            if [[ -f $state/pool-touched && -r /sys/bus/dsa/devices/dsa0/state ]]; then dsa=$(cat /sys/bus/dsa/devices/dsa0/state); fi
            echo "RESTORED role=${4:-A} dsa=$dsa"
        fi
    fi
    if [[ ${3:-} = scrub && $rc = 0 ]]; then echo "RESTORED pool and DSA"; fi
    if [[ -d $state && ${4:-A} = B ]]; then chown -R ijkim:ijkim "${state%/state}" || rc=1; fi
    return "$rc"
}
maintain() {
    local b=$1 stage=$2 state=$3 role=$4 vms=$5 capacity=$6 action=$7 seed=$8
    local mib=$((1<<20)) off bytes left op dev
    [[ $stage != guest && $stage != merge ]] || return 0
    local -a lanes epts
    IFS=, read -ra lanes <<< "${9}"
    IFS=, read -ra epts <<< "${10}"
    case $action in
        invalidate)
            left=$((capacity<<20))
            for dev in "${lanes[@]}"; do
                local size=$(( $(cat "/sys/bus/dax/devices/$dev/size") )) span
                span=$((left<size ? left : size))
                for ((off=0; off<span; off+=64*mib)); do
                    bytes=$((span-off<64*mib ? span-off : 64*mib))
                    printf 'inv\nquit\n' | "$b/metal-probe" "/dev/$dev" "$off" "$bytes"
                done
                left=$((left-span))
            done
            op=$'inv\nquit';;
        prepare) op=$'zero\nwb\nquit';;
        refresh) op=$'inv\nquit';;
        *) return 1;;
    esac
    local k span
    for k in "${!epts[@]}"; do
        dev=/dev/${epts[k]}
        span=$(meta_span_mib "$vms" "${#epts[@]}" "$k" "${15:-}")
        for ((off=0; off<span; off+=64)); do
            bytes=$(( (span-off<64 ? span-off : 64)*mib ))
            printf '%s\n' "$op" | "$b/metal-probe" "$dev" "$((off*mib))" "$bytes"
        done
    done
}
functions=$(declare -f lane_geometry module_dir meta_span_mib precheck setup restore maintain)
on_host() {
    local role=$1 op=$2 action=${3:-} dram=$dram_a
    if [[ $role = B ]]; then dram=$dram_b; fi
    local invoke
    case $op in
        setup|restore) invoke="$op"' "$3" "$1" "$2" "$4" "$5" "$6" "$9" "${12}" "${13}" "${14}"' ;;
        *) invoke="$op"' "$@"' ;;
    esac
    local code=$'set -eo pipefail\n'"$functions"$'\n'"$invoke"
    if [[ $role = A ]]; then
        "${N[@]}" bash -se -- "$bundle" "$stage" "$root/state" "$role" "$vms" "$pool_mib" "$action" "$seed" "$data" "$meta" "$dram" "$engine" "$scrub_engine" "$pool_a_mib" "$meta_used" <<< "$code"
    else
        peer_shell "$remote_bundle" "$stage" "$remote_root/state" "$role" "$vms" "$pool_mib" "$action" "$seed" "$peer_data" "$peer_meta" "$dram" "$engine" "$scrub_engine" "$pool_a_mib" "$meta_used" <<< "$code"
    fi
}
lane_action() {
    local role=$1 action=$2 base=${E2_LANE_BASE:-0x3900000000}
    if [[ $role == A ]]; then
        "${N[@]}" python3 "$bundle/e2_lanes.py" "$action" "$root/state/lanes.json" --base "$base" --data-mib "$pool_mib" --meta-lanes "$meta_lanes"
    else
        peer_shell "$remote_bundle" "$action" "$remote_root/state/lanes.json" "$base" "$pool_mib" "$meta_lanes" <<'LANE'
set -eu
exec python3 -B "$1/e2_lanes.py" "$2" "$3" --base "$4" --data-mib "$5" --meta-lanes "$6"
LANE
    fi
}
engine=dsa
scrub_engine=${E2_SCRUB_ENGINE:-dsa}
[[ $scrub_engine = cpu || $scrub_engine = dsa ]]
# CPU-only runs do not require idxd configuration.
for ((k=1; k<=$#; k++)); do
    if [[ ${!k} = --engine ]]; then j=$((k+1)); engine=${!j}; fi
    if [[ ${!k} = --engine=* ]]; then engine=${!k#*=}; fi
done
if [[ $stage == scrub && $scrub_engine == cpu ]]; then engine=cpu; fi
lanes_touched=0
seed=$(( (RANDOM<<16) | RANDOM | 1 ))
cleanup() {
    local rc=$? role restored=1
    trap - EXIT HUP INT TERM
    set +e
    for role in "${roles[@]}"; do
        on_host "$role" restore >"$root/restore-$role.log" 2>&1 || { restored=0; rc=1; }
    done
    if ((lanes_touched && restored)); then
        # Check the lanes before returning them to kmem.
        for role in "${lane_roles[@]}"; do
            lane_action "$role" check-restore >>"$root/restore-lanes-$role.log" 2>&1 || { restored=0; rc=1; }
        done
        if ((restored)); then
            for role in "${restore_roles[@]}"; do
                lane_action "$role" restore >>"$root/restore-lanes-$role.log" 2>&1 || { rc=1; break; }
            done
        fi
    fi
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
if [[ $stage == restore-lanes ]]; then
    lanes_touched=1
    roles=()
    exit 0
fi
if ((pool_mib && (peer_locked || one_host))); then
    # Snapshot and check every participating host before the first write.
    a_lanes=$(lane_action A snapshot)
    read -r data meta <<< "$a_lanes"
    if ((peer_locked)); then
        b_lanes=$(lane_action B snapshot)
        read -r peer_data peer_meta <<< "$b_lanes"
    fi
    for role in "${lane_roles[@]}"; do lane_action "$role" check; done
    lanes_touched=1
    for role in "${lane_roles[@]}"; do lane_action "$role" prepare; done
    export E2_DATA_DEVICES="$data" E2_EPT_DEVICES="$meta"
    if ((peer_locked)); then export E2_PEER_DATA_DEVICES="$peer_data" E2_PEER_EPT_DEVICES="$peer_meta"; fi
    if [[ $stage == lanes ]]; then
        roles=()
        echo "Prepared $pool_mib MiB data plus metadata on both hosts; restoring."
        exit 0
    fi
fi
if ((peer_locked)) && [[ $stage != two-host ]]; then
    # The peer's caches may still contain lines from its earlier kmem use.
    cat <<'PEER_IDLE' | peer_shell "$peer_data" "$peer_meta"
set -eu
[[ $(hostname -s) = bud04 || " $(hostname -I) " = *" 143.248.188.22 "* ]]
test ! -d /sys/module/e2pool
IFS=, read -ra devices <<< "$1,$2"
for name in "${devices[@]}"; do
    dev=/dev/$name
    # A peer using this HPA as System RAM is already using the shared lane.
    test "$(basename "$(readlink "/sys/bus/dax/devices/$name/driver")")" = device_dax
    test -c "$dev"
    rc=0; output=$(fuser -v "$dev" 2>&1) || rc=$?
    test "$rc" = 1 && test -z "$output" || { echo "peer DAX busy or unreadable: $dev $output" >&2; exit 1; }
done
PEER_IDLE
fi
for role in "${roles[@]}"; do on_host "$role" precheck >"$root/geometry-$role"; done
if ((pool_mib)) && [[ $stage != guest && $stage != merge ]]; then
    for role in "${lane_roles[@]}"; do on_host "$role" maintain invalidate >"$root/invalidate-$role.log"; done
    if [[ $stage != scrub ]]; then on_host A maintain prepare >"$root/initialize.log"; fi
    if ((!one_host)) && [[ $stage = two-host ]]; then on_host B maintain refresh >"$root/refresh.log"; fi
fi
for role in "${roles[@]}"; do on_host "$role" setup >"$root/setup-$role.log" 2>&1; done
ulimit -l unlimited
if [[ $stage == scrub ]]; then
    "${N[@]}" python3 -B "$repo/.codex-runs/48/scrub-bench.py" >"$root/scrub.jsonl"
    cat "$root/scrub.jsonl"
    exit 0
fi
"${N[@]}" python3 "$repo/harness/trace-replay/experiment.py" fc-e2 "${args[@]}" "$@"
