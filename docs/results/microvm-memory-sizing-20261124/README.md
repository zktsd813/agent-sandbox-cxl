# microVM 메모리: 크기, 확보, 늘리기, 돌려받기 (2026-11-24 조사)

질문(사용자, 11-24): microVM의 메모리 양은 어떻게 정하나? 미리 잡아 두나, 실행 중에 늘리나? 안 쓰는 메모리는 어떻게 돌려받나? agent 환경에서만 하는 방식이 따로 있으면 그것도 본다.

**표시.**
- **[확인]**: 원문(공식 문서, 소스, 논문 본문·초록)을 이 문서를 쓰며 다시 본 것이다.
- **[조사]**: 조사 agent가 원문에서 봤다고 보고했지만 다시 보지 않은 것이다.
- **[측정]**: 우리가 bud04·bud05에서 잰 것이다.

새로 잰 것은 없다.

## 요약

1. **크기는 부팅할 때 정하고, 바꾸지 않는 것이 기본이다.**
   - Firecracker는 `machine-config`의 `mem_size_mib`로 정한다. 부팅 전에만 설정할 수 있다 [조사].
   - host는 이 크기를 미리 잡지 않는다. guest RAM은 `MAP_NORESERVE` 익명 매핑이고, guest가 page를 처음 건드릴 때 host page가 잡힌다 [조사, Firecracker 소스].
   - 미리 잡는 경우는 둘이다. 하나는 hugepage pool(hugetlbfs)이다. 다른 하나는 prealloc 옵션이다(QEMU `prealloc`, Cloud Hypervisor `prefault`, Kata `enable_mem_prealloc`).
2. **늘리기는 hotplug로 한다.** ACPI DIMM은 붙이기는 쉽지만 떼기 어렵다. 요즘은 virtio-mem을 쓴다. virtio-mem은 실행 중인 VM에 2 MiB 단위 block을 붙였다 뗄 수 있다.
   - Firecracker는 1.14.0(2025-12)부터 `/hotplug/memory` API로 지원한다 [확인].
   - 우리가 쓰는 1.17.0 바이너리에도 이 API가 있다(`implementation/virtual_machine/firecracker.patch`의 upstream 문맥).
3. **돌려받기는 거의 다 guest의 협조가 필요하다.** 방법은 다섯 가지다.
   - balloon 부풀리기
   - free page reporting: 빈 page만 2 MiB 덩어리로 돌려준다
   - free page hinting
   - virtio-mem 떼기
   - guest 안 회수(DAMON, MGLRU)를 reporting과 함께 쓰기

   공통 약점은 **guest page cache**다. guest는 메모리 압박이 없으면 cache를 비우지 않는다. 그래서 reporting만으로는 잘 줄지 않는다.
4. **agent 서비스는 대부분 고정 크기 tier다.** 차이는 대기 중 메모리를 어떻게 하느냐에 있다.
   - 통째로 pause·snapshot한다: E2B, Blaxel, Fly, Daytona VM, GKE, AgentENV.
   - 쓰는 만큼만 과금하고 대기 중 메모리를 회수한다: AWS AgentCore v2.
   - 크기를 키운다: E2B는 늘리기만 하고, Daytona는 줄이려면 멈춰야 한다.
5. **agent 전용 연구가 2026년에 여럿 나왔다.**
   - Tide: phase마다 쓴 메모리를 hypervisor가 직접 회수한다.
   - TenonAgent: action 경계에서 sandbox를 내렸다 올린다.
   - AgentENV: balloon으로 운영 중 9.6배 overcommit을 한다.
   - AgentCgroup·AgentSysBench: CPU가 아니라 메모리가 병목이다.

   우리 설계와 직접 닿는 내용이 많다(아래 "우리에게").

## 1. VMM별 방식

