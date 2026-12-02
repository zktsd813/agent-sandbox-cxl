#!/bin/bash
# bud05: guest node 1 on host node 2 (CXL). Same lanes as tier-ratio.
cd /tmp/claude-1001/-home-ijkim-agent-sandbox-cxl/66fb69ff-ccd8-44e1-94d8-c36cc08ab09d/scratchpad/dbd
python3 configure.py setup --state-file dsa0-state-bud05.json --wqs 1 --engines 4 > dsa-setup-bud05.json 2>&1 || { echo DSA_SETUP_FAIL; exit 1; }
O="--host-node1 2 --vcpu-cpus 20-27 --vmm-cpus 28-29 --pv-cpu 30 --mib 512 --rounds 2"
run() { taskset -c 18-19 python3 dbd.py $O "$@"; }
for t in cache anon; do for e in dsa off; do for p in batch none folio; do
  run --type $t --engine $e --probes $p --out runs5/c-$t-$e-$p
done; done; done
run --type cache --engine dsa --probes rtt --out runs5/c-cache-dsa-rtt
run --type anon --engine dsa --probes rtt --out runs5/c-anon-dsa-rtt
for t in dirty mapped thp; do for e in dsa off; do
  run --type $t --engine $e --probes batch --out runs5/c-$t-$e-batch
done; done
run --type cache --engine hostcpu --probes batch --out runs5/c-cache-hostcpu-batch
python3 configure.py reset --state-file dsa0-state-bud05.json > dsa-reset-bud05.json 2>&1 && echo DSA_RESET_OK
echo MATRIX_DONE
