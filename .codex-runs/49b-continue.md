# 49b. 49를 이어서 끝낸다

너는 Codex다. 먼저 `.codex-runs/49-handoff-corruption.md`(원래 지시)를 읽는다. 같은 worktree·branch·CPU(0-7)·제약을 그대로 따른다. 이번에는 Codex sandbox(workspace-write) 안에서 돈다. 쓸 수 있는 곳은 이 worktree와 `/Serverless/agent-sandbox-cxl/wt48/49`이다.

## 이어받는 상태
- 이전 49 실행은 약 10분 뒤 Codex 세션 오류("thread ... not found")로 중단됐다. 보고서와 commit이 없다.
- 그 실행이 남긴 **미commit 변경**이 worktree에 있다(`git diff`): e2pool.c(최종 단계에서 dirty-log가 깨끗한 page도 home과 비교해 다시 복사, hand-off audit ioctl), experiment.py, e2_host.py, kvm-dax-state.patch, kvm-dax-source.json, build-modules.sh. 먼저 이 변경을 검토하고, 맞으면 이어서 완성하고, 틀리면 고친다.
- 이전 실행의 마지막 관찰: vm-17의 B 출발에서 정지 후 1,223쪽을 다시 복사했고, A 도착에서 57 chunk 승격이 끝났으며, 양쪽 daemon DSA COPY 1,862건은 오류·fallback 0이었다. 한 VM의 예외가 스케줄러 전체를 빠져나가는 경로도 찾았다.

## 새 실장비 결과 (Claude, 2026-11-29)
- **64 VM least-active, `--engine cpu`: PASS.** hand-off 102회(A→B 54, B→A 48), 명령 3,163개 모두 완료, 두 host 64 VM 콘솔 모두 oops 없음. run `/Serverless/agent-sandbox-cxl/wt48/48/runs/20261129T040540Z-182961-two-host` (root 소유. 필요한 파일은 Claude에게 요청한다고 보고서에 적는다).
- 64 VM least-active, DSA: vm-17 1건 guest 메모리 손상(53회 중). static(DSA, hand-off 0): PASS.
- 따라서 **DSA 경로가 유력**하다(각 1회라 확정은 아님). DSA가 guest 메모리에 쓰는 경로(guest-driven demotion·promotion COPY)가 KVM dirty log에 잡히지 않는 것, DSA 완료와 hand-off precopy/최종 복사 사이의 순서, DSA write의 cache 제어(비일관 CXL home에 쓴 내용이 다른 host에서 보이는지), 48b의 fault 재시도를 특히 본다.
- Claude가 `codex48-e2`에 `319eca2`(`--policy overload --host-cores N`)를 commit했다. experiment.py가 겹치니 마지막에 이 commit을 병합한다.
- 지금 Claude는 bud05 CPU 24-31과 bud04에서 CPU 엔진 static/overload 64 VM 실행을 돌리고 있다.

## 결과물
원래 지시와 같다: `codex49-handoff`에 local commit, `.codex-runs/49.report.md`(맨 위 원인 판정·고친 것, 아래 Claude 실행 명령). DSA 엔진으로 64 VM least-active와 overload를 다시 돌려 손상이 없음을 확인할 명령을 포함한다. bundle 재빌드는 Claude가 한다(sandbox 밖 경로가 필요하면 명령만 적는다). 1시간 안에 보고를 목표로 한다.
