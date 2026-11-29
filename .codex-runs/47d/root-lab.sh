#!/usr/bin/env bash
# Claude's physical test entry. One controller owns both host changes and cleanup.
set -euo pipefail
if [[ ${1:-} != --bound ]]; then
    exec python3 "$(dirname "$0")/../../implementation/virtual_machine/e2_cpus.py" bash "$0" --bound "$@"
fi
shift
stage=$1
shift
case $stage in merge|guest|pool|method1|method2|two-host|lanes|restore-lanes|scrub) ;; *) exit 2 ;; esac
test "$(id -u)" = 0
[[ $(hostname -s) == bud05 || " $(hostname -I) " == *" 143.248.188.122 "* ]]
export PYTHONDONTWRITEBYTECODE=1
repo=$(cd "$(dirname "$0")/../.." && pwd)
bundle=${E2_BUNDLE:-/Serverless/agent-sandbox-cxl/wt48/48/bundle}
remote_bundle=${E2_PEER_BUNDLE:-/home/ijkim/agent-sandbox-cxl-metal/48/bundle}
root="${E2_RUNS_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48/runs}/$(date -u +%Y%m%dT%H%M%SZ)-$$-$stage"
remote_root="$(dirname "$remote_bundle")/runs/${root##*/}"
locks=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
exec 9<"$locks/lab.lock"; flock -x 9
exec 8<"$locks/quiet.lock"; flock -x 8
N=(python3 -B "$bundle/e2_cpus.py")
peer_bind=(env "E2_CPUS=${E2_CPUS:-}" python3 -B "$remote_bundle/e2_cpus.py")
peer_shell() {
    local cmd
    printf -v cmd '%q ' sudo -n "${peer_bind[@]}" bash -se -- "$@"
    runuser -u ijkim -- ssh -T -o BatchMode=yes bud04 "$cmd"
}
shape_stage=$stage
case $stage in lanes|restore-lanes|scrub) shape_stage=pool ;; esac
args=(--stage "$shape_stage" --bundle "$bundle" --out "$root" --peer-bundle "$remote_bundle" --peer-out "$remote_root")
for arg in "$@"; do
    case ${arg%%=*} in --stage|--bundle|--out|--peer-bundle|--peer-out|--describe) exit 2 ;; esac
