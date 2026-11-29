#!/usr/bin/env bash
# Claude on bud05: root-run.sh single | fleet. Tiny modes use TCG on host node 0.
set -euo pipefail
phase=${1:-single}
case "$phase" in single|fleet|tiny|tiny-fleet) ;; *) echo "usage: $0 [single|fleet|tiny|tiny-fleet]" >&2; exit 2;; esac
repo=$(cd "$(dirname "$0")/../.." && pwd)
big=/Serverless/agent-sandbox-cxl/wt47/47e
locks=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
kernel=${GUEST_KERNEL:-$big/base42e/build-turnend/arch/x86/boot/bzImage}
live=/home/ijkim/agent-sandbox-cxl-wt/44/.local/tier44-live/experiments/tier-ratio
pv=$repo/experiments/pv-demote
wq=${DSA_WQ:-/dev/dsa/wq0.0}
configure=$repo/implementation/virtual_machine/e2pool/configure.py
n=6
if [[ $phase == tiny* ]]; then n=2; fi
read -r cpus vcpus vmm daemon_cpu < <(python3 -B "$repo/implementation/virtual_machine/e2_cpus.py" --single-vm "$n")
if [[ ${GUEST47E_BOUND:-0} != 1 ]]; then
    exec nice -n 19 taskset -c "$cpus" numactl --membind=0 env GUEST47E_BOUND=1 "$0" "$phase"
fi
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
unset PV_FORCE_ENGINE
if [[ $phase == tiny* ]]; then
    exec 9<>"$locks/quiet.lock"
    flock -s 9
else
    [[ $EUID == 0 ]] || { echo "single and fleet require root on bud05" >&2; exit 1; }
    [[ $(hostname -s) == bud05 || $(cat /etc/machine-id) == 16d3d88c43fd4c209ead77d03c8ebcba ]] ||
        { echo "bud05 host identity required" >&2; exit 1; }
    exec 8<>"$locks/lab.lock" 9<>"$locks/quiet.lock"
    flock -x 8
    flock -x 9
    [[ -c /dev/kvm && -c /dev/vhost-vsock && -r /sys/devices/system/node/node2/meminfo ]]
fi

mkdir -p "$big/runs"
run=$(mktemp -d "$big/runs/$phase-$(date -u +%Y%m%dT%H%M%SZ)-XXXX")
if [[ $phase != tiny* ]]; then
    chgrp --reference="$repo" "$run"
    chmod g+rx "$run"
