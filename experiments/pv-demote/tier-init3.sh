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
kernel_layout() {
  [ -f "$J/kernel-layout" ] || return 0
  $B awk -v i="$1" -v phase="$2" -v out="$J/out" '
    BEGIN { OFS="\t" }
    function finish_zone() {
      if (zone!="") print i,phase,node,zone,present,managed,present-managed,pcp >> (out "/zones.tsv")
    }
    FILENAME == "/proc/zoneinfo" {
      if ($1=="Node" && $3=="zone") {finish_zone(); node=$2+0; zone=$4; pcp=0}
      if ($1=="present") present=$2
      if ($1=="managed") managed=$2
      if ($1=="count:") pcp+=$2
      next
    }
    $1=="Node" {seen[$2]=1; mem[$2,$3]=$4}
    END {
      finish_zone()
      for (n in seen) {
        print i,phase,n,mem[n,"MemTotal:"],mem[n,"MemFree:"],mem[n,"Slab:"],mem[n,"PageTables:"],
              mem[n,"KernelStack:"],mem[n,"AnonPages:"],mem[n,"FilePages:"] >> (out "/kernel-memory.tsv")
        if (n==0 && phase=="post-demote")
          print i,mem[n,"MemFree:"],mem[n,"MemTotal:"]-mem[n,"MemFree:"] >> (out "/post-demote.tsv")
      }
    }' /proc/zoneinfo /sys/devices/system/node/node*/meminfo || pv_fail
}
if [ -f "$J/kernel-layout" ]; then
  export TRX_KERNEL_LAYOUT=1
  $B printf 'idx\tphase\tnode\tzone\tpresent\tmanaged\treserved\tpcp_free\n' > "$J/out/zones.tsv"
  $B printf 'idx\tphase\tnode\ttotal_kib\tfree_kib\tslab_kib\tpt_kib\tstack_kib\tanon_kib\tfile_kib\n' > "$J/out/kernel-memory.tsv"
  $B cat /proc/zoneinfo > "$J/out/zoneinfo-boot.txt" || pv_fail
  $B cat /sys/devices/system/node/node*/meminfo > "$J/out/nodes-boot.txt" || pv_fail
  $B cat /proc/iomem > "$J/out/iomem-boot.txt" || pv_fail
  $B cat /sys/firmware/acpi/tables/SRAT > "$J/out/SRAT.bin" || pv_fail
  kernel_layout -1 boot
fi
PV=/sys/kernel/mm/pv_copy
BAL=/sys/kernel/mm/pv_balloon
BAL_GLOBALS=18
[ ! -f "$BAL/pressure_hold_ms" ] || BAL_GLOBALS=21
SAMPLE_MS=500
if [ -f $J/pv-42 ]; then
  SAMPLE_MS=100
  if [ -f $J/pv-copy ]; then
    for knob in bulk_pages max_entries inflight; do
      # 32 MiB per batch and request: the 11-27 sweep reached the full bulk benefit at 32 MiB.
      case "$knob" in inflight) value=1 ;; *) value=8192 ;; esac
      echo "$value" > "$PV/$knob" || pv_fail
      read actual < "$PV/$knob" && [ "$actual" = "$value" ] || pv_fail
      echo "$knob $actual" >> $J/out/bulk-knobs.txt
    done
  fi
fi
if [ -f $J/pv-copy ]; then
  read PV_ENABLED PV_REASONS < $J/pv-copy
  echo "$PV_REASONS" > /sys/kernel/mm/pv_copy/reasons || pv_fail
  echo "$PV_ENABLED" > /sys/kernel/mm/pv_copy/enabled || pv_fail
  $B cat /sys/kernel/mm/pv_copy/stats > $J/out/pv-copy-stats-start.txt
  $B cat /sys/kernel/mm/pv_copy/reasons > $J/out/pv-copy-reasons.txt
fi
# Configure both modes and the floor before starting the guest balloon worker.
: "${PV_BALLOON:=0}" "${PV_BALLOON_NODE0_FLOOR:=-1}" "${PV_BALLOON_MODE0:=guest}"
: "${PV_BALLOON_MODE1:=host}" "${PV_BALLOON_SET:=auto}"
if [ -f $J/pv-balloon ]; then
  read PV_BALLOON PV_BALLOON_NODE0_FLOOR PV_BALLOON_MODE0 PV_BALLOON_MODE1 PV_BALLOON_SET < $J/pv-balloon || pv_fail