done
if [[ $stage == restore-lanes ]]; then
    [[ $# = 1 && $1 =~ ^[0-9]{8}T[0-9]{6}Z-[0-9]+-(lanes|pool|method[12]|two-host|scrub)$ ]]
    root="${root%/*}/$1"
    remote_root="${remote_root%/*}/$1"
    shift
fi
shape=$("${N[@]}" python3 "$repo/harness/trace-replay/experiment.py" fc-e2 "${args[@]}" "$@" --describe)
read -r vms pool_mib dram_a dram_b pool_a_mib meta_used <<< "$shape"
if [[ -n $pool_a_mib && $pool_mib != 0 ]]; then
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
data= meta= peer_data= peer_meta=
mkdir -p "$root"
printf 'Stage %s, results %s\n' "$stage" "$root"
roles=(A)
if [[ $stage = two-host ]]; then roles+=(B); fi
peer_locked=0
if [[ $stage != guest && $stage != merge ]]; then
    # Keep the peer's local shared locks on a dedicated SSH session until restore.
    printf -v lock_cmd '%q ' sudo -n "${peer_bind[@]}" bash -c 'set -eu; exec 9<"$1/lab.lock"; flock -xn 9; exec 8<"$1/quiet.lock"; flock -xn 8; echo LOCKED; cat >/dev/null' bash "$locks"
    coproc PEER_LOCK { runuser -u ijkim -- ssh -T -o BatchMode=yes bud04 "$lock_cmd"; }
    read -r -t 20 locked <&"${PEER_LOCK[0]}"
    test "$locked" = LOCKED
    peer_locked=1
    peer_lock_input=${PEER_LOCK[1]}
    peer_lock_pid=$PEER_LOCK_PID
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
    test -s "$mods/SHA256SUMS" || { echo "missing modules for $(uname -r) in $1" >&2; return 1; }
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
    local b=$1 stage=$2 vms=$5 capacity=$6 m p
    local dram=${11} free_mib mods
    free_mib=$(awk '/MemFree:|Inactive\(file\):/ {kb+=$4} END {print int(kb/1024)}' /sys/devices/system/node/node0/meminfo)
    ((free_mib>=dram)) || { echo "node0 free ${free_mib} MiB, need $dram MiB" >&2; return 1; }
    python3 -B "$b/e2_host.py" verify-bundle "$b" >&2
    (cd "$b" && awk '$2 !~ /^.\/modules\// {print}' SHA256SUMS | sort -k2)
    command -v setpriv >/dev/null
    if [[ $4 = B ]]; then
        [[ $(hostname -s) = bud04 || " $(hostname -I) " = *" 143.248.188.22 "* ]]
    fi
    # DRAM workers boot the installed KVM on each host.
    if ((capacity==0)); then test -c /dev/kvm; return; fi
    mods=$(module_dir "$b")
    if [[ -s $mods/wide-kvm.srcversion ]]; then
        test "$(modinfo -F srcversion "$mods/kvm.ko")" = "$(cat "$mods/wide-kvm.srcversion")"
    else
        [[ -z ${14:-} ]]
        test "$(modinfo -F srcversion "$mods/kvm.ko")" = CAF2F60C68ABB362F48F5B9
    fi
    test "$(modinfo -F srcversion "$mods/kvm-intel.ko")" = 390AC658FAB3461BDC5A951
    python3 -B "$b/e2_host.py" verify-bundle "$mods" >&2
    if [[ $stage != scrub ]]; then
        for m in kvm kvm_intel; do
            p="$mods/${m/_/-}.ko"
            test "$(modinfo -F vermagic "$p")" = "$(modinfo -F vermagic "$m")"
            test -n "$(modinfo -F srcversion "$m")"
            test "$(cat "/sys/module/$m/srcversion")" = "$(modinfo -F srcversion "$m")"
        done
        test "$(modinfo -F srcversion kvm)" != "$(modinfo -F srcversion "$mods/kvm.ko")"
        test -s "/boot/config-$(uname -r)"
        sha256sum "/boot/config-$(uname -r)" "$(modinfo -n kvm)" >&2
        test "$(cat /sys/module/kvm/refcnt)" = 1
        test "$(cat /sys/module/kvm_intel/refcnt)" = 0
        test "$(ls /sys/module/kvm/holders)" = kvm_intel
    fi
    test ! -d /sys/module/kvm_amd
    test ! -d /sys/module/pool_memory_module
    test ! -d /sys/module/e2pool
    mountpoint -q /sys/kernel/debug
    if [[ $stage = two-host ]]; then
        awk -F: '/^(vendor_id|cpu family|model[[:space:]]*:|stepping|microcode)/ {print $1,$2}' /proc/cpuinfo | sort -u
        # SMT and host CPU IDs can differ. The runner compares per-vCPU CPUID/MSR receipts.
        cat /sys/devices/system/cpu/smt/active >&2
        python3 "$b/e2_cpus.py" >&2
    fi
    test "$(modinfo -F vermagic "$mods/e2pool.ko")" = "$(modinfo -F vermagic kvm)"
    if [[ $stage != guest && $stage != merge ]]; then
        if [[ ${12} = dsa && $stage != scrub ]]; then
            python3 -B "$b/configure.py" setup --dry-run --wqs 1 --engines 1 --state-file "$3/dsa.json" >&2
        fi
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
    local mods engine=$8 scrub_engine=$9
    mkdir -p "$state"
    if ((capacity==0)); then return; fi
    mods=$(module_dir "$b")
    if [[ $stage != scrub ]]; then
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
        insmod "$mods/kvm.ko" nx_huge_pages=0 enable_pmu=0 dax_nested_root_sync=0
        insmod "$mods/kvm-intel.ko" nested=0 pml=1 enable_apicv=0 flexpriority=0 preemption_timer=0
        for m in kvm kvm_intel; do
            test "$(cat /sys/module/$m/srcversion)" = "$(modinfo -F srcversion "$mods/${m/_/-}.ko")"
        done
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
        test "$(cat /sys/module/e2pool/srcversion)" = "$(modinfo -F srcversion "$mods/e2pool.ko")"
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
        # kvm_intel resolves kvm.pi_inject_timer (-1 -> 0/1) at load, so compare after both are in.
        for m in kvm kvm_intel; do modprobe "$m" || rc=1; done
        for m in kvm kvm_intel; do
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
            if [[ -f $state/pool-touched && -r /sys/bus/dsa/devices/dsa0/state ]]; then dsa=$(cat /sys/bus/dsa/devices/dsa0/state); fi
            echo "RESTORED role=${4:-A} kvm=$(cat /sys/module/kvm/srcversion) refcnt=1,0 dsa=$dsa"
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
        peer-read)
            for dev in "${lanes[@]/#//dev/}" "${epts[@]/#//dev/}"; do
                printf 'inv\nread\nquit\n' | "$b/metal-probe" "$dev" 0 4096 |
                    python3 -c 'import sys,json; assert any(r.get("errors")==0 and r.get("value")==int(sys.argv[1]) for r in map(json.loads,sys.stdin))' "$seed"
            done
            return;;
        peer-write)
            for dev in "${lanes[@]/#//dev/}" "${epts[@]/#//dev/}"; do
                printf 'fill %s\nwb\nquit\n' "$seed" | "$b/metal-probe" "$dev" 0 4096
            done
            return;;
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
        # Neither peer may still be using the HPA when the first host binds kmem.
        for role in A B; do
            lane_action "$role" check-restore >>"$root/restore-lanes-$role.log" 2>&1 || { restored=0; rc=1; }
        done
        if ((restored)); then
            for role in B A; do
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
if ((peer_locked && pool_mib)); then
    # Both snapshots (and every offline/busy check) precede the first write.
    a_lanes=$(lane_action A snapshot)
    b_lanes=$(lane_action B snapshot)
    read -r data meta <<< "$a_lanes"
    read -r peer_data peer_meta <<< "$b_lanes"
    lane_action A check
    lane_action B check
    lanes_touched=1
    lane_action A prepare
    lane_action B prepare
    export E2_DATA_DEVICES="$data" E2_EPT_DEVICES="$meta"
    export E2_PEER_DATA_DEVICES="$peer_data" E2_PEER_EPT_DEVICES="$peer_meta"
    if [[ $stage == lanes ]]; then
        roles=()
        echo "Prepared $pool_mib MiB data plus metadata on both hosts; restoring."
        exit 0
    fi
