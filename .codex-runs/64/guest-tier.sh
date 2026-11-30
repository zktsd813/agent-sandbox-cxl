#!/bin/sh
set -eu
echo 0 > /sys/kernel/mm/pv_copy/enabled
mkdir -p /mnt
mount -t ext4 -o ro,noload /dev/vda /mnt
echo 'LAYOUT'
uname -r
ls /sys/firmware/acpi/tables
for tier in /sys/devices/virtual/memory_tiering/memory_tier*; do
    echo "${tier##*/} $(cat "$tier/nodelist")"
done
for node in /sys/devices/system/node/node[0-9]*; do
    echo "${node##*/} cpus=[$(cat "$node/cpulist")] distance=$(cat "$node/distance")"
done
echo "demotion_enabled=$(cat /sys/kernel/mm/numa/demotion_enabled)"
echo "numa_balancing=$(cat /proc/sys/kernel/numa_balancing)"
dmesg | grep -Ei 'ACPI: (HMAT|SLIT|SRAT)|acpi/hmat:|abstract distance|memory tier' || :
sample() {
    echo "SAMPLE $1"
    cat /proc/sys/vm/stat_refresh >/dev/null
    awk '$1 ~ /^(pgdemote_(kswapd|direct)|pgsteal_(kswapd|direct|file)|pgscan_file|workingset_refault_file|pgpromote_success|numa_hint_faults|numa_pages_migrated|pgmigrate_success)$/' /proc/vmstat
    grep -E ' (MemTotal|MemUsed|FilePages|AnonPages|Active\(file\)|Inactive\(file\)):' /sys/devices/system/node/node*/meminfo
    echo "balloon $(cat /sys/kernel/mm/pv_balloon/stats)"
    if [ "$#" -eq 2 ]; then
        echo "vma $(grep "^$(head -1 /tmp/touch) " "/proc/$2/numa_maps")"
    fi
}
touch_start() {
    rm -f /tmp/touch
    /mnt/touch "$1" "$2" >/tmp/touch &
    job=$!
    until [ -s /tmp/touch ]; do
        kill -0 "$job"
        sleep .05
    done
}
trace=/sys/kernel/tracing
mount -t tracefs tracefs "$trace"
echo 'r:e2_demotion_target next_demotion_node source=$arg1:s32 target=$retval:s32' > "$trace/kprobe_events"
echo 32 > "$trace/buffer_size_kb"
echo 1 > "$trace/events/kprobes/e2_demotion_target/enable"
sample before
dd if=/mnt/cache of=/dev/null bs=1M
sample cache
touch_start 512 0
sample pressure "$job"
dd if=/mnt/cache of=/dev/null bs=1M
sample reread "$job"
kill "$job"
wait "$job" || :
echo 0 > "$trace/events/kprobes/e2_demotion_target/enable"
echo 'OBSERVED_DEMOTION_TARGETS (last trace ring)'
sed -n 's/.*source=\([0-9]*\) target=\(-\{0,1\}[0-9]*\).*/\1 -> \2/p' "$trace/trace" | sort | uniq -c
echo 1 > /proc/sys/vm/drop_caches
touch_start 64 30
sample step_before "$job"
echo host > /sys/kernel/mm/pv_balloon/mode_node1
echo '0 1 0' > /sys/kernel/mm/page_idle/demote_all
echo guest > /sys/kernel/mm/pv_balloon/mode_node1
echo "demote_all $(cat /sys/kernel/mm/page_idle/demote_all)"
sample step_demoted "$job"
kill -USR1 "$job"
until grep -q touched /tmp/touch; do
    kill -0 "$job"
    sleep .2
done
sample step_retouch "$job"
kill -USR1 "$job"
wait "$job"
