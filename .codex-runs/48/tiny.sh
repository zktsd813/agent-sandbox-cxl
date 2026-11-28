#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
if [[ ${1:-} != --bound ]]; then
    exec python3 "$repo/implementation/virtual_machine/e2_cpus.py" bash "$0" --bound
fi
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48}
exec 8</home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock
flock -sn 8 || { echo "quiet.lock busy" >&2; exit 75; }
dir=$(mktemp -d "$d/tiny-XXXXXXXX")
echo "$dir"
pv=$repo/experiments/pv-demote
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
for trial in DRAM E2 E2-hm1 E2-mov E2-noscan E2-options; do
    condition=$trial
    args=()
    if [[ $trial = E2-options ]]; then condition=E2; args+=(--batch-promotion --tuned --remote-memmap); fi
    if [[ $condition = E2-hm1 ]]; then args+=(--align-handoff --dram-reference "$dir/DRAM"); fi
    python3 -B "$pv/fleetvm.py" --locks-held --tcg --k 3 --vcpus 2 --vm-mib 512 --cxl-mib 256 \
        --traces tiny --stagger-s 0 --upper-gib 1 --timeout 60 --run-limit 180 --cid 24830 --port 21830 \
        --condition "$condition" --out "$dir/$trial" "${args[@]}" >"$dir/$trial.log" 2>&1
done
python3 -B "$pv/fleetreport.py" "$dir" --out "$dir/analysis"
