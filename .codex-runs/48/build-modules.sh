#!/usr/bin/env bash
# Reuse the audited KVM pair, rebuild only the changed mapper against that exact release.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
if [[ ${1:-} != --bound ]]; then
    exec python3 "$repo/implementation/virtual_machine/e2_cpus.py" bash "$0" --bound "$@"
fi
shift
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48}
prev=/Serverless/agent-sandbox-cxl/wt47/47r
v=$repo/implementation/virtual_machine
for release in "${@:-$(uname -r)}"; do
    old=$prev/modules-$release
    work=$d/kmod-$release
    mods=$d/bundle/modules/$release
    mkdir -p "$work/mapper" "$mods"
    (cd "$old" && sha256sum --strict -c SHA256SUMS)
    (cd "$v" && awk '$2 ~ /^kvm-/' "$old/build-inputs.sha256" | sha256sum --strict -c -)
    input=$(cat "$old/build-path")
    if [[ ! -d $work/build ]]; then
        cp -a --reflink=auto "$input/"{build,source} "$work/"
        ln -sfn "$work/source" "$work/build/source"
        printf 'include %s/Makefile\n' "$work/source" > "$work/build/Makefile"
    fi
    test "$(cat "$work/build/include/config/kernel.release")" = "$release"
    compiler=()
    if [[ $release = *-roam-* ]]; then
        g=$prev/bud04-toolchain
        compiler=("CC=$g/bin/gcc-roam" "LD=$g/bin/x86_64-linux-gnu-ld.bfd")
        export LD_LIBRARY_PATH="$g/lib"
    fi
    cp "$v/e2pool/"{Makefile,e2pool.c} "$work/mapper/"
    make -s -C "$work/build" "${compiler[@]}" M="$work/mapper" -j4 modules
    cp "$old/"{kvm.ko,kvm-intel.ko} "$work/mapper/e2pool.ko" "$mods/"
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
