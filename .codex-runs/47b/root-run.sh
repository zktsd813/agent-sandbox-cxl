#!/usr/bin/env bash
# bud05 operator. "prepare" builds/checks inputs without starting a VM.
set -euo pipefail
stage=${1:-single}
action=${2:-run}
[[ $stage == single || $stage == fleet ]] && [[ $action == run || $action == prepare ]] || {
    echo 'usage: root-run.sh [single|fleet] [run|prepare]' >&2; exit 2;
}
repo=$(cd "$(dirname "$0")/../.." && pwd)
big=/Serverless/agent-sandbox-cxl/wt47/47b
locks=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
read -r cpus vcpus vmm daemon_cpu < <(python3 -B "$repo/implementation/virtual_machine/e2_cpus.py" --single-vm 6)
if [[ $action == run && ${HM47_LOCKED:-0} != 1 ]]; then
    [[ $EUID == 0 ]] || { echo 'Run on bud05 as root.' >&2; exit 1; }
    exec nice -n 19 taskset -c "$cpus" numactl --membind=0 \
        flock -x "$locks/lab.lock" flock -x "$locks/quiet.lock" env HM47_LOCKED=1 bash "$0" "$stage"
fi
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
source_pv=${PV47_SOURCE:-$repo/experiments/pv-demote}
kernel=${KERNEL47:-$big/kbuild/out/bzImage}
owner=/home/ijkim/agent-sandbox-cxl-latest/experiments/tier-ratio
traces=(sharkdp__bat-562 gohugoio__hugo-12579 apache__druid-15402)
totals=(2048 4608 5632)
cxl_mib=1536
if [[ $action == prepare ]]; then
    campaign=$(mktemp -d "$big/prepare-$stage.XXXXXX")
else
    mkdir -p "$big/runs"
    campaign=$(mktemp -d "$big/runs/$(date -u +%Y%m%dT%H%M%SZ)-$stage.XXXXXX")
fi
echo "$campaign"
checkout=$campaign/checkout
pv=$checkout/experiments/pv-demote
tierdir=$checkout/experiments/tier-ratio
tier=$tierdir/tier.py
mkdir -p "$pv" "$tierdir/.local"
export PV_DEMOTE_DIR=$pv PYTHONPATH="$pv:$repo/implementation/virtual_machine"
# Writable builds, initrd stamps and output stay under this campaign.
for name in Makefile pvcp.h pvcopy-core.h balloon-stats.h trx3.c pvcopyd.c tier-init3.sh pvmap.py hosttier.py pvmem.py pvreport.py; do
    cp "$source_pv/$name" "$pv/"
done
sh -n "$pv/tier-init3.sh"
if [[ $stage == fleet ]]; then
    for name in fleetvm.py pvcopyd-fleet.cpp; do cp "$source_pv/$name" "$pv/"; done
    make -C "$pv" -j3 fleet > "$campaign/build.log"
else
    make -C "$pv" -j3 .local/trx3 .local/pvcopyd > "$campaign/build.log"
fi
ln -s "$repo/experiments/contention" "$checkout/experiments/contention"
for name in traces images; do ln -s "$owner/.local/$name" "$tierdir/.local/$name"; done
cp "$owner/candidates-extra.json" "$tierdir/"
cp "$owner"/.local/overlay-initrd.* "$tierdir/.local/"
if [[ -n ${TIER47:-} ]]; then
    cp "$TIER47" "$tier"
else
    cp /home/ijkim/agent-sandbox-cxl-wt/44/.local/tier-ref/tier.py "$tier"
    for series in 42 44; do patch -s "$tier" < "$source_pv/tier-ratio-$series.patch"; done
    echo "fd969d6c443d8a82353422c49ae5fd98049e7b9f29f8550870605b3edeb44096  $tier" | sha256sum -c -
    cp "$tier" "$campaign/tier44.py"
    patch -s "$tier" < "$source_pv/tier-ratio-47b.patch"
    if [[ $stage == fleet ]]; then
        cp "$campaign/tier44.py" "$campaign/tier47c.py"
        patch -s "$campaign/tier47c.py" < "$source_pv/tier-ratio-47c.patch"
        git merge-file "$tier" "$campaign/tier44.py" "$campaign/tier47c.py"
    fi
