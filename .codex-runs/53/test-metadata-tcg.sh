#!/usr/bin/env bash
set -euo pipefail
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/53}
area=$(mktemp -d "$d/meta-initrd.XXXXXXXX")
trap 'rm -rf -- "$area"' EXIT
mkdir -p "$area"/{bin,proc,sys,dev,tmp}
install -m755 /bin/busybox "$area/bin/busybox"
mapfile -t binaries < <(find "$d/fc/build/cargo_target/x86_64-unknown-linux-musl/release/deps" -maxdepth 1 -name 'vmm-*' -type f -executable)
test "${#binaries[@]}" = 1
install -m755 "${binaries[0]}" "$area/test-vmm"
cat > "$area/init" <<'GUEST'
#!/bin/busybox sh
set -e
/bin/busybox --install -s /bin
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
exec </dev/ttyS0 >/dev/ttyS0 2>&1
/test-vmm --exact ept_adopt::sparse::tests::bundle_compact_tables_stay_inside_each_slot
/test-vmm --exact vstate::memory::tests::e2_swe_memslots_dram_memfd_is_lazy
echo 'TCG metadata and DRAM PASS'
poweroff -f
GUEST
chmod +x "$area/init"
(cd "$area" && find . -print0 | cpio --quiet --null -o -H newc --owner=0:0) > "$d/meta-tcg.cpio"
exec 9</home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock
flock -s 9
kernel=/Serverless/agent-sandbox-cxl/wt48/48/base42e/build-turnend/arch/x86/boot/bzImage
timeout -k 5 240 qemu-system-x86_64 -nodefaults -machine q35,accel=tcg -cpu max -m 512 -smp 2 \
    -display none -serial stdio -monitor none -no-reboot -kernel "$kernel" -initrd "$d/meta-tcg.cpio" \
    -append 'console=ttyS0 rdinit=/init panic=1 loglevel=3 nokaslr' </dev/null > "$d/meta-tcg.log" 2>&1
test "$(grep -c '1 passed; 0 failed' "$d/meta-tcg.log")" = 2
grep 'TCG metadata and DRAM PASS' "$d/meta-tcg.log"
