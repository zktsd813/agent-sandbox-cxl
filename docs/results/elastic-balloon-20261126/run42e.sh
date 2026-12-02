#!/bin/bash
set -u
E=/home/ijkim/agent-sandbox-cxl-wt/42e
R=$E/.local/tierrun/experiments/tier-ratio
K=$E/.local/42e/out/bzImage
OUT=$E/.local/runs42e
CONFIG=/home/ijkim/agent-sandbox-cxl-wt/31e/experiments/dsa-bench/configure.py
STATE=$OUT/dsa-state.json
mkdir -p $OUT
say() { echo "$(date -u +%H:%M:%S) $*" | tee -a $OUT/run.log; }
sudo -n nice -n 19 taskset -c 0-3 numactl --membind=0 python3 $CONFIG setup --wqs 1 --engines 4 --state-file $STATE >> $OUT/run.log 2>&1 || { say "dsa setup FAILED"; exit 1; }
sudo -n chown "$(id -u)" /dev/dsa/wq0.0
say "dsa ready"
cd $R
run() { local pv=$1 t=$2 c=$3; shift 3; say "start $t $c"; PV_DEMOTE_DIR=$E/experiments/$pv taskset -c 0-3 python3 tier.py run $t --kernel $K --pv-dir $E/experiments/$pv --no-lock "$@" --out $OUT/$t/$c > $OUT/$t-$c.out 2>&1; say "end $t $c rc=$? $(tail -1 $OUT/$t-$c.out | cut -c1-160)"; }
for spec in "sharkdp__bat-562 2048 536" "gohugoio__hugo-12579 4608 1536" "apache__druid-15402 5632 1288"; do
  set -- $spec; t=$1; vm=$2; n0=$3
  run pv-demote $t DRAM --vm-mib $vm --node0-mib $vm --pv-42
  run pv-demote $t C --vm-mib $vm --node0-mib $n0 --pv-condition C --pv-42
  run pv-demote $t E1 --vm-mib $vm --node0-mib $n0 --node1-full --pv-condition E1 --pv-42 --headroom-mib 32
  run pv-demote $t E2 --vm-mib $vm --node0-mib $n0 --node1-full --pv-condition E2 --pv-42 --headroom-mib 32
  run pv-demote-s1000 $t E1s --vm-mib $vm --node0-mib $n0 --node1-full --pv-condition E1 --pv-42 --headroom-mib 256
  run pv-demote-s1000 $t E2s --vm-mib $vm --node0-mib $n0 --node1-full --pv-condition E2 --pv-42 --headroom-mib 256
done
sudo -n nice -n 19 taskset -c 0-3 numactl --membind=0 python3 $CONFIG reset --state-file $STATE >> $OUT/run.log 2>&1 && say "dsa reset"
say RUN42E_DONE