| VMM(버전) | 부팅 크기 | host 확보 | 늘리기 | 돌려받기 |
|---|---|---|---|---|
| Firecracker(1.18.0, 2026-11) | `mem_size_mib`. 부팅 전에만 설정 [조사] | `MAP_PRIVATE\|MAP_ANONYMOUS\|MAP_NORESERVE`로 처음 건드릴 때 잡는다. 2M hugetlbfs(pool이 모자라면 SIGBUS)나 THP(1.17.0)를 고를 수 있다. prefault 옵션은 없다 [조사] | virtio-mem(1.14.0~). `total_size_mib`, `slot_size_mib`(기본 128), `block_size_mib`(기본 2), PATCH `requested_size_mib`. guest kernel 5.16 이상이 필요하고, 떼려면 `memhp_default_state=online_movable`이어야 한다 [확인] | balloon: `amount_mib`, `deflate_on_oom`, `free_page_reporting`, `free_page_hinting`(1.14.0, hinting은 developer preview). 돌려받을 때 익명 메모리는 `MADV_DONTNEED`, memfd는 `MADV_REMOVE`를 쓴다. 기존 balloon 부풀리기로는 hugetlbfs 메모리가 풀리지 않는다 [확인]. 운영 문서는 host swap과 KSM을 끄라고 한다(보안) [조사] |
| Cloud Hypervisor(v55) | `--memory size=`, 기본 512 MiB [조사] | 기본은 처음 건드릴 때 잡는다. `prefault=on`, `hugepages`, `thp`(기본 켬), `mergeable`(KSM, 기본 끔) [조사] | ACPI(기본이지만 deprecated, 줄이기는 재부팅 뒤 적용) 또는 virtio-mem `resize`(줄이기는 "부분적으로만 될 수 있음") [조사] | balloon + free page reporting. hinting은 없다. 복원 때 page를 lazy로 불러올 수 있다(userfaultfd) [조사] |
| QEMU | `-m size,slots=,maxmem=` [조사] | `memory-backend-*`의 `reserve` 기본값은 true다. `prealloc`도 있다. KSM(`mem-merge`)은 기본 켬 [조사] | DIMM `device_add`, virtio-mem(5.1~) [조사] | balloon(`free-page-reporting`, `free-page-hint`는 migration용), virtio-mem 떼기 [조사] |
| crosvm(ChromeOS) | `--mem`, `--init-mem` [조사] | memfd [조사] | balloon 줄이기로 늘린다. virtio-mem은 없다 [조사] | balloon + reporting + working-set 보고. vmm-swap은 guest 메모리를 host 파일로 내린다 [조사] |
| Kata | `default_memory`(2048 MiB), `default_maxmemory` [조사] | `enable_mem_prealloc`을 켜면 미리 잡고 잠근다 [조사] | container를 붙일 때 container 메모리 한도의 합만큼 늘린다. QEMU는 DIMM(떼지 않음) 또는 virtio-mem을 쓴다. Firecracker를 쓰면 hotplug 없이 처음 크기를 정적으로 정한다 [조사] | `reclaim_guest_freed_memory`(reporting). guest 안 mem-agent가 MGLRU로 cache를 회수하고 압축한다 [조사] |

**Linux guest가 부팅 때 RAM 전체를 0으로 채우나.** 기본 설정에서는 채우지 않는다. `init_on_free=1`이면 부팅 때 전체를 건드린다. Firecracker CI의 guest kernel 설정은 `init_on_free`와 `init_on_alloc`을 둘 다 끈다. struct page(4 KiB당 64 B, RAM의 약 1.6%)는 부팅 때 항상 잡힌다 [조사]. 우리 측정에서는 2 GiB guest 하나의 guest kernel 쪽 몫이 약 107 MiB였다 [측정, virtual-node-rl-20261026/guest-memory].

## 2. 돌려받는 방법 비교

