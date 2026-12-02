#!/usr/bin/env bash
# 2.3 (c): 고정 DRAM(trad-576) vs 공유 예산(idle-576), v8h 56대, bud05, 600초.
# 기본은 계획 검사만. RUN=1이면 실측(사용자 승인 뒤). DRAM=1이면 DRAM only 기준도 돈다.
set -euo pipefail
source "$(dirname "$0")/../env.sh"
flag=()
[[ ${RUN:-0} == 1 ]] || flag=(--describe)
export E2_VMS=56 E2_DURATION=600 E2_MANIFESTS=$E2_V8H
bash "$MOT_REPO/scripts/run-tiers.sh" "${flag[@]}" trad-576 idle-576
if [[ ${DRAM:-0} == 1 ]]; then
    bash "$MOT_REPO/scripts/run-budget.sh" "${flag[@]}" dram
fi