fi
if ((peer_locked)) && [[ $stage != two-host ]]; then
    # The peer's caches may still contain lines from its earlier kmem use.
    # Only the verified probe runs there; its KVM modules and WQ stay local to A.
    IFS=, read -ra single_lanes <<< "$data,$meta"
    lane_geometry "${single_lanes[@]}" > "$root/lanes-A"
    digest=$(sha256sum "$bundle/metal-probe")
    { declare -f lane_geometry; cat <<'PEER_IDLE'
set -eu
[[ $(hostname -s) = bud04 || " $(hostname -I) " = *" 143.248.188.22 "* ]]
test ! -d /sys/module/e2pool
probe=$(sha256sum "$3/metal-probe")
test "${probe%% *}" = "$4"
IFS=, read -ra devices <<< "$1,$2"
lane_geometry "${devices[@]}"
for name in "${devices[@]}"; do
    dev=/dev/$name
    # A peer using this HPA as System RAM is already using the shared lane.
    test "$(basename "$(readlink "/sys/bus/dax/devices/$name/driver")")" = device_dax
    test -c "$dev"
    rc=0; output=$(fuser -v "$dev" 2>&1) || rc=$?
    test "$rc" = 1 && test -z "$output" || { echo "peer DAX busy or unreadable: $dev $output" >&2; exit 1; }
done
PEER_IDLE
    } | peer_shell "$peer_data" "$peer_meta" "$remote_bundle" "${digest%% *}" > "$root/lanes-B"
    cmp "$root/lanes-A" "$root/lanes-B"
fi
for role in "${roles[@]}"; do on_host "$role" precheck >"$root/geometry-$role"; done
if [[ $stage = two-host ]]; then cmp "$root/geometry-A" "$root/geometry-B"; fi
if ((pool_mib)) && [[ $stage != guest && $stage != merge ]]; then
    for role in A B; do on_host "$role" maintain invalidate >"$root/invalidate-$role.log"; done
    if [[ $stage = two-host ]]; then
        on_host A maintain peer-write >"$root/canary-write.log"
        on_host B maintain peer-read >"$root/canary-read.log"
        seed=$((seed ^ 0x5a5a5a5a))
        on_host B maintain peer-write >"$root/canary-write-B.log"
        on_host A maintain peer-read >"$root/canary-read-A.log"
    fi
    if [[ $stage != scrub ]]; then on_host A maintain prepare >"$root/initialize.log"; fi
    if [[ $stage = two-host ]]; then on_host B maintain refresh >"$root/refresh.log"; fi
fi
for role in "${roles[@]}"; do on_host "$role" setup >"$root/setup-$role.log" 2>&1; done
ulimit -l unlimited
if [[ $stage == scrub ]]; then
    "${N[@]}" python3 -B "$repo/.codex-runs/48/scrub-bench.py" >"$root/scrub.jsonl"
    cat "$root/scrub.jsonl"
    exit 0
fi
"${N[@]}" python3 "$repo/harness/trace-replay/experiment.py" fc-e2 "${args[@]}" "$@"
