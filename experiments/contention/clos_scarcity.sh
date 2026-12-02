#!/bin/bash
# CLOS-scarcity runs (docs/memory-interference-plan.md 7절). A population of emulated sandboxes (clos_emu) floats over
# NUMA 0 except CPU 4; a victim (gcc compile / python dict sort proxies) runs on CPU 4, whose SMT sibling 68 the
# population may use. Per policy, the victim's resctrl group, instructions and cycles (perf) and the population's work
# totals are recorded. Governor is set to performance on NUMA 0 for the run and restored after. NUMA 0 only.
# Usage: clos_scarcity.sh OUT_DIR [SCENARIO...]   (scenarios: within between; default both)
# THR_SWEEP="L3MASK:MB ..." runs only solo, none and dyn0 with each throttle setting (policy dyn0_<mask>_<mb>).
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$1; shift
SCENARIOS=${*:-within between}
P=/usr/lib/linux-tools-6.8.0-146/perf
EMU=$HERE/.local/bin/clos_emu
R=/sys/fs/resctrl
E=instructions,cycles,LLC-load-misses,cycle_activity.stalls_l3_miss
POP_CPUS=2-3,5-31,64-95
WARM=${WARM:-40} VICTIM_S=${VICTIM_S:-45} SEEDS=${SEEDS:-1 2} P_HEAVY=${P_HEAVY:-0.1} THR_SWEEP=${THR_SWEEP:-}
PY='import random; d = {random.random(): i for i in range(1_500_000)}; s = sorted(d.items())'
mkdir -p "$OUT"
NUMA0=$(seq 0 31; seq 64 95)
OLD_GOV=$(cat /sys/devices/system/cpu/cpu4/cpufreq/scaling_governor)

cleanup() {
  sudo -n pkill -TERM -f "$EMU" 2>/dev/null
  for g in $R/ctemu* $R/ctthr $R/ctprot; do [ -d "$g" ] && sudo -n rmdir "$g"; done
  for c in $NUMA0; do echo "$OLD_GOV" | sudo -n tee /sys/devices/system/cpu/cpu$c/cpufreq/scaling_governor >/dev/null; done
}
trap cleanup EXIT
for c in $NUMA0; do echo performance | sudo -n tee /sys/devices/system/cpu/cpu$c/cpufreq/scaling_governor >/dev/null; done

mkgroup() {  # name, L3 mask on socket 0, MB percent
  sudo -n mkdir -p $R/$1
  echo "L3:0=$2" | sudo -n tee $R/$1/schemata >/dev/null
  echo "MB:0=$3" | sudo -n tee $R/$1/schemata >/dev/null
}

static_groups() {  # k: split the 15 ways into k contiguous chunks
  local k=$1 lo=0
  for ((i = 0; i < k; i++)); do
    local w=$(( (15 - lo) / (k - i) ))
    mkgroup ctemu$i "$(printf %x $(( ((1 << w) - 1) << lo )))" 100
    lo=$((lo + w))
  done
}

victim() {  # policy, scenario, seed, victim group ("" = root)
  local end=$(( $(date +%s) + VICTIM_S )) i=0
  local join=""
  [ -n "$4" ] && join="echo \$\$ > $R/$4/tasks;"
  while [ "$(date +%s)" -lt "$end" ]; do
    for v in gcc py; do
      if [ $v = gcc ]; then cmd="gcc -O2 -mavx512f -pthread $HERE/be_load.c -o /dev/null"; else cmd="python3 -I -c '$PY'"; fi
      out=$(sudo -n sh -c "$join exec taskset -c 4 numactl --membind=0 $P stat -x, -e $E -- $cmd" 2>&1 >/dev/null)
      echo "$1,$2,$3,$v,$i,$(echo "$out" | awk -F, '{printf "%s;", $1}')"
    done
    i=$((i + 1))
  done
}

run() {  # policy, scenario, seed, victim group, emulator args...
  local policy=$1 scenario=$2 seed=$3 vgroup=$4; shift 4
  if [ "$policy" != solo ]; then
    sudo -n numactl --membind=0 "$EMU" --cpus $POP_CPUS --scenario "$scenario" --p-heavy "$P_HEAVY" --seed "$seed" \
      --duration-s $((WARM + VICTIM_S + 5)) "$@" > "$OUT/emu-$policy-$scenario-$seed.json" &
    sleep $WARM
  fi
  victim "$policy" "$scenario" "$seed" "$vgroup" >> "$OUT/victim.csv"
  wait
  for g in $R/ctemu* $R/ctthr $R/ctprot; do [ -d "$g" ] && sudo -n rmdir "$g"; done
  echo "$(date +%T) $policy $scenario $seed done" >&2
}

for seed in $SEEDS; do
  for sc in $SCENARIOS; do
    run solo "$sc" "$seed" ""
    run none "$sc" "$seed" ""
    if [ -n "$THR_SWEEP" ]; then
      for t in $THR_SWEEP; do
        mkgroup ctthr "${t%:*}" "${t#*:}"; mkgroup ctprot 7ffc 100; run "dyn0_${t%:*}_${t#*:}" "$sc" "$seed" ctprot --dynamic ctthr:ctprot:0
      done
      continue
    fi
    for k in 2 4 8; do static_groups $k; run static$k "$sc" "$seed" ctemu0 --groups $k; done
    mkgroup ctthr 3 20; mkgroup ctprot 7ffc 100; run class "$sc" "$seed" ctprot --protect ctprot --class ctthr
    for lag in 0 100 1000; do
      mkgroup ctthr 3 20; mkgroup ctprot 7ffc 100; run dyn$lag "$sc" "$seed" ctprot --dynamic ctthr:ctprot:$lag
    done
  done
done
