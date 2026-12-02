#!/bin/bash
cd /home/ijkim/dbd
python3 configure.py setup --state-file dsa0-state.json --wqs 1 --engines 4 > dsa-setup2.json 2>&1 || { echo DSA_SETUP_FAIL; exit 1; }
for t in cache anon; do taskset -c 19-21 python3 dbd.py --type $t --mib 512 --engine dsa --probes rtt --rounds 2 --out runs/m1-$t-dsa-rtt; done
python3 configure.py reset --state-file dsa0-state.json > dsa-reset2.json 2>&1 && echo DSA_RESET_OK
echo RTT_DONE
