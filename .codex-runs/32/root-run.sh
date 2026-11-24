#!/usr/bin/env bash
# Claude/operator root shell only; Codex did not execute this script.
# Run after the existing 31d experiments release their lanes. Reuses identical 31d modules.
set -euo pipefail
cd /home/ijkim/agent-sandbox-cxl-wt/32
V=$PWD/implementation/virtual_machine
M=$V/.local/metal/20261124-bg2
R=/home/ijkim/agent-sandbox-cxl-metal/bg2-20261124
N=(nice -n 19 numactl --cpunodebind=0 --membind=0)
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n' --remote-root "$R")
# Checks only. There is no module unload/load in this revision.
(cd "$M" && "${N[@]}" sha256sum --check deployment-SHA256SUMS)
runuser -u ijkim -- ssh bud04 "cd '$R' && nice -n 19 numactl --physcpubind=24-31 --membind=0 sha256sum --check deployment-SHA256SUMS"
ulimit -l unlimited
# Each suite collects fresh root-check evidence on both hosts and verifies module build IDs.
# 4 x 50 hops, 32 batch pauses/hop at n1024. Stop at first failure with diagnostics intact.
for repeat in 1 2 3 4; do
  out="$M/repro-complete-$repeat"
  if "${N[@]}" python3 "$V/metal.py" suite --lanes 0 "${H[@]}" \
       --bundle "$M/bundle" --only '^numa-bg-correct-complete$' --guest-debug \
       --bg-promote-batch 16 --output "$out" > "$out.log" 2>&1; then
    python3 .codex-runs/32/analyze.py "$out" > "$out-diagnostics.json"
  else
    python3 .codex-runs/32/analyze.py "$out" > "$out-diagnostics.json"
    printf 'Preserved failed run: %s\n' "$out"
    exit 1
  fi
done
# Cancellation, including pending bitmap retention and pool conservation.
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 1 2 "${H[@]}" \
  --bundle "$M/bundle" --only '^numa-bg-correct-' --guest-debug \
  --output "$M/verify-correct-01" > "$M/verify-correct-01.log" 2>&1
python3 .codex-runs/32/analyze.py "$M/verify-correct-01" > "$M/verify-correct-01-diagnostics.json"
# Timing uses the same rebuilt kernel, hashes off, debug cmdline off; batches report sub-times.
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 "${H[@]}" \
  --bundle "$M/bundle" --only '^numa-bg-time-n256-' \
  --output "$M/verify-time-n256-01" > "$M/verify-time-n256-01.log" 2>&1
python3 .codex-runs/32/analyze.py "$M/verify-time-n256-01" > "$M/verify-time-n256-01-diagnostics.json"
