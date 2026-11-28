#!/usr/bin/env bash
# K=8 with the common guest, current fleet conditions and full traces.
set -euo pipefail
phase=${1:-run}
case "$phase" in run|prepare|tcg) ;; *) echo "usage: bash $0 [run|prepare|tcg]" >&2; exit 2;; esac
repo=$(cd "$(dirname "$0")/../.." && pwd)
pv=$repo/experiments/pv-demote
big=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48}
cpus=$(python3 -B "$repo/implementation/virtual_machine/e2_cpus.py")
bind=$cpus
if [[ ${FLEET48_BOUND:-} != "$bind" ]]; then
    exec nice -n 19 taskset -c "$bind" numactl --membind=0 env FLEET48_BOUND="$bind" bash "$0" "$phase"
fi
export OPENBLAS_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$pv"
export NODE0_FIXED_MIB=${NODE0_FIXED_MIB:-2048}
unset PV_FORCE_ENGINE PV_GUEST_OPT
if [[ $phase == run ]]; then
    [[ $EUID == 0 ]] || { echo "bud05 root shell required" >&2; exit 1; }
    exec 8<>/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/lab.lock
    flock -x 8
    exec 9<>/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock
    flock -x 9
elif [[ $phase == tcg ]]; then
    exec 9</home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock
    flock -sn 9 || exit 75
fi
[[ $(hostname -s) == bud05 || " $(hostname -I) " == *" 143.248.188.122 "* ]]
mkdir -p "$big/runs" "$big/native"
if [[ -n ${REUSE_CAMPAIGN:-} ]]; then
    campaign=$REUSE_CAMPAIGN  # rerun selected fleets (ONLY_RUNS) into an existing campaign
else
    campaign=$(mktemp -d "$big/runs/$phase-$(date -u +%Y%m%dT%H%M%SZ)-XXXX")
fi
chmod 755 "$campaign"
echo "$campaign"
wq=/sys/bus/dsa/devices/wq0.0
device=/sys/bus/dsa/devices/dsa0
configure=$repo/implementation/virtual_machine/e2pool/configure.py
state=$campaign/dsa-original.json
active=
initial_dsa=
snapshot() {
    hostname -I
    uname -r
    git -C "$repo" rev-parse HEAD
    numactl --show
    cat /sys/module/{kvm,kvm_intel}/srcversion /sys/devices/system/node/node{0,2}/meminfo
    cat "$device/state" "$wq"/{state,mode,clients}
}
cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    set +e
    if [[ -n $active ]]; then
        kill -TERM "$active" 2>/dev/null
        wait "$active"
    fi
    if [[ -f $state ]]; then
        python3 "$configure" reset --state-file "$state" > "$campaign/dsa-reset.log" 2>&1 || rc=1
    fi
    if [[ -n $initial_dsa ]]; then
        snapshot > "$campaign/after.txt" || rc=1
        [[ $(<"$device/state") == "$initial_dsa" && $(<"$wq/clients") == 0 ]] || rc=1
        if pgrep -a -x 'firecracker|qemu-system-x86|pvcopyd|pvcopyd-fleet' >> "$campaign/after.txt"; then rc=1; fi
    fi
    echo "$rc" > "$campaign/exit-status"
    echo "$campaign"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if [[ $phase == run ]]; then
    [[ -c /dev/kvm && -r /dev/kvm && -w /dev/kvm && -w /dev/vhost-vsock && -d /sys/kernel/debug/kvm ]]
    grep -q '\[never\]' /sys/kernel/mm/transparent_hugepage/shmem_enabled
    grep -qx 2 /sys/bus/dax/drivers/kmem/dax*/target_node
    if pgrep -a -x 'firecracker|qemu-system-x86|pvcopyd|pvcopyd-fleet'; then
        echo "another VMM or copy daemon is active under the host locks" >&2; exit 1
    fi
    [[ $(<"$wq/clients") == 0 ]]
    initial_dsa=$(<"$device/state")
    snapshot > "$campaign/before.txt"
fi
(cd "$big/out" && sha256sum -c sha256)
if [[ ! -e $pv/.local ]]; then ln -s "$big/native" "$pv/.local"; fi
make -s -C "$pv" -j4 fleet > "$campaign/build.log" 2>&1
common=(--k 8 --cpus "$cpus" --vcpus 4 --cxl-mib 768 --seed 47 --gap-cap 20 --stagger-s 5
        --cid 24730 --port 21730 --timeout 900 --run-limit 1200 --kernel "$big/out/bzImage"
        --node0-fixed-mib "${NODE0_FIXED_MIB:-2048}")
if [[ $phase == tcg ]]; then
    common=(--tcg --k 3 --cpus "$bind" --vcpus 2 --vm-mib 512 --cxl-mib 256 --traces tiny
            --seed 47 --gap-cap 20 --stagger-s 0 --cid 24730 --port 21730 --upper-gib 1
            --timeout 45 --run-limit 120 --kernel "$big/out/bzImage")
fi
python3 "$pv/fleetvm.py" "${common[@]}" --condition E2 --plan > "$campaign/slots.json"
python3 - "$campaign" "$phase" <<'PY'
import json
import math
from pathlib import Path
import random
import sys

import fleetvm as f

