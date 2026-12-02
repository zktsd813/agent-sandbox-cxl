#!/usr/bin/env bash
# Usage: run-tiers.sh [--describe] COND...
# tiers-S uses a shared DRAM budget of S MiB per slot. TIER_DISK_S and
# TIER_RESTORE select the disk timer and restore placement.
# tiers-small-S and tiers-small-unguarded-S use POOL_SMALL_MIB (default 8192)
# with the idle disk timer off by default, to isolate pressure-triggered spills.
set -euo pipefail
S=/Serverless/agent-sandbox-cxl/wt48/step
D=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/clean-build}
repo=${E2_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
bundle=${E2_BUNDLE:-$D/bundle}
L=$D/physical
M=${E2_MANIFESTS:-$S/v8h}
T=${E2_TEMPLATES:-"$D/templates/$(cat "$bundle/template-release")"}
batch=$(date -u +%Y%m%dT%H%M%SZ)
describe=0
if [[ ${1:-} == --describe ]]; then describe=1; shift; fi
common=(two-host --one-host --vms "${E2_VMS:-56}" --sessions steady --duration "${E2_DURATION:-600}" --start restore --templates "$T" --receiver lazy
        --warm-pool 0 --method 1 --memory e2 --engine dsa --pool-overcommit
        --policy static --guest-memlog 2 --guest-hmat on --host-cores 32 --allow-diverged --keep-going
        --idle-seconds 0 --command-timeout 240 ${E2_EXTRA:-})

run() {
    local label=$1 manifest=$2 boundary=$3 boot_jobs rc=0 results
    shift 3
    boot_jobs=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["admission"]["boot_jobs"])' "$manifest")
    local -a launch=(env PVCP_BUDGET_ACCOUNT="${PVCP_BUDGET_ACCOUNT:-backed}" E2_DROP_CACHES=1 ${PVCP_NICE:+PVCP_NICE=$PVCP_NICE} ${PVCP_DISCARD_NICE:+PVCP_DISCARD_NICE=$PVCP_DISCARD_NICE} FC_E2_FULL_INVALIDATE=0 FC_E2_SYNC_RETIRE=0
        E2_BUILD_ROOT="$D" E2_HOST_NODE=0 E2_CPUS=0-31 E2_LANE_BASE=0x3880000000 E2_SCRUB_ENGINE=dsa
        E2_BUNDLE="$bundle" E2_RUNS_ROOT="$L/$batch/$label"
        bash scripts/root-run.sh "${common[@]}" --boot-jobs "$boot_jobs" --trace "$manifest"
        --boundary "$boundary" --guest-balloon on "$@")
    if ((describe)); then
        (cd "$repo" && "${launch[@]}" --describe)
        return
    fi
    printf '== START %s %s\n' "$label" "$(date -u +%T)" >> "$L/queue.log"
    (cd "$repo" && sudo -n "${launch[@]}" > "$L/$label.log" 2>&1) || rc=$?
    results=$(grep -m1 -o 'results /[^ ]*' "$L/$label.log" || true)
    printf '== END %s rc=%s %s %s\n' "$label" "$rc" "$(date -u +%T)" "$results" >> "$L/queue.log"
    return "$rc"
}

one() {
    local -a tier
    case "$1" in
        tiers-small-unguarded-*|tiers-small-*)
            local budget=${1##*-} reserve=${POOL_RESERVE_MIB:-1024}
            if [[ $1 == tiers-small-unguarded-* ]]; then reserve=0; fi
            tier=(--tier-disk-s "${TIER_DISK_S:-inf}" --tier-restore "${TIER_RESTORE:-cxl}" --pool-reserve-mib "$reserve")
            run "$1" "$M/realmix-wss100.json" tiers --dram-budget-per-vm-mib "$budget" \
                --data-mib "${POOL_SMALL_MIB:-8192}" "${tier[@]}"
            ;;
        tiers-*)
            tier=(--tier-disk-s "${TIER_DISK_S:-60}" --tier-restore "${TIER_RESTORE:-cxl}" --pool-reserve-mib "${POOL_RESERVE_MIB:-1024}")
            run "$1" "$M/realmix-wss100.json" tiers --dram-budget-per-vm-mib "${1#tiers-}" "${tier[@]}"
            ;;
        trad-*) run "$1" "$M/realmix-cxl${1#trad-}.json" kernel ;;
        step-*) run "$1" "$M/realmix-wss100.json" step-budget --dram-budget-per-vm-mib "${1#step-}" ;;
        idle-*) run "$1" "$M/realmix-wss100.json" idle-budget --dram-budget-per-vm-mib "${1#idle-}" ;;
    esac
}

(( $# )) || { echo 'Supply tiers-S, tiers-small-S, tiers-small-unguarded-S, trad-S, step-S or idle-S' >&2; exit 2; }
for c in "$@"; do [[ $c =~ ^(tiers(-small(-unguarded)?)?|trad|step|idle)-[0-9]+$ ]] || { echo "Unknown condition $c" >&2; exit 2; }; done
if ((!describe)); then mkdir -p "$L"; fi
status=0
for c in "$@"; do one "$c" || status=$?; done
if ((!describe)); then printf '== DONE %s rc=%s %s\n' "$batch" "$status" "$(date -u +%T)" >> "$L/queue.log"; fi
exit "$status"
