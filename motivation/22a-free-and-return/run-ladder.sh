#!/usr/bin/env bash
# 공유 실행 3(크기 사다리): 2.2 (a), 2.2 (b), 2.3 (b).
# bud05 한 대. 조건마다 같은 실제 session 5개(VM 크기 0.5~8 GiB)를 재생한다.
# 기본은 계획 검사만. RUN=1이면 실측(사용자 승인 뒤). CONDS로 일부 조건만 고를 수 있다.
set -uo pipefail
source "$(dirname "$0")/../env.sh"
dram=$MOT_STORE/ladder/ladder-dram.json   # 메모리 전부 DRAM, node 0 = guest 전체
pool=$MOT_STORE/ladder/ladder-pool.json   # node 0(DRAM) + node 1(CXL)
dur=${DURATION:-900}
for m in "$dram" "$pool"; do
    [[ -f $m ]] || { mot_missing "$m: 크기 사다리 manifest 생성기(실제 session 5개 선택)"; exit 3; }
done
status=0
one() {
    case $1 in
        dram)         mot_run one ladder-dram "$dram" --memory dram --duration "$dur" ;;
        # 방식 1, 되돌리기 = 이미지를 다 읽고 재개(2.2 (b)의 "전부 복원 후 시작"과 같다).
        snapshot)     mot_run one ladder-snapshot "$dram" --boundary snapshot-direct --snapshot-after-s 0 \
                          --dram-budget-per-vm-mib "${SNAP_CAP_MIB:-8192}" --duration "$dur" ;;
        # 방식 4: 첫 단계(마지막 명령이 안 쓴 page)만 내린다(t2=inf). 승격은 guest가 명령 중에 한다.
        guest)        mot_run one ladder-guest "$pool" --memory e2 --engine dsa --pool-overcommit --guest-balloon on \
                          --boundary idle-budget --boundary-t 0 --boundary-t2 inf \
                          --dram-budget-per-vm-mib "${GUEST_BUDGET_MIB:-6144}" --duration "$dur" ;;
        # 2.2 (b) "CXL에서 바로 실행": 대기마다 전부 CXL로 내리고 명령 중 승격 없음(--noscan의 의미는 실행 전 확인).
        cxl)          mot_run one ladder-cxl "$pool" --memory e2 --engine dsa --pool-overcommit --guest-balloon on \
                          --boundary idle-budget --boundary-t 0 --boundary-t2 0 --noscan \
                          --dram-budget-per-vm-mib "${GUEST_BUDGET_MIB:-2048}" --duration "$dur" ;;
        compress)     mot_missing "방식 2 압축(방법 미정: host snapshot 파일 압축 / guest zram)" ;;
        host)         mot_missing "방식 3: 한 서버 대기 경계에서 node 0 전체를 CXL로 옮기고 명령 전에 되돌리는 동작" ;;
        lazy)         mot_missing "2.2 (b) lazy restore: snapshot 메모리를 파일 mapping으로 두고 page fault로 읽는 복원" ;;
        *)            echo "모르는 조건 $1" >&2; return 2 ;;
    esac
}
for c in ${CONDS:-dram snapshot guest cxl compress host lazy}; do
    one "$c" || status=$?
done
exit "$status"
