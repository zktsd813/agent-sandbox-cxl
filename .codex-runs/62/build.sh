#!/usr/bin/env bash
# Reuse 61's guest/kernel ABI and build the changed userspace in the private tree.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
d=/Serverless/agent-sandbox-cxl/wt48/62
prev=/Serverless/agent-sandbox-cxl/wt48/61
src=$(mktemp -d "$d/compile.XXXXXXXX")
trap 'rm -rf -- "$src"' EXIT
git -C "$d/fcgit" archive 288fecc | tar -x -C "$src"
patch --batch --fuzz=0 -s -p1 -d "$src" < "$repo/implementation/virtual_machine/firecracker.patch"
export E2_BUILD_ROOT=$d CXL_LAB_TOOL_ROOT=$d CXL_LAB_FC_SOURCE=$src CARGO_BUILD_JOBS=4
export CARGO_TARGET_DIR="$d/release-target"
for dep in cargo musl; do
    [[ -d "$d/$dep" ]] || cp -a --reflink=auto "$prev/$dep" "$d/"
done
[[ -e "$d/rust" ]] || ln -s "$prev/rust" "$d/rust"
bash "$repo/implementation/virtual_machine/build.sh" firecracker
make -C "$repo/experiments/pv-demote" OUT="$d/native" -j4 fleet
mkdir -p "$d/bundle"
cp "$CARGO_TARGET_DIR/x86_64-unknown-linux-musl/release/firecracker" "$d/native/pvcopyd-fleet" "$d/bundle/"
cp -a --reflink=auto "$prev/bundle/"{vmlinux,guest.config,metal-probe,modules} "$d/bundle/"
cp /Serverless/agent-sandbox-cxl/wt48/60/main64.json "$d/main64.json"
export E2_PAYLOAD=/Serverless/agent-sandbox-cxl/wt48/57/payload
bash "$repo/.codex-runs/51/build.sh" pack "$d/main64.json" /Serverless/agent-sandbox-cxl/wt48/57/smoke.json
