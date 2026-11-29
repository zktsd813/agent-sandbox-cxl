#!/usr/bin/env bash
# Build release 60 from its patch and reuse build 59's guest and KVM pair.
set -euo pipefail
case ${1:-} in ""|--tests) ;; *) echo "usage: $0 [--tests]" >&2; exit 2 ;; esac
repo=$(cd "$(dirname "$0")/../.." && pwd)
d=/Serverless/agent-sandbox-cxl/wt48/60
prev=/Serverless/agent-sandbox-cxl/wt48/59
rel=6.6.0-rc6-roam-20261128
src=$(mktemp -d "$d/fc-release.XXXXXXXX")
trap 'rm -rf -- "$src"' EXIT
export CARGO_BUILD_JOBS=4 CXL_LAB_TOOL_ROOT="$d" CXL_LAB_FC_SOURCE="$src"
export CARGO_TARGET_DIR="$d/release-target"
git -C "$d/fcgit" archive 288fecc | tar -xf - -C "$src"
patch --batch --fuzz=0 -s -d "$src" -p1 < "$repo/implementation/virtual_machine/firecracker.patch"
for dep in musl cargo; do
    [[ -d "$d/$dep" ]] || cp -a --reflink=auto "$prev/$dep" "$d/"
done
[[ -e "$d/rust" ]] || ln -s "$prev/rust" "$d/rust"
bash "$repo/implementation/virtual_machine/build.sh" firecracker
make -C "$repo/experiments/pv-demote" OUT="$d/native" -j4 fleet

kmod="$d/kmod-$rel"
mkdir -p "$kmod/mapper"
# All external-module outputs go to the private mapper/build directories.
[[ -d "$kmod/build" ]] || cp -a --reflink=auto "$prev/kmod-$rel/build" "$kmod/"
cp "$repo/implementation/virtual_machine/e2pool/"{Makefile,e2pool.c} "$kmod/mapper/"
tc=/Serverless/agent-sandbox-cxl/wt47/47r/bud04-toolchain
LD_LIBRARY_PATH="$tc/lib" make -s -C "$kmod/build" CC="$tc/bin/gcc-roam" \
    LD="$tc/bin/x86_64-linux-gnu-ld.bfd" M="$kmod/mapper" -j4 modules

mkdir -p "$d/bundle"
cp -a --reflink=auto "$prev/bundle/." "$d/bundle/"
install -m755 "$CARGO_TARGET_DIR/x86_64-unknown-linux-musl/release/firecracker" "$d/bundle/"
install -m755 "$d/native/pvcopyd-fleet" "$d/bundle/"
install -m644 "$kmod/mapper/e2pool.ko" "$d/bundle/modules/$rel/"
install -m644 "$repo/implementation/virtual_machine/e2_host.py" "$d/bundle/"
cp "$prev/main64.json" "$d/main64.json"
echo "Release bundle installed in $d/bundle"

if [[ ${1:-} == --tests ]]; then
    mkdir -p "$d/checks"
    RUST_TEST_THREADS=1 bash "$repo/implementation/virtual_machine/build.sh" test-e2 2>&1 | tee "$d/checks/unit-e2.log"
    # Use the very executable Cargo just ran, including on incremental builds.
    for crate in vmm firecracker; do
        main=src/lib.rs
        [[ $crate != firecracker ]] || main=src/main.rs
        bin=$(awk -v crate="$crate" -v main="$main" '$1 == "Running" && $2 == "unittests" && $3 == main && $4 ~ ("/deps/" crate "-") {
            print substr($4, 2, length($4)-2)
            exit
        }' "$d/checks/unit-e2.log")
        (cd "$src" && install -m755 "${bin:?missing Cargo test executable}" "$d/checks/$crate-test")
    done
fi
