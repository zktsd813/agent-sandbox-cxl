> 이전 판(2026-12-01). 설명보다 우리 설계와의 비교가 중심이다. 논문 설명은 [README.md](README.md)가 기준이다.

# Demeter(SOSP '25)와 우리 설계 비교 (2026-12-01)

실험은 하지 않았다. 문서와 코드만 읽었다. 하드웨어, lock 파일, Codex는 쓰지 않았다.

**읽은 것**
- **Demeter 본문**: 17쪽 전부, 사용자가 준 ACM PDF로 읽었다.
- **Demeter artifact**: 저자가 Zenodo에 올린 것이다. 커널 patch, Cloud Hypervisor patch, 실험 harness를 읽었다.
- **이웃 연구**: 원문을 확인했다. 일부는 초록만 읽었다(6.1절 표의 마지막 열).
- **우리 쪽 코드**: guest kernel 소스와 설정, patch 0014·0015, Firecracker 소스

**Demeter 서지**
- *Demeter: A Scalable and Elastic Tiered Memory Solution for Virtualized Cloud via Guest Delegation*
- 저자: Junliang Hu, Zhisheng Hu, Chun-Feng Wu, Ming-Chang Yang (CUHK, National Yang Ming Chiao Tung University)
- SOSP '25, DOI 10.1145/3731569.3764801, CC BY 4.0

## 출처 표시

| 표시 | 뜻 |
|---|---|
| [논문 본문] | 논문 본문에서 직접 확인한 것. Demeter 본문은 내가 읽었다. 이웃 연구 본문은 하위 agent가 읽고 절 번호를 붙여 요약했고, 핵심 문장은 내가 원문에서 다시 대조했다 |
| [논문 본문: …] | 그 논문이 아니라 같은 저자의 다른 본문(학위논문, arXiv 예비판)에서 확인한 것 |
| [논문 초록·발표] | 초록, 공식 문서 |
| [코드 확인] | 내가 직접 읽은 코드나 설정 |
| [기존 문서] | 이 repo의 이전 측정과 조사 |
| [계산] | 코드 상수나 기존 수치로 산술만 한 값 |
| [추정] | 내 추론, 또는 원문으로 확인하지 않은 일반 지식 |

Demeter 본문을 인용할 때는 절 번호를 함께 쓴다(예: §3.2.1).

## 결론

**한 줄.** Demeter의 분업과 tier별 공급 수단은 가져올 수 있다. 그러나 Demeter의 page 관리 자체는 우리 workload에 맞지 않는다. 그리고 우리 설계의 두 메시지("더 달라", "돌려준다")와 VM 사이 DRAM 빌려주기는 이미 선행 연구가 있다. 새로 주장할 것은 무거운 일을 명령/대기 경계에 맞춰 하는 **시점 계약**과, 그것이 필요하다는 측정이다.

1. **Demeter는 오래 도는 process 하나의 익명 메모리를, VM마다 고정한 DRAM 몫 안에서 계속 맞바꾸는 시스템이다.**
   - 분업: guest가 tiering의 세 단계를 다 한다. 세 단계는 접근 추적, hotness 분류, 이동이다. hypervisor는 tier별 메모리 공급만 한다. [논문 본문 §1, §3.1]
   - 근거: hypervisor가 accessed bit로 추적하면 VM 전체 TLB를 비워야 한다. GUPS에서 guest 방식보다 2.5배 느렸다. [논문 본문 §2.3.1]
   - 수단은 셋이다. [논문 본문 §3.2, §3.3]
     - guest 안 PEBS 샘플
     - guest 가상 주소 범위 분류
     - page 맞바꾸기, 그리고 tier마다 둔 balloon
   - host가 VM 사이에 DRAM을 나누는 정책은 일부러 정하지 않았다. 실험은 VM마다 고정 비율이다. [논문 본문 §3.3, §7.3]
2. **Demeter의 page 관리는 우리 workload에 맞지 않는다.** 이유는 셋이다.
   - **process 하나의 익명 메모리만 본다.** [코드 확인] [논문 본문 §3.4.2]
     - 코드는 pid 하나를 등록받고, 다른 process의 샘플은 버린다.
     - 본문도 page cache는 다루지 않는다고 쓴다.
     - 우리 명령은 매번 새 process로 뜬다. DRAM을 쥔 사용자 page도 상당 부분이 page cache다. [기존 문서]
   - **자리 잡는 데 수 초 이상 걸린다.** [논문 본문 §3.2.1, §5.2.2] [계산]
     - 맞바꾸기는 주소 범위가 2 MiB까지 나뉜 뒤에야 시작한다.
     - 16 GiB VM이면 최소 7초다. 본문은 64 TiB 주소 공간에서 약 12초라고 쓴다.
     - 본문 실험에서 처리량은 처음 80초 동안 오른다.
   - **명령 중에 계속 돈다.** 우리는 명령 중 CPU를 아끼려 한다. Demeter는 명령이 도는 동안 샘플을 받고, 주기마다 분류하고, page를 맞바꾼다.
3. **가져올 것은 셋이다.**
   - **tier마다 guest NUMA node를 VM 전체 크기로 잡고, node마다 balloon을 두는 공급 방식** [논문 본문 §3.3, §5.2.1] [추정]
     - 우리 허용량을 실제로 강제할 가장 가까운 기성 수단이다.
     - 본문에서 node별 balloon은 한 개짜리 balloon보다 처리량이 68% 높았다. 한 개짜리 balloon은 느린 tier를 줄이라 해도 DRAM을 내준다.
     - 다만 방향을 뒤집는다. host가 목표를 정하는 대신, guest가 요청하고 대기 시작에 돌려준다.
   - **page 맞바꾸기** [논문 본문 §3.2.3] [추정]
     - 빈 DRAM page 없이 promotion할 수 있다.
     - 우리에게는 host 예산이 다 차서 허용량을 늘릴 수 없을 때만 필요하다.
   - **논증 세 개** [논문 본문]
     - hypervisor가 page를 옮기지 않아야 하는 이유: TLB flush 비용(§2.3.1)
     - swap보다 tiering이 나은 이유: 느린 tier도 fault 없이 load/store된다(§7.1)
     - 요청 남용 방어: tier별 token bucket(§7.3)
4. **가져오지 않을 것은 둘이다.** [추정]
   - **PEBS 추적.** 우리가 묻는 것은 "지난 sync 뒤 쓰였나"라는 예/아니오다. PEBS는 이것을 잘 답하지 못한다.
     - kernel이 대신 한 `read()` 복사를 보지 못한다.
     - cache에서 끝난 접근도 보지 못한다.
     - Firecracker는 guest에 PMU를 숨긴다.
   - **가상 주소 범위 분류.** process 하나 안에서만 뜻이 있고, page cache에는 쓸 수 없다.
5. **Demeter가 명령 중에 하던 일은 모두 대기 시작으로 옮길 수 있다.** [추정] [계산]
   - 옮길 것: 분류, 맞바꾸기, balloon 부풀리기.
   - 샘플 수집은 옮길 수 없다. 다만 대기 중에는 process가 돌지 않으니 비용도 없다.
   - 우리 대기 시작 작업의 비용 추정은 VM당 약 55~95 ms다(4.4절). LLM 대기 중앙값은 SWE 1.7초, RL 7.7초다. 대부분의 대기 안에 끝난다. [기존 문서] [계산]
