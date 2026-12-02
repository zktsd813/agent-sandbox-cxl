#!/usr/bin/env bash
# 2.1 (c): bud05 한 대, DRAM only, 계획한 혼합이 수용 한도까지 차게 한다.
# 기본은 계획 검사만. RUN=1이면 실측(사용자 승인 뒤).
set -euo pipefail
source "$(dirname "$0")/../env.sh"
out=$MOT_STORE/fill
m=$out/mix-dram.json
if [[ ! -f $m ]]; then
    python3 "$MOT_REPO/traces/mix_trace.py" "${CAL[@]}" --exec-runs "$EXEC_RUNS" \
        --hosts 1 --capacity-gib 79 --load 1.3 --arrive-minutes 40 \
        --out "$out" --payload "$out/payload" ${PLAN:+--plan}
    [[ -n ${PLAN:-} ]] && exit 0
    mot_missing "pack: E2_PAYLOAD=<합친 payload> scripts/build.sh pack $m (traces/README.md 참고)"
    exit 3
fi
mot_run one fill-mem "$m" --memory dram --duration "${DURATION:-3600}"
# 두 번째 실행(vCPU 요청 합으로 수용)은 harness에 규칙이 생긴 뒤:
# mot_run one fill-cpu "$m" --memory dram --duration 3600 --admission-rule vcpu   # 없음
