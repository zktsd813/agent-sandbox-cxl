#!/usr/bin/env bash
set -euo pipefail
D=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt47/47d}
src=$D/base42e/linux-6.12.119
out=$D/base42e/build-turnend
if [[ ! -d "$src" ]]; then cp -a --reflink=auto /Serverless/agent-sandbox-cxl/kbuild/base42e "$D/"; fi
ln -sfn "$src" "$out/source"
"$src/scripts/config" --file "$out/.config" --enable VIRTIO_MMIO --enable VIRTIO_MMIO_CMDLINE_DEVICES
make -C "$src" O="$out" olddefconfig
for opt in VIRTIO_MMIO VIRTIO_MMIO_CMDLINE_DEVICES VIRTIO_VSOCKETS X86_64_ACPI_NUMA MEMORY_HOTPLUG; do
    grep -qx "CONFIG_${opt}=y" "$out/.config"
done
make -C "$src" O="$out" -j4 vmlinux
file "$out/vmlinux"
sha256sum "$out/vmlinux" "$out/.config"