6. **새로움** (6절)
   - **주장하면 안 되는 것**: 아래는 모두 선행 연구가 있다.
     - guest 배치 + host tier별 크기 (HeteroOS, Demeter, TierVM)
     - guest가 더 요청하고, host가 다른 VM의 빈 page를 거둬 준다 (HeteroOS, Hyper-V)
     - 쉬는 VM의 DRAM을 바쁜 VM에 주기 (TierVM, ESX, Hyper-V)
     - agent 단계에 맞춘 회수 (Tide)
   - **이번 검색에서 찾지 못한 것**:
     - 시점 계약: 두 tier VM에서 무거운 일을 모두 대기 시작에 몰고, 명령 중에는 허용량만 늘린다.
     - 그 덕분에 대기 중인 VM의 "쓰지만 지난 명령 뒤 안 쓴" DRAM까지 빌려준다.
     - 그 근거 측정
     - host 사이 EPT 재사용
7. **아직 답이 없는 것.** 셋 다 정하지 않았다.
   - 허용량을 무엇으로 강제할지
   - guest가 거짓으로 요청할 때 어떻게 막을지
   - 대기가 짧을 때 일괄 작업을 어떻게 끊을지

## 1. 용어

- **tier / FMEM / SMEM**: 빠른 메모리(DRAM)와 느린 메모리(CXL, Optane PMEM)를 층으로 나눈 것. Demeter 본문은 빠른 층을 FMEM, 느린 층을 SMEM이라 부른다.
- **demotion / promotion**: page를 DRAM에서 느린 tier로 / 느린 tier에서 DRAM으로 옮기는 일.
- **TMM (tiered memory management)**: Demeter 본문의 말. 어느 page를 어느 tier에 둘지 관리하는 일이다. 세 단계로 나눈다: 접근 추적, hotness 분류, 이동.
- **TMP (tiered memory provisioning)**: Demeter 본문의 말. VM에 tier별로 메모리를 얼마나 줄지 정하는 일.
- **gVA / gPA / hPA**: guest 가상 주소 / guest 물리 주소 / host 물리 주소.
- **EPT (Extended Page Table)**: gPA를 hPA로 바꾸는 표. guest page table과 합쳐 2단계 주소 변환이 된다.
- **TLB / TLB flush / TLB shootdown**
  - TLB는 주소 변환 cache다.
  - TLB flush는 page table을 바꾼 뒤 TLB의 낡은 변환을 지우는 일이다.
  - 다른 CPU의 TLB까지 지우게 하는 것이 TLB shootdown이다. 다른 CPU에는 IPI(CPU 사이 인터럽트)로 알린다.
- **INVEPT**: EPT로 만든 변환을 TLB에서 지우는 명령. VM 하나 전체를 지운다. gVA 하나만 지우는 명령(INVLPG 등)과 다르다.
- **accessed bit / idle page tracking / PG_idle**
  - accessed bit는 CPU가 page를 쓸 때 page table 항목에 켜는 비트다.
  - idle page tracking은 비트를 지우고 page에 PG_idle 표시를 켜 두는 Linux 기능이다. 다음에 볼 때도 PG_idle이면 "그 사이 안 쓰였다"고 본다.
- **PEBS (Processor Event-Based Sampling) / PMU / PMI**
  - PEBS는 정한 이벤트가 N번 날 때마다 그때의 데이터 주소를 메모리 버퍼에 적는 Intel CPU 기능이다. N을 sampling period라 한다.
  - PMU는 성능 계수기 장치다.
  - PMI는 버퍼가 찼을 때 나는 인터럽트다.
- **EPT-friendly PEBS**: guest가 PEBS를 쓰는 중에 EPT fault가 나도 안전하게 동작하는 PEBS. Demeter 본문은 PEBS version 5부터 된다고 쓴다.
- **range tree, split, decay**
  - range tree는 Demeter가 gVA 공간을 범위로 나눠 범위마다 샘플 수를 세는 자료구조다.
  - split은 많이 맞은 범위를 반으로 나누는 일이다.
  - decay는 주기마다 횟수를 반으로 줄이는 일이다.
- **맞바꾸기(exchange)**: page 두 개의 내용과 매핑을 서로 바꾸는 일. 빈 page 없이 두 tier 사이에서 page를 옮긴다.
- **migration entry**: page를 옮기는 동안 PTE 자리에 넣는 표시. 그 page를 건드린 thread는 옮기기가 끝날 때까지 잠든다.
- **`mmap_lock`, folio lock, LRU lock, anon_vma lock, PTE lock**: 순서대로 지키는 대상은 아래와 같다.
  - `mmap_lock`: process 주소 공간 구조
  - folio lock: page 하나
  - LRU lock: 회수용 page 목록
  - anon_vma lock: 익명 page의 역매핑 정보
  - PTE lock: page table 한 장
- **balloon / inflate / deflate**
  - balloon은 guest 안 driver가 page를 잡아 host에 넘겨 guest 메모리를 줄이는 장치다.
  - inflate(부풀리기)는 줄이기, deflate는 되돌리기다.
- **free page reporting**: guest가 빈 page 블록(기본 2 MiB)을 host에 알려, host가 그 backing을 버리게 하는 기능.
- **우리 설계의 말**
  - **허용량**: host가 VM 하나에 허락한 DRAM(guest node 0) backing의 양
  - **host 예산**: 한 host의 DRAM 중 VM들에게 나눠 줄 전체
  - **명령**: sandbox가 tool 명령을 실행하는 구간
  - **대기**: 다음 LLM 응답을 기다리는 구간
  - **sync**: 명령이 끝나 대기가 시작되는 시점

## 2. Demeter 정리 (본문 기준)

### 2.1 문제 제기 [논문 본문 §1, §2.3]

- 이전 VM tiering(HeteroOS, RAMinate, vTMM)은 hypervisor가 accessed bit로 접근을 추적한다. 이것을 hypervisor 방식이라 부른다. (§2.2)
- **hypervisor 방식은 TLB flush가 비싸다.** (§2.3.1)
  - hypervisor는 gVA를 모른다. 그래서 accessed bit를 지운 뒤 VM 전체 변환을 지우는 INVEPT를 써야 한다.
  - guest는 gVA를 알기 때문에 주소 하나만 지울 수 있다.
- **hypervisor는 PEBS를 쓸 수 없다.** (§2.3.2, §7.5)
  - PEBS 설정과 버퍼는 guest 전용이다.
  - 샘플 주소는 gVA라 hypervisor가 해석하려면 guest page table을 따라가야 한다.
- **"VM에서는 PEBS를 못 쓴다"는 이전 가정은 틀렸다고 쓴다.** 이 가정은 vTMM과 Memstrata가 했다. (§2.3.2)
  - 예전에는 PEBS 기록 중 EPT fault가 나면 기계가 잘못될 수 있었다. PEBS version 5부터 이 문제가 없다.
  - PEBS 버퍼는 guest가 정한 gPA에 있고, VM 전환 때 하드웨어가 바꿔 끼운다. 그래서 VM 사이에 샘플이 새지 않는다.
