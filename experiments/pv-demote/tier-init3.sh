#!/microvm/busybox sh
# Tier-ratio replay agent (tier.py). Like experiments/contention/guest-init.sh, plus: NUMA balancing mode and demotion
# from the job file `numa` ("MODE DEMOTION"), memory-tier and NUMA layout dumps, a 500 ms node/vmstat sampler, and
# commands run through /job/trx (wall and CPU time, node meminfo and vmstat deltas per command).
# tier-init3.sh (trx3):
# Optional /job/demote-all = "FROM TO DROP_CLEAN" takes precedence over turnend.
# Optional /job/pv-copy = "ENABLED REASONS" configures the copy client.
# tier-init2.sh (trx2): optional job file `turnend` = K turns: after every command, during the next LLM wait,
# `trx turn` demotes node-0 pages untouched for K turns to node 1 and marks the rest; the wait is shortened by
# the time that took (out/turns.tsv).
set -u
B=/microvm/busybox
J=/job
$B mount -t proc proc /proc
$B mount -t sysfs sysfs /sys
$B mkdir -p /dev/pts /dev/shm /run /tmp
$B mount -t devpts devpts /dev/pts
$B mount -t tmpfs -o mode=1777,size=64m tmpfs /dev/shm
$B chmod 1777 /tmp
$B ip link set lo up
$B hostname swe-microvm
$B printf '127.0.0.1 localhost swe-microvm\n::1 localhost ip6-localhost ip6-loopback\n' > /etc/hosts
$B mkdir -p $J/out
if [ -f $J/net ]; then
  read ADDR GW DNS < $J/net
  $B ip link set eth0 up && $B ip addr add "$ADDR" dev eth0 && $B ip route add default via "$GW" \
    || { echo SWE_NET_FAILED; $B poweroff -f; }
  $B rm -f /etc/resolv.conf
  for d in $(echo "$DNS" | $B tr ',' ' '); do echo "nameserver $d"; done > /etc/resolv.conf
fi
pv_fail() { echo SWE_PV_FAILED; $B poweroff -f; exit 1; }
if [ -f $J/pv-copy ]; then
  read PV_ENABLED PV_REASONS < $J/pv-copy
  echo "$PV_REASONS" > /sys/kernel/mm/pv_copy/reasons || pv_fail
  echo "$PV_ENABLED" > /sys/kernel/mm/pv_copy/enabled || pv_fail
  $B cat /sys/kernel/mm/pv_copy/stats > $J/out/pv-copy-stats-start.txt
  $B cat /sys/kernel/mm/pv_copy/reasons > $J/out/pv-copy-reasons.txt
fi
# 40 conditions keep automatic memory tiering on, and the 39d extension off.
[ -f /sys/kernel/mm/numa/pagecache_promotion ] && { echo 0 > /sys/kernel/mm/numa/pagecache_promotion || pv_fail; }
PROMOTE=none
if [ -f $J/promote-back ]; then
  read PROMOTE PROMOTE_FROM PROMOTE_TO PROMOTE_MAX < $J/promote-back
  case "$PROMOTE" in sync|bg) ;; *) pv_fail ;; esac
  echo 1 > /sys/kernel/mm/page_idle/promote_back_track || pv_fail
  echo 'idx from to max_pages scanned eligible migrated skipped_gone skipped_moved failed nospace kernel_ns pv_requests pv_bytes pv_host_wall_ns pv_host_cpu_ns fallback_pages guest_wall_ns' | $B tr ' ' '\t' > $J/out/promote-back.tsv
fi
ALL=0
if [ -f $J/demote-all ]; then
  read ALL_FROM ALL_TO ALL_DROP < $J/demote-all
  ALL=1
  echo 'idx from to drop_clean scanned isolated migrated failed dropped kernel_ns pv_requests pv_bytes pv_host_wall_ns pv_host_cpu_ns fallback_pages guest_wall_ns' | $B tr ' ' '\t' > $J/out/demote-all.tsv
