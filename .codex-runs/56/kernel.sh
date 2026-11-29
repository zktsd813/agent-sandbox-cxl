#!/usr/bin/env bash
# Enable guest VMGenID in a private copy of an existing configured guest build.
set -euo pipefail
d=/Serverless/agent-sandbox-cxl/wt48/56
seed=${1:-/Serverless/agent-sandbox-cxl/wt48/52/tcg-kernel/build-turnend}
source=$(readlink -f "$seed/source")
[[ -f $d/kernel/.config ]] || cp -a --reflink=auto "$seed" "$d/kernel"
"$source/scripts/config" --file "$d/kernel/.config" -e VIRT_DRIVERS -e VMGENID
make -C "$source" O="$d/kernel" olddefconfig
make -C "$source" O="$d/kernel" -j4 vmlinux bzImage
mkdir -p "$d/bundle"
cp "$d/kernel/vmlinux" "$d/bundle/vmlinux"
cp "$d/kernel/.config" "$d/bundle/guest.config"