| 방법 | guest 협조 | 단위 | 알려진 비용 | 비고 |
|---|---|---|---|---|
| balloon 부풀리기 | 필요(guest driver가 page를 잡아 넘긴다) | 4 KiB | QEMU에서 줄이기 0.95 GiB/s, 늘리기 2.3 GiB/s(HyperAlloc 논문) [조사] | guest가 따르지 않을 수 있다. Firecracker 문서는 host가 VM 전체 크기를 감당할 준비를 하라고 한다 [확인] |
| free page reporting | 필요(guest가 계속 보고) | 2 MiB 이상(order 9, 바꿀 수 있음), 2초 지연 [조사] | 빈 page만 돌려준다. page cache는 그대로 남는다 | 우리 microVM은 기본으로 켠다 |
| free page hinting | 필요(host가 요청) | 빈 block | Firecracker 1 GB VM에 약 200 ms [확인] | Firecracker에서는 developer preview다 |
| virtio-mem 떼기 | 필요(guest가 block을 offline하고, 쓰던 page는 옮긴다) | 2 MiB block | 빈 block이면 34 GiB/s. 쓰던 page가 있으면 512 MiB에 617 ms, 2 GiB에 약 2.5초(61.5%가 page 이동, 24%가 0 채우기)(Squeezy) [조사] | 떼어 낸 영역은 snapshot 파일에서 sparse hole이 된다 [확인] |
| guest 안 회수(DAMON_RECLAIM, `memory.reclaim`, MGLRU) | guest 안에서 돈다 | page | reporting이나 balloon과 함께 써야 host로 돌아온다 | DSec이 DAMON + reporting을 쓴다 |
| DAX(virtio-pmem) | guest가 `-o dax`로 mount | host page cache를 공유 | guest page cache 사본이 없어진다. 대신 guest에 장치 크기의 1/64만큼 struct page가 든다 [측정, 10-27] | Firecracker 1.14.0~ |
| KSM | 불필요 | 4 KiB | scan CPU를 쓴다. QEMU는 기본 켬, Firecracker는 끄라고 권한다 [조사] | |
| host swap·zswap | 불필요 | 4 KiB | hugetlbfs에는 안 된다 | Firecracker는 끄라고 권한다 |
| snapshot 후 내리기(pause) | 불필요 | VM 전체 | 다시 올릴 때 working set만큼 비용이 든다(UFFD lazy 복원) | agent 서비스가 가장 많이 쓰는 방법이다 |

## 3. agent sandbox 서비스

| 서비스 | 격리 | 크기 정하는 법 | 미리 잡나 | 실행 중 바꾸기 | 대기 중 처리 |
|---|---|---|---|---|---|
| E2B | Firecracker | template마다 `memoryMB`. 기본 2 vCPU / 512 MiB [조사] | node의 hugepage pool에 설정 크기만큼 센다. overcommit 상한을 flag로 둔다 [확인, open-source infra 문서] | 늘리기만 된다. `maxMemoryMB`로 hotplug 영역을 두고, create와 resume 때만 128 MiB 단위로 키운다. 줄이지 않는다 [확인] | pause는 메모리와 파일을 저장한다. GiB당 약 4초 걸리고 resume은 약 1초다. 시간이 다 되면 자동으로 pause할 수 있다 [조사] |
| Daytona | container(기본), VM(선택) | 기본 1 vCPU / 1 GiB [조사] | 잡는다. 멈추거나 보관하면 pool로 돌려준다 [조사] | 실행 중 늘리기는 되고, 줄이려면 멈춰야 한다 [조사] | 15분 뒤 자동 정지(메모리를 비움). VM은 60분 뒤 pause(메모리를 유지) [조사] |
| Modal | gVisor 또는 VM | request(기본 128 MiB) + limit [조사] | 잡지 않는다. request를 넘어 쓸 수 있고, 과금은 max(request, 사용량)이다. VM은 request 크기 그대로다 [조사] | 문서에 없다 | memory snapshot은 alpha다. 뜨면 sandbox가 끝난다 [조사] |
| Vercel Sandbox | Firecracker | vCPU당 2 GB 고정 [조사] | 메모리는 실행 내내 과금된다(대기 포함). CPU는 LLM 호출 대기 중 과금하지 않는다 [조사] | 안 된다 | 파일만 저장한다 |
| Fly Machines | Firecracker | 사용자가 정한다. `swap_size_mb`를 선택할 수 있다 [조사] | 문서에 없다 | 문서에 없다 | suspend는 2 GB 이하이고 swap이 없을 때만 된다. VM 전체를 snapshot한다 [조사] |
| Blaxel | VM | 만들 때 정한다. 메모리에 비례해 CPU를 준다 [조사] | 설정 크기로 과금한다 | 문서에 없다 | 마지막 연결 15초 뒤 standby(process와 파일 snapshot), 25 ms 안에 재개 [조사] |
| AWS AgentCore Runtime v2 | 세션마다 microVM | 작게 시작해 필요할 때 늘린다 [조사] | 실제 사용량으로 과금한다. "Idle memory is reclaimed automatically in Runtime v2 after 120 seconds" [확인] | 늘리고 줄인다 [조사] | I/O 대기 중 CPU 과금 0 [확인]. 유휴 900초 뒤 종료 [조사] |
| GKE Agent Sandbox(k8s SIG) | gVisor(Kata 가능) | pod request [조사] | Kubernetes request | in-place pod resize는 GA지만, 이를 쓴 "Soft-Pause"는 검토 단계다 [조사] | `suspend()`가 메모리와 파일을 Cloud Storage로 내린다(gVisor만). warm pool [조사] |
| OpenAI Code Interpreter | container | 1g/4g/16g/64g tier [조사] | — | 안 된다 | 20분 쓰지 않으면 만료 [조사] |
| Anthropic code execution | container | 5 GiB 고정 [조사] | — | 안 된다 | — |