fi
stage=$run/stage
tier=$stage/experiments/tier-ratio
guest=$stage/experiments/pv-demote
mkdir -p "$tier/.local" "$guest"
active=
q=/sys/bus/dsa/devices/${wq##*/}
cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    set +e
    if [[ -n $active ]] && kill -0 -- "-$active" 2>/dev/null; then
        kill -TERM -- "-$active" 2>/dev/null || true
        wait "$active" 2>/dev/null || true
    fi
    if [[ -n $active ]] && kill -0 -- "-$active" 2>/dev/null; then
        echo "campaign process group $active still active" >&2; rc=1
    fi
    if [[ $phase != tiny* ]]; then
        if [[ -e "$run/dsa-original.json" ]]; then
            python3 "$configure" reset --state-file "$run/dsa-original.json" > "$run/dsa-reset.log" 2>&1 || rc=1
        fi
        cat "$q/state" "$q/clients" > "$run/dsa-end.txt"
        [[ $(<"$q/clients") == 0 ]] || rc=1
    fi
    echo "$rc" > "$run/exit-status"
    echo "$run"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
owned() {
    setsid "$@" 8>&- 9>&- &
    active=$!
    wait "$active" || return $?
    active=
}

if [[ $phase != tiny* ]]; then
    cat /sys/devices/system/node/node{0,2}/meminfo > "$run/host-before.txt"
    cat "$q/state" "$q/mode" "$q/clients" > "$run/dsa-before.txt"
    if [[ $wq == /dev/dsa/wq0.0 && $(</sys/bus/dsa/devices/dsa0/state) == disabled ]]; then
        python3 "$configure" setup --wqs 1 --engines 4 --state-file "$run/dsa-original.json" > "$run/dsa-setup.log" 2>&1
    fi
    [[ -c $wq && $(<"$q/state") == enabled && $(<"$q/mode") == dedicated && $(<"$q/clients") == 0 ]] ||
        { echo "an idle enabled dedicated DSA queue is required" >&2; exit 1; }
fi
cp --reflink=auto "$kernel" "$stage/bzImage"
kernel=$stage/bzImage

# The staged harness owns its generated files. Only the prepared images are shared.
provider=$pv
if [[ $phase == *fleet && ! -f $provider/fleetvm.py ]]; then
    provider=${FLEET_PV_DIR:-/home/ijkim/agent-sandbox-cxl-wt/47c/experiments/pv-demote}
fi
cp "$provider"/{Makefile,*.py,*.c,*.h,tier-init3.sh} "$guest/"
if [[ $phase == *fleet ]]; then
    cp "$provider/pvcopyd-fleet.cpp" "$guest/"
    if [[ $provider != "$pv" ]]; then
        git -C "$repo" show 46f2de2:experiments/pv-demote/tier-init3.sh > "$stage/base-init.sh"
        git merge-file -p "$pv/tier-init3.sh" "$stage/base-init.sh" "$provider/tier-init3.sh" > "$guest/tier-init3.sh"
    fi
    make -s -C "$guest" -j3 fleet
else
    make -s -C "$guest" -j3 .local/trx3 .local/pvcopyd
fi
ln -s "$repo/experiments/contention" "$stage/experiments/contention"
cp /home/ijkim/agent-sandbox-cxl-wt/44/.local/tier-ref/tier.py "$tier/tier.py"
for series in 42 44; do
    patch -s --fuzz=0 "$tier/tier.py" "$pv/tier-ratio-$series.patch"
done
sed -i '/engine = "dsa" if dsa and not args.tcg else "cpu"/a\    engine = os.environ.get("PV_FORCE_ENGINE", engine)' "$tier/tier.py"
if [[ $phase == *fleet ]]; then
    patch -s --fuzz=0 "$tier/tier.py" "$pv/tier-ratio-47c.patch"
fi
patch -s --fuzz=0 "$tier/tier.py" "$pv/tier-ratio-47e.patch"
export PV_DEMOTE_DIR="$guest"
export PYTHONPATH="$guest:$repo/implementation/virtual_machine"
cp "$live"/.local/overlay-initrd.* "$tier/.local/"
if [[ $phase == tiny* ]]; then
    (cd "$tier" && python3 -c 'import tier, test_tier42; test_tier42.make_input(tier, True)')
else
    ln -s "$(realpath "$live/.local/images")" "$tier/.local/images"
    ln -s "$(realpath "$live/.local/traces")" "$tier/.local/traces"
    cp "$live/candidates-extra.json" "$tier/"
fi
numactl --show > "$run/policy.txt"
printf '%s\n' "$phase" > "$run/phase"
traces=(sharkdp__bat-562 gohugoio__hugo-12579 apache__druid-15402)
vm=(2048 4608 5632)
cxl=${CXL_MIB:-1536}
extra=(--host-residency)
if [[ $phase == tiny* ]]; then
    traces=(tiny); vm=(512); cxl=256
    extra=(--tcg --node1-dram --upper-gib 1 --timeout 30 --run-limit 120)
fi
[[ $cxl =~ ^[1-9][0-9]*$ ]] && (( cxl >= 64 && cxl + 64 <= vm[0] )) ||
    { echo "CXL_MIB must leave at least 64 MiB in both guest nodes" >&2; exit 1; }
echo "47e $phase results in $run"
for opt in DRAM E2 E2-scan E2-promote E2-both; do
    # Keep the historical result directory names and their measured settings.
    case $opt in
        DRAM) export PV_GUEST_OPT=DRAM ;;
        E2|E2-promote) export PV_GUEST_OPT=E2-noscan ;;
        *) export PV_GUEST_OPT=E2 ;;
    esac
    export PV_BATCH_PROMOTION=0
    if [[ $opt == E2-promote || $opt == E2-both ]]; then export PV_BATCH_PROMOTION=1; fi
    if [[ $phase == *fleet ]]; then
        mode=shared
        [[ $opt != DRAM ]] || mode=dram
        fleet_opts=(--cxl-mib "$cxl" --vcpus 6 --gap-cap 2 --stagger-s 5)
        if [[ $phase == tiny-fleet ]]; then
            fleet_opts=(--tcg --vm-mib 512 --cxl-mib 256 --vcpus 2 --upper-gib 1 --timeout 30 --run-limit 120)
        fi
        names=$(IFS=,; echo "${traces[*]}")
        owned python3 "$guest/fleetvm.py" --mode "$mode" --tier "$tier/tier.py" --kernel "$kernel" \
            --k "${FLEET_K:-3}" --cpus "$cpus" --traces "$names" --wq "$wq" --seed 47 \
            --cid 14780 --port 11780 --headroom-mib 32 --locks-held "${fleet_opts[@]}" --out "$run/$opt"
        continue
    fi
    for i in "${!traces[@]}"; do
        n0=$((vm[i] - cxl))
        args=(--pv-condition E2)
        if [[ $opt == DRAM ]]; then
            n0=${vm[i]}; args=()
        elif [[ $phase == single ]]; then
            free_kib=$(awk '/MemFree:/ {print $4}' /sys/devices/system/node/node2/meminfo)
            (( free_kib >= (vm[i] - n0) * 1024 )) || { echo "insufficient free CXL for ${traces[i]}" >&2; exit 1; }
        fi
        owned python3 "$tier/tier.py" run "${traces[i]}" --kernel "$kernel" --pv-dir "$guest" \
            --pv-42 --headroom-mib 32 --pv-wait sleep --pv-wq "$wq" --guest-cid 7478 --pv-port 10478 \
            --vm-mib "${vm[i]}" --node0-mib "$n0" --vcpu-cpus "$vcpus" --vmm-cpus "$vmm" \
            --pv-cpus "$daemon_cpu" --no-lock "${extra[@]}" "${args[@]}" --out "$run/$opt/${traces[i]}"
    done
done
python3 "$repo/.codex-runs/47e/metrics.py" "$run"
