#!/usr/bin/env bash
# Rebuild the KVM pair and mapper against each release's audited build inputs.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
if [[ ${1:-} != --bound ]]; then
    exec python3 "$repo/implementation/virtual_machine/e2_cpus.py" bash "$0" --bound "$@"
fi
shift
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48}
prev=/Serverless/agent-sandbox-cxl/wt47/47r
v=$repo/implementation/virtual_machine
mkdir -p "$d"
stage=$(mktemp -d "$d/kvm-patch.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
git -C "$repo" show 29e1685:implementation/virtual_machine/kvm-dax-state.patch > "$stage/previous.patch"
for release in "${@:-$(uname -r)}"; do
    old=$prev/modules-$release
    work=$d/kmod-$release
    mods=$d/bundle/modules/$release
    mkdir -p "$work/mapper" "$mods"
    (cd "$old" && sha256sum --strict -c SHA256SUMS)
    input=$(cat "$old/build-path")
    if [[ ! -d $work/build ]]; then
        cp -a --reflink=auto "$input/"{build,source} "$work/"
        ln -sfn "$work/source" "$work/build/source"
        printf 'include %s/Makefile\n' "$work/source" > "$work/build/Makefile"
    fi
    # Use a fresh copy of the original patched files on every invocation.
    files=$stage/$release
    mkdir "$files"
    test "$(sha256sum "$stage/previous.patch" | cut -d' ' -f1)" = "$(awk '$2=="kvm-dax-state.patch"{print $1}' "$old/build-inputs.sha256")"
    (cd "$input/source" && awk '/^\+\+\+ b\// {print substr($2,3)}' "$stage/previous.patch" |
        xargs cp --parents -t "$files")
    patch --batch --fuzz=0 -s -R -p1 -d "$files" -i "$stage/previous.patch"
    patch --batch --fuzz=0 -s -p1 -d "$files" -i "$v/kvm-dax-state.patch"
    (cd "$files" && python3 -c 'import json,sys; print("\n".join(p["patched_sha256"]+"  "+f for f,p in json.load(open(sys.argv[1]))["files"].items()))' "$v/kvm-dax-source.json" | sha256sum --strict -c -)
    rsync -rc "$files/" "$work/source/"
    test "$(cat "$work/build/include/config/kernel.release")" = "$release"
    compiler=()
    if [[ $release = *-roam-* ]]; then
        g=$prev/bud04-toolchain
        compiler=("CC=$g/bin/gcc-roam" "LD=$g/bin/x86_64-linux-gnu-ld.bfd")
        export LD_LIBRARY_PATH="$g/lib"
    fi
    cp "$v/e2pool/"{Makefile,e2pool.c} "$work/mapper/"
    make -s -C "$work/build" "${compiler[@]}" M="$work/source/arch/x86/kvm" CONFIG_KVM_AMD= -j4 modules
    make -s -C "$work/build" "${compiler[@]}" M="$work/mapper" -j4 modules
    cp "$work/source/arch/x86/kvm/"{kvm.ko,kvm-intel.ko} "$work/mapper/e2pool.ko" "$mods/"
    ln -sfn "$mods" "$work/modules"
    PYTHONPATH="$v" python3 -B - "$work" > "$work/audit.json" <<'PYCRC'
import json
from pathlib import Path
import sys
from metal_build import audit
print(json.dumps(audit(Path(sys.argv[1]), ("kvm.ko","kvm-intel.ko","e2pool.ko")),indent=2))
PYCRC
    for f in "$mods"/*.ko; do test "$(modinfo -F vermagic "$f" | cut -d' ' -f1)" = "$release"; done
    (cd "$mods" && sha256sum *.ko > SHA256SUMS)
done