- **guest 안에서 기존 tiering을 그대로 돌리면 VM 수만큼 비용이 쌓인다.** (§2.3.2, 그림 2) VM 9대, 36코어에서 각 방식이 쓴 core 수는 아래와 같다.
  - guest TPP: 4.5개 넘음
  - Memtis: 약 1.25개
  - Demeter: 0.2개 안

**TLB flush 측정** (§2.3.1, 표 1). 조건: GUPS, 작업 크기 126 GiB, thread 36, DRAM 36 GiB, PMEM 무제한.

| 방식 | 주소 하나 flush 수 | VM 전체 flush 수 |
|---|---:|---:|
| hypervisor 방식 (TPP-H) | 6,229만 | 2,021만 |
| guest TPP | 1,771만 | 0 |
| Demeter | 931만 | 0 |

같은 실행의 걸린 시간은 TPP-H 896초, guest TPP 354초, Demeter 300초다.

### 2.2 설계 [논문 본문 §3]

**분업** (§3.1)
- guest: TMM 세 단계를 모두 한다. guest kernel module(`demeter.ko`)이 맡는다.
- hypervisor: TMP만 한다. balloon driver(`balloon.ko`)와 Cloud Hypervisor가 맡는다.
- application은 고치지 않는다.

**접근 추적: EPT-friendly PEBS** (§3.2.2)
- load 지연 이벤트(`MEM_TRANS_RETIRED.LOAD_LATENCY`) 하나를 쓴다.
  - 지연 문턱 "64 ns"를 넘는 load만 샘플한다. cache hit를 거르기 위해서다. 그 기계에서 cache hit는 53.6 ns, local DRAM은 68.7 ns였다.
  - 한 이벤트로 DRAM과 느린 tier를 함께 본다.
- sampling period는 4,093으로 고정한다. 주기를 바꾸면 버퍼가 넘쳐 PMI가 잦아진다고 쓴다.
- 샘플은 process가 CPU에서 내려갈 때(context switch) 버퍼에서 비운다. 수집 전용 thread가 없다.
- 샘플의 gVA를 물리 주소로 바꾸지 않고 바로 분류에 넣는다.

**hotness 분류: gVA 범위** (§3.2.1, 그림 4, 5)
- 근거: page allocator가 지역성을 흩뜨리므로 gPA보다 gVA에 지역성이 남는다. DAMON으로 LibLinear를 찍어 보였다.
- heap 범위(`start_brk`부터)와 mmap 범위(`mmap_base`까지)에서 시작한다. 코드·데이터·stack은 뺀다.
- 0.5초 epoch마다 아래를 한다.
  - 이웃 둘보다 확실히 많이 맞은 범위를 반으로 나눈다. 문턱은 τ_split = 15이고, vCPU 수를 곱한다.
  - 2 MiB 아래로는 나누지 않는다.
  - 모든 횟수를 반으로 줄인다.
  - 이웃 횟수가 0까지 줄고 split이 τ_merge번 지나면 합친다.
- 순위는 크기당 횟수로 매기고, 빠른 tier 용량만큼 위에서부터 고른다. 같으면 새로 생긴 범위를 앞에 둔다.
- 64 TiB 주소 공간에서 2 MiB 크기의 뜨거운 곳까지 split 약 24번, 약 12초가 걸린다고 쓴다.

**이동: 균형 맞바꾸기** (§3.2.3)
1. 뜨거운 범위에서 느린 tier에 있는 page m개를 page table을 따라 모은다.
2. 가장 차가운 범위에서 빠른 tier에 있는 page를 정확히 m개 모은다.
3. 짝을 지어 매핑을 풀고, 내용을 맞바꾸고, 다시 매핑한다. "batch로 해서 lock과 TLB flush를 줄인다"고 쓴다.
- 장점: 임시 page가 없어 메모리 압박이 없다. 그래서 kswapd 회수와 연쇄 demotion도 없다.

**공급: double balloon** (§3.3)
- tier마다 guest NUMA node를 하나씩 ACPI 표로 보이고, 거리 값으로 성능 차이를 알린다.
- node마다 balloon을 하나 둔다. page 단위로 부풀리고 줄인다. node 최대 크기는 VM 전체 메모리의 100%다.
  - 그래서 DRAM만 쓰는 구성부터 느린 tier만 쓰는 구성까지 오갈 수 있다.
  - 낮은 등급 VM은 overcommit하고 높은 등급 VM은 넉넉히 주는 데 쓸 수 있다고 쓴다.
- virtio, workqueue, epoll로 비동기로 돈다.
- **QoS 정책은 일부러 정하지 않았다.**
  - stats queue로 tier별 사용량, 접근 패턴, 압박 지표를 host에 내보낸다.
  - 이것을 쓰는 정책 설계는 앞으로의 과제로 남겼다.

### 2.3 평가 [논문 본문 §5]

**설정** (§5.1)
- Xeon 8360Y(Ice Lake) 36코어 2소켓. 소켓당 DDR4 128 GiB와 Optane PMem 200 512 GiB. hyper-threading 끔, 주파수 고정.
- VM: vCPU 4, 16 GiB, 빠른 tier 1/5.
- CXL은 진짜 장치가 아니다. Pond 방식대로 원격 NUMA DRAM(128 GiB)으로 흉내 냈다(§5.5).
- 비교 대상
  - guest 안에서 도는 TPP, Nomad, Memtis
  - hypervisor 방식 TPP-H: TPP의 accessed bit 훑기를 KVM MMU notifier에 붙였다
- workload 7개: btree, Silo, bwaves, XSBench, graph500, PageRank, LibLinear. 부품 실험에는 GUPS를 쓴다.

**결과.** 각 행의 조건이 다르므로 한 행씩 읽는다.

| 실험 | 조건 | 결과 |
|---|---|---|
| balloon (§5.2.1, 그림 6) | VM 9대 GUPS, 빠른 tier 1/5 | node별 balloon이 한 개짜리 virtio balloon + TPP보다 처리량 68% 높다. 고정 할당과 비슷하다 |
| 관리 CPU 시간 (§5.2.2, 그림 7) | VM 9대 GUPS, CPU 초 합 | Demeter: 추적 3초, 분류 12초, 맞바꾸기 27초. 추적은 Memtis(49초)의 1/16이다 |
| 추적 방식 비용 (§5.2.3, 표 3) | VM 9대 GUPS, 126 GiB, DRAM만. 켠 것과 끈 것의 차이 | CPU 비율: PEBS 0.64%, accessed bit 훑기 3.08%, PML 14.61% |
| 실제 workload (§5.3, 그림 10) | VM 1·5·9대 | 최대 2.2배 빠르다. 다음으로 좋은 TPP보다 기하평균 28% 빠르다 |
| hypervisor 방식과 비교 (§5.4) | VM 9대. guest 방식은 DRAM 합 28.8 GiB(VM마다 고정). TPP-H는 36 GiB를 VM 사이에 마음대로 나눈다 | 7개 중 6개에서 Demeter가 빠르다. PageRank만 60% 느리다. 기하평균 16% 빠르다 |
| CXL 흉내 (§5.5, 그림 11) | 원격 DRAM | 뜨거운 곳이 뚜렷한 Silo, LibLinear, XSBench에서 TPP보다 10% 이상 빠르다 |

- 민감도(§5.2.4): split 주기가 5초를 넘거나 0.5초보다 짧을 때만 크게 나빠진다. split 문턱이 17을 넘어도 그렇다.
- 처리량은 처음 80초 동안 오른다(그림 8).

