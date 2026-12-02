#!/usr/bin/env bash
# CXL pool capacity: 192 real-image VMs (coding 96, RL 88, TB2 8), guest node 0 cap = 2x fixed-ratio cap (coding 3 GiB, RL 1.75 GiB, TB 1.25 GiB), rest on CXL, HMAT on, kernel tiering, per-trace vCPU 8 or 2 [assumption], snapshot start, 900 s steady.
D=/Serverless/agent-sandbox-cxl/wt48/wide8; L=$D/physical
T="$D/templates/$(cat $D/bundle/template-release)"
batch=$(date -u +%Y%m%dT%H%M%SZ)
common=(two-host --vms 192 --sessions steady --duration 900 --start restore --templates "$T" --receiver lazy
        --boot-jobs 1 --warm-pool 0 --method 1 --memory e2 --engine dsa --pool-overcommit
        --policy static --guest-memlog 5 --guest-hmat on --host-cores 32 --allow-diverged --keep-going
        --idle-seconds 0 --command-timeout 240)
label=wide190-pool
echo "== START $label $(date -u +%T)" >> $L/queue.log
(cd /home/ijkim/agent-sandbox-cxl-wt/64 && sudo -n env E2_DROP_CACHES=1 FC_E2_FULL_INVALIDATE=0 FC_E2_SYNC_RETIRE=0 \
    E2_BUILD_ROOT=$D E2_HOST_NODE=0 E2_CPUS=0-31 E2_LANE_BASE=0x3880000000 E2_SCRUB_ENGINE=dsa \
    E2_BUNDLE=$D/bundle E2_PEER_BUNDLE=/Serverless/agent-sandbox-cxl/metalwide8/bundle E2_RUNS_ROOT=$L/$batch/$label \
    bash .codex-runs/48/root-run.sh "${common[@]}" --trace $D/wide190-pool.json --tiering kernel > $L/$label.log 2>&1)
rc=$?
echo "== END $label rc=$rc $(date -u +%T) $(grep -m1 -o 'results /[^ ]*' $L/$label.log)" >> $L/queue.log
exit $rc