fi
python3 "$tier" run --help > "$campaign/tier-options.txt"
rg -q 'E2-hm1' "$campaign/tier-options.txt"
if [[ $stage == fleet ]]; then
    rg -q -- '--shared-control' "$campaign/tier-options.txt"
    python3 "$pv/fleetvm.py" --tier "$tier" --list-traces --k 3 --mode shared --cxl-mib "$cxl_mib" \
        --traces "$(IFS=,; echo "${traces[*]}")" --cpus "$cpus" > "$campaign/fleet-inventory.json"
fi
sha256sum "$kernel" "$pv/.local/trx3" "$pv/.local/pvcopyd" "$tier" > "$campaign/sha256"
(cd "$tierdir" && python3 - "${traces[@]}" <<'PY'
import sys, tier
for name in sys.argv[1:]:
    entry = tier.find_entry(name)
    for p in (tier.trace_path(entry), tier.image_dir(entry)/"rootfs.ext4", tier.image_dir(entry)/"image.json"):
        if not p.is_file():
            raise FileNotFoundError(p)
PY
)
[[ $action != prepare ]] || exit 0

configure=$repo/implementation/virtual_machine/e2pool/configure.py
state=$campaign/dsa-state.json
wq=/sys/bus/dsa/devices/wq0.0
active=
snapshot() {
    hostname -I
    uname -r
    cat /sys/module/{kvm,kvm_intel}/srcversion
    cat /sys/devices/system/node/node{0,2}/meminfo
    cat /sys/bus/dsa/devices/dsa0/state "$wq"/{state,mode,clients}
}
cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    set +e
    if [[ -n $active ]]; then kill -TERM "$active" 2>/dev/null; wait "$active"; fi
    if [[ -f $state ]]; then python3 "$configure" reset --state-file "$state" > "$campaign/dsa-reset.json" || rc=1; fi
    snapshot > "$campaign/after.txt" || rc=1
    echo "exit=$rc" >> "$campaign/after.txt"
    exit "$rc"
}
run_child() {
    "$@" &
    active=$!
    local rc=0
    wait "$active" || rc=$?
    active=
    return "$rc"
}
[[ $(hostname -s) == bud05 || " $(hostname -I) " == *" 143.248.188.122 "* ]]
[[ -r /dev/kvm && -w /dev/kvm && -w /dev/vhost-vsock ]]
[[ -d /sys/kernel/debug/kvm ]] || { echo 'KVM debugfs is required for per-VM pf_fixed' >&2; exit 1; }
for mod in kvm kvm_intel; do [[ $(cat "/sys/module/$mod/srcversion") == "$(modinfo -F srcversion "$mod")" ]]; done
if pgrep -a -x 'firecracker|qemu-system-x86|pvcopyd|pvcopyd-fleet'; then
    echo 'VM or copy daemon active under lab locks' >&2; exit 1
fi
rg -q '\[never\]' /sys/kernel/mm/transparent_hugepage/shmem_enabled
rg -qx 2 /sys/bus/dax/drivers/kmem/dax*/target_node
snapshot > "$campaign/before.txt"
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if [[ $(cat /sys/bus/dsa/devices/dsa0/state) == disabled ]]; then
    python3 "$configure" setup --wqs 1 --engines 4 --state-file "$state" > "$campaign/dsa-setup.json"
fi
[[ -w /dev/dsa/wq0.0 && $(cat "$wq/state") == enabled && $(cat "$wq/mode") == dedicated && $(cat "$wq/clients") == 0 ]]
unset PV_FORCE_ENGINE