### 2.4 본문이 인정한 한계 [논문 본문]

- **page cache를 다루지 않는다** (§3.4.2).
  - page cache는 kernel이 물리 주소로 관리해서 gVA 범위에 들어오지 않는다.
  - "느린 tier에 두기만 해도 I/O보다 낫다"고 쓴다.
- huge page 안의 치우침은 다루지 않는다. 최소 단위가 2 MiB다 (§3.4.1).
- 실험은 고정 비율이다 (§7.3).
  - 실제 배포에서는 tier별 상한을 두라고 쓴다.
  - deflate 요청을 되풀이하는 공격과 위조 통계는 token bucket으로 막으라고 쓴다.
- vTMM 비판 (§7.6)
  - vTMM은 "PML로 바뀐 page-table page만 훑는다"고 한다. Demeter는 평가 하드웨어에서 이것이 안 된다고 쓴다. PML은 VM 전체에 켜져 page-table page와 데이터 page를 가리지 못한다.
  - 표 3에서 PML 추적은 accessed bit 훑기의 4.7배 비쌌다.

### 2.5 코드로 확인한 것 [코드 확인]

Zenodo artifact(record 16912877)의 동작이다. 본문이 말하지 않은 범위 제한과, 본문과 다른 곳이 있다.

**추적 범위**
- 대상은 sysfs로 등록한 pid 하나다.
  - 등록하면 2초 잠든 뒤 추적을 시작한다.
  - 실행 스크립트는 대상 칸 0번만 쓴다.
- perf 이벤트는 그 task에만 붙고 자식이 물려받는다. 하지만 tgid가 다른 샘플은 버린다. 그래서 **자식 process는 보이지 않는다.**
- 사용자 모드만 샘플한다(`exclude_kernel`). kernel이 대신 한 복사(`read()`)는 보이지 않는다.
- **첫 맞바꾸기까지 걸리는 시간** [계산]
  - 시작 범위 폭은 guest RAM의 2배다. guest RAM에는 balloon page도 들어간다. driver가 managed page 수를 줄이지 않기 때문이다.
  - 그래서 balloon을 켠 16 GiB VM이면 시작 범위가 64 GiB이고, 2 MiB까지 15번 나뉘어야 한다.
  - 한 범위는 0.5초에 많아야 한 번 나뉜다. 순위와 맞바꾸기는 그 차례에 나뉨이 있고, 가장 작은 범위가 2 MiB 이하일 때만 돈다.
  - 그래서 첫 맞바꾸기까지 최소 7~7.5초에, 등록 대기 2초가 더 붙는다.

**맞바꾸기 경로의 잠금과 flush**

| 단계 | 잡는 것 | 영향 |
|---|---|---|
| 순위 매기기와 후보 격리 (policy kthread) | `mmap_lock` 읽기 잠금을 끝까지 잡는다. 그 안에서 모든 범위의 VMA를 4 KiB씩 `follow_page`로 걷는다. folio마다 LRU lock을 인터럽트를 끈 채 잡는다 | 같은 process의 `mmap`·`munmap`·`brk`가 기다린다 [추정] |
| 맞바꾸기 (migration kthread, `MIGRATE_SYNC`) | 두 folio의 folio lock(기다림), anon_vma 읽기, PTE lock | 그 page를 건드린 thread는 migration entry에서 잠든다 [추정: kernel 일반 동작] |
| TLB | `try_to_migrate(folio, 0)`: batch flag가 없어 **PTE마다 바로 flush**한다. 짝마다 최소 2번이다 | 그 process를 돌린 다른 vCPU에 IPI가 간다 [추정] |
| 내용 | 두 page를 kmap하고 8바이트씩 제자리에서 swap한다. 임시 page가 없다 | — |
| EPT | 바꾸지 않는다. host는 모른다 | INVEPT가 없다 |

- 익명이 아닌 folio는 blacklist에 넣고 128번 건너뛴다.
- 짝이 모자라 남은 folio는 옮기지 않는다(`FIXME`).
- 실험 guest는 `transparent_hugepage=never`로 부팅한다. 그래서 익명 folio는 모두 4 KiB다.

**balloon**
- 기본 `virtio_balloon`은 막고 자체 driver를 쓴다.
- 목표는 virtio 설정 공간에 있는 두 값이다. host가 부팅 인자 또는 `vm.resize` API로 정한다.
- 실험 harness는 `resize`를 부르지 않는다. 목표는 부팅 때 값 그대로다.
- guest가 DRAM을 더 달라고 하는 경로는 없다.
- 메모리가 부족해지면(OOM) 느린 tier balloon을 1 MiB 줄인다.
- 부풀리기
  - 1 MiB씩 할당해 PFN을 보내고, host의 확인을 기다린다.
  - 할당에 `__GFP_THISNODE`가 없다. 그래서 그 node가 차 있으면 다른 node의 page가 들어갈 수 있다.
- free page reporting은 협상만 하고, 처리 함수는 `TODO`다.

**host 쪽 준비**
- KVM patch가 guest에 adaptive PEBS를 다시 연다.
  - upstream은 이것을 막아 두었다. 이유는 셋이다: 기능이 깨져 있다, guest가 host LBR을 읽을 수 있다, event filter를 우회할 수 있다.
  - 본문의 격리 논증(§2.3.2, §7.3)은 PEBS 버퍼만 다룬다. LBR 문제는 다루지 않는다.
- 우리 Firecracker 1.17은 CPUID leaf 0xA를 0으로 만들어 guest에 PMU를 숨긴다.

**본문과 다른 곳**

| 항목 | 본문 | 코드 |
|---|---|---|
| 범위 합치기 | 있다 (τ_merge) | 없다 |
| 맞바꾸기 flush | batch로 줄인다 | PTE마다 바로 한다. "TODO: batching" 주석이 있다 |
| 샘플 이벤트 | load 지연 하나 | 모든 store도 65,535번에 1번 샘플한다 |
| 지연 문턱 | 64 ns | 기본값 60. 이 레지스터의 단위는 core cycle로 알고 있다 [추정: Intel 문서 일반 지식] |
| 막 나뉜 범위 | 같은 빈도면 앞에 둔다 | 순위 꼭대기에서 잘라 내는 규칙이 더 있다 |

Demeter를 인용할 때는 본문을 쓰고, 동작을 따질 때는 코드를 본다.

## 3. workload가 다르다

| 항목 | Demeter 평가 [논문 본문 §5] | 우리 sandbox [기존 문서] |
|---|---|---|
| VM | vCPU 4, 16 GiB. 빠른 tier 1/5로 고정 | vCPU 8 (11-30 측정). node 0 크기는 설계에서 대기마다 바뀐다 |
| 메모리를 쓰는 것 | 오래 도는 process 하나 | 명령마다 새 process. 명령의 36~45%는 탐색 명령이다 |
| 메모리 종류 | 익명 heap·mmap | 11-30 측정에서 줄어든 node 0 DRAM의 대부분이 page cache였다 |
| 활동 | 끝날 때까지 계속 메모리를 쓴다 | 일하는 시간은 전체의 3~10%다(Terminal-Bench는 36%). LLM 대기 중앙값은 SWE 1.7초, RL 7.7초다 |
| 목표 | 고정 DRAM 몫 안에서 hit를 늘린다 | 쉬는 VM이 쥔 DRAM을 줄여 다른 VM에 빌려준다 |

