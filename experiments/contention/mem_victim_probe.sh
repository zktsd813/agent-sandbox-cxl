#!/bin/bash
# Memory-interference probe (docs/memory-interference-plan.md 1절): two victim proxies on CPU 4 (SMT sibling 68),
# solo and under be_load on the sibling or on the other NUMA 0 cores, optionally with the BE in a restricted resctrl
# group (L3 4 ways, MBA 30%). Prints CSV: condition,victim,rep,wall_s,instructions;cycles;LLC-load-misses;l2_rqsts.miss;
# cycle_activity.stalls_l3_miss. Compare cycles (IPC), not wall time: under schedutil the frequency moves with load.
# NUMA 0 only. Usage: mem_victim_probe.sh > out.csv
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
P=/usr/lib/linux-tools-6.8.0-146/perf
BE=$HERE/.local/bin/be_load
E=instructions,cycles,LLC-load-misses,l2_rqsts.miss,cycle_activity.stalls_l3_miss
OTHER=8-31,72-95
GROUP=/sys/fs/resctrl/ctvbe
PY='import random; d = {random.random(): i for i in range(1_500_000)}; s = sorted(d.items())'

run() {  # condition, be_load args or "none", put BE in $GROUP (0/1)
  local name=$1 be=$2 rdt=$3 pid=""
  if [ "$be" != none ]; then numactl --membind=0 "$BE" $be >/dev/null 2>&1 & pid=$!; sleep 2; fi
  if [ "$rdt" = 1 ] && [ -n "$pid" ]; then
    for t in /proc/$pid/task/*; do echo "${t##*/}" | sudo -n tee $GROUP/tasks >/dev/null; done
  fi
  for v in gcc py; do
    for i in 1 2 3 4 5; do
      if [ $v = gcc ]; then cmd=(gcc -O2 -mavx512f -pthread "$HERE/be_load.c" -o /dev/null); else cmd=(python3 -I -c "$PY"); fi
      s=$(date +%s.%N)
      out=$(numactl --membind=0 taskset -c 4 $P stat -x, -e $E -- "${cmd[@]}" 2>&1 >/dev/null)
      e=$(date +%s.%N)
      echo "$name,$v,$i,$(echo "$e - $s" | bc),$(echo "$out" | awk -F, '{printf "%s;", $1}')"
    done
  done
  if [ -n "$pid" ]; then kill $pid; wait $pid 2>/dev/null; fi
}

run solo none 0
run sib_cpu "--cpus 68 --level 1.0 --kind cpu" 0
run sib_mem "--cpus 68 --level 1.0 --kind mem" 0
run sock_mem50 "--cpus $OTHER --level 0.5 --kind mem" 0
run sock_mem100 "--cpus $OTHER --level 1.0 --kind mem" 0
if sudo -n mkdir -p $GROUP 2>/dev/null; then
  echo "L3:0=000f" | sudo -n tee $GROUP/schemata >/dev/null
  echo "MB:0=30" | sudo -n tee $GROUP/schemata >/dev/null
  run sock_mem50_rdt "--cpus $OTHER --level 0.5 --kind mem" 1
  run sock_mem100_rdt "--cpus $OTHER --level 1.0 --kind mem" 1
  sudo -n rmdir $GROUP
fi
