# 31a 진행

- 범위: firecracker.patch 및 이 보고/진행 파일. branch codex31a-fc-bgpromote, base 0ee1fa9.
- 계획/30c/30e 보고서와 실제 Vmm, runtime/native dispatch, cxl_ram, noncoherent 경로 확인.
- toolchain/cache/FC source-build만 30e에서 cp -a --reflink=auto로 독립 복사. DAX open/host 변경 없음.
- 설계: promoter는 memfd 사본 생성만 별도 thread에서 수행; eventfd로 Vmm event loop에 commit 요청.
  pause/dirty harvest/MAP_FIXED/KVM tier/owner marker/resume은 같은 Vmm 잠금 아래 직렬 처리.
  중단은 pending 요청을 폐기하고 join하므로 잠긴 Vmm을 기다리는 thread와 교착하지 않음.
- dirty: collect의 실제 KVM/device 경로 재사용 + 전체 ledger.union을 pending에 OR하여 publish 전 보존.

- 구현 완료: Import resume 뒤 pinned background copy; eventfd/Vmm commit; 4개 action stop/join;
  post-resume old-home clflushopt/mfence 후 pool 반환; 고정 receipt와 receipt 전 pool-state 갱신.
- FC_COPY_CPUS opt-in: pinned scoped NT copy, 양쪽 연속 run MAP_FIXED, flags5→EINVAL일 때 flags1 retry.
  env 없으면 기존 serial 경로/flags 유지. prepared guard 확장 없음.
- 실제 함수 시험9개 추가. 최종 build.sh test exit0: Python82, Rust39개/40회, failed/ignored0.
  musl release 및 binary --version 성공. 상세 시험 목록과 action 순서표는 31a.report.md.
- 최종 patch fuzz0 reverse/apply 왕복31개 파일 byte 동일, 비수정 section byte 동일,
  복사 원본과 공유 inode0/18,362개. git diff --check 통과.
- FC binary SHA256: 1bec3dba2bf0913146b1872144ec72d7c7981b7812782ca5aee6694afe47ff16.
- 물리 CXL/새 ioctl/실제 guest dirty concurrent complete·cancel hop·시간 실측은 미실행.
  DAX/module/host sysfs/NUMA1/다른 session·VM/다른 worktree 쓰기/push 없음.
- 보고서와 패치를 로컬 커밋. push하지 않음.
