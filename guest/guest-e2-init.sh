#!/bin/busybox sh
# Serial commands are supplied by the E2 trace runner.
set -eu
export PATH=/bin
/bin/busybox --install -s /bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mount -t tmpfs tmpfs /tmp
# Kernel messages on the serial console can split the E2_* lines the host parses.
echo 4 > /proc/sys/kernel/printk  # errors and worse only
# Same process environment as the tier-ratio reference guest: loopback, hostname, pts and shm.
# Without lo, Java test forks (Maven surefire) wait forever on a localhost connection.
mkdir -p /dev/pts /dev/shm
mount -t devpts devpts /dev/pts
mount -t tmpfs -o mode=1777 tmpfs /dev/shm
ip link set lo up
hostname swe-microvm
mount_vm() {
    name=${1:-swe-microvm}
    hostname "$name"
    if grep -qw fc_rootfs=1 /proc/cmdline; then
        for i in $(seq 100); do [ -b /dev/vda ] && break; sleep .1; done
        test -b /dev/vda
        mkdir -p /lower /worktree /tmp/upper /tmp/work
        blockdev --flushbufs /dev/vda
        mount -t ext4 -o ro,noload /dev/vda /lower
        mount -t overlay overlay -o lowerdir=/lower,upperdir=/tmp/upper,workdir=/tmp/work /worktree
        if [ -d /e2-replay ]; then
            mkdir -p /worktree/e2-replay
            mount -o bind /e2-replay /worktree/e2-replay
        fi
        for fs in dev proc sys tmp; do
            mkdir -p "/worktree/$fs"
            mount -o rbind "/$fs" "/worktree/$fs"
        done
        printf '%s\n' "$name" > /worktree/etc/hostname
        printf '127.0.0.1 localhost %s\n::1 localhost ip6-localhost ip6-loopback\n' "$name" > /worktree/etc/hosts
    fi
}
start_memlog() {
    read -r cmdline </proc/cmdline
    for arg in $cmdline; do
        case "$arg" in
            e2_memlog=0) return ;;
            e2_memlog=*)
                /bin/e2-memlog "${arg#*=}" </dev/null >/dev/null 2>&1 &
                return ;;
        esac
    done
}
exec </dev/ttyS0 >/dev/ttyS0 2>&1
stty -echo
if grep -qw fc_legacy=1 /proc/cmdline; then
    mount_vm swe-microvm
    test "$(cat /sys/devices/system/node/online)" = 0
    test ! -e /sys/firmware/acpi/tables/SRAT
    echo "FC_LEGACY $(uname -r) nodes=1 srat=0"
    start_memlog
    while read -r seq op payload; do
        test "$op" = baseline
        echo "E2_DONE $seq 0"
    done
    exit 0
fi
dram=0
if grep -qw fc_dram=1 /proc/cmdline; then
    test "$(cat /sys/devices/system/node/online)" = 0
    test ! -e /sys/firmware/acpi/tables/SRAT
    dram=1

else
    p=/sys/kernel/mm/pv_copy
    b=/sys/kernel/mm/pv_balloon
    d=/sys/kernel/mm/page_idle/demote_all
    idle=/sys/kernel/mm/page_idle/demote_idle
    headroom_mib=32
    n0_target=0
    read -r cmdline </proc/cmdline
    for arg in $cmdline; do
        case "$arg" in e2_n0_headroom_mib=*) headroom_mib=${arg#*=} ;; esac
    done
    case "$headroom_mib" in
        ''|*[!0-9]*) echo 'invalid e2_n0_headroom_mib'; exit 1 ;;
    esac
    headroom_pages=$(awk -v mib="$headroom_mib" 'BEGIN {printf "%.0f\n", mib * 256}')
    echo 8192 > "$p/bulk_pages"
    echo 8192 > "$p/max_entries"
    echo 1 > "$p/inflight"
    echo 0x100 > "$p/reasons"
    echo 1 > "$p/enabled"
    scan=Y
    if grep -qw e2_noscan=1 /proc/cmdline; then scan=N; fi
    echo "$scan" > /sys/module/page_idle/parameters/demote_lru
    batch=0
    if grep -qw e2_batch_promotion=1 /proc/cmdline; then batch=1; fi
    echo "$batch" > /sys/kernel/mm/pv_promote/enabled
    echo "E2_OPTIONS scan=$(cat /sys/module/page_idle/parameters/demote_lru) batch=$(cat /sys/kernel/mm/pv_promote/enabled)"
    echo 2 > /proc/sys/kernel/numa_balancing
    if grep -qw e2_numa_fast=1 /proc/cmdline; then
        # Scan sooner and more often so short-lived processes still get hint faults.
        # Needs CONFIG_SCHED_DEBUG for the debugfs knobs; the 11-30 guest kernel has it off.
        mount -t debugfs none /sys/kernel/debug
        nb=/sys/kernel/debug/sched/numa_balancing
        [ -d "$nb" ] || { echo 'E2_NUMA_FAST unavailable: no sched debugfs (CONFIG_SCHED_DEBUG)'; exit 1; }
        echo 100 > "$nb/scan_delay_ms"
        echo 100 > "$nb/scan_period_min_ms"
        echo 2000 > "$nb/scan_period_max_ms"
        echo 1024 > "$nb/scan_size_mb"
        echo "E2_NUMA_FAST $(cat "$nb/scan_delay_ms") $(cat "$nb/scan_period_min_ms")"
    fi
    echo 1 > /sys/kernel/mm/numa/demotion_enabled
    echo guest > "$b/mode_node1"
    balloon_fields=31
    if grep -qw e2_budget=1 /proc/cmdline; then
        echo host > "$b/mode_node0"
        echo 1 > "$b/budget"
        balloon_fields=36
    else
        echo guest > "$b/mode_node0"
        echo 0 > "$b/target_node0"
    fi
    echo -1 > "$b/node0_after_demote_floor"
    if grep -qw e2_balloon=0 /proc/cmdline; then echo 0 > "$b/enabled"; else echo 1 > "$b/enabled"; fi
    test "$(cat /sys/devices/system/node/online)" = 0-1
    test -z "$(cat /sys/devices/system/node/node1/cpulist)"
    test "$(cat /sys/devices/system/node/node0/cpulist)" = "$(cat /sys/devices/system/cpu/online)"

