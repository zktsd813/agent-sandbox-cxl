#!/usr/bin/env bash
# 공유 실행 1(혼자 재생): workload마다 bud05 한 대, DRAM only, 낮은 부하.
# 기본은 계획 검사만. RUN=1이면 실측(사용자 승인 뒤). KINDS로 일부만 고를 수 있다.
# 2.3 (a)의 page 기록을 함께 켜려면 그 도구가 준비된 뒤 E2_EXTRA에 옵션을 넣는다(지금은 없음).
set -euo pipefail
source "$(dirname "$0")/../env.sh"
status=0
for kind in ${KINDS:-human auto rl terminal}; do
    m=$MOT_STORE/alone/$kind/mix-dram.json
    [[ -f $m ]] || { mot_missing "$m (make-traces.sh와 pack 먼저)"; status=3; continue; }
    # 도착 20분 + 가장 긴 human session 30분 + 여유.
    mot_run one "alone-$kind" "$m" --memory dram --duration "${DURATION:-3300}" ${E2_EXTRA:-} || status=$?
done
exit "$status"
