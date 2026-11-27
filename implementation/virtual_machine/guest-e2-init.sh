#!/bin/busybox sh
# Serial commands are supplied by the E2 trace runner.
set -eu
export PATH=/bin
/bin/busybox --install -s /bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mount -t tmpfs tmpfs /tmp
if [ -b /dev/vda ]; then
    mkdir -p /base /worktree /tmp/upper /tmp/work
    mount -t ext4 -o ro,noload /dev/vda /base
    mount -t overlay overlay -o lowerdir=/base,upperdir=/tmp/upper,workdir=/tmp/work /worktree
    for fs in dev proc sys tmp; do
        mkdir -p "/worktree/$fs"
        mount -o bind "/$fs" "/worktree/$fs"
    done
fi
exec </dev/ttyS0 >/dev/ttyS0 2>&1
stty -echo
p=/sys/kernel/mm/pv_copy
b=/sys/kernel/mm/pv_balloon
d=/sys/kernel/mm/page_idle/demote_all
echo 8192 > "$p/bulk_pages"
echo 8192 > "$p/max_entries"
echo 1 > "$p/inflight"
echo 0x100 > "$p/reasons"
echo 1 > "$p/enabled"
echo 2 > /proc/sys/kernel/numa_balancing
echo 1 > /sys/kernel/mm/numa/demotion_enabled
echo guest > "$b/mode_node0"
echo host > "$b/mode_node1"
echo 0 > "$b/target_node0"
echo -1 > "$b/node0_after_demote_floor"
echo 1 > "$b/enabled"
test "$(cat /sys/devices/system/node/online)" = 0-1
test -z "$(cat /sys/devices/system/node/node1/cpulist)"
test "$(cat /sys/devices/system/node/node0/cpulist)" = 0-1
echo "E2_READY $(uname -r) $(cat /sys/devices/system/node/node0/cpulist)"
while read -r seq op payload; do
    rc=0
    case "$op" in
        first) printf '%s' "$payload" > /tmp/e2-cmd.b64 ;;
        part) printf '%s' "$payload" >> /tmp/e2-cmd.b64 ;;
        run|runfile)
            if [ "$op" = runfile ]; then
                base64 -d /tmp/e2-cmd.b64 > /tmp/command
            else
                printf '%s' "$payload" | base64 -d > /tmp/command
            fi
            if [ -d /worktree ]; then
                PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin chroot /worktree /bin/sh /tmp/command || rc=$?
            else
                sh /tmp/command || rc=$?
            fi
            echo '0 1 0' > "$d"
            cat "$d"
            ;;
        proof) echo "E2_PROOF $(cat /tmp/e2-id) $(sha256sum /tmp/e2-data | cut -d' ' -f1)" ;;
        demote) echo '0 1 0' > "$d"; cat "$d" ;;
        bitmap)
            echo "$payload" > /sys/kernel/mm/pv_handoff/prepare
            echo "E2_BITMAP $(cat /sys/kernel/mm/pv_handoff/prepare)"
            ;;
        zones)
            awk '/^Node / {n=$2+0; z=$4} $1=="managed" {
                if (n==0 && z=="Movable") movable+=$2
                if (n==0 && z!="Movable") fixed+=$2
                if (n==1) cxl+=$2
            } END {printf "E2_ZONES movable=%d fixed=%d cxl=%d\n",movable,fixed,cxl}' /proc/zoneinfo
            ;;
        *) exit 1 ;;
    esac
    echo "E2_DONE $seq $rc"
done
