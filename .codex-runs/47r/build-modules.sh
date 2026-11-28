#!/usr/bin/env bash
# Ordinary-file build. E2_KERNEL_HOST optionally supplies read-only rsync inputs.
set -euo pipefail
if [[ ${1:-} != --bound ]]; then
    exec python3 "$(dirname "$0")/../../implementation/virtual_machine/e2_cpus.py" bash "$0" --bound "$@"
fi
shift
repo=$(cd "$(dirname "$0")/../.." && pwd)
v=$repo/implementation/virtual_machine
release=${1:-$(uname -r)}
host_src=${2:-/Serverless/Niagara-serverless/.work/kernel-l-page-source}
host_build=${3:-/Serverless/Niagara-serverless/.work/kernel-l-page-build}
area=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48}
prefix=${E2_KERNEL_HOST:+$E2_KERNEL_HOST:}
mkdir -p "$area"
work=$(mktemp -d "$area/kmod-$release.XXXXXXXX")
src=$work/source; build=$work/build
mkdir -p "$src" "$build" "$work/modules" "$work/mapper"
# Only the external KVM build and its headers, from this kernel. Avoid old Kbuild objects.
files=(Makefile Kbuild arch/x86 include scripts virt/kvm tools/include)
args=()
for f in "${files[@]}"; do args+=("$prefix$host_src/./$f"); done
rsync -aR --exclude='*.o' --exclude='*.ko' --exclude='*.mod' --exclude='*.mod.c' \
    --exclude='.*.cmd' --exclude=generated --exclude=Module.symvers "${args[@]}" "$src/"
files=(include arch/x86/include scripts tools/objtool .config Module.symvers)
args=()
for f in "${files[@]}"; do args+=("$prefix$host_build/./$f"); done
rsync -aLR "${args[@]}" "$build/"
rsync -aL "$prefix/boot/config-$release" "$work/boot.config"
cmp "$build/.config" "$work/boot.config"
test "$(cat "$build/include/config/kernel.release")" = "$release"
test -s "$build/Module.symvers"
python3 -B - "$src" "$v/kvm-dax-source.json" <<'PY'
import hashlib,json,sys
from pathlib import Path
for name,info in json.loads(Path(sys.argv[2]).read_text())['files'].items():
    p=Path(sys.argv[1])/name
    if info.get('new'): assert not p.exists(),name
    else: assert hashlib.sha256(p.read_bytes()).hexdigest()==info['base_sha256'],name
PY
patch --batch --fuzz=0 -s -p1 -d "$src" -i "$v/kvm-dax-state.patch"
printf 'include %s/Makefile\n' "$src" > "$build/Makefile"
ln -s "$src" "$build/source"
echo 'CONFIG_KVM_EPT_ADOPT=y' >> "$build/.config"
echo 'CONFIG_KVM_EPT_ADOPT=y' >> "$build/include/config/auto.conf"
echo '#define CONFIG_KVM_EPT_ADOPT 1' >> "$build/include/generated/autoconf.h"
compiler=()
if [[ -n ${E2_CC:-} ]]; then compiler+=("CC=$E2_CC"); fi
if [[ -n ${E2_LD:-} ]]; then compiler+=("LD=$E2_LD"); fi
make -s -C "$build" "${compiler[@]}" M="$src/arch/x86/kvm" CONFIG_KVM_AMD= -j5 modules
cp "$v/e2pool/"{Makefile,e2pool.c} "$work/mapper/"
make -s -C "$build" "${compiler[@]}" M="$work/mapper" -j3 modules
cp "$src/arch/x86/kvm/"{kvm,kvm-intel}.ko "$work/mapper/e2pool.ko" "$work/modules/"
PYTHONPATH="$v" python3 -B - "$work" > "$work/audit.json" <<'PY'
import json,sys
from pathlib import Path
from metal_build import audit
print(json.dumps(audit(Path(sys.argv[1]), ('kvm.ko','kvm-intel.ko','e2pool.ko')),indent=2))
PY
for f in "$work/modules/"*.ko; do
    test "$(modinfo -F vermagic "$f" | cut -d' ' -f1)" = "$release"
done
(cd "$work/modules" && sha256sum *.ko > SHA256SUMS)
mkdir -p "$area/modules-$release"
cp "$work/modules/"{*.ko,SHA256SUMS} "$area/modules-$release/"
(cd "$v" && sha256sum kvm-dax-state.patch kvm-dax-source.json e2pool/{e2pool.c,Makefile}) > "$area/modules-$release/build-inputs.sha256"
printf '%s\n' "$work" > "$area/modules-$release/build-path"
echo "$area/modules-$release"
