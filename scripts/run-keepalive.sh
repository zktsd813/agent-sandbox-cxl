#!/usr/bin/env bash
# P1 comparator: snapshot after T s of idle (keep-alive), DRAM-only VMs, same 31.5 GiB cap with longest-idle pressure eviction.
set -u
S=/Serverless/agent-sandbox-cxl/wt48/step
cd "$(dirname "$0")/.."
for T in 10 60; do
    E2_BUILD_ROOT=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/clean-build} E2_REPO=$PWD E2_MANIFESTS=${E2_MANIFESTS:-$S/v8h} E2_VMS=56 E2_DURATION=600 E2_EXTRA="--snapshot-after-s $T" \
        bash scripts/run-budget.sh "$@" snapcache-576; echo "keepalive-$T rc=$? $(date -u +%T)"
done
