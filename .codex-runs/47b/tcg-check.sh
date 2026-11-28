#!/usr/bin/env bash
# Repeat the tiny trace on bud05 with real shmem placement and TCG vCPUs.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
big=/Serverless/agent-sandbox-cxl/wt47/47b
lock=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock
if [[ ${HM47_TCG_BOUND:-0} != 1 ]]; then
    exec python3 -B "$repo/implementation/virtual_machine/e2_cpus.py" env HM47_TCG_BOUND=1 bash "$0"
fi
read -r cpus vcpus vmm daemon_cpu < <(python3 -B "$repo/implementation/virtual_machine/e2_cpus.py" --single-vm 2)
work=$(mktemp -d "$big/tcg-check.XXXXXX")
echo "$work"
p=$repo/experiments/pv-demote
pv=$work/experiments/pv-demote
t=$work/experiments/tier-ratio
mkdir -p "$pv" "$t/.local" "$work/runs"
cp "$p"/{Makefile,trx3.c,pvcopyd.c,pvcp.h,pvcopy-core.h,balloon-stats.h,tier-init3.sh,hosttier.py,pvmap.py} "$pv/"
make -s -C "$pv" -j3 .local/trx3 .local/pvcopyd
ln -s "$repo/experiments/contention" "$work/experiments/contention"
cp /home/ijkim/agent-sandbox-cxl-wt/44/.local/tier-ref/tier.py "$t/"
for n in 42 44 47b; do patch -s "$t/tier.py" < "$p/tier-ratio-$n.patch"; done
export PV_DEMOTE_DIR=$pv PYTHONPATH=$p PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
cd "$t"
python3 -c 'import tier, test_tier42; test_tier42.make_input(tier, True, dentries=2048)'
for cond in DRAM E2 E2-hm1 every none H-bulk split; do
    vm=512; n0=256; opts=()
    case $cond in
        DRAM) n0=512 ;;
        E2) opts=(--pv-condition E2) ;;
        every) opts=(--pv-condition E2-hm1 --host-move-single --handoff-at 1) ;;
        none) opts=(--pv-condition E2-hm1 --host-move-single --handoff-at 3) ;;
        H-bulk) opts=(--pv-condition H-bulk --host-move-single) ;;
        split) vm=4352; n0=4096; opts=(--pv-condition E2-hm1 --host-move-single --heavy-idx 1) ;;
        *) opts=(--pv-condition "$cond" --host-move-single --handoff-at heavy --heavy-idx 1) ;;
    esac
    flock -s "$lock" python3 tier.py run tiny --tcg --nokaslr --pv-42 --host-residency --no-lock \
        --vm-mib "$vm" --node0-mib "$n0" --vcpu-cpus "$vcpus" --vmm-cpus "$vmm" --pv-cpus "$daemon_cpu" \
        --kernel "${KERNEL47:-$big/kbuild/out/bzImage}" --pv-dir "$pv" --upper-gib 1 \
        --guest-cid 7747 --pv-port 10472 --timeout 40 --run-limit 100 \
        "${opts[@]}" --out "$work/runs/$cond" > "$work/$cond.log" 2>&1
done
python3 "$p/pvmem.py" "$work/runs"/{DRAM,E2,E2-hm1} --out "$work/analysis"
python3 - "$work" <<'PY'
import csv, json, sys
from pathlib import Path

work = Path(sys.argv[1])
for path in sorted((work/"runs").glob("*/result.json")):
    r = json.loads(path.read_text())
    assert r["completed"] and r["qemu_rc"] == 0 and r["pv_42_configured"], path
    assert r.get("pv_valid", True) and all(c["rc"] == 0 for c in r["commands"]), path
    assert r.get("host_tier", {}).get("valid", True), path
    ids = {"E2-hm1": [1], "split": [1], "every": [0, 1]}.get(path.parent.name, [])
    h = r.get("handoff", {})
    assert h.get("valid", True) and [e["idx"] for e in h.get("events", [])] == ids, path
    assert all(e["return"]["ro_data_equal"] for e in h.get("events", [])), path
    if path.parent.name == "split":
        base_pfn = h["events"][0]["guest"]["base_pfn"]
        first_full_byte_above_4g = ((1 << 20) - base_pfn + 7) // 8
        assert any((path.parent/"handoff-1.bin").read_bytes()[first_full_byte_above_4g:]), path
with (work/"analysis/handoffs.csv").open() as f:
    rows = list(csv.DictReader(f))
assert len(rows) == 1 and all(r["valid"] == r["heavy"] == "True" for r in rows)
PY
