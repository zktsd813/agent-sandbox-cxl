#!/usr/bin/env bash
# Exercise the real modules, agent protocol and source-derived mapper in one CPU-only guest.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/60}
out="$d/checks"
mkdir -p "$out"
area=$(mktemp -d "$d/tcg-initrd.XXXXXXXX")
trap 'rm -rf -- "$area"' EXIT
mkdir -p "$area"/{bin,dev,proc,sys,tmp,etc,usr/bin,usr/lib,repo}
install -m755 /bin/busybox "$area/bin/"
cp /etc/passwd "$area/etc/"
cp /usr/bin/python3.12 "$area/usr/bin/"
ln -s python3.12 "$area/usr/bin/python3"
cp -a /usr/lib/python3.12 "$area/usr/lib/"
while read -r lib; do
    cp -L --parents "$lib" "$area"
done < <(ldd /usr/bin/python3.12 /usr/lib/python3.12/lib-dynload/*.so |
         awk '/=> \// {print $3} /^[[:space:]]*\/.* \(/ {print $1}' | sort -u)
(cd "$repo" && cp --parents implementation/virtual_machine/{e2_host,e2_start,e2_cpus,experiment_sources,lab,handoff_bench,nfs_bench,metal}.py \
    harness/trace-replay/{experiment,fc_start,policy_compare}.py experiments/pv-demote/fleetvm.py \
    .codex-runs/60/test-stop.py "$area/repo")
install -m755 "$d/native/pvcopyd-fleet" "$area/bin/"
python3 -B "$repo/.codex-runs/47d/test-pool.py" --binary "$area/bin/mapper-test"
install -m755 "$out/vmm-test" "$out/firecracker-test" "$area/bin/"
cat > "$area/init" <<'GUEST'
#!/bin/busybox sh
set -eu
/bin/busybox --install -s /bin
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
exec </dev/ttyS0 >/dev/ttyS0 2>&1
ip link set lo up
mapper-test
vmm-test ept_adopt::sparse::tests --test-threads=1
firecracker-test resident_control_reassembles_fragments_and_rejects_oversized_frames --test-threads=1
E2_FLEET_BIN=/bin/pvcopyd-fleet /usr/bin/python3 -B /repo/.codex-runs/60/test-stop.py -v
echo 'STOP60 TCG PASS'
poweroff -f
GUEST
chmod +x "$area/init"
(cd "$area" && find . -print0 | cpio --quiet --null -o -H newc --owner=0:0) | gzip -1 > "$out/stop-initrd.cpio.gz"
kernel=/Serverless/agent-sandbox-cxl/wt48/48/base42e/build-turnend/arch/x86/boot/bzImage
timeout -k 5 300 qemu-system-x86_64 -nodefaults -machine q35,accel=tcg -cpu max -m 1024 -smp 2 \
    -display none -serial stdio -monitor none -no-reboot -kernel "$kernel" -initrd "$out/stop-initrd.cpio.gz" \
    -append 'console=ttyS0 rdinit=/init panic=1 loglevel=3 nokaslr' </dev/null >"$out/stop-tcg.log" 2>&1
grep 'STOP60 TCG PASS' "$out/stop-tcg.log"
