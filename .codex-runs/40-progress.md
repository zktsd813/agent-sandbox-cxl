# 40 progress

- 2026-11-25 08:05 UTC 시작. branch codex40-promote-back, base efc5465.
- 지정한 39 PLAN, README, 39a/39c/39d report를 읽었다. minimal-readable-experiments skill 적용.
- 39d source + O=를 cp -a로 .local/40에 복사(약 2.1 GiB). hardlink 없음. copied source symlink/Makefile만 40 경로로 변경.
- 모든 변경/산출물은 40 안에 둔다. tier-ratio 및 39c/39d는 readonly.
- 설계: bounded per-node destination records, migration-success/free hooks로 PFN reuse/이동 무효화, 별도 MR_PROMOTE_BACK.

- 08:12–08:56: 0004/build, guest tools, P policies, metrics, pvreport/queue 및 fixture 구현.
- 실제 PFN 재사용 1024 pages, 내용·배치, cap, 공간 부족·retry, reset와 overlap을 TCG에서 확인.
- 09:01–09:09: THP ENOMEM split 문제를 MR_PROMOTE_BACK nosplit으로 수정. pressure fixture는 population 전 mlock으로 고정. 검사는 완화하지 않았다.
- 최종 #20 kernel: core 4 + canonical init 4 + 실제 private tier.replay 2 TCG VM PASS. daemon/map 11 및 report/handoff/integration 11 tests PASS.
- kernel/tier patch private apply 및 byte equality PASS, checkpatch 0/0, config 동일.
- copied full source/O=와 재생성 VM 중간물 정리, 디스크 사용량 storage.json 및 40.report.md 기록. local commit 준비.

- 09:18 UTC: .local/40 3363.6 MiB → 21.9 MiB, tool 4.1 MiB. filesystem 여유 약14 GiB. 초기 cp-a에 CPU/nice prefix 누락을 audit에서 확인하여 보고서에 명시(기본 membind0). 빌드/시험 제한은 적용. local commit.
