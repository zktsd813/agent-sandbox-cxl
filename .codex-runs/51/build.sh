#!/usr/bin/env bash
# Prepare a private release of the current checkout and the union of manifest inputs.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
v=$repo/implementation/virtual_machine
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/51}
prev=/Serverless/agent-sandbox-cxl/wt47/47r
base=/Serverless/agent-sandbox-cxl/wt48/48/bundle
b=$d/bundle
[[ $(realpath -m "$b") != "$(realpath "$base")" ]]
mkdir -p "$b"
if [[ $1 == native ]]; then
    export E2_BUILD_ROOT=$d
    bash "$repo/.codex-runs/48/build-modules.sh" 6.6.0-rc6-roam-20261128
    mods=$b/modules/6.6.0-rc6-roam-20261128
    modinfo -F srcversion "$mods/kvm.ko" > "$mods/wide-kvm.srcversion"
    mkdir -p "$d/fc"; rsync -ac --delete --exclude=/build "$prev/fc/" "$d/fc/"
    for dep in cargo musl; do [[ -d $d/$dep ]] || cp -a --reflink=auto "$prev/$dep" "$d/"; done
    [[ -e $d/rust ]] || ln -s "$prev/rust" "$d/rust"
    git -C "$repo" show 29e1685:implementation/virtual_machine/firecracker.patch > "$d/fc-base.patch"
    patch --batch --fuzz=0 -s -R -p1 -d "$d/fc" -i "$d/fc-base.patch"
    patch --batch --fuzz=0 -s -p1 -d "$d/fc" -i "$v/firecracker.patch"
    CXL_LAB_TOOL_ROOT="$d" CXL_LAB_FC_SOURCE="$d/fc" CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-4} bash "$v/build.sh" firecracker
    cp "$d/fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker" "$b/"
    make -C "$repo/experiments/pv-demote" OUT="$d/native" -j4 fleet
    cp "$d/native/pvcopyd-fleet" "$b/"
    (cd "$base" && awk '$2=="./metal-probe" || $2=="./vmlinux" || $2=="./guest.config"' SHA256SUMS | sha256sum --strict -c -)
    cp "$base/"{metal-probe,vmlinux,guest.config} "$b/"
    exit
fi
[[ $1 == pack && $# -ge 2 ]]; shift
cp "$v/"{e2_host,e2_cpus,e2_lanes,metal,handoff_bench,lab,nfs_bench,experiment_sources}.py "$b/"
cp "$v/e2pool/configure.py" "$b/"
image=$(mktemp -d "$d/initrd.XXXXXXXX"); trap 'rm -rf -- "$image"' EXIT
mkdir -p "$image/"{bin,dev,sys,proc,tmp,e2-replay}
install -m755 /bin/busybox "$image/bin/busybox"
install -m755 "$v/guest-e2-init.sh" "$image/init"
install -m755 "$v/swe-handoff-guest-run.sh" "$image/swe-handoff-guest-run.sh"
install -m755 "$v/bundle-tb.sh" "$image/e2-replay/tb"
gcc -std=gnu11 -Wall -Wextra -Werror -O2 -static -pthread "$v/bundle-load.c" -lm -o "$image/e2-replay/load"
# The measured PTY harness takes its controller input on a FIFO inside this VM.
trx=${TB2_TOOLS:-/home/ijkim/agent-sandbox-cxl-latest/experiments/tier-ratio}/trx3.c
grep -Fq 'control ? fopen("/dev/ttyS0", "r")' "$trx"
sed 's@control ? fopen("/dev/ttyS0", "r")@control ? fopen(getenv("TRX_CONTROL"), "r")@' "$trx" > "$image/trx.c"
gcc -O2 -static "$image/trx.c" -o "$image/e2-replay/trx"; rm "$image/trx.c"
python3 -B "$repo/harness/trace-replay/bundle2fc.py" stage "$b" "${E2_PAYLOAD:-$d/payload}" "$image/e2-replay" "$@"
(cd "$image" && find . -print0 | sort -z | cpio --quiet --null -o -H newc --owner=0:0) > "$b/initramfs.cpio.new"
mv "$b/initramfs.cpio.new" "$b/initramfs.cpio"
(cd "$b"
    { find -L . -type f ! -name 'SHA256SUMS*' ! -name '*.ext4' ! -path '*/__pycache__/*' -print0
      python3 -B -c 'import json,sys; sys.stdout.buffer.write(b"".join(("./"+p).encode()+b"\0" for p in json.load(open("bundle-manifests.json"))["images"]))'
      find ./modules -name SHA256SUMS -print0
    } | sort -z | xargs -0 -r sha256sum > SHA256SUMS.new
    mv SHA256SUMS.new SHA256SUMS)