fi
if [ "$PV_BALLOON" = 1 ]; then
  echo "$PV_BALLOON_MODE0" > "$BAL/mode_node0" || pv_fail
  echo "$PV_BALLOON_MODE1" > "$BAL/mode_node1" || pv_fail
  echo 0 > "$BAL/target_node0" || pv_fail
  echo "$PV_BALLOON_NODE0_FLOOR" > "$BAL/node0_after_demote_floor" || pv_fail
  if [ -f $J/pressure-hold-ms ]; then
    $B cat $J/pressure-hold-ms > "$BAL/pressure_hold_ms" || pv_fail
  fi
  echo 1 > "$BAL/enabled" || pv_fail
fi
if [ -f $J/pv-42 ] && [ -r "$BAL/enabled" ]; then
  for knob in enabled mode_node0 mode_node1 node0_after_demote_floor sync_ms pressure_hold_ms; do
    [ -f "$BAL/$knob" ] || continue
    read actual < "$BAL/$knob" || pv_fail
    echo "$knob $actual" >> $J/out/balloon-knobs.txt
  done
fi

balloon_zero() {
  if [ "$PV_BALLOON_SET" != sysfs ]; then
    if $J/trx balloon-set 0 0 $J/out/balloon-set.tsv; then
      echo "$i trx3" >> $J/out/balloon-set-method.txt
      return
    else
      rc=$?
      # Old trx3 returns usage status 2 for an unknown subcommand.
      [ "$PV_BALLOON_SET" = auto ] && [ "$rc" = 2 ] || pv_fail
      PV_BALLOON_SET=sysfs
    fi
  fi
  echo 0 > "$BAL/target_node0" || pv_fail
  # Match trx3's fence. Only acknowledged pages can return to the allocator.
  while :; do
    $B awk -v g="$BAL_GLOBALS" 'NF<g+5 || (NF-g)%5 || $(g+4)!=0 {exit 1}
      $(g+1)>0 && $(g+2)>0 {exit 3} END {if (NR!=1) exit 1}' "$BAL/stats" && break
    [ "$?" = 3 ] || pv_fail
    $B sleep 0.001
  done
  echo "$i sysfs" >> $J/out/balloon-set-method.txt
}

balloon_snap() {
  [ -r "$BAL/stats" ] || { [ "$PV_BALLOON" = 0 ] || pv_fail; return; }
  $B awk -v idx="$1" -v phase="$2" -v header="$3" -v g="$BAL_GLOBALS" '
    NF {
      if (NR != 1 || NF < g+5 || (NF-g)%5) exit 1
      for (i=1; i<=NF; i++) if ($i !~ /^[0-9]+$/) exit 1
      if (header) {
        printf "idx\tphase\tinflate_calls\tinflate_pages\tinflate_ns\tinflate_failures\tdeflate_calls\tdeflate_pages\tdeflate_ns"
        printf "\tdiscard_requests\tdiscard_bytes\tdiscard_status1\tdiscard_status2\tdiscard_transport_errors\tdiscard_host_ns"
        printf "\tsync_requests\tsync_errors\tdemote_pre_deflate_pages\tdemote_post_inflate_pages\tpromotion_nospace"
        if (g==21) printf "\tshrinker_deflate_pages\toom_deflate_pages\twatermark_stops"
        for (n=0; n<(NF-g)/5; n++)
          printf "\tn%d_held\tn%d_returned\tn%d_pending\tn%d_target\tn%d_last_sync_target",n,n,n,n,n
        printf "\n"
      }
      printf "%d\t%s",idx,phase
      for (i=1; i<=NF; i++) printf "\t%s",$i
      printf "\n"
    }
    END {if (NR!=1) exit 1}
  ' "$BAL/stats" >> $J/out/balloon.tsv || pv_fail
}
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
OPT=
HINT=/sys/kernel/mm/pv_promote
if [ -f "$J/guest-opt" ]; then
  read -r OPT < "$J/guest-opt" || pv_fail
  case "$OPT" in
    DRAM|E2|E2-mov|E2-hm1|E2-hm1s) scan=N; batch=0 ;;
    E2-scan) scan=Y; batch=0 ;;
    E2-bp|E2-promote) scan=N; batch=1 ;;
    E2-opt|E2-both) scan=Y; batch=1 ;;
    *) pv_fail ;;
  esac
  scan_knob=/sys/module/page_idle/parameters/demote_lru
  read initial_scan < "$scan_knob" && read initial_batch < "$HINT/enabled" &&
    read initial_account < "$HINT/account" || pv_fail
  echo "$initial_scan $initial_batch $initial_account" > "$J/out/guest-opt-boot.txt"
  echo "$scan" > "$scan_knob" && echo 1 > "$HINT/account" &&
    echo "$batch" > "$HINT/enabled" || pv_fail
  read actual_scan < "$scan_knob" && read actual_batch < "$HINT/enabled" &&
    [ "$actual_scan" = "$scan" ] && [ "$actual_batch" = "$batch" ] || pv_fail
  echo "$OPT $actual_scan $actual_batch" > "$J/out/guest-opt.txt"
  for knob in batch_pages delay_ms retries account; do
    read value < "$HINT/$knob" || pv_fail
    echo "$knob $value" >> "$J/out/guest-opt.txt"
  done