- 이 차이가 4절의 판단을 정한다.
- Demeter는 "빠른 tier 몫이 고정일 때 무엇을 넣을까"를 푼다.
- 우리는 "지금 이 VM이 DRAM을 얼마나 쥐어야 하나"를 푼다.

## 4. 단계별 비교: 무엇을 가져오고 무엇이 다른가

### 4.1 우리 설계 (만들지 않음)

- guest가 어느 page를 DRAM(node 0)에 둘지 정한다. host는 VM마다 허용량을 host 예산 하나에서 정한다.
- host는 guest page를 몰래 옮기지 않는다.
- 메시지는 둘이다.
  - **더 달라**: 예산이 허락하면 바로 승인한다. page는 옮기지 않는다.
  - **돌려준다**: guest가 빈 page를 알리면 허용량이 준다.
- sync에서 guest가 아래를 몰아서 한다.
  1. 지난 명령 뒤 쓰이지 않은 node 0 page를 센다 (idle 표시, patch 0014)
  2. 그 page를 node 1(CXL)로 demotion한다
  3. 지난 명령이 쓴 node 1 page를 promotion한다
  4. 비운 자리를 돌려준다

**설계 근거** (11-30, 16대, 600초, 두 host) [기존 문서]
- VM마다 node 0 크기를 고정한 Linux tiering에서, 대기 중인 VM이 host DRAM의 63~70%를 쥐었다.
- 쉰 지 2초에 센 node 0 사용자 page의 78~81%는 직전 명령 뒤 쓰이지 않았다. VM당 42~84 MiB다.
- 다른 VM의 DRAM이 노는데도 일하는 VM의 새 할당 66 GiB가 CXL로 갔다(node 0 = WSS 30% 조건).
- 명령마다 node 0을 전부 비우면 host DRAM이 6~17% 준다. 대신 무거운 명령이 2~10% 느려진다.

### 4.2 단계별 비교

| 단계 | Demeter [논문 본문] | 우리 설계 | 판단 [추정] |
|---|---|---|---|
| 접근 추적 | PEBS load 샘플. 대상 process가 도는 동안 계속. 9대 GUPS에서 CPU 3초 | sync 때 idle 표시를 한 번 본다. node의 LRU에 있는 모든 사용자 page가 대상이다. 한 번에 약 3 ms [기존 문서] [계산] | **우리 방식이 맞다.** 묻는 것이 "쓰였나"다. PEBS는 kernel 복사, cache hit, 새 process를 놓친다 |
| hotness 분류 | gVA 범위를 빈도로 줄 세워, 고정 용량만큼 고른다 | 줄 세우지 않는다. "쓰였다 / 안 쓰였다" 두 묶음이다 | **가져오지 않는다.** 용량이 고정이 아니고, page cache는 gVA 범위에 없다. 단, 예산이 찼을 때 쓰인 page 사이의 순서는 필요하다 |
| 이동 | 균형 맞바꾸기, 명령 중에. 9대 GUPS에서 CPU 27초로 세 단계 중 가장 크다 | sync에서 먼저 demotion, 다음 promotion (`migrate_pages`, batch flush) | **조건부로 가져온다.** 먼저 비우므로 보통은 짝이 필요 없다. 허용량을 늘릴 수 없을 때만 맞바꾼다 |
| 공급 | node마다 balloon. host가 목표를 정하고, 실험에서는 고정이다. 정책 없음 | guest가 "더 달라"로 허용량을 늘리고, sync에서 돌려준다. host 예산 하나 | **틀을 가져오고 방향을 뒤집는다.** node를 VM 전체 크기로 잡고 node별로 강제한다. 목표는 guest 요청과 sync가 바꾼다 |

**추적을 더 따지면**
- Demeter는 accessed bit가 비싸다고 한다(§2.3.1). 그 비용은 두 가지에서 온다. [논문 본문] [추정: 우리에게 적용]
  - 실행 중에 계속 비트를 지우고 다시 보며 TLB를 비운다.
  - hypervisor는 gVA를 몰라 VM 전체 flush를 쓴다.
- 우리 idle 표시는 다르다. [추정: kernel 동작]
  - guest 안에서, 대기 중에 한 번만 비트를 지운다.
  - x86에서는 지울 때 TLB를 비우지 않는다(`ptep_clear_young_notify`). 대신 TLB에 남은 변환으로 한 접근은 놓칠 수 있다.
  - 명령마다 process가 새로 뜨므로 영향은 작다고 본다. 오래 사는 daemon이 있으면 확인해야 한다.
- PEBS가 놓치는 것 [코드 확인] [논문 본문 §3.2.2]
  - kernel 모드 접근: `read()`로 page cache를 읽는 복사
  - 지연 문턱 아래의 접근, 곧 cache에서 끝난 접근
  - 대상이 아닌 process
  - 4,093번에 1번이라 드물게 쓰인 page
- PEBS는 promotion 순서를 정하는 보조로만 검토할 수 있다. 그것도 Firecracker가 PMU를 보여 주고, adaptive PEBS의 보안 문제를 받아들여야 가능하다.

**공급을 더 따지면**
- 본문 그림 6은 node별 제어가 필요하다는 근거다. 한 개짜리 balloon은 느린 tier를 줄이라 해도 DRAM page를 내준다. 우리도 node 0만 골라 돌려줘야 한다. [논문 본문 §5.2.1]
- **허용량 강제는 아직 빈칸이다.** [추정]
  - free page reporting으로만 돌려주면, guest는 그 page를 host에 묻지 않고 다시 쓴다.
  - host는 EPT fault를 거절할 수 없다. 그래서 허용량을 넘는 것을 막지 못한다.
  - Demeter식 node별 balloon은 몫 밖의 page를 guest allocator에서 빼 둔다. 그래서 강제된다.
- 11-30 오전 실행이 이미 balloon 방식이었다. sync마다 node 0의 빈 page를 balloon으로 잡고, 다음 명령에 풀었다. [기존 문서]
  - 16대·4분에 guest balloon 12.5~26.1초, host 버리기 4.7~8.3초가 들었다.
  - 경계 처리가 늦어 명령 시작이 합해 0.6~3.3초 늦었다.
  - 잡은 page의 대부분은 host가 DRAM을 붙인 적 없는 page였다. host가 실제로 쥔 page만 잡으면 줄일 수 있다.
- 우리 "더 달라"는 Demeter가 말한 deflate 요청과 같은 모양이다. 본문의 token bucket 방어가 그대로 필요하다. [논문 본문 §7.3]

### 4.3 대기 시작으로 옮기기

| Demeter 작업 | Demeter에서 도는 때 [논문 본문] [코드 확인] | 대기 시작으로 옮기나 [추정] |
|---|---|---|
| 샘플 수집 | 대상 process가 도는 동안 | 옮길 수 없다. 대기 중에는 process가 돌지 않아 비용도 없다 |
| 샘플 비우기 | context switch 때 | 처리만 대기로 미룰 수 있다 |
| 범위 나누기, 순위 매기기 | 0.5초마다 | 옮길 수 있다. `mmap_lock`을 잡아도 다툴 thread가 없다 |
| 맞바꾸기 | 나뉨이 있는 차례마다 | 옮길 수 있다. migration entry에서 잠들 thread가 없다 |
| balloon 부풀리기·줄이기 | host가 목표를 바꿀 때 | 부풀리기는 sync에, 줄이기는 "더 달라" 승인 때 |