fi
read MODE DEMOTE < $J/numa
echo "$MODE" > /proc/sys/kernel/numa_balancing
[ -f /sys/kernel/mm/numa/demotion_enabled ] && echo "$DEMOTE" > /sys/kernel/mm/numa/demotion_enabled
{
  echo "pagecache_promotion $($B cat /sys/kernel/mm/numa/pagecache_promotion 2>/dev/null)"
  echo "promote_back_track $($B cat /sys/kernel/mm/page_idle/promote_back_track)"
  echo "numa_balancing $($B cat /proc/sys/kernel/numa_balancing)"
  echo "demotion_enabled $($B cat /sys/kernel/mm/numa/demotion_enabled 2>/dev/null)"
  for f in /proc/sys/kernel/numa_balancing_promote_rate_limit_MBps /sys/kernel/debug/sched/numa_balancing/scan_delay_ms; do
    [ -f "$f" ] && echo "$f $($B cat $f)"
  done
  for t in /sys/devices/virtual/memory_tiering/memory_tier*; do
    [ -d "$t" ] && echo "tier $($B basename $t) nodes $($B cat $t/nodelist)"
  done
  for n in /sys/devices/system/node/node*; do
    echo "$($B basename $n) cpus [$($B cat $n/cpulist)] $($B grep MemTotal $n/meminfo)"
  done
  echo "thp $($B cat /sys/kernel/mm/transparent_hugepage/enabled)"
  echo "uname $($B uname -r)"
} > $J/out/layout.txt 2>&1
$B cat /proc/meminfo > $J/out/meminfo-start.txt
$B cat /proc/vmstat > $J/out/vmstat-start.txt
read COUNT CAP < $J/meta
$J/trx hz > $J/out/clock-ticks.txt
$J/trx boundary -1 ready $J/out/boundaries.tsv
$J/trx sample 500 $J/out/samples.tsv &
SAMPLER=$!
cd "$($B cat $J/cwd)" || { echo SWE_CWD_FAILED; $B poweroff -f; }
echo "SWE_READY $($B cut -d' ' -f1 /proc/uptime)"
TURN=0
[ -f $J/turnend ] && TURN=$($B cat $J/turnend)
[ "$ALL" = 0 ] && [ "$TURN" != 0 ] && $J/trx turn -1 0 $J/out/turns.tsv > /dev/null
i=0
while [ "$i" -lt "$COUNT" ]; do
  n=$($B printf '%03d' "$i")
  gap=$($B cat $J/cmd/$n.gap)
  $J/trx wait "$gap" || pv_fail
  TRX_GAP_S="$gap" $J/trx run "$i" "$($B cat $J/cmd/$n.timeout)" "$J/cmd/$n.sh" || pv_fail
  if [ "$ALL" = 1 ]; then
    $J/trx demote-all "$i" "$ALL_FROM" "$ALL_TO" "$ALL_DROP" $J/out/demote-all.tsv > /dev/null || {
      echo SWE_DEMOTE_FAILED
      $B poweroff -f
      exit 1
    }
  elif [ "$TURN" = h ]; then
    # only after heavy commands (cmd/NNN.heavy): the turn spans everything since the previous heavy command
    [ -f $J/cmd/$n.heavy ] && $J/trx turn "$i" 1 $J/out/turns.tsv > /dev/null
  elif [ "$TURN" != 0 ]; then $J/trx turn "$i" "$TURN" $J/out/turns.tsv > /dev/null; fi
  $J/trx boundary "$i" post-demote $J/out/boundaries.tsv
  # Record residual node-0 use after either whole-LRU or legacy turn demotion.
  $B awk -v i="$i" '/MemTotal:/ {t=$4} /MemFree:/ {f=$4} END {printf "%d\t%d\t%d\n",i,f,t-f}' \
    /sys/devices/system/node/node0/meminfo >> $J/out/post-demote.tsv
  if [ "$PROMOTE" = sync ]; then
    $J/trx promote-back "$i" "$PROMOTE_FROM" "$PROMOTE_TO" "$PROMOTE_MAX" $J/out/promote-back.tsv > /dev/null || pv_fail
    $J/trx boundary "$i" post-promote $J/out/boundaries.tsv
  fi
  echo "SWE_STEP_END $i"
  i=$((i + 1))
done
$J/trx boundary -1 complete $J/out/boundaries.tsv
[ "$PROMOTE" != none ] && $B cat /sys/kernel/mm/page_idle/promote_back_records > $J/out/promote-back-records.txt
$B kill $SAMPLER
$J/trx snap $J/out/samples.tsv
$B cat /proc/meminfo > $J/out/meminfo-end.txt
$B cat /proc/vmstat > $J/out/vmstat-end.txt
[ -f /sys/kernel/mm/pv_copy/stats ] && $B cat /sys/kernel/mm/pv_copy/stats > $J/out/pv-copy-stats.txt
for n in /sys/devices/system/node/node*; do $B cat $n/meminfo; done > $J/out/nodes-end.txt
$B dmesg > $J/out/dmesg.txt
echo done > $J/out/complete
$B sync
$B mount -o remount,ro $J || true
echo SWE_COMPLETE
$B poweroff -f
while true; do $B sleep 1; done
