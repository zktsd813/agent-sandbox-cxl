#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
D=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/63}
mkdir -p "$D/tb-images" "$D/steady-tb/images"
ln -sfn /Serverless/agent-sandbox-cxl/tb2/runs "$D/steady-tb/runs"
for image in /Serverless/agent-sandbox-cxl/wt48/{51,53,57}/tb-images/*/rootfs.ext4; do
    task=$(basename "$(dirname "$image")")
    mkdir -p "$D/tb-images/$task"
    ln -sfn "/Serverless/agent-sandbox-cxl/tb2/images/$task" "$D/steady-tb/images/$task"
    [[ -e "$D/tb-images/$task/rootfs.ext4" ]] || ln -s "$(readlink -f "$image")" "$D/tb-images/$task/rootfs.ext4"
done
make_trace() {
    local name=$1
    shift
    python3 -B harness/trace-replay/bundle2fc.py --sessions steady --duration 3600 --vms 115 \
        --seed 51 --tb-root "$D/steady-tb" --boot-jobs 1 --payload "$D/payload" --out "$D/$name.json" "$@"
}
make_trace fixed78 --pool-select fixed:0.78 --dram-gib 116
make_trace cold --pool-select cold --dram-gib 118
make_trace dram --memory dram --dram-gib 121