**대기 시작에는 page 옮기기도 싸다.** [추정: kernel 동작] [기존 문서]
- 대기 시작에는 명령 process가 대부분 끝나 있다. node 0에 남은 사용자 page는 주로 어느 process에도 매핑되지 않은 page cache다.
- 매핑되지 않은 page는 옮길 때 PTE를 바꾸지 않는다. 그래서 TLB flush도 없다.

### 4.4 sync 한 번의 비용 추정 [계산]

| 작업 | VM 하나, sync 한 번 | 근거 |
|---|---|---|
| idle 세기 | 약 3 ms | 경계 251번에 guest kernel 0.81초 [기존 문서] |
| demotion | 11~22 ms | 안 쓰인 node 0 page 42~84 MiB(11-30 오후)를 DSA 복사 속도로 나눴다. DSA는 DRAM→CXL 1 GiB에 271 ms였다(11-24 측정) [기존 문서] |
| 돌려주기 (balloon) | guest 39~51 ms + host 12~19 ms | 11-30 오전 실행(vCPU 1~4, 240초)의 합계를 경계 수로 나눴다 [기존 문서] |
| promotion | 재지 않았다 | — |
| 합 (promotion 뺌) | 약 55~95 ms | — |

- 이 합은 서로 다른 실행의 값을 더한 것이다. 한 실행에서 잰 값이 아니다.

- LLM 대기 중앙값은 SWE 1.7초, RL 7.7초다. [기존 문서]
- 그러니 대부분의 대기 안에 끝난다. 다만 SWE 대기의 절반은 2초 미만이다. 다음 명령이 오면 batch 사이에서 멈출 수 있어야 한다. [추정]

### 4.5 정하지 않은 것

- 허용량을 무엇으로 강제할지: node별 balloon, reporting + guest 쪽 상한, virtio-mem.
- 공정성과 남용 방어: 가중치, 상한, 요청 속도 제한.
- 대기가 짧을 때 일괄 작업을 끊는 방법.
- host 예산이 찼을 때, 쓰인 page 가운데 무엇을 DRAM에 둘지.

## 5. 리뷰어가 물을 것

질문마다 지금 할 수 있는 답과, 답에 필요하지만 아직 없는 근거를 적었다.

| # | 질문 | 지금 할 수 있는 답 | 아직 없는 근거 |
|---|---|---|---|
| 1 | "HeteroOS와 TierVM이 이미 했다. guest가 tiering하고, host가 요청이나 활동에 따라 VM 사이 DRAM을 나눈다. 무엇이 새로운가?" | 시점이다. 결정을 명령/대기 경계에 묶고, 명령 중에는 page를 옮기지 않는다. HeteroOS는 최소량을 넘을 때만 움직이고, TierVM은 counter로 활동을 추정해 64 MB 범위를 옮긴다 [논문 본문: 각 논문] | TierVM식 활동 추정과 경계 맞춤을 같은 host DRAM에서 견준 실측 |
| 2 | "Demeter에 host 정책만 얹으면 되지 않나?" | Demeter는 pid 하나의 익명 메모리만 보고, 자리 잡는 데 수 초 이상 걸린다. page cache는 본문도 범위 밖이라고 쓴다 [코드 확인] [논문 본문 §3.4.2] | 우리 workload에서 Demeter식 추적이 놓치는 page 비율 |
| 3 | "Demeter §2.3.1은 accessed bit 추적이 비싸다고 했다. 왜 accessed bit를 쓰나?" | 비싼 것은 실행 중에 계속 지우고, hypervisor가 VM 전체 flush를 쓸 때다. 우리는 guest 안에서 대기 중에 한 번, flush 없이 본다. 한 번에 약 3 ms다 [추정] [기존 문서] | TLB에 남은 변환 때문에 놓치는 접근이 있는지 |
| 4 | "Demeter §5.4에서는 VM 사이에 DRAM을 마음대로 나누는 TPP-H(36 GiB)가 고정 몫 guest 방식(28.8 GiB)에 졌다. 빌려주기가 필요한가?" | 그 패배는 host 추적의 flush 비용 탓이다. 그 workload는 쉬지 않는다. 우리 VM은 대부분 쉬고, 고정 몫에서 쉬는 VM이 DRAM의 63~70%를 쥔다 [논문 본문] [추정: 해석] [기존 문서] | 고정 몫 + guest tiering과 빌려주기를 같은 DRAM에서 견준 실측 |
| 5 | "Tide가 agent microVM에서 단계에 맞춘 회수를 이미 했다" | Tide는 tier가 하나이고(swap과 버리기), VM 사이 예산이 없고, harness를 고쳐야 한다. Tide는 balloon 목표에 "안전한 값이 없다"고 한다. 우리 "더 달라"는 할당할 때 허용량을 늘리므로 이 지적에 답한다 [논문 본문: Tide] | "더 달라"의 승인 지연. swap 방식과 견준 실측 |
| 6 | "대기 시작 일괄 작업이 다음 명령을 늦추지 않나?" | sync 한 번이 약 55~95 ms로 추정된다. 대기 중앙값은 1.7~7.7초다(4.4절) [계산] | 끊기를 넣은 뒤 다음 명령 시작 지연 실측 |
| 7 | "대기마다 비우면 다음 명령이 느려진다(2~10%)" | 지난 명령이 쓴 page는 남기거나 promotion한다. hot page의 46~95%는 예전 step에서도 쓴 page였다 [기존 문서] | 그 규칙을 넣은 뒤 무거운 명령 지연 |
| 8 | "허용량을 어떻게 강제하나? guest가 거짓으로 요청하면?" | 아직 답이 없다(4.5절). 선례는 있다 [논문 본문: 각 논문] [논문 초록·발표: Hyper-V] | 강제 수단과 공정성 규칙 |
| 9 | "대기 중에는 swap이나 압축이면 되지 않나?" | CXL은 load/store로 바로 읽혀 fault가 없다. Demeter §7.1도 이것을 tiering의 장점으로 든다 [논문 본문] | swap·zswap과 견준 실측 |
| 10 | "하드웨어 tiering(Flat Memory Mode, Memstrata)이면 되지 않나?" | 우리 서버에는 그 하드웨어가 없다. 또 local과 CXL line이 1:1로 짝지어져, 쉬는 VM의 DRAM은 같은 짝의 상대 line에게만 넘어간다 [논문 본문: Memstrata §3.1] [추정: 해석] | — |

8번의 선례
- HeteroOS: 가중 DRF
- Hyper-V: memory weight와 buffer
- ESX: share와 idle memory tax
- Demeter: tier별 상한과 token bucket

## 6. 이웃 연구와 새로움

### 6.1 한눈에

