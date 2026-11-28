# 40b progress

- 2026-11-25 09:24 UTC 시작. branch `codex40-promote-back`, HEAD `16019b5`.
- 원래 요청서는 worktree에 없어 latest의 `.codex-runs/40-promote-back.md`를 읽었다. 40 report, README, kernel/tier patch를 확인했다. minimal-readable-experiments skill 적용.
- tier.py 원본 SHA256 `33867af30696600026e2bac4adb4298df34d4ffee25548d80b9e7c321db8db18` 확인.
- 39d source와 O=를 `nice -n 19 taskset -c 24-31 numactl --membind=0 cp -a`로 `.local/40/`에 복사 완료. hardlink 사용 없음.
- 설계: 기본 OFF tracking, node별 영구 head-PFN bitmap. 외부 split 뒤 남은 head만 반환. 미기록 free는 bitmap test 후 반환하며, 기록된 bit의 제거에만 atomic accounting을 한다.

- 09:28–09:35: bitmap hooks/default-OFF sysfs, P-only init/records, 새 ABI와 legacy report 호환을 구현. 39d config 그대로 build #16 완료. bzImage.40a 보존.
- 09:36: 0001–0004 git apply --check/apply, 20개 파일 build source byte equality PASS; checkpatch 0 errors / 0 warnings.
- 09:36: 원본 tier.py가 09:30 QMP socket 경로 수정으로 abb180dacde485aec74a6bf43c0496dde5d156e0fbe7cddbf0dc0290be750003으로 바뀐 것을 발견. 3-way merge로 원본 변경을 보존해 새 preimage 위로 patch 재생성. 기존 인자 기본값 24개 전부 동일.
- 기존 소유 세션이 vsock 9407을 사용하므로 첫 final-host 시도가 EADDRINUSE로 종료. 해당 세션/장치는 건드리지 않았고 TCG만 --port 9440–9448로 분리. production 포트 기본값 9407 유지.
- 09:39: 최종 SHA 37d60f5c34a573ced0e8c5f712661f8142ab76d4cd2ae685f96c255d2965a0ac의 core host/off/huge와 private tier.replay 2 VM PASS. PFN reuse 1024, node0 free 131072, node1 GONE 1024, bitmap 20480 bytes/2 nodes 및 OFF/재ON 보존 확인.
- strict C/core + daemon/map 11 tests PASS; report/tier 11 tests(2 TCG VM 포함) PASS. 회귀/replay matrix 진행.

- 09:44–09:48: 회귀/replay sync 첫 host-copy 실행의 SIGSEGV를 보존. guest CPU 회귀와 전체 matrix 재실행 PASS. Linux 없는 boot-sector TCG 진단에서 외부 RAM 코드 write 후 stale A 실행, GDB physical write 후 B 실행을 재현. 해당 SIGSEGV 원인이라고 단정하지 않고 보고서에 추론/한계를 구분.
- 09:49–10:00: 최종 patch 0001–0004 20개 파일 byte equality, checkpatch 0/0, tier 원본 재hash/개인 copy check/apply 및 24개 기존 기본값 비교 PASS. 6-run 분석 + 새 bitmap fixture PASS.
- 최종 core host/off/huge에서 B mode=2/demotion_enabled=1/pagecache_promotion=0/track=0 미할당을 재확인. final-reg도 PASS. 선택한 10 VM 모두 동일 최종 kernel SHA. strict C/core + 11 daemon/map 및 11 report/tier(2 VM 포함) PASS.
- 최종 이미지/40a 보존본과 tools/manifest를 갱신하고 복사 source/O=·VM 중간물을 정리. storage40b.json에 전후 사용량과 삭제 목록 기록.
- 자원 예외 audit: 초기 일부 짧은 파일 읽기/편집 shell·Python은 prefix 미적용. 요청한 cp 및 모든 빌드/compile/TCG/진단에는 제한을 적용했다. 보고서에 명시.
- local commit 준비. 원본 tier hash abb180dacde485aec74a6bf43c0496dde5d156e0fbe7cddbf0dc0290be750003을 마지막에도 확인한다.

- 10:02 UTC: 변경과 보고서/진행 로그를 local commit에 포함. 마지막 tier 원본 hash는 abb180dacde485aec74a6bf43c0496dde5d156e0fbe7cddbf0dc0290be750003 그대로다. worktree clean, push 없음.