**정리.**
- 크기는 대부분 고정 tier이거나 template 값이다. 실행 중 줄이는 곳은 AgentCore v2뿐이다.
- 대기 중 메모리를 비우는 방법은 거의 모두 VM 통째 pause·snapshot이다.
- Vercel은 대기 중 CPU는 과금하지 않지만, 메모리는 계속 과금한다. 메모리가 대기 중에도 자리를 잡는다는 점을 과금 구조가 그대로 보여 준다.

## 4. agent 전용 연구와 운영 기록 (2025~2026)

| 이름 | 무엇 | 숫자 |
|---|---|---|
| **Tide**(arXiv 2609.40082, 2026-09) | agent microVM에서 harness는 LLM을 기다리는 동안 거의 놀고, tool 메모리는 갑자기 치솟는다. harness가 phase마다 메모리 의도를 "arena"로 알린다. guest kernel은 그 할당을 huge page 정렬 extent로 모으고, hypervisor가 그 extent를 직접 회수한다. guest 용량은 바꾸지 않는다. Firecracker에서 구현했다 [확인, 본문] | Terminal-Bench 6개 task를 OpenCode·OpenClaude·Codex trajectory로 재생했다. host 메모리가 free page reporting 대비 45.3/41.0/34.2% 줄고, harness 시간은 5.1/1.1/1.9% 늘었다 [확인]. 크기 설정, snapshot, CXL은 다루지 않는다 |
| **TenonAgent**(arXiv 2611.00051, 2026-10) | 평생 최대치로 잡으면 낭비이고, 과하게 넣으면 OOM이 난다. 전역 메모리 압박을 보고 action 경계에서 sandbox를 내렸다 올린다. tool 실행 중에는 sched_ext gate로 동시 증가를 늦춘다 [확인, 초록] | 8.6배 oversubscription burst에서도 task 100% 성공. Docker와 Firecracker 모두에서 동작 [확인] |
| **AgentENV**(Moonshot·kvcache-ai, Kimi K3 sandbox, 2026-07 공개) | Firecracker. 메모리·파일 증분 snapshot, fork, ublk로 page cache 공유 [확인, README] | balloon으로 운영 중 9.6배 overcommit. pause 100 ms 미만, 재개 50 ms 미만 [확인] |
| **DSec**(DeepSeek) | virtio-pmem DAX로 image page cache를 공유하고, DAMON + reporting으로 식은 guest 파일 page를 회수한다 | 최대 메모리 −40.2% (11-23 확인) |
| **AgentCgroup**(arXiv 2602.09345) | tool call에 맞춘 cgroup | "memory, not CPU, is the concurrency bottleneck". tool call 때 최대/평균 15.4배 [조사] |
| **AgentSysBench**(arXiv 2608.15127) | agent sandbox 특성 측정 | 최대 메모리 중앙값 약 0.8 GB, 최대 28 GB. 세션 수명의 20%만 실행. LLM 대기 중 checkpoint를 권한다 [조사] |
| **Aries**(arXiv 2607.29069, SoCC'26) | 상용 sandbox 100여 개 관찰 | CPU는 80% 넘게, 메모리는 50% 넘게 유휴. tool call마다 내리면 비용 −65%지만 snapshot 비용 때문에 지금은 맞지 않는다고 한다 [조사] |
| **CUA-Sandbox**(arXiv 2609.32750) | computer-use 환경. 초기화된 앱 runtime을 공유하고, rollout마다 CoW 상태를 둔다 | 8개 동시: OSWorld 2,654 → 837 MiB, WebArena 2,103 → 464 MiB [조사] |
| **LLM-in-Sandbox**(arXiv 2601.16206) | container | 유휴 약 50 MB, 최대 약 200 MB. DGX 한 대에 512개 [조사] |
| **TrEnv-X**(arXiv 2509.09525) | mm-template, browser 공유, virtio-pmem | VM agent에서 E2B 대비 −61% [조사] |

serverless·일반 VM 연구 중 비교할 것:
- **Squeezy**(arXiv 2411.12893, EuroSys'26): 함수마다 할당을 따로 hotplug 영역에 모아, 뗄 때 page를 옮기지 않는다. 2 GiB를 127 ms에 돌려받는다(기존 virtio-mem 약 2.5초) [조사].
- **HyperAlloc**(EuroSys'25): hypervisor가 guest page allocator 상태를 직접 고친다. virtio-mem보다 10배, balloon보다 362배 빨리 줄인다 [조사].
- **Firecracker NSDI'20**: Lambda는 운영 중 최대 10배 oversubscription이다 [조사].
- **ChromeOS ARCVM**: MGLRU 나이로 balloon 크기를 정해 유휴 사용자 약 750 MB를 아낀다 [조사].

## 5. 우리에게

**우리 microVM 설정과 잰 값.**
- `experiments/contention/sandbox.py`: `mem_size_mib`는 2 GiB(CI 1 GiB) 고정이다. balloon은 `amount_mib: 0`, `deflate_on_oom: true`, `free_page_reporting: true`다. hotplug와 미리 잡기는 쓰지 않는다.
- 그래서 host는 guest가 건드린 만큼만 잡고, guest가 비운 page는 reporting으로 돌려받는다.
- 11-19 측정 [측정, sandbox-footprint-20261118]: sandbox당 host 메모리는 RL 0.20 GiB, SWE 0.44 GiB, CI 0.09 GiB였다. 설정 크기의 4~22%다.
- 데스크톱 VM(QEMU 4 GiB)은 3.35 GiB를 잡았다. reporting을 켜도 0.4%만 줄었다. guest page cache가 남기 때문이다 [측정, mixed-node-vm-20261122].
- 결론: **"설정 크기"는 상한일 뿐이다. 실제 자리는 guest가 건드려서 아직 돌려주지 않은 양이다.** 다만 상용 서비스는 대부분 설정 크기로 자리를 센다(E2B hugepage pool, Sandman request = limit). 그래서 서비스 쪽에서는 설정 크기 자체가 밀도를 정한다.

**설계와 닿는 곳.**
1. RESEARCH 1.1의 "DRAM 영역은 virtio-mem으로 붙이고, 무거운 명령 때 붙이고 LLM 대기 중에 뗀다"는 Firecracker 1.14 이상에 upstream 경로가 있다.
   - 뗄 때 쓰던 page가 있으면 옮겨야 해서 느리다. Squeezy 측정으로 2 GiB에 약 2.5초다.
   - 명령 단위로 할당을 모아야 이동 없이 뗄 수 있다. Squeezy(함수 단위)와 Tide(phase 단위)가 이 방향이다.
2. **Tide는 가장 가까운 선행 연구다.**
   - "이번 phase가 새로 잡은 메모리"를 따로 모은다는 점이 11-23 turn-split 실험의 "이번 turn 새 할당만 DRAM"과 같은 생각이다.
   - 다른 점은 셋이다. Tide는 회수(용량 줄이기)이고, 우리는 tier 배치(DRAM/CXL)다. Tide는 노드 하나 안에서 끝난다. Tide는 명령마다 process가 새로 뜨는 Terminal-Bench에서 쟀다.
   - 데스크톱 VM처럼 오래 사는 process가 있으면, phase 단위 구분이 잘 듣지 않을 수 있다(11-23 결과).
3. **pause·snapshot 경쟁 상대가 더 강해졌다.**
   - AgentENV는 pause 100 ms 미만, 재개 50 ms 미만의 증분 snapshot을 운영 중이다.
   - 우리가 11-18에 잰 full snapshot 1.25초보다 한 자릿수 빠르다.
   - "snapshot·pause가 이겨야 할 대안"이라는 판단을 이 숫자로 다시 따져야 한다.
4. **메모리가 병목이라는 전제는 외부 기록과 맞는다.**
   - AgentCgroup("memory, not CPU"), Aries(메모리 50% 넘게 유휴), AgentENV(9.6배 overcommit)가 11-19 microVM 측정과 같은 방향이다.
   - 다만 9.6배 overcommit이 운영되고 있다는 것은, 회수를 잘하면 노드 하나 안에서 꽤 버틴다는 뜻이기도 하다.
5. **우리 설계에서 그대로 안 듣는 것이 있다.** guest RAM을 CXL frame mapper(공유 매핑)에 두면 host KSM(익명 private만), swap, zswap이 듣지 않는다. balloon·reporting·virtio-mem의 반납은 host에서 `MADV_DONTNEED`/`MADV_REMOVE`로 page를 버리는 것이다. 그래서 mapper 쪽에 "chunk를 pool로 돌려주는" 경로를 만들어야 한다. memfd 경로(`MADV_REMOVE`)가 가장 가깝다.

## 출처

조사 agent 두 개가 본 원문 목록 중 주요한 것만 적는다.

- **Firecracker** `docs/memory-hotplug.md`, `docs/ballooning.md`, `docs/hugepages.md`, `docs/pmem.md`, `src/vmm/src/vstate/memory.rs`, `CHANGELOG.md`
- **Cloud Hypervisor** `docs/memory.md`, `docs/hotplug.md`, `docs/balloon.md`
- **QEMU**
  - invocation 문서
  - `qapi/qom.json`
  - `hw/virtio/virtio-balloon.c`
  - virtio-mem.gitlab.io
- **crosvm** `cmdline.rs`, crosvm.dev swap 문서
- **Kata** `configuration-*.toml.in`, `how-to-use-virtio-mem-with-kata.md`, `how-to-use-memory-agent.md`
- **Linux** `mm/page_reporting.c`, DAMON reclaim 문서, cgroup-v2 문서, KSM 문서
- **E2B** github.com/e2b-dev/infra `docs/ARCHITECTURE.md`, docs.e2b.dev
- **AWS** aws.amazon.com/bedrock/agentcore/pricing
- **GKE** agent-sandbox.sigs.k8s.io
- **기타 서비스**: Daytona, Modal, Vercel, Fly, Blaxel, OpenAI, Anthropic 공식 문서
- **AgentENV**: github.com/kvcache-ai/AgentENV
- **논문(arXiv)**
  - Tide 2609.40082
  - TenonAgent 2611.00051
  - AgentCgroup 2602.09345
  - AgentSysBench 2608.15127
  - Aries 2607.29069
  - CUA-Sandbox 2609.32750
  - LLM-in-Sandbox 2601.16206
  - TrEnv-X 2509.09525
  - Squeezy 2411.12893
- **논문(학회)**
  - HyperAlloc(EuroSys'25)
  - Firecracker(NSDI'20)

## 한계

- 서비스 문서는 공개된 내용만 담는다. 실제로 overcommit을 얼마나 하는지는 거의 쓰여 있지 않다(Modal, AgentENV, E2B flag만 있음).
- [조사] 표시 항목은 다시 확인하지 않았다. arXiv 논문 대부분은 초록이나 일부만 봤다.
- guest page cache가 얼마나 빨리 차오르는지를 잰 원문은 찾지 못했다.
