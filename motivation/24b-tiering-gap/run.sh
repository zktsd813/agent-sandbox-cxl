#!/usr/bin/env bash
# 2.4 (b): bud05(A) + bud04(B), tiering(서버마다 CXL 따로, 이동 없음). DRAM only는 2.4 (a)의 실행을 쓴다.
# 기본은 계획 검사만. RUN=1이면 실측(사용자 승인 뒤).
set -uo pipefail
source "$(dirname "$0")/../env.sh"
m=$MOT_STORE/placement/fair-queue-pool.json   # 같은 session 목록의 pool manifest, initial_pool_mib A/B를 나눔
[[ -f $m ]] || { mot_missing "$m: 서버 미정 queue pool manifest(서버별 CXL 몫 포함)"; exit 3; }
mot_run two tiering-split "$m" --memory e2 --engine dsa --pool-overcommit --guest-balloon on \
    --boundary idle-budget --boundary-t 2 --boundary-t2 30 --dram-budget-mib auto \
    --duration "${DURATION:-9000}"
