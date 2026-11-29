#!/usr/bin/env bash
# Run the built VMM unit tests in an isolated, CPU-only TCG guest.
set -euo pipefail
root=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/55}
area=$(mktemp -d "$root/checks/tcg-initrd.XXXXXXXX")
trap 'rm -rf -- "$area"' EXIT
mkdir -p "$area"/{bin,proc,sys,dev,tmp,etc}
install -m755 /bin/busybox "$area/bin/busybox"
install -m644 /etc/passwd "$area/etc/passwd"
mapfile -t binaries < <(find "$root/fcgit/build/cargo_target/x86_64-unknown-linux-musl/release/deps" -maxdepth 1 -name 'vmm-*' -type f -executable)
test "${#binaries[@]}" = 1
install -m755 "${binaries[0]}" "$area/test-vmm"
cat > "$area/init" <<'GUEST'
#!/bin/busybox sh
set -eu
/bin/busybox --install -s /bin
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
exec </dev/ttyS0 >/dev/ttyS0 2>&1
for filter in ept_adopt::sparse::tests worker::tests test_prepare_save_ io_uring::tests::test_drain_ e2::tests e2_swe_memslots ept_adopt::tests noncoherent::tests devices::virtio::vsock::; do
    /test-vmm "$filter" --test-threads=1
done
echo 'ARRIVAL_TCG_PASS'
poweroff -f
GUEST
chmod +x "$area/init"
(cd "$area" && find . -print0 | cpio --quiet --null -o -H newc --owner=0:0) > "$root/checks/arrival-tcg.cpio"
kernel=/Serverless/agent-sandbox-cxl/wt48/48/base42e/build-turnend/arch/x86/boot/bzImage
timeout -k 5 240 qemu-system-x86_64 -nodefaults -machine q35,accel=tcg -cpu max -m 768 -smp 2 \
    -display none -serial stdio -monitor none -no-reboot -kernel "$kernel" \
    -initrd "$root/checks/arrival-tcg.cpio" \
    -append 'console=ttyS0 rdinit=/init panic=1 loglevel=3 nokaslr' \
    </dev/null > "$root/checks/arrival-tcg.log" 2>&1
grep -q 'ARRIVAL_TCG_PASS' "$root/checks/arrival-tcg.log"