fi
# Snapshot boundary includes common kernel setup and excludes per-VM mounts.
if grep -qw e2_template=1 /proc/cmdline; then
    if grep -qw fc_rootfs=1 /proc/cmdline; then
        for i in $(seq 100); do [ -b /dev/vda ] && break; sleep .1; done
        test -b /dev/vda
    fi
    echo "E2_TEMPLATE_READY $(uname -r)"
    read -r seq op payload
    test "$op" = mount
    identity=$(printf '%s' "$payload" | base64 -d)
    set -- $identity
    name=$1
    sectors=${2:-0}
    if [ "$sectors" != 0 ]; then
        for i in $(seq 100); do
            [ "$(cat /sys/class/block/vda/size)" = "$sectors" ] && break
            sleep .1
        done
        test "$(cat /sys/class/block/vda/size)" = "$sectors"
    fi
    mount_vm "$name"
    echo "E2_DONE $seq 0"
else
    mount_vm swe-microvm
fi
if [ "$dram" = 1 ]; then
    echo "FC_DRAM $(uname -r) nodes=1 srat=0"
else
    echo "E2_READY $(uname -r) $(cat /sys/devices/system/node/node0/cpulist)"
fi
start_memlog
clock_ns() { /bin/e2-memlog --clock; }
boundary_error() {
    echo "E2_BOUNDARY_ERROR $seq $*"
    exit 1
}
balloon_state() {
    local attempt newline='
'
    # Read the sysfs snapshot in one block. Keep the newline through command substitution.
    for attempt in 1 2 3 4 5; do
        if balloon_row=$(cat "$b/stats" && printf .); then
            balloon_row=${balloon_row%"$newline".}
            case "$balloon_row" in
                *[!0-9\ ]*) ;;
                *)
                    set -- $balloon_row
                    if [ "$#" -eq "$balloon_fields" ]; then
                        # Five fields per node follow the global counters.
                        shift $(($# - 10))
                        held=$1 returned=$2 pending=$3
                        return
                    fi
                    ;;
            esac
        fi
        [ "$attempt" = 5 ] || sleep .005
    done
    boundary_error 'invalid pv_balloon stats'
}
balloon_delta() {
    awk -v before="$1" -v after="$2" 'BEGIN {
        split(before, a); count = split(after, b)
        old = split("inflate_calls inflate_pages inflate_ns inflate_failures deflate_calls deflate_pages deflate_ns discard_requests discard_bytes discard_status1 discard_status2 discard_transport_errors discard_host_ns sync_requests sync_errors demote_pre_deflate_pages demote_post_inflate_pages promotion_nospace shrinker_deflate_pages oom_deflate_pages watermark_stops", keys)
        extra = split("return_calls return_pages return_ns grant_pages shrinker_blocked", budget)
        for (i = 1; i <= old && i <= count - 10; i++)
            printf " balloon_%s=%.0f", keys[i], b[i] - a[i]
        for (i = 1; i <= extra && old + i <= count - 10; i++)
            printf " budget_%s=%.0f", budget[i], b[old + i] - a[old + i]
    }'
}
return_node0() {
    [ "$(cat "$b/enabled")" = 1 ] || boundary_error 'node-0 return needs pv_balloon enabled'
    balloon_state
    previous_returned=$returned
    free=$(awk '$3 == "MemFree:" {print int($4 / 4)}' /sys/devices/system/node/node0/meminfo)
    room=$((free - headroom_pages))
    if [ "$room" -lt 0 ]; then room=0; fi
    n0_target=$((held + room))
    began=$(clock_ns)
    last_progress=$began
    last_returned=$returned
    echo "$n0_target" > "$b/target_node0"
    while :; do
        balloon_state
        now=$(clock_ns)
        if [ "$returned" -ge "$n0_target" ] && [ "$pending" = 0 ]; then break; fi
        if [ "$returned" != "$last_returned" ]; then
            last_progress=$now
            last_returned=$returned
        fi
        if [ "$((now - began))" -ge 2000000000 ] ||
           { [ "$pending" = 0 ] && [ "$((now - last_progress))" -ge 200000000 ]; }; then
            break
        fi
        sleep .02
    done
    [ "$pending" = 0 ] || boundary_error 'node-0 DISCARD did not complete'
    pages_returned=$((returned > previous_returned ? returned - previous_returned : 0))
    return_wait_ns=$((now - began))
}
return_budget_node0() {
    # The net change can include new grants. budget_return_pages counts pages inflated by the return.
    balloon_state
    previous_returned=$returned
    began=$(clock_ns)
    echo 1 > "$b/return_now" || boundary_error 'host budget return failed'
    return_wait_ns=$(($(clock_ns) - began))
    balloon_state
    pages_returned=$((returned > previous_returned ? returned - previous_returned : 0))
}
report_on() {
    [ -w "$b/reporting" ] || boundary_error 'missing pv_balloon reporting'
    [ "$(cat "$b/reporting")" = 1 ] || echo 1 > "$b/reporting"
}
report_row() {
    [ -r "$b/report_stats" ] || return 0
    set -- $(cat "$b/report_stats")
    printf ' report_calls=%s report_pages=%s report_ns=%s report_host_ns=%s report_rejects=%s report_retries=%s report_errors=%s' "$@"
}
deflate_node0() {
    [ "$n0_target" -gt 0 ] || return 0
    began=$(clock_ns)
    balloon_state
    previous_held=$held
    echo 0 > "$b/target_node0"
    n0_target=0
    while :; do
        balloon_state
        now=$(clock_ns)
        if [ "$held" = 0 ]; then break; fi
        [ "$((now - began))" -lt 2000000000 ] || boundary_error 'node-0 balloon did not deflate'
        sleep .005
    done
    echo "E2_DEFLATE $seq deflate_ns=$((now - began)) deflate_pages=$previous_held"
}
demote() {
    action=${1:-all}
    do_return=${2:-0}
    began_boundary=$(clock_ns)
    balloon_state
    before=$balloon_row
    timing=
    case "$action" in
        all|idle|count)
            path=$d args='0 1 0'
            if [ "$action" = idle ]; then path=$idle args='0 1'; fi
            # count: mark and count node-0 pages unused since the last call, migrate nothing
            if [ "$action" = count ]; then path=$idle args='0 1 0'; fi
            [ -w "$path" ] || boundary_error "missing $path"
            echo host > "$b/mode_node1"
            timing=$(/bin/e2-memlog --measure-write "$path" "$args") ||
                boundary_error "write failed for $path"
            echo guest > "$b/mode_node1"
            if [ "$action" = all ]; then
                echo "E2_DEMOTE $seq $(cat "$path")"
            else
                echo "E2_DEMOTE_IDLE $seq $(cat "$path")"
            fi
            ;;
        none) ;;
        *) boundary_error "invalid action $action" ;;
    esac
    pages_returned=0 return_wait_ns=0
    case "$do_return" in
        1) return_node0 ;;
        2) report_on ;;
        3) return_budget_node0 ;;
        0) ;;
        *) boundary_error "invalid return flag $do_return" ;;
    esac
    balloon_state
    delta=$(balloon_delta "$before" "$balloon_row")
    wall_ns=$(($(clock_ns) - began_boundary))
    echo "E2_BOUNDARY $seq guest_wall_ns=$wall_ns pages_returned=$pages_returned return_wait_ns=$return_wait_ns node0_held_pages=$held $timing$delta$(report_row)"
}
while read -r seq op payload; do
    rc=0
    case "$op" in
        ping) ;;
        first) printf '%s' "$payload" > /tmp/e2-cmd.b64 ;;
        part) printf '%s' "$payload" >> /tmp/e2-cmd.b64 ;;
        run|runfile|exec|execfile)
            if [ "$dram" = 0 ]; then
                deflate_node0
                echo host > "$b/mode_node1"
            fi
            if [ "$op" = runfile ] || [ "$op" = execfile ]; then
                base64 -d /tmp/e2-cmd.b64 > /tmp/command
            else
                printf '%s' "$payload" | base64 -d > /tmp/command
            fi
            if [ -d /worktree ]; then
                # Keep workload output off the control tty, including long build logs.
                PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin chroot /worktree /bin/sh /tmp/command </dev/null >/tmp/e2-command.out 2>&1 || rc=$?
            else
                sh /tmp/command </dev/null || rc=$?
            fi
            case "$op" in run|runfile) demote ;; esac
            ;;
        demote)
            if [ -n "$payload" ]; then
                decoded=$(printf '%s' "$payload" | base64 -d)
                set -- $decoded
                [ "$#" = 2 ] || boundary_error 'expected action and return flag'
                demote "$@"
            else
                demote
            fi
            ;;
        bitmap)
            echo 0 > /sys/kernel/mm/pv_handoff/prepare
            echo "E2_BITMAP $(cat /sys/kernel/mm/pv_handoff/prepare)"
            ;;
        *) exit 1 ;;
    esac
    echo "E2_DONE $seq $rc"
done
