#!/usr/bin/env bash
# Build the FC release in the private build root, then pack the eight coding VMs.
set -euo pipefail
cd "$(dirname "$0")/../.."
D=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/64}
P=/Serverless/agent-sandbox-cxl/wt48/63
mkdir -p "$D/bundle"
if [[ ${1:-} != pack ]]; then
    [[ -d "$D/fcgit" ]] || git clone --local "$P/fcgit" "$D/fcgit"
    for dep in cargo musl; do
        [[ -d "$D/$dep" ]] || cp -a --reflink=auto "$P/$dep" "$D/"
    done
    [[ -e "$D/rust" ]] || ln -s "$P/rust" "$D/rust"
    src=$(mktemp -d "$D/compile.XXXXXXXX")
    trap 'rm -rf -- "$src"' EXIT
    git -C "$D/fcgit" archive 288fecc | tar -x -C "$src"
    patch --batch --fuzz=0 -s -p1 -d "$src" < implementation/virtual_machine/firecracker.patch
    export CARGO_BUILD_JOBS=4 CARGO_TARGET_DIR="$D/target" CXL_LAB_FC_SOURCE="$src" CXL_LAB_TOOL_ROOT="$D"
    bash implementation/virtual_machine/build.sh firecracker
fi
cp "$D/target/x86_64-unknown-linux-musl/release/firecracker" "$D/bundle/"
cp -a --reflink=auto "$P/bundle/"{vmlinux,guest.config,modules,metal-probe,pvcopyd-fleet} "$D/bundle/"
python3 -B .codex-runs/64/coding.py "$P/fixed78.json" "${P%/*}/62/fixed100.json" "$D"
E2_BUILD_ROOT="$D" E2_PAYLOAD="$P/payload" bash .codex-runs/51/build.sh pack "$D/"coding-fixed{78,100}.json
date -u +%Y%m%dT%H%M%SZ > "$D/bundle/template-release"
