# 39d 진행 기록

- 2026-11-25 06:07 UTC 시작. branch `codex39d-pagecache-promote`, base `a9fae81`.
- 공통 39-PLAN 및 39a 보고서를 끝까지 읽었다. bat 재build +33~42%, hint fault/promotion 0 관측을 목표 문제로 삼는다.
- Gregory Price RFC v4 (2025-04-11), task_work 기반 unmapped page cache promotion과 검토 의견을 읽었다: https://lore.kernel.org/all/20250411221111.493193-1-gourry@gourry.net/ . 직접 folio_mark_accessed 안에서 migration하면 잠금 문제가 있으므로 후보 수집과 이동을 분리한다.
- 39a source/O=를 `cp -a`로 복사 중이다. hardlink 없음. 빌드/시험은 nice 19, CPU 24–31, host membind 0, make -j4 이하. TCG만 사용한다.
- 시험 도구는 minimal-readable-experiments 스킬을 적용하여 기존 39a TCG/HMAT 구성을 재사용한다.
- 06:10 UTC 첫 bzImage 빌드 시작. 39a config와 byte-for-byte 동일하며 source/Makefile 링크를 39d로 바꾸었다. `folio_mark_accessed`의 active+referenced 재접근을 선택했다(새 folio의 4번째 표시, 이미 warm인 folio는 더 빠름). 한 번 읽은 cold 파일은 승격하지 않는 대조군으로 검증한다.
- 후보는 LRU isolation reference로 중복 수집을 막고 task당 512 base page로 제한한다. 실제 이동은 TWA_RESUME task_work에서 `migrate_misplaced_folio(..., NULL, 0)`/MR_NUMA_MISPLACED/MIGRATE_ASYNC를 재사용한다.
- 기존 NUMA의 destination별 rate budget/여유가 충분할 때의 rate bypass/high watermark 검사를 재사용했다. 새 pgpromote_pagecache 세 통계는 base-page 단위이며 queued = success + fail 관계를 시험한다.
- on/off, cold 한 번 읽기, shmem/mapped/dirty 제외, pipe 추가 참조와 해제, rate limit 0/복원, NUMA tiering off/복원을 검사하는 static guest 도구를 추가했다. CPU 복사는 guest가 수행하며 pv_copy는 꺼 둔다.
- 06:14 UTC 첫 빌드 성공. 첫 TCG는 hot/cold 및 제외 조건은 통과했으나 single-page 같은-fd 재읽기의 접근 표시 생략 때문에 참조 해제 후 승격 검사가 실패했다. 매 pass reopen으로 실제 다음 build의 파일 열기를 재현하도록 고쳤다.
- 짧은 시험에서 failed putback folio가 CPU LRU addition batch에 남아 다음 접근의 재시도를 놓치는 경우도 관측했다. worker 끝에 `lru_add_drain()`을 추가하고 guest checker를 vCPU 0에 고정하여 local batch를 결정적으로 검증했다. production의 다른 CPU batch/참조로 바쁜 folio는 계속 best effort다.
- 06:18 UTC 최종 bzImage(#13) on 시험 통과. pipe 파일을 16 page로 키우고 fail counter 증가를 필수로 검사하여 실제 refcount 거절이 실행됐음을 확인했다. 단순히 single-page LRU activation 지연으로 남는 경우와 구분했다.
- 06:19 UTC 최종 on/off 및 기존 39a CPU offload 회귀 시험 통과. on: candidate=3154, success=1808, fail=1346, hint_faults=0. off: 세 통계=0, hot 1024 page 전부 node 1. cold 256 page는 두 조건 모두 node 1.
- 세 patch를 baseline에 fuzz=0으로 순서대로 재적용한 16개 파일이 빌드 source와 byte-for-byte 일치했다. config diff는 비어 있다. compiler warning/error 없음. checkpatch는 0 errors, core MM의 보수적 `in_atomic()` exclusion에 대한 일반 경고 1개다.
- 06:22 UTC 보고서/README/manifest 작성 완료. 세 최종 시험의 bzImage hash 일치 확인. initramfs staging, 시험 disk, link 임시물과 낡은 구현 스크립트를 정리했다. 디스크 여유 약 18 GiB. source/O=와 최종 산출물·원시 로그는 보존했다. KVM/금지 장치/host sysfs/NUMA 1/push 없이 로컬 커밋으로 마무리한다.
- staged patch 파일 전체의 git diff --check 경고는 unified diff context prefix를 코드 공백으로 해석한 것이다. patch를 제외한 C/Python/문서의 whitespace 검사를 따로 통과했고, kernel patch는 checkpatch 및 실제 재적용 일치로 검증했다.