root, phase = Path(sys.argv[1]), sys.argv[2]
slots = json.loads((root / "slots.json").read_text())
tcg = phase == "tcg"
expected = [
    ("gohugoio__hugo-12579", 4608), ("laravel__framework-52680", 2048),
    ("tokio-rs__tokio-6603", 8192), ("fluent__fluentd-4655", 2048),
    ("fmtlib__fmt-3901", 3072), ("phpoffice__phpspreadsheet-3659", 2048),
    ("preactjs__preact-4182", 8192), ("jordansissel__fpm-1850", 2048),
]
if not tcg and ([(v["name"], v["vm_mib"]) for v in slots] != expected or
                any(v["node1_mib"] != (v["vm_mib"] - min(int(__import__("os").environ.get("NODE0_FIXED_MIB", "0")),
                                                        v["vm_mib"] - 512)
                                       if __import__("os").environ.get("NODE0_FIXED_MIB", "0") != "0" else 768)
                    for v in slots)):
    raise SystemExit("prepared seed-47 catalog or VM capacity changed")
tier = f.read_tier(f.TIER)
names = list(f.CONDITIONS)
if not tcg:
    names += ["E2", "E2-hm1"]
# Randomize all feasible orders. DRAM supplies the measured indices for both hand-off arms.
rng = random.Random(47)
while True:
    rng.shuffle(names)
    if all(names.index("DRAM") < names.index(cond) for cond in f.HANDOFF):
        break
runs, reps = [], {}
for i, name in enumerate(names, 1):
    rep = reps[name] = reps.get(name, 0) + 1
    runs.append(dict(condition=name, rep=rep, directory=f"{i:02d}-{name}-r{rep}"))

# One fleet takes the longest concurrent slot. Keep all actions and use recorded inter-batch gaps.
setup_s, boot_s = 120, 60
slot_budget = (4*3600 - setup_s) / len(runs) - boot_s
for v in slots:
    trace = tier.sb.replay.load_trace(v["trace"])
    batches = trace["batches"]
    if v["pv40_reference"]:
        ref = json.loads(Path(v["pv40_reference"]).read_text())
        work_s = sum(c["wall_ns"] for c in ref["commands"]) / 1e9
        source = "pv40 DRAM command wall"
    else:
        work_s = sum(max((o["timestamp"] for o in b["observations"]), default=b["at"]) - b["at"] for b in batches)
        source = "recorded action wall"
    fixed = 2 * work_s + trace["command_count"] + v["offset_s"]
    for cap in range(20, -1, -1):
        gap_s = sum(min(b["gap"], cap) for b in batches)
        if fixed + gap_s <= slot_budget:
            break
    else:
        raise SystemExit(f"{v['name']}: full command workload exceeds the four-hour budget even without gaps")
    v.update(gap_cap_s=cap, capped_gaps_s=gap_s, reference_command_wall_s=work_s, wall_source=source,
             estimated_slot_s=fixed+gap_s)
f.save(root / "slots.json", slots)
required = sum(v["node0_mib" if tcg else "node1_mib"] for v in slots) * 1024
free = tier.node_meminfo(2)["MemFree"]
import os
if os.environ.get("NODE0_FIXED_MIB", "0") != "0" and not tcg:
    # Design layout: node 1 is elastic (prealloc off) and node 2 page cache is reclaimable;
    # fleetvm guards node 2 headroom at runtime instead of reserving every node 1 up front.
    info = tier.node_meminfo(2)
    free = info["MemFree"] + info.get("Active(file)", 0) + info.get("Inactive(file)", 0)
    required = 0
seconds = math.ceil(setup_s + len(runs)*(boot_s + max(v["estimated_slot_s"] for v in slots)))
plan = dict(seed=47, k=len(slots), tcg=tcg, runs=runs, expected_s=seconds, setup_allowance_s=setup_s,
            boot_allowance_per_run_s=boot_s, command_wall_factor=2, per_step_allowance_s=1,
            node2_required_kib=required, node2_free_kib=free, handoff_headroom_kib=free-required,
            gap_cap_adjusted=any(v["gap_cap_s"] != 20 for v in slots))
f.save(root / "campaign.json", plan)
print(f"{len(runs)} fleets, estimated {seconds}s, node 2 needs {required} KiB, free {free} KiB")
if required > free:
    raise SystemExit("K unchanged: insufficient free host node 2 capacity")
PY
sha256sum "$big/out/bzImage" "$pv"/.local/{pvcopyd-fleet,trx3} "$pv/tier-init3.sh" \
    "$big/stage/experiments/tier-ratio/tier.py" > "$campaign/inputs.sha256"
[[ $phase != prepare ]] || exit 0
if [[ $phase == run ]]; then
    if [[ $initial_dsa == disabled ]]; then
        python3 "$configure" setup --wqs 1 --engines 4 --state-file "$state" > "$campaign/dsa-setup.log"
    fi
    [[ $(<"$wq/state") == enabled && $(<"$wq/mode") == dedicated && $(<"$wq/clients") == 0 && -w /dev/dsa/wq0.0 ]]
fi
failed=()
while read -r condition rep directory; do
    opts=()
    if [[ -n ${ONLY_RUNS:-} && " $ONLY_RUNS " != *" $directory "* ]]; then continue; fi
    if [[ $phase == tcg && $condition == E2-hm1 ]]; then opts+=(--align-handoff); fi
    echo "$directory"
    python3 "$pv/fleetvm.py" "${common[@]}" --locks-held --expected-plan "$campaign/slots.json" \
        --condition "$condition" --rep "$rep" "${opts[@]}" --out "$campaign/$directory" > "$campaign/$directory.log" 2>&1 &
    active=$!
    if wait "$active"; then active=; else rc=$?; active=; failed+=("$directory:$rc"); tail -20 "$campaign/$directory.log" >&2; fi
done < <(jq -r '.runs[] | [.condition,.rep,.directory] | @tsv' "$campaign/campaign.json")
((${#failed[@]} == 0)) || echo "failed fleets: ${failed[*]}" | tee "$campaign/failed.txt" >&2
python3 "$pv/fleetreport.py" "$campaign" --campaign-plan "$campaign/campaign.json" --out "$campaign/analysis" \
    > "$campaign/analysis.jsonl"
