#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
d=/Serverless/agent-sandbox-cxl/wt48/56
export CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-4}
(( CARGO_BUILD_JOBS <= 4 ))
export CXL_LAB_TOOL_ROOT=$d
export CXL_LAB_FC_SOURCE=${CXL_LAB_FC_SOURCE:-$d/fcgit}
mkdir -p "$d/bundle"
# Toolchain/cache are read-only shared inputs. All generated files stay under run 56.
for part in rust cargo; do
    [[ -e $d/$part ]] || ln -s /Serverless/agent-sandbox-cxl/wt48/51/$part "$d/$part"
done
[[ -e $d/musl ]] || cp -a --reflink=auto /Serverless/agent-sandbox-cxl/wt48/51/musl "$d/musl"
bash "$repo/implementation/virtual_machine/build.sh" firecracker
cp "$CXL_LAB_FC_SOURCE/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker" "$d/bundle/"
make -C "$repo/experiments/pv-demote" OUT="$d/native" -j"$CARGO_BUILD_JOBS" fleet
cp "$d/native/pvcopyd-fleet" "$d/bundle/"
cp "$repo/implementation/virtual_machine/"{e2_host,e2_start,e2_cpus,e2_lanes,metal,handoff_bench,lab,nfs_bench,experiment_sources}.py "$d/bundle/"
if [[ -f $d/kernel/vmlinux ]]; then
    cp "$d/kernel/vmlinux" "$d/bundle/"
    cp "$d/kernel/.config" "$d/bundle/guest.config"
else
    cp /Serverless/agent-sandbox-cxl/wt48/51/bundle/vmlinux "$d/bundle/"
fi
