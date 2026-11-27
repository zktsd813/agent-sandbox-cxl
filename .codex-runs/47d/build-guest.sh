#!/usr/bin/env bash
set -euo pipefail
D=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt47/47d}
src=$D/base42e/linux-6.12.119
out=$D/base42e/build-turnend
if [[ ! -d "$src" ]]; then cp -a --reflink=auto /Serverless/agent-sandbox-cxl/kbuild/base42e "$D/"; fi
repo=$(cd "$(dirname "$0")/../.." && pwd)
bitmap_patch=$repo/experiments/pv-demote/kernel/0010-node0-handoff-bitmap.patch
if [[ ! -e "$src/fs/pv_handoff.c" ]]; then
    patch --forward --batch --fuzz=0 -p1 -d "$src" -i "$bitmap_patch"
fi
(cd "$src" && git apply --reverse --check "$bitmap_patch")
ln -sfn "$src" "$out/source"
"$src/scripts/config" --file "$out/.config" --enable MEMORY_HOTREMOVE --enable PV_HANDOFF --enable VIRTIO_MMIO --enable VIRTIO_MMIO_CMDLINE_DEVICES
make -C "$src" O="$out" olddefconfig
for opt in PV_HANDOFF VIRTIO_MMIO VIRTIO_MMIO_CMDLINE_DEVICES VIRTIO_VSOCKETS X86_64_ACPI_NUMA MEMORY_HOTPLUG MEMORY_HOTREMOVE; do
    grep -qx "CONFIG_${opt}=y" "$out/.config"
done
make -C "$src" O="$out" -j4 vmlinux bzImage
file "$out/vmlinux"
sha256sum "$out/vmlinux" "$out/.config"
