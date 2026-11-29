#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
v=$repo/implementation/virtual_machine
if [[ ${1:-} != --bound ]]; then
    exec python3 "$v/e2_cpus.py" bash "$0" --bound "$@"
fi
shift
mode=${1:---full}
[[ $# -le 1 && ( $mode == --full || $mode == --update ) ]]
# An update contains only experiment code and the current Roam modules.
if [[ $mode == --update ]]; then : "${E2_BUILD_ROOT:?set a separate staging directory}"; fi
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48}
prev=/Serverless/agent-sandbox-cxl/wt47/47r
pv=$repo/experiments/pv-demote
b=$d/bundle
mkdir -p "$b"
if [[ $mode == --full ]]; then
    bash "$repo/.codex-runs/47d/build-guest.sh"
    releases=(6.6.0-rc6-niagara-lreclaim-20260923 6.6.0-rc6-roam-20261127 6.6.0-rc6-roam-20261128)
else
    releases=(6.6.0-rc6-roam-20261128)
fi
bash "$repo/.codex-runs/48/build-modules.sh" "${releases[@]}"
# Reconstruct the patched source in private storage; the offline cargo
# registry and musl compiler wrapper also need their own writable copies.
if [[ ! -d $d/fc/src ]]; then
    mkdir -p "$d/fc"
    rsync -a --exclude=/build "$prev/fc/" "$d/fc/"
fi
for dir in cargo musl; do
    if [[ ! -d $d/$dir ]]; then cp -a --reflink=auto "$prev/$dir" "$d/"; fi
done
if [[ ! -e $d/rust ]]; then ln -s "$prev/rust" "$d/rust"; fi
stage=$(mktemp -d "$d/fc-patch.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
git -C "$repo" show 29e1685:implementation/virtual_machine/firecracker.patch > "$stage/previous.patch"
mkdir "$stage/srcs"
(cd "$prev/fc" && awk '/^\+\+\+ b\// {print substr($2,3)}' "$stage/previous.patch" |
    xargs cp --parents -t "$stage/srcs")
patch --batch --fuzz=0 -s -R -p1 -d "$stage/srcs" -i "$stage/previous.patch"
patch --batch --fuzz=0 -s -p1 -d "$stage/srcs" -i "$v/firecracker.patch"
rsync -rc "$stage/srcs/" "$d/fc/"
CXL_LAB_FC_SOURCE="$d/fc" CXL_LAB_TOOL_ROOT="$d" CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-4} bash "$v/build.sh" firecracker
cp "$d/fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker" "$b/"
(cd "$prev/bundle" && awk '$2=="./metal-probe"' SHA256SUMS | sha256sum --strict -c -)
cp "$prev/bundle/metal-probe" "$b/"
mkdir -p "$d/native"
make -C "$pv" OUT="$d/native" -j4 fleet
cp "$d/native/pvcopyd-fleet" "$b/"
if [[ $mode == --full ]]; then
    cp "$d/base42e/build-turnend/vmlinux" "$b/"
    cp "$d/base42e/build-turnend/.config" "$b/guest.config"
fi
cp "$v/e2pool/configure.py" "$b/"
cp "$v/"{e2_host,e2_cpus,e2_lanes,metal,handoff_bench,lab,nfs_bench,experiment_sources}.py "$b/"
image=$stage/initrd
mkdir -p "$image/"{bin,dev,sys,proc,tmp}
install -m755 /bin/busybox "$image/bin/busybox"
install -m755 "$v/guest-e2-init.sh" "$image/init"
install -m755 "$v/swe-handoff-guest-run.sh" "$image/swe-handoff-guest-run.sh"
(cd "$image" && find . -print0 | sort -z | cpio --quiet --null -o -H newc --owner=0:0) > "$b/initramfs.cpio"
if [[ $mode == --update ]]; then
    (cd "$b" && {
        sha256sum ./firecracker ./metal-probe ./pvcopyd-fleet ./initramfs.cpio ./{configure,e2_host,e2_cpus,e2_lanes,metal,handoff_bench,lab,nfs_bench,experiment_sources}.py
        sha256sum ./modules/"${releases[0]}"/{*.ko,SHA256SUMS}
    } > "$d/UPDATE.sha256" && sha256sum --strict -c "$d/UPDATE.sha256")
    exit
fi
touch "$b/SHA256SUMS"
catalog=/Serverless/agent-sandbox-cxl/wt47/47c/catalog.json
traces=(gohugoio__hugo-12579 apache__druid-15402 --catalog "$catalog" --gap-cap 5)
python3 -B "$repo/harness/trace-replay/trace2fc.py" "${traces[@]}" --vms-per-host 1 --bundle "$b" --out "$d/swe-pair.json"
python3 -B "$repo/harness/trace-replay/trace2fc.py" "${traces[@]}" --vms-per-host 2 --out "$d/swe-four.json"
(cd "$b" && python3 -B -c 'import e2_host, e2_cpus, e2_lanes' &&
    find -L . -type f ! -path ./SHA256SUMS ! -path '*/__pycache__/*' -print0 | sort -z |
    xargs -0 -r sha256sum > SHA256SUMS && sha256sum --strict -c SHA256SUMS)
