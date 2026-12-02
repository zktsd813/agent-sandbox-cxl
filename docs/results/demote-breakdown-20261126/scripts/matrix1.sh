#!/bin/bash
cd /home/ijkim/dbd
python3 configure.py setup --state-file dsa0-state.json --wqs 1 --engines 4 > dsa-setup.json 2> dsa-setup.err || { echo DSA_SETUP_FAIL; cat dsa-setup.err; exit 1; }
ls -l /dev/dsa
for t in cache anon dirty mapped thp; do for e in off dsa; do for p in batch none folio; do
  taskset -c 19-21 python3 dbd.py --type $t --mib 512 --engine $e --probes $p --rounds 2 --out runs/m1-$t-$e-$p
done; done; done
for t in cache anon; do
  taskset -c 19-21 python3 dbd.py --type $t --mib 512 --engine hostcpu --probes batch --rounds 2 --out runs/m1-$t-hostcpu-batch
done
python3 configure.py reset --state-file dsa0-state.json > dsa-reset.json 2>&1 && echo DSA_RESET_OK
echo MATRIX_DONE
