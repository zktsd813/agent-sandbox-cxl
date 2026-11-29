#!/usr/bin/env bash
# Rebuild the KVM pair and mapper against each release's build inputs.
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
    input=$(cat "$old/build-path")
    if [[ ! -d $work/build ]]; then
        cp -a --reflink=auto "$input/"{build,source} "$work/"
        ln -sfn "$work/source" "$work/build/source"
        printf 'include %s/Makefile\n' "$work/source" > "$work/build/Makefile"
    fi
    # Use a fresh copy of the original patched files on every invocation.
    files=$stage/$release
    mkdir "$files"
    (cd "$input/source" && awk '/^\+\+\+ b\// {print substr($2,3)}' "$stage/previous.patch" |
        xargs cp --parents -t "$files")
    patch --batch --fuzz=0 -s -R -p1 -d "$files" -i "$stage/previous.patch"
    patch --batch --fuzz=0 -s -p1 -d "$files" -i "$v/kvm-dax-state.patch"
    rsync -r --ignore-times "$files/" "$work/source/"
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
    for f in "$mods"/*.ko; do test "$(modinfo -F vermagic "$f" | cut -d' ' -f1)" = "$release"; done
done
