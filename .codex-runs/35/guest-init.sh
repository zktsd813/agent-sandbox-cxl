#!/bin/busybox sh
export PATH=/bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
stty -F /dev/ttyS0 raw -echo
exec </dev/ttyS0 >/dev/ttyS0 2>&1
printf 'SERIAL_READY\n'
while read -r seq payload; do
    printf 'REPLY %s %s\n' "$seq" "$payload"
done
printf 'SERIAL_EOF\n'
sleep 10000
