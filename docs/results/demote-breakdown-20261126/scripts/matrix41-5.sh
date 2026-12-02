#!/bin/bash
# bud05 CXL: 40b default vs 41 bulk, same lanes as tier-ratio. Run under lab+quiet locks.
cd /tmp/claude-1001/-home-ijkim-agent-sandbox-cxl/66fb69ff-ccd8-44e1-94d8-c36cc08ab09d/scratchpad/dbd
python3 configure.py setup --state-file dsa0-state-bud05.json --wqs 1 --engines 4 > dsa-setup-41.json 2>&1 || { echo DSA_SETUP_FAIL; exit 1; }
O="--host-node1 2 --vcpu-cpus 20-27 --vmm-cpus 28-29 --pv-cpu 30 --mib 512 --rounds 2 --kernel k41/bzImage --pvcopyd k41/pvcopyd --cid 5951 --port 9507"
BULK="bulk_pages=65536 max_entries=65536 inflight=1"
run() { taskset -c 18-19 python3 dbd.py $O "$@"; }
for t in cache anon; do
  run --type $t --engine dsa --probes none --out runs41/$t-dsa-default-none
  run --type $t --engine dsa --probes none --knobs "$BULK" --out runs41/$t-dsa-bulk-none
  run --type $t --engine dsa --probes batch --knobs "$BULK" --out runs41/$t-dsa-bulk-batch
  run --type $t --engine dsa --probes batch --out runs41/$t-dsa-default-batch
done
for t in mapped dirty thp; do
  run --type $t --engine dsa --probes none --knobs "$BULK" --out runs41/$t-dsa-bulk-none
done
run --type cache --engine off --probes none --out runs41/cache-off-default-none
python3 configure.py reset --state-file dsa0-state-bud05.json > dsa-reset-41.json 2>&1 && echo DSA_RESET_OK
echo MATRIX_DONE