fi
scan_snapshot() {
  [ -n "$OPT" ] || return 0
  read probes < /sys/kernel/mm/page_idle/demote_scan_work || pv_fail
  echo "$1 $probes" >> "$J/out/demote-scan-work.txt"
}
hint_snapshot() {
  # Fold per-CPU vmstat before reading the native success counter.
  $B cat /proc/sys/vm/stat_refresh > /dev/null || pv_fail
  read -r totals < "$HINT/stats" || pv_fail
  promoted=$($B awk '$1=="pgpromote_success" {print $2}' /proc/vmstat)
  [ -n "$promoted" ] || pv_fail
  echo "$1 $totals $promoted" >> "$J/out/hint-stats.txt"
}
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
if [ -f "$J/kernel-layout" ]; then
  read MOVABLE_MIB < "$J/kernel-layout" || pv_fail
  if [ "$MOVABLE_MIB" -gt 0 ]; then
    $B awk -v pages="$((MOVABLE_MIB * 256))" '$3==0 && $5>0 {
      if ($4=="Movable" && $5==pages && $6==pages) ok++; else bad++
    } END {exit !(ok==1 && !bad)}' "$J/out/zones.tsv" || pv_fail
    [ "$($B cat /sys/devices/system/node/node0/cpulist)" = "$($B cat /sys/devices/system/cpu/online)" ] || pv_fail
    $B awk '/^tier / {if ($4=="0") fast=substr($2,12); if ($4=="1") slow=substr($2,12)}
      END {exit !(fast!="" && slow!="" && fast+0<slow+0)}' "$J/out/layout.txt" || pv_fail
  fi
fi
$B cat /proc/meminfo > $J/out/meminfo-start.txt
$B cat /proc/vmstat > $J/out/vmstat-start.txt
read COUNT CAP < $J/meta
HOST_TIER=0
if [ -f $J/host-tier ]; then
  HOST_TIER=1
  export TRX_HOST_TIER=1
fi
if [ -f $J/handoff ]; then
  read SHRINK < $J/handoff || pv_fail
  ALL=0  # The hand-off gate runs this demotion before the selected command.
fi
if [ "$HOST_TIER" = 1 ] || [ -f $J/handoff ]; then
  exec 3</dev/ttyS0
  $B stty -echo <&3 || pv_fail
fi
$J/trx hz > $J/out/clock-ticks.txt
if [ -f $J/fleet ]; then
  exec 3</dev/ttyS0
  $B stty -echo <&3 || pv_fail
  echo SWE_FLEET_READY
  IFS= read -r go <&3 && [ "$go" = go ] || pv_fail
fi
$J/trx boundary -1 ready $J/out/boundaries.tsv
[ -z "$OPT" ] || hint_snapshot ready
if [ -f $J/pv-42 ]; then
  echo 'SWE_MEM_BOUNDARY -1 ready'
  if [ "$HOST_TIER" = 1 ]; then
    IFS= read -r ranges <&3 || pv_fail
    echo "$ranges" > $J/hosttier-map
  fi
  balloon_snap -1 ready 1
