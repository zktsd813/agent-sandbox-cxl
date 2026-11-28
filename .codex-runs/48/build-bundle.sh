#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
v=$repo/implementation/virtual_machine
if [[ ${1:-} != --bound ]]; then
    exec python3 "$v/e2_cpus.py" bash "$0" --bound "$@"
fi
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/48}
prev=/Serverless/agent-sandbox-cxl/wt47/47r
pv=$repo/experiments/pv-demote
b=$d/bundle
mkdir -p "$b"
bash "$repo/.codex-runs/47d/build-guest.sh"
bash "$repo/.codex-runs/48/build-modules.sh" 6.6.0-rc6-niagara-lreclaim-20260923 6.6.0-rc6-roam-20261127 6.6.0-rc6-roam-20261128
# Reuse the reviewed FC binary only for a byte-identical patch and verified artifact.
git -C "$repo" show 29e1685:implementation/virtual_machine/firecracker.patch | cmp - "$v/firecracker.patch"
(cd "$prev/bundle" && awk '$2=="./firecracker" || $2=="./metal-probe"' SHA256SUMS | sha256sum --strict -c -)
cp "$prev/bundle/"{firecracker,metal-probe} "$b/"
mkdir -p "$d/native"
if [[ ! -e $pv/.local ]]; then ln -s "$d/native" "$pv/.local"; fi
[[ $pv/.local -ef $d/native ]]
make -C "$pv" OUT="$d/native" -j4 fleet
cp "$d/native/pvcopyd-fleet" "$b/"
cp "$d/base42e/build-turnend/vmlinux" "$b/"
cp "$d/base42e/build-turnend/.config" "$b/guest.config"
cp "$v/e2pool/configure.py" "$b/"
cp "$v/"{e2_host,e2_cpus,e2_lanes,metal,handoff_bench,lab,nfs_bench,experiment_sources}.py "$b/"
image=$(mktemp -d "$d/initrd.XXXXXXXX")
trap 'rm -rf -- "$image"' EXIT
mkdir -p "$image/"{bin,dev,sys,proc,tmp}
install -m755 /bin/busybox "$image/bin/busybox"
install -m755 "$v/guest-e2-init.sh" "$image/init"
install -m755 "$v/swe-handoff-guest-run.sh" "$image/swe-handoff-guest-run.sh"
(cd "$image" && find . -print0 | sort -z | cpio --quiet --null -o -H newc --owner=0:0) > "$b/initramfs.cpio"
touch "$b/SHA256SUMS"
catalog=/Serverless/agent-sandbox-cxl/wt47/47c/catalog.json
traces=(gohugoio__hugo-12579 apache__druid-15402 --catalog "$catalog" --gap-cap 5)
python3 -B "$repo/harness/trace-replay/trace2fc.py" "${traces[@]}" --vms-per-host 1 --bundle "$b" --out "$d/swe-pair.json"
python3 -B "$repo/harness/trace-replay/trace2fc.py" "${traces[@]}" --vms-per-host 2 --out "$d/swe-four.json"
(cd "$b" && python3 -B -c 'import e2_host, e2_cpus, e2_lanes' &&
    find -L . -type f ! -path ./SHA256SUMS ! -path '*/__pycache__/*' -print0 | sort -z |
    xargs -0 -r sha256sum > SHA256SUMS && sha256sum --strict -c SHA256SUMS)
