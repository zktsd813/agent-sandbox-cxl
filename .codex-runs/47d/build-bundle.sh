#!/usr/bin/env bash
# Build and stage operator inputs on bud05. This entry only uses ordinary files.
set -euo pipefail
if [[ ${1:-} != --bound ]]; then
    exec nice -n 19 taskset -c 9-12,73-76 numactl --membind=0 bash "$0" --bound "$@"
fi
shift
repo=$(cd "$(dirname "$0")/../.." && pwd)
v=$repo/implementation/virtual_machine
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt47/47d}
kdir=${E2_KERNEL_HEADERS:-/lib/modules/$(uname -r)/build}
mods=${E2_KVM_MODULES:-/home/ijkim/agent-sandbox-cxl-wt/37/implementation/virtual_machine/.local/metal/20261125-bg6/bundle/modules}
configure=${E2_DSA_CONFIGURE:-/home/ijkim/agent-sandbox-cxl-wt/31e/experiments/dsa-bench/configure.py}
mkdir -p "$d" "$d/module" "$d/bundle/modules"
b=$d/bundle
exec 8</home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock
flock -s 8
export CXL_LAB_FC_SOURCE=${CXL_LAB_FC_SOURCE:-$d/fc}
if [[ ! -d $CXL_LAB_FC_SOURCE ]]; then
    cp -a --reflink=auto "${E2_FC_PRISTINE:-$d/pristine}" "$CXL_LAB_FC_SOURCE"
    patch --batch --forward --fuzz=0 -s -p1 -d "$CXL_LAB_FC_SOURCE" -i "$v/firecracker.patch"
fi
patch --dry-run --batch -R --fuzz=0 -s -p1 -d "$CXL_LAB_FC_SOURCE" -i "$v/firecracker.patch"
export JOBS=4 CARGO_BUILD_JOBS=4
bash "$v/build.sh" firecracker
bash "$repo/.codex-runs/47d/build-guest.sh"
cp "$v/e2pool/"{Makefile,e2pool.c} "$d/module/"
make -s -C "$kdir" M="$d/module" modules
make -C "$repo/experiments/pv-demote" OUT="$d/pv-static" LDFLAGS=-static -j4 fleet
(cd "$mods" && sha256sum --strict -c SHA256SUMS)
cp "$mods/"{kvm.ko,kvm-intel.ko} "$d/module/e2pool.ko" "$b/modules/"
cp "$CXL_LAB_FC_SOURCE/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker" "$b/"
cp "$d/base42e/build-turnend/vmlinux" "$b/"
cp "$d/base42e/build-turnend/.config" "$b/guest.config"
cp "$d/pv-static/"{pvcopyd,pvcopyd-fleet} "$configure" "$b/"
for bin in firecracker pvcopyd pvcopyd-fleet; do
    if readelf -lW "$b/$bin" | grep -q 'Requesting program interpreter'; then
        echo "$bin needs a host dynamic loader" >&2; exit 1
    fi
done
cp "$v/"{e2_host,metal,handoff_bench,lab,nfs_bench,experiment_sources}.py "$b/"
gcc -O2 -Wall -Wextra -Werror -static "$v/metal_probe.c" -o "$b/metal-probe"
image=$(mktemp -d "$d/initrd.XXXXXXXX")
trap 'rm -rf -- "$image"' EXIT
mkdir -p "$image/"{bin,dev,sys,proc,tmp}
install -m755 /bin/busybox "$image/bin/busybox"
install -m755 "$v/guest-e2-init.sh" "$image/init"
(cd "$image" && find . -print0 | sort -z | cpio --quiet --null -o -H newc --owner=0:0) > "$b/initramfs.cpio"
(cd "$b" && PYTHONDONTWRITEBYTECODE=1 python3 -c 'import e2_host,metal' &&
    find . -type f ! -name SHA256SUMS ! -path '*/__pycache__/*' -print0 | sort -z |
    xargs -0 -r sha256sum > SHA256SUMS && sha256sum --strict -c SHA256SUMS)
printf 'Bundle %s\n' "$b"