fi
kernel_layout -1 ready
$J/trx sample "$SAMPLE_MS" $J/out/samples.tsv &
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
  if [ "$HOST_TIER" = 0 ]; then $J/trx wait "$gap" || pv_fail; fi
  if [ -f $J/pv-42 ]; then
    balloon_snap "$i" pre-command 0
    if [ "$PV_BALLOON" = 1 ] && [ "$PV_BALLOON_NODE0_FLOOR" -ge 0 ]; then
      balloon_zero
    fi
    balloon_snap "$i" start 0
  fi
  if [ -f $J/handoff ] && [ -f "$J/cmd/$n.heavy" ]; then
    [ -z "$OPT" ] || echo "SWE_MEM_BOUNDARY $i pre-handoff"
    $J/trx demote-all "$i" "$ALL_FROM" "$ALL_TO" "$ALL_DROP" $J/out/demote-all.tsv > /dev/null || pv_fail
    [ -z "$OPT" ] || echo "SWE_MEM_BOUNDARY $i handoff-demoted"
    scan_snapshot "$i"
    $J/trx prepare-handoff "$i" "$SHRINK" || pv_fail
    export TRX_HOST_TIER=1
  fi
  TRX_GAP_S="$gap" $J/trx run "$i" "$($B cat $J/cmd/$n.timeout)" "$J/cmd/$n.sh" || pv_fail
  [ ! -f $J/handoff ] || unset TRX_HOST_TIER
  [ ! -f $J/pv-42 ] || balloon_snap "$i" end 0
  if [ "$i" = 0 ] && [ -f $J/fleet-align ]; then
    echo SWE_FLEET_DEMOTE
    IFS= read -r go <&3 && [ "$go" = go ] || pv_fail
  fi
  if [ "$ALL" = 1 ]; then
    $J/trx demote-all "$i" "$ALL_FROM" "$ALL_TO" "$ALL_DROP" $J/out/demote-all.tsv > /dev/null || {
      echo SWE_DEMOTE_FAILED
      $B poweroff -f
      exit 1
    }
    scan_snapshot "$i"
  elif [ "$TURN" = h ]; then
    # only after heavy commands (cmd/NNN.heavy): the turn spans everything since the previous heavy command
    [ -f $J/cmd/$n.heavy ] && $J/trx turn "$i" 1 $J/out/turns.tsv > /dev/null
  elif [ "$TURN" != 0 ]; then $J/trx turn "$i" "$TURN" $J/out/turns.tsv > /dev/null; fi
  if [ "$HOST_TIER" = 1 ]; then
    $J/trx free-map "$i" || pv_fail
    echo "SWE_MEM_BOUNDARY $i post-demote"
    IFS= read -r ack <&3 && [ "$ack" = "go $i post-demote" ] || pv_fail
  fi
  $J/trx boundary "$i" post-demote $J/out/boundaries.tsv
  if [ -f $J/pv-42 ]; then
    [ "$HOST_TIER" = 1 ] || echo "SWE_MEM_BOUNDARY $i post-demote"
    balloon_snap "$i" post-demote 0
  fi
  # Record residual node-0 use after either whole-LRU or legacy turn demotion.
  if [ -f "$J/kernel-layout" ]; then
    kernel_layout "$i" post-demote
  else
    $B awk -v i="$i" '/MemTotal:/ {t=$4} /MemFree:/ {f=$4} END {printf "%d\t%d\t%d\n",i,f,t-f}' \
      /sys/devices/system/node/node0/meminfo >> $J/out/post-demote.tsv
  fi
  if [ "$PROMOTE" = sync ]; then
    $J/trx promote-back "$i" "$PROMOTE_FROM" "$PROMOTE_TO" "$PROMOTE_MAX" $J/out/promote-back.tsv > /dev/null || pv_fail
    $J/trx boundary "$i" post-promote $J/out/boundaries.tsv
  fi
  echo "SWE_STEP_END $i"
  i=$((i + 1))
done
kernel_layout -1 complete
if [ -n "$OPT" ]; then
  # The final demote already fenced this step. Drain any subsequent hint too.
  echo 0 > "$HINT/enabled" || pv_fail
  hint_snapshot complete
fi
$J/trx boundary -1 complete $J/out/boundaries.tsv
if [ -f $J/pv-42 ]; then
  echo 'SWE_MEM_BOUNDARY -1 complete'
  if [ -f $J/handoff ]; then
    IFS= read -r ack <&3 && [ "$ack" = "go -1 complete" ] || pv_fail
  fi
  balloon_snap -1 complete 0
fi
[ "$PROMOTE" != none ] && $B cat /sys/kernel/mm/page_idle/promote_back_records > $J/out/promote-back-records.txt
$B kill $SAMPLER
$J/trx snap $J/out/samples.tsv
$B cat /proc/meminfo > $J/out/meminfo-end.txt
$B cat /proc/vmstat > $J/out/vmstat-end.txt
if [ -f $J/pv-42 ] && [ -r "$PV/stats" ]; then
  # Read in this shell. Creating the ext4 output can itself trigger reclaim/COPY.
  IFS= read -r final_pv_stats < "$PV/stats" || pv_fail
  echo SWE_PV_STATS_END
  echo "$final_pv_stats" > $J/out/pv-copy-stats.txt || pv_fail
elif [ -f "$PV/stats" ]; then
  $B cat "$PV/stats" > $J/out/pv-copy-stats.txt
fi
for n in /sys/devices/system/node/node*; do $B cat $n/meminfo; done > $J/out/nodes-end.txt
$B dmesg > $J/out/dmesg.txt
echo done > $J/out/complete
$B sync
$B mount -o remount,ro $J || true
echo SWE_COMPLETE
$B poweroff -f
while true; do $B sleep 1; done
