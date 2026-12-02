#!/usr/bin/env bash
# One-host budget and capacity arms. --describe stops before root, locks or devices.
set -euo pipefail
S=/Serverless/agent-sandbox-cxl/wt48/step
D=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/clean-build}
repo=${E2_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
bundle=${E2_BUNDLE:-$D/bundle}
M=${E2_MANIFESTS:-$S/v8h}
T=${E2_TEMPLATES:-"$D/templates/$(cat "$bundle/template-release")"}
batch=$(date -u +%Y%m%dT%H%M%SZ)
L=$D/physical/$batch
describe=0
if [[ ${1:-} == --describe ]]; then describe=1; shift; fi
common=(two-host --one-host --sessions steady --duration "${E2_DURATION:-600}" --start restore --templates "$T"
        --receiver lazy --warm-pool 0 --method 1 --memory e2 --engine dsa --pool-overcommit
        --policy static --guest-memlog 2 --guest-hmat on --guest-balloon on --host-cores 32
        --allow-diverged --keep-going --idle-seconds 0 --command-timeout 240 ${E2_EXTRA:-})

run() {
    local label=$1 manifest=$2 boundary=$3 cap=$4 rc=0
    shift 4
    local -a launch=(env PVCP_BUDGET_ACCOUNT="${PVCP_BUDGET_ACCOUNT:-backed}" E2_DROP_CACHES=1 ${PVCP_NICE:+PVCP_NICE=$PVCP_NICE} ${PVCP_DISCARD_NICE:+PVCP_DISCARD_NICE=$PVCP_DISCARD_NICE}
        FC_E2_FULL_INVALIDATE=0 FC_E2_SYNC_RETIRE=0 E2_BUILD_ROOT="$D" E2_HOST_NODE=0 E2_CPUS=0-31
        E2_LANE_BASE=0x3880000000 E2_SCRUB_ENGINE=dsa E2_BUNDLE="$bundle" E2_RUNS_ROOT="$L/$label"
        bash scripts/root-run.sh "${common[@]}" --trace "$M/$manifest" --boundary "$boundary"
        --dram-budget-mib "$cap" "$@")
    if ((describe)); then
        (cd "$repo" && "${launch[@]}" --describe)
        return
    fi
    mkdir -p "$L"
    printf '== START %s %s\n' "$label" "$(date -u +%T)"
    (cd "$repo" && sudo -n "${launch[@]}" > "$L/$label.log" 2>&1) || rc=$?
    grep -m1 -o 'results /[^ ]*' "$L/$label.log" || true
    printf '== END %s rc=%s %s\n' "$label" "$rc" "$(date -u +%T)"
    return "$rc"
}

(( $# )) || { echo 'Supply stepauto, idleauto, idle-u2048, idle70 or idle84' >&2; exit 2; }
for c in "$@"; do
    case "$c" in
        stepauto|idleauto|idle-u2048|idle70|idle84) ;;
        *) echo "Unknown condition $c" >&2; exit 2 ;;
    esac
done
cap=${E2_DRAM_BUDGET_MIB:-auto}
status=0
for c in "$@"; do
    case "$c" in
        stepauto|idleauto) run "$c" realmix-wss100.json "${c%auto}-budget" "$cap" || status=$? ;;
        idle-u2048) run "$c" realmix-u2048.json idle-budget "${E2_UNIFORM_BUDGET_MIB:-32256}" || status=$? ;;
        idle70|idle84) run "$c" "realmix-${c#idle}${E2_P4_SUFFIX:-}.json" "${E2_P4_BOUNDARY:-idle-budget}" "$cap" --admission capacity || status=$? ;;
    esac
done
exit "$status"
