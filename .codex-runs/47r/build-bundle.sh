#!/usr/bin/env bash
# Stage the reviewed FC/host paths, the 47d guest and this worktree's daemon.
set -euo pipefail
if [[ ${1:-} != --bound ]]; then
    exec nice -n 19 taskset -c "${E2_LOCAL_CPUS:-9-15,73-79}" numactl --membind=0 bash "$0" --bound "$@"
fi
repo=$(cd "$(dirname "$0")/../.." && pwd)
v=$repo/implementation/virtual_machine
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt47/47r}
base=${E2_47D_ROOT:-/Serverless/agent-sandbox-cxl/wt47/47d}
release=$(uname -r)
mods=$d/modules-$release
b=${E2_BUNDLE:-$d/bundle}
mkdir -p "$b/modules"
if [[ ! -s $mods/build-inputs.sha256 ]] || ! (cd "$v" && sha256sum --status -c "$mods/build-inputs.sha256"); then
    bash "$repo/.codex-runs/47r/build-modules.sh" --bound
fi
(cd "$mods" && sha256sum --strict -c SHA256SUMS)
(cd "$base/bundle" && sha256sum --strict -c SHA256SUMS)
export CXL_LAB_TOOL_ROOT=$d CXL_LAB_FC_SOURCE=$d/fc CARGO_BUILD_JOBS=5
for dir in cargo musl; do
    if [[ ! -d $d/$dir ]]; then cp -aL --reflink=auto "$base/$dir" "$d/$dir"; fi
done
if [[ ! -e $d/rust ]]; then ln -s "$base/rust" "$d/rust"; fi
if [[ ! -d $d/fc ]]; then
    cp -a --reflink=auto "$base/pristine" "$d/fc"
    patch --batch --fuzz=0 -s -p1 -d "$d/fc" -i "$v/firecracker.patch"
fi
patch --dry-run --batch -R --fuzz=0 -s -p1 -d "$d/fc" -i "$v/firecracker.patch"
bash "$v/build.sh" firecracker
cp "$d/fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker" "$b/"
cp "$mods/"*.ko "$b/modules/"
cp "$base/bundle/"{configure.py,vmlinux,guest.config,metal-probe} "$b/"
cp "$v/"{e2_host,metal,handoff_bench,lab,nfs_bench,experiment_sources}.py "$b/"
tmp=$(mktemp -d "$(dirname "$b")/build-bundle.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
make -C "$repo/experiments/pv-demote" OUT="$tmp/pv" LDFLAGS=-static -j2 "$tmp/pv/pvcopyd" "$tmp/pv/pvcopyd-fleet"
cp "$tmp/pv/"{pvcopyd,pvcopyd-fleet} "$b/"
image=$(mktemp -d "$tmp/initrd.XXXXXXXX")
mkdir -p "$image/"{bin,dev,sys,proc,tmp}
install -m755 /bin/busybox "$image/bin/busybox"
install -m755 "$v/guest-e2-init.sh" "$image/init"
install -m755 "$v/swe-handoff-guest-run.sh" "$image/swe-handoff-guest-run.sh"
(cd "$image" && find . -print0 | sort -z | cpio --quiet --null -o -H newc --owner=0:0) > "$b/initramfs.cpio"
(cd "$b" && python3 -B -c 'import e2_host,metal' &&
    find -L . -type f ! -name SHA256SUMS ! -path '*/__pycache__/*' -print0 | sort -z |
        xargs -0 -r sha256sum > SHA256SUMS && sha256sum --strict -c SHA256SUMS)
echo "$b"