| 연구 | guest가 배치? | VM 사이 fast memory 재분배? | guest가 더 요청? | 단계·대기 개념 | 읽은 것 |
|---|---|---|---|---|---|
| Demeter (SOSP '25) | 예 | 없음 (고정 비율, 정책은 과제) | 없음 | 없음 | 본문, 코드 |
| HeteroOS (ISCA '17) | 예 | 예 (balloon, 가중 DRF) | **예** | 없음 | 저자 학위논문 4장 |
| TierVM (SoCC '25) | 예 (100 ms마다) | **예** (활동 VM에 DRAM, 쉬는 VM은 CXL 쪽으로) | 힌트만 | 피크·비피크 | 본문 |
| Memstrata (OSDI '24) | 아니오 (guest 모름) | 예 (10초마다) | 아니오 | 없음 | 본문 |
| vTMM (EuroSys '23) | 아니오 (host가 옮김) | 예 (예비판: 처음 몫의 75~125%) | 아니오 | 없음 | 예비판 본문, 초록 |
| vtism (SYSTOR '25) | guest와 host가 함께 분류 | 초록에 없음 | 초록에 없음 | 초록에 없음 | 초록 |
| Tide (arXiv 2609.40082) | tier 없음 | 없음 | 없음 | **예** (모델 대기, tool 종료) | 본문 |
| Hyper-V Dynamic Memory | tier 없음 | 예 | **예** (committed memory 보고) | 없음 | 공식 문서, Linux driver |
| VMware ESX (OSDI '02) | tier 없음 | 예 (쉬는 메모리에 세금) | 아니오 | 없음 | 본문 |

### 6.2 연구별 요점

- **HeteroOS** (Kannan 외, ISCA '17) [논문 본문: 저자 학위논문 4장]
  - ISCA 본문은 받지 못했다. 1저자 박사논문 4장(같은 연구)을 읽었다.
  - guest가 fast/slow node에 page를 놓는다. I/O가 끝난 page cache는 곧바로 slow tier로 옮긴다.
  - guest가 최소 fast memory를 다 쓰면 balloon driver가 VMM에 더 요청한다. VMM은 다른 VM의 balloon을 부풀려 그 종류의 빈 page를 거둔다. 요청이 겹치면 가중 DRF로 나눈다.
  - Xen 위에서 slow memory를 흉내 냈고, DRF 실험은 VM 2대였다.
  - Demeter는 HeteroOS를 "GPT 갱신을 trap하는 hypervisor 방식"으로 분류하고, guest 요청 balloon은 언급하지 않는다. [논문 본문: Demeter §2.2]
- **TierVM** (Xing 외, SoCC '25) [논문 본문]
  - host가 L3 miss counter와 CPU 사용률로 VM이 "활동 중"인지 "거의 쉼"인지 본다. 활동 VM에 DRAM을 더 두고, 쉬는 VM은 CXL 쪽으로 바꾼다(§4.1).
  - 64 MB guest 물리 범위를 host가 옮긴다. guest는 그 범위의 NUMA 소속만 바꾼다(dyno-NUMA).
  - guest는 DAMON 등으로 100 ms마다 page 단위 tiering을 한다.
  - guest는 힌트만 보낸다. 결정은 host가 한다.
- **Memstrata** (Zhong 외, OSDI '24) [논문 본문]
  - 하드웨어 Flat Memory Mode 위에서, host가 guest 모르게 10초마다 VM 사이 전용 DRAM을 맞바꾼다.
  - 판단은 VM별 counter와 random forest로 한다. 한 번에 VM page의 10%까지만 옮긴다.
  - guest 협조는 열린 과제로 남겼다.
- **vTMM** (Sha 외, EuroSys '23) [논문 본문: 예비판 HMM-V] [논문 초록·발표]
  - host가 guest page table을 추적하고 page를 옮긴다. guest module이 page-table page 목록을 넘기고, PML로 바뀐 것만 다시 훑는다.
  - 예비판에 이미 VM 사이 DRAM pool이 있다. VM마다 처음 몫의 75~125% 안에서 늘고 준다.
  - Demeter는 PML 방법이 실제 하드웨어에서 안 된다고 반박한다(2.4절). 어느 쪽이 맞는지는 확인하지 않았다.
- **Tide** (Wu 외, arXiv 2609.40082) [논문 본문]
  - agent microVM에서 모델 대기에는 harness 메모리를 swap으로 내보내고, tool이 끝나면 그 메모리를 버린다.
  - harness를 고쳐 단계를 알린다.
  - tier도, VM 사이 예산도 없다.
  - balloon이나 virtio-mem으로 크기를 바꾸는 방식에는 "안전한 목표가 없다"고 쓴다(§2.2).
- **Hyper-V Dynamic Memory** [논문 초록·발표: Microsoft 문서] [코드 확인: Linux `hv_balloon.c` v6.6]
  - guest가 committed memory로 수요를 1초에 많아야 한 번 보고한다.
  - host는 hot-add나 balloon 줄이기로 메모리를 준다.
  - 수요가 낮은 VM에서 높은 VM으로 옮긴다.
- **VMware ESX** (Waldspurger, OSDI '02) [논문 본문]
  - 쉬는 page를 표본으로 잰다. 기본은 30초에 100 page다.
  - 쉬는 메모리가 많은 VM에서 balloon으로 먼저 거둔다. 기본 세율은 75%다.

### 6.3 주장해도 되는 것과 안 되는 것

**주장하면 안 되는 것**

| 주장 | 먼저 한 연구 |
|---|---|
| guest가 배치를 정하고 host는 tier별 크기만 정한다 | HeteroOS, Demeter, TierVM |
| tier마다 balloon을 둔다 | HeteroOS, Demeter |
| guest가 fast memory를 더 요청하고, host가 다른 VM의 빈 page를 거둬 준다 | HeteroOS. 단일 tier로는 Hyper-V |
| 쉬는 VM의 DRAM을 바쁜 VM에 준다 | TierVM, ESX, Hyper-V |
| 한 host에서 VM 사이 DRAM을 다시 나눈다 | Memstrata, vTMM 예비판, HeteroOS, TierVM |
| agent microVM에서 모델 대기와 tool 종료에 맞춰 회수한다 | Tide |
| I/O가 끝난 page cache를 곧바로 slow tier로 옮긴다 | HeteroOS |
| 두 tier 사이 page 맞바꾸기 | Demeter, Memstrata, vTMM. Nimble(ASPLOS '19)도 있다 [추정: 원문 확인 안 함] |
| CXL을 CPU 없는 guest NUMA node로 보인다 | Pond [추정: 이번에 원문 확인 안 함] |
| hypervisor가 page를 옮기지 않아 TLB flush를 피한다 | Demeter |

**이번 검색 범위에서 찾지 못한 것** ("우리가 아는 한"을 붙인다)
1. **시점 계약.** 두 tier VM에서 tiering의 무거운 일 전부를 agent의 대기 시작 한 시점에 몬다. 무거운 일은 세기, demotion, promotion, 돌려주기다. 명령 중에는 허용량만 늘리고 page는 옮기지 않는다.
   - 가장 가까운 것은 셋이다.
     - Tide: 같은 경계를 쓴다. 단일 tier, swap이다.
     - HeteroOS: 요청으로 움직인다. 경계가 없다.
     - TierVM: 활동 추정으로 움직인다. 시간 척도가 거칠다.
2. **쓰지만 안 쓴 page까지 비워 빌려주기.** HeteroOS와 Hyper-V가 거두는 것은 이미 빈 page다. ESX와 TierVM은 거두지만, 신호가 수십 초 단위 표본이나 counter다.
3. **근거 측정.** 아래는 agent workload에서 잰 값이다. [기존 문서]
   - 대기 중인 VM이 DRAM의 63~70%를 쥔다.
   - node 0 사용자 page의 78~81%가 명령 사이에 안 쓰인다.
   - 다른 VM의 DRAM이 노는데 CXL로 새 할당이 간다.
4. **host 사이 CXL node EPT 재사용.** 이 문서의 범위 밖이다.

**위치 문장 후보** [추정]
- "HeteroOS·Demeter의 분업과 tier별 공급을 쓰되, 결정 시점을 agent의 명령/대기 경계로 옮긴다. 그래서 명령 중에는 page를 옮기지 않는다."
- "Tide가 단일 tier에서 swap으로 한 단계 맞춤 회수를, 두 tier 배치와 VM 사이 DRAM 예산으로 넓힌다."

## 7. 우리 쪽 측정 수단에서 확인한 것

### 7.1 idle 표시가 page cache를 보나 [코드 확인]

| kernel | MGLRU | `read()`한 page cache가 idle 표시에 보이나 | 이유 |
|---|---|---|---|
| guest 6.12.119 | 빌드 안 됨 (`# CONFIG_LRU_GEN is not set`) | 보인다 | `folio_mark_accessed()`가 고전 경로로 가서 `folio_clear_idle()`을 부른다 |
| host 6.6.0-rc6-roam | 켜짐 (`/sys/kernel/mm/lru_gen/enabled` = `0x0007`) | 안 보인다 | `folio_inc_refs()`만 하고 돌아간다 |

- 예전 host 측정에서 `read()`가 안 보인 것은 MGLRU 탓으로 설명된다.
- guest kernel을 다시 빌드할 때 `CONFIG_LRU_GEN`을 켜면 이 측정이 조용히 틀어진다. [추정]
- **남는 사각지대**
  - `write()`로 이미 있는 page cache를 덮어쓰면 PG_idle이 지워지지 않는다. sync 때 dirty page를 "쓰임"으로 치면 막을 수 있다. [코드 확인] [추정: 대책]
  - tmpfs `read()`는 offset 0부터 읽을 때만 표시한다. [코드 확인]
  - direct I/O는 page cache를 거치지 않는다. [추정]
  - TLB에 남은 변환으로 한 접근은 놓칠 수 있다(4.2절). [추정]
  - kernel 메모리(VM당 약 240 MiB)는 LRU에 없어 대상이 아니다. [기존 문서]

### 7.2 돌려주기가 sync 때 끝나지 않는다 [코드 확인]

- 우리 free page reporting(patch 0015)은 upstream core에 등록만 한다.
- core는 빈 블록이 생기고 2초 뒤에 시작한다. 한 번에 order별 빈 블록의 약 1/16만 보고하고, 2초 뒤 다시 한다.
- 커널 주석은 쉬는 시스템에서 다 보고하는 데 약 30초 걸린다고 쓴다.
- zone 여유가 low watermark + 64 MiB 아래면 그 zone은 건너뛴다. 2 MiB 미만으로 조각난 빈 공간은 보고하지 않는다.
- 그래서 "sync에 다 돌려준다"를 하려면 sync가 보고를 직접 끝까지 돌려야 한다.
- 11-30 오후 본 실험은 reporting(2 MiB)을 썼다. 경계에서 끝까지 돌렸는지는 확인하지 않았다. 오전 실행은 balloon을 썼다. [기존 문서]

## 8. 남은 확인

- **Demeter 본문**
  - 그림 10·11의 workload별 막대 값은 옮기지 않았다.
  - 맞바꾸기 속도(초당 page 수)는 본문에도 없다.
- **이웃 연구 본문**
  - 못 읽은 것: HeteroOS ISCA 본문(학위논문과 다를 수 있다), vTMM EuroSys·TOCS 본문, vtism 본문
  - 원문으로 다시 확인하지 않은 것: Pond, Nimble
- **우리 설계의 빈칸**: 4.5절. 모두 정하지 않았다.
- **실측**: 5절 표 오른쪽 열의 실측은 하나도 하지 않았다. promotion 비용도 재지 않았다.

## 9. 출처

**Demeter**
- 본문: 사용자가 준 ACM PDF. 원본은 `~/.claude/uploads/` 아래 `3731569.3764801.pdf`다. repo에는 복사하지 않았다.
- artifact: https://zenodo.org/records/16912877 (`sosp25-demeter.tar.gz`)
  - `patch/demeter.patch`
    - `mm/demeter/{core.c, range_tree.h, balloon.c, mpsc.h, sysfs.c, module.[ch]}`
    - `mm/exchange.c`
    - `arch/x86/kvm/{pmu.c, vmx/pmu_intel.c, vmx/vmx.c}`
    - `arch/x86/events/intel/ds.c`
    - `arch/x86/include/asm/intel_ds.h`
  - `patch/hypervisor.patch`: balloon, PML
  - `bench/`, `script/demeter.py`

**이웃 연구**
- HeteroOS
  - 학위논문: https://repository.gatech.edu/entities/publication/e678ac28-4272-40c0-a779-c0e2fc8862b7
  - 회고: https://sites.coecis.cornell.edu/isca50retrospective/files/2023/06/Kannan_2017_HeteroOS.pdf
- TierVM: https://doi.org/10.1145/3772052.3772213 (CC BY 사본: https://www.pure.ed.ac.uk/ws/portalfiles/portal/633958702/XingEtalSoCC2025RethinkingTieredMemoryManagement.pdf)
- Memstrata: https://www.usenix.org/system/files/osdi24-zhong-yuhong.pdf
- vTMM: https://doi.org/10.1145/3552326.3587449
  - 예비판 HMM-V: https://arxiv.org/abs/2209.13111
  - TOCS 기록: https://digitalcommons.mtu.edu/michigantech-p2/637
- vtism: https://doi.org/10.1145/3757347.3759131
- Tide: https://arxiv.org/abs/2609.40082
- Hyper-V Dynamic Memory: https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/dynamic-memory
- Linux `hv_balloon.c` v6.6: https://github.com/torvalds/linux/blob/v6.6/drivers/hv/hv_balloon.c
- Waldspurger, OSDI '02: https://www.usenix.org/legacy/events/osdi02/tech/full_papers/waldspurger/waldspurger.pdf

**우리 코드와 측정**
- guest kernel 소스: `/Serverless/agent-sandbox-cxl/wt48/step/linux-6.12.119`
- guest 설정: `/Serverless/agent-sandbox-cxl/wt48/step/kernel/.config`
- patch 0014(idle 표시·demotion), 0015(free page reporting): `/home/ijkim/agent-sandbox-cxl-wt/step-c/experiments/pv-demote/kernel/`
- Firecracker 1.17 PMU 숨김: `/home/ijkim/agent-sandbox-cxl-wt/27b/firecracker/src/vmm/src/cpu_config/x86_64/cpuid/intel/normalize.rs`
- 측정 문서
  - `docs/results/step-tiering-20261130/`: 11-30 오후 본 실험, 오전 balloon 반납 실행
  - `docs/results/step-locality-20261128/`
  - `docs/RESEARCH.md`: LLM 대기 길이, 명령 종류
