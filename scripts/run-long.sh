#!/usr/bin/env bash
# Long finite two-host workload: run-long.sh [--describe] LABEL MANIFEST POLICY DURATION_S
set -uo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
source "$repo/scripts/paths.sh"
describe=0
if [[ ${1:-} == --describe ]]; then describe=1; shift; fi
D=$E2_BUILD_ROOT
L=$D/physical
long_bundle=$E2_INPUTS/metal/long/bundle
bundle=${E2_BUNDLE:-$long_bundle}
label=$1 manifest=$2 policy=$3 duration=$4
T=${E2_TEMPLATES:-"$D/templates/$(cat "$bundle/template-release")"}
batch=$(date -u +%Y%m%dT%H%M%SZ)
common=(two-host --vms 373 --sessions steady --duration "$duration" --start restore --templates "$T" --receiver lazy
        --boot-jobs 1 --warm-pool 0 --method 1 --memory e2 --engine dsa --pool-overcommit
        --policy "$policy" --guest-memlog 5 --guest-hmat on --host-cores 32 --allow-diverged --keep-going
        --idle-seconds 0 --command-timeout 240)
launch=(env E2_DROP_CACHES=1 FC_E2_FULL_INVALIDATE=0 FC_E2_SYNC_RETIRE=0
    E2_BUILD_ROOT="$D" E2_HOST_NODE=0 E2_CPUS=0-31 E2_LANE_BASE=0x3880000000 E2_SCRUB_ENGINE=dsa
    E2_BUNDLE="$bundle" E2_PEER_BUNDLE="${E2_PEER_BUNDLE:-$long_bundle}" E2_PEER_RUNS_ROOT="$E2_PEER_RUNS_ROOT"
    E2_RUNS_ROOT="$L/$batch/$label" bash "$repo/scripts/root-run.sh" "${common[@]}" --trace "$manifest" --tiering kernel)
if ((describe)); then exec "${launch[@]}" --describe; fi
mkdir -p "$L"
echo "== START $label $(date -u +%T)" >> "$L/queue.log"
rc=0
sudo -n "${launch[@]}" > "$L/$label.log" 2>&1 || rc=$?
echo "== END $label rc=$rc $(date -u +%T) $(grep -m1 -o 'results /[^ ]*' "$L/$label.log")" >> "$L/queue.log"
exit "$rc"
