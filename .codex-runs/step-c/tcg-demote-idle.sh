#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 || ( $3 != lru && $3 != pfn ) ]]; then
    echo "usage: $0 BZIMAGE OUTPUT_DIR lru|pfn" >&2
    exit 2
fi
kernel=$(realpath "$1")
mkdir "$2"
out=$(realpath "$2")
scan=$3
here=$(dirname "$(realpath "$0")")

mkdir -p "$out"/initramfs/{dev,mnt,proc,sys} "$out/files"
gcc -O2 -Wall -Wextra -Werror -static "$here/demote-idle-init.c" -o "$out/initramfs/init"
(cd "$out/initramfs" && find . -print | cpio --quiet -o -H newc) > "$out/initramfs.cpio"
truncate -s 1G "$out/files/cached" "$out/files/mapped"
mke2fs -q -F -t ext4 -d "$out/files" "$out/data.ext4" 32M

timeout 300 qemu-system-x86_64 \
    -machine q35,accel=tcg,hmat=on,max-ram-below-4g=3G \
    -cpu max -smp 2 -m 3072M -nodefaults -display none -monitor none \
    -serial stdio -no-reboot -kernel "$kernel" -initrd "$out/initramfs.cpio" \
    -append "console=ttyS0 rdinit=/init nokaslr panic=1 nmi_watchdog=0 swiotlb=noforce numa_balancing=disable transparent_hugepage=never step_scan=$scan" \
    -object memory-backend-ram,id=dram,size=1536M,host-nodes=1,policy=bind \
    -object memory-backend-ram,id=cxl,size=1536M,host-nodes=1,policy=bind \
    -numa node,nodeid=0,memdev=dram,cpus=0-1,initiator=0 \
    -numa node,nodeid=1,memdev=cxl,initiator=0 \
    -numa dist,src=0,dst=1,val=14 \
    -numa hmat-lb,initiator=0,target=0,hierarchy=memory,data-type=access-latency,latency=119 \
    -numa hmat-lb,initiator=0,target=1,hierarchy=memory,data-type=access-latency,latency=661 \
    -numa hmat-lb,initiator=0,target=0,hierarchy=memory,data-type=access-bandwidth,bandwidth=116G \
    -numa hmat-lb,initiator=0,target=1,hierarchy=memory,data-type=access-bandwidth,bandwidth=10G \
    -drive "if=none,id=data,format=raw,readonly=on,file=$out/data.ext4" \
    -device virtio-blk-pci,drive=data > "$out/serial.log" 2>&1
grep -q '^PASS demote_idle and demote_all' "$out/serial.log"
grep -E '^(SCAN|TIER|BOUNDARY|PLACEMENT|MEMINFO|DEMOTE_ALL|PASS) ' "$out/serial.log"
