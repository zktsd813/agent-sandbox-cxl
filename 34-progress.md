# 34 진행 상황

2026-11-24 UTC, bud05. branch `codex34-dsa-mismatch`, base `3ac2786`.

- 원인 확정은 보류. 정상 parent 완료는 leaf 전체 완료 뒤이며 성공 memmove bytes_completed=0이다. 기존 코드가 partial status를 성공으로 삼거나 commit을 먼저 시작하는 경로는 찾지 못했다.
- 가장 먼저 제거할 미확정 후보인 staging VA/backing 재사용을 고정 populate/mlock memfd arena로 바꿨다. 설치 슬롯은 guest VMA 교체 뒤에만 반환한다. CPU background/stopped node0도 공통 경로다.
- descriptor/completion 저장소도 WQ 수명 동안 유지한다. 모든 leaf status, memmove bytes=0와 parent count 검사(NOOP unused byte-count 제외), 오류 drain 뒤 batch 전체 fallback을 적용했다.
- hashes-on에서 descriptor/completion/VA, 이전 destination 및 copy 뒤 source/destination, paused mismatch의 hash·recopy·다른 home 일치 진단을 추가했다.
- 최종 전체 `build.sh test` exit0: Python93, Rust50개 고유/51회. musl release 완료. 실제 함수 호출 새 시험5개 및 기존 recopy/cancel/pool 시험 통과.
- patch33파일 fuzz0 왕복/source byte 일치, 독립 build 재료18,363쌍 공유 inode0, source/patch/binary/bundle 일치 확인.
- bg4 local/bud04 배포 완료. bundle은33에서 FC/manifest/SHA 세 파일만 변경, raw3개는 각 host 내부 hardlink. code53+bundle21 SHA74개 양쪽 일치.
- `.codex-runs/34/root-run.sh` 작성·문법·비특권 trap7개 시험 완료. Claude 수정본33의 기본 parameter modprobe 복원 유지. 요청한 lane0/2 DSA complete 각50, lane1 CPU cancel25, SWE2, timing4개를 준비했다. root 실행은 하지 않았다.
- arena는 전체 guest RAM 크기를 선점한다(이번 설정 프로세스당2GiB). 물리 원인 확정·DSA 재시험·성능 개선 폭은 남아 있다.
- 상세: [.codex-runs/34.report.md](.codex-runs/34.report.md).
- 권한 상승, DAX/DSA open, sysfs 쓰기, module 변경, NUMA1 allocation, 다른 worktree 쓰기, push 없음.