# SIGTERM unwinds tier.replay's finally blocks, which drain pvcopyd and reap QEMU.
tier_run='import runpy,signal,sys; signal.signal(signal.SIGTERM, lambda *_: sys.exit(143)); sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name="__main__")'
single() {
    local cond=$1 i trace vm n0
    for i in "${!traces[@]}"; do
        trace=${traces[i]}; vm=${totals[i]}; n0=$((vm-cxl_mib))
        local opts=()
        if [[ $cond == DRAM ]]; then
            n0=$vm
        else
            opts+=(--pv-condition "$cond")
            if [[ $cond == E2-hm1* ]]; then
                opts+=(--handoff-at heavy --heavy-idx "$(jq -er --arg t "$trace" '.[$t]' "$campaign/heavy.json")")
            fi
        fi
        run_child taskset -c "$vmm" python3 -c "$tier_run" "$tier" run "$trace" --pv-dir "$pv" --kernel "$kernel" \
            --vm-mib "$vm" --node0-mib "$n0" --vcpu-cpus "$vcpus" --vmm-cpus "$vmm" --pv-cpus "$daemon_cpu" \
            --no-lock --pv-42 --nokaslr --host-residency --kvm-stats --pv-wait sleep --gap-cap 2 \
            --guest-cid 7747 --pv-port 10472 --pv-wq /dev/dsa/wq0.0 --headroom-mib 32 \
            "${opts[@]}" --out "$campaign/$cond/$trace" > "$campaign/$cond-$trace.log" 2>&1
    done
}
fleet() {
    local cond=$1 mode=shared
    [[ $cond != DRAM ]] || mode=dram
    # 47c owns placement, start barrier, CID assignment, the shared WQ and teardown.
    run_child python3 - "$cond" "$campaign/heavy.json" --k 3 --mode "$mode" --tier "$tier" \
        --kernel "$kernel" --cpus "$cpus" --vcpus 6 --cxl-mib "$cxl_mib" --gap-cap 2 --seed 47 \
        --cid 17747 --port 11472 --headroom-mib 32 --traces "$(IFS=,; echo "${traces[*]}")" \
        --locks-held --out "$campaign/$cond" > "$campaign/$cond.log" 2>&1 <<'PY'
import json, sys
from pathlib import Path
import fleetvm

cond, heavy = sys.argv[1:3]
del sys.argv[1:3]
points = json.loads(Path(heavy).read_text()) if cond.startswith("E2-hm1") else {}
original = fleetvm.tier_command

def tier_command(args, vm, epoch, sock, log):
    cmd = original(args, vm, epoch, sock, log)
    if points:
        cmd[cmd.index("--pv-condition") + 1] = cond
        cmd.extend(["--handoff-at", "heavy", "--heavy-idx", points[vm["name"]]])
    return cmd + ["--host-residency", "--kvm-stats", "--nokaslr"]

fleetvm.tier_command = tier_command
fleetvm.main()
PY
}

"$stage" DRAM
python3 - "$campaign" "${traces[@]}" <<'PY'
import json, sys
from pathlib import Path
import pvreport, pvmem

root = Path(sys.argv[1])
runs = pvreport.load([root/"DRAM"])
refs = pvreport.references(runs, 1.0)
points = {}
for r in runs:
    if not r["completed"] or r["qemu_rc"] or not r["pv_42_configured"] or pvmem.replay_issue(r):
        raise SystemExit(f"invalid DRAM reference: {r['path']}")
    ref = refs[pvreport.identity(r)]
    points[r["name"]] = ",".join(str(i) for i, c in ref.items() if c["heavy"])
if set(points) != set(sys.argv[2:]) or not all(points.values()):
    raise SystemExit(f"missing heavy reference: {points}")
(root/"heavy.json").write_text(json.dumps(points, indent=2) + "\n")
PY
for cond in E2 E2-hm1; do "$stage" "$cond"; done
python3 "$pv/pvmem.py" "$campaign"/{DRAM,E2,E2-hm1} --out "$campaign/analysis"
python3 - "$campaign" <<'PY'
import csv, json, sys
from pathlib import Path
root = Path(sys.argv[1])
points = json.loads((root/"heavy.json").read_text())
with (root/"analysis/handoffs.csv").open() as f:
    rows = list(csv.DictReader(f))
expected = {(t, i, "E2-hm1") for t, indices in points.items() for i in indices.split(",")}
if {(r["trace"], r["idx"], r["condition"]) for r in rows} != expected or len(rows) != len(expected):
    raise SystemExit("incomplete hand-offs")
if any(r["valid"] != "True" or r["heavy"] != "True" or not all(r[k] for k in
       ("return_pf_fixed", "resume_to_return_pf_fixed", "command_pf_fixed", "command_tax_pct")) for r in rows):
    raise SystemExit("invalid hand-off, EPT counters or DRAM match")
with (root/"analysis/runs.csv").open() as f:
    runs = list(csv.DictReader(f))
if len(runs) != 3 * len(points) or any(r["accelerator"] != "kvm" or r["valid"] != "True" for r in runs):
    raise SystemExit("incomplete or invalid KVM campaign")
for run in runs:
    path = Path(run["path"])
    if not json.loads((path/"result.json").read_text()).get("pv_condition"):
        continue
    requests = 0
    with (path/"pvcopyd.jsonl").open() as log:
        for line in log:
            e = json.loads(line)
            if e["kind"] == "request" and e["bytes"]:
                if e["engine"] != "dsa" or e["fallback"] or e["status"]:
                    raise SystemExit(f"unsuccessful DSA COPY in {path}")
                requests += 1
    if not requests:
        raise SystemExit(f"missing DSA COPY in {path}")
PY
