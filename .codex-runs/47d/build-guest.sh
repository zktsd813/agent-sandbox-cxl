#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
if [[ ${1:-} != --bound ]]; then
    exec python3 -B "$repo/implementation/virtual_machine/e2_cpus.py" bash "$0" --bound "$@"
fi
D=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48}
src=$D/base42e/linux-6.12.119
out=$D/base42e/build-turnend
origin=/Serverless/agent-sandbox-cxl/kbuild/base42e
mkdir -p "$D"
if [[ ! -d $src ]]; then cp -a --reflink=auto "$origin" "$D/"; fi
[[ ! $src -ef $origin/linux-6.12.119 && ! $out -ef $origin/build-turnend ]]
# Reconstruct only the series' touched files from the pristine base. Later
# patches can overlap earlier hunks; an individual reverse apply is ambiguous.
stage=$(mktemp -d "$D/guest-series.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
patches=("$repo"/experiments/pv-demote/kernel/001{0,1,2,3}-*.patch)
(cd "$origin/linux-6.12.119"
 while read -r file; do
     if [[ -f $file ]]; then cp --parents "$file" "$stage/"; fi
 done < <(awk '/^diff --git / {print substr($3,3)}' "${patches[@]}" | sort -u))
for patch in "${patches[@]}"; do
    patch --batch --forward --fuzz=0 -s -p1 -d "$stage" -i "$patch"
done
rsync -rc "$stage/" "$src/"
ln -sfn "$src" "$out/source"
"$src/scripts/config" --file "$out/.config" --enable MEMORY_HOTREMOVE --enable PV_HANDOFF --enable VIRTIO_MMIO --enable VIRTIO_MMIO_CMDLINE_DEVICES
make -C "$src" O="$out" olddefconfig
for opt in PV_HANDOFF VIRTIO_MMIO VIRTIO_MMIO_CMDLINE_DEVICES VIRTIO_PCI VIRTIO_BLK VIRTIO_NET VIRTIO_VSOCKETS X86_64_ACPI_NUMA MEMORY_HOTPLUG MEMORY_HOTREMOVE; do
    grep -qx "CONFIG_${opt}=y" "$out/.config"
done
make -C "$src" O="$out" -j9 vmlinux bzImage
file "$out/vmlinux"
mkdir -p "$D/out"
cp "$out/arch/x86/boot/bzImage" "$D/out/"
(cd "$D/out" && sha256sum bzImage > sha256)
sha256sum "$out/vmlinux" "$out/.config" "$D/out/bzImage"
