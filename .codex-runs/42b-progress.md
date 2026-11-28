# 42b 작업 기록

- 2026-11-26 UTC. bud04(ubuntu, eno1 143.248.188.22)에서 `codex42b-demeter`의 시작점이 `8dd204c`임을 확인했다. 빌드와 시험용 process는 nice 19, CPU 28–31, NUMA memory policy bind:0을 상속한다.
- 42-PLAN, 41b·39b 보고서와 현행 daemon, map 생성기, 시험을 확인했다. 기존 수신기는 현재 frame까지만 읽는다. 송신기는 고정 48 B를 기준으로 다음 header를 열고 있어 SYNC payload까지 보낸 뒤에만 열도록 수정한다.
- 기존 map 등록은 mmap 직후 fd를 닫는다. 등록 시 fd를 보존하고 전체 옵션을 읽은 뒤 mmap하여 `--map` 뒤의 `--populate`도 적용한다. 분할 GPA map들이 같은 memfd를 가리킬 때 계측은 inode당 한 번이다.
- 6.6-rc6 shmem의 `shmem_set_policy`와 `shmem_pseudo_vma_init`에서 inode/file index별 정책의 저장과 fault 시 조회를 확인했다. 별도 프로세스의 node 0 mbind fixture로 daemon의 실제 page 배치를 측정한다.
- 12:12 UTC. 동적 바이너리에서 기존 C core와 Python 22개, 새 UNIX/memfd 시험 12개 통과. node 0 mbind 전에 별도 VMA에서 조회한 정책은 DEFAULT였고 mbind 뒤에는 BIND mask 1이었다. daemon이 처음 쓴 dst 3개 page 모두 `N0=3`; 두 memfd의 시작 할당은 0이었다. 잘못된 마지막 entry, 실제 truncate 후 madvise 실패, DISCARD 도중 주입 실패와 재시도, 240회의 1-byte 응답 쓰기를 확인했다.
- 42c용 형식. `account.map`은 해당 inode의 첫 번째 `--map` index(0부터), `backend`는 서로 다른 memfd의 등록 순번(0부터)이다. `dev,inode`는 QEMU fd의 `st_dev,st_ino`와 조인할 수 있다. `bytes=st_blocks*512`, `t_ns=CLOCK_MONOTONIC`이다. COPY는 `kind=request`와 기존 total, DISCARD는 `kind=discard`의 `bytes,n_done,discard_ns,wall_ns`, 목적지 prefault는 `kind=populate`와 해당 COPY의 `populate_ns`를 쓴다.
- 12:16 UTC. 기존 22개와 새 15개를 합친 Python 37개, C core가 정적 daemon과 ASan+UBSan 검증에서 통과했다. memfd의 실제 F_SEAL_FUTURE_WRITE에 의한 EPERM도 status 2, n_done=1로 처리했다. 시작 도중 control bind가 실패할 때 해당 프로세스가 만든 listener를 회수했다.
- 12:23 UTC. eager DSA는 시작 시 MAP_POPULATE의 결과를 MADV_POPULATE_WRITE로 한 번 확인해 기존 COPY 구간을 유지한다. 첫 punch syscall 뒤에는 DSA 제출 전 dst와 src를 다시 준비한다. C core에서 두 모드의 dst·src 실패가 제출/복사 전에 끝나는 것도 검증했다. 128 MiB COPY의 처리 구간에서 계측 thread가 할당량 표본 42개를 기록했다.
- QEMU 9.2.4 TCG, 64 MiB memfd 2개, prealloc=off, host-nodes=0, policy=bind, share=on, vCPU 정지 상태로 실제 QMP map을 검증했다. daemon 시작 (0,0) B → COPY (4096,4096) → punch (4096,0). QEMU에서 같은 GPA를 읽으면 0이었고, 다시 punch 후 COPY로 채운 목적지도 N0=1이었다. 원시 자료는 `.local/42b/qemu-final/`에 있다.
- 12:24 UTC. VM 간 DISCARD 격리와 거절된 SYNC 뒤 상태 보존까지 포함해 `make static check` 및 ASan+UBSan 전 시험 재통과.
- 최종 빌드에서 41b COPY JSON의 기존 키 순서까지 보존하고 맨 뒤에 `populate_ns`를 추가했다. C core + Python 37개, ASan+UBSan, 정지한 QEMU의 COPY → punch → 재할당 시험을 같은 소스에서 다시 통과했다. 128 MiB COPY 도중 account 표본 41개, 그 뒤 역순 DISCARD 65,536 entry의 단일 punch와 후속 SYNC를 확인했다. 두 빌드별 32개 JSONL의 total 합계도 일치했다.
- 42c용 `.local/42b/out/pvcopyd`와 `experiments/pv-demote/.local/pvcopyd`의 최종 SHA256은 모두 `95d825cc1d892f4ac409cf3d9fe5d3f01ff977af9f4d634ec533acb39fc10062`다. 이 해시의 QEMU 증거는 `.local/42b/qemu-release/result.json`에 있다.
