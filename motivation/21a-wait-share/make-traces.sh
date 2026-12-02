#!/usr/bin/env bash
# 공유 실행 1(혼자 재생)의 trace: workload마다 한 서버 DRAM-only manifest 하나.
# PLAN=1이면 규모만 출력한다. 쓰는 곳: 2.1 (a), 2.1 (b), 2.3 (a).
set -euo pipefail
source "$(dirname "$0")/../env.sh"
out=$MOT_STORE/alone
if ! python3 "$MOT_REPO/traces/mix_trace.py" --help | grep -q -- '--only'; then
    mot_missing "traces/mix_trace.py --only KIND (한 종류만 생성; 지금은 RL 묶음이 항상 생긴다)"
    exit 3
fi
for kind in human auto rl terminal; do
    # load는 초안이다. --plan 결과를 보고 session 30개 이상, 평균 바쁜 코어 16개 미만이 되게 고친다.
    python3 "$MOT_REPO/traces/mix_trace.py" "${CAL[@]}" --exec-runs "$EXEC_RUNS" \
        --hosts 1 --capacity-gib 79 --load "${LOAD:-0.35}" --arrive-minutes 20 --only "$kind" \
        --out "$out/$kind" --payload "$out/$kind/payload" ${PLAN:+--plan}
done
