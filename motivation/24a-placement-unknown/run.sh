#!/usr/bin/env bash
# 2.4 (a): bud05(A) + bud04(B), DRAM only, 도착 때 배치 규칙별 1회.
# 기본은 계획 검사만. RUN=1이면 실측(사용자 승인 뒤).
set -uo pipefail
source "$(dirname "$0")/../env.sh"
m=$MOT_STORE/placement/fair-queue-dram.json   # 서버를 정하지 않은 fair session 목록(두 서버 queue)
[[ -f $m ]] || { mot_missing "$m: pair_trace.py가 fair 목록을 서버 미정 queue manifest로 쓰는 선택지"; exit 3; }
status=0
for rule in ${RULES:-free}; do
    case $rule in
        free) ;;   # 지금 harness의 규칙(남은 DRAM 최대). 다만 기다리는 방식이 슬라이드와 다르다(README 빠진 것 2).
        count|random) mot_missing "배치 규칙 $rule (harness Admission)"; status=3; continue ;;
        *) echo "모르는 규칙 $rule" >&2; status=2; continue ;;
    esac
    mot_run two "place-$rule" "$m" --memory dram --duration "${DURATION:-9000}" || status=$?
done
exit "$status"
