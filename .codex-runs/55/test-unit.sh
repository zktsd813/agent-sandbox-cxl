#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
export CXL_LAB_TOOL_ROOT=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/55}
export CXL_LAB_FC_SOURCE=$CXL_LAB_TOOL_ROOT/fcgit
export CARGO_BUILD_JOBS=4
export RUST_TEST_THREADS=1
source <(sed -n '1,/^build_firecracker()/ { /^build_firecracker()/d;p; }' "$repo/implementation/virtual_machine/build.sh" | sed '/^lab_dir=/,/^repo_dir=/d')
python3 -B "$repo/.codex-runs/55/test-arrival.py"
filters=(
    ept_adopt::sparse::tests
    worker::tests
    test_prepare_save_
    io_uring::tests::test_drain_
    e2::tests
    e2_swe_memslots
    ept_adopt::tests
    noncoherent::tests
    devices::virtio::vsock::
)
for filter in "${filters[@]}"; do
    fc_cargo test -p vmm "$filter"
done
fc_cargo test -p firecracker test_parse_put_actions
bash "$repo/implementation/virtual_machine/build.sh" firecracker
