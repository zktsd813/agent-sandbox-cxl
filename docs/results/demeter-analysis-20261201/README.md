# Demeter (SOSP '25) 논문 설명 (2026-12-01)

*Demeter: A Scalable and Elastic Tiered Memory Solution for Virtualized Cloud via Guest Delegation*
- 저자: Junliang Hu, Zhisheng Hu, Chun-Feng Wu, Ming-Chang Yang (CUHK, National Yang Ming Chiao Tung University)
- SOSP '25, DOI 10.1145/3731569.3764801, CC BY 4.0

**읽은 것**
- 본문 17쪽을 처음부터 끝까지 읽었다. 사용자가 준 ACM PDF다.
- 저자가 Zenodo에 올린 artifact 코드도 읽었다.
- 실험은 하지 않았다.

**출처 표시**
- 표시가 없는 내용은 모두 본문에서 왔다. § 번호는 본문의 절 번호다.
- 다른 출처는 따로 표시한다.
  - [코드 확인]: artifact 코드
  - [계산]: 본문이나 코드 수치로 산술만 한 값
  - [추정]: 내 판단 또는 일반 지식
  - [기존 문서]: 이 repo의 이전 측정
- 우리 설계와의 비교는 마지막 9절에 짧게만 둔다.

## 한눈에

**Demeter는 VM 안의 tiered memory 관리를 hypervisor가 아니라 guest kernel에 통째로 맡기자는 논문이다.** hypervisor는 VM에 빠른 tier(DRAM)와 느린 tier(PMEM, CXL)를 각각 얼마나 줄지만 정한다.

- **문제**
  - core당 DRAM이 줄어 cloud가 DRAM과 느린 메모리를 섞어 쓰기 시작했다.
  - 기존 VM용 tiering은 hypervisor가 한다. 이 방식에는 약점이 둘 있다.
    - hypervisor는 guest 가상 주소를 모른다. 그래서 접근 표시 비트를 지울 때마다 VM의 TLB를 통째로 비워야 한다.
    - hypervisor는 PEBS도 쓰지 못한다.
  - GUPS 실험에서 hypervisor 방식은 guest 방식보다 2.5배 느렸다(§2.3.1).
- **핵심 관찰 둘**
  - guest에 맡기면 hypervisor의 추적 비용과 VM 전체 TLB flush가 사라진다.
  - 최신 Intel CPU(PEBS version 5)에서는 guest가 PEBS를 안전하게 쓸 수 있다(§2.3.2).
- **guest 쪽 세 단계**
  - **추적**: guest 안 PEBS로 메모리 load 샘플을 받는다. 수집 thread는 없다. process가 CPU에서 내려갈 때 버퍼를 비운다.
  - **분류**: 물리 주소가 아니라 guest 가상 주소 범위를 반씩 나눠 가며 뜨거운 곳을 찾는다. 0.5초마다 나누고, 샘플 횟수를 반으로 줄인다.
  - **이동**: 느린 tier의 뜨거운 page m개와 빠른 tier의 차가운 page m개를 짝지어 맞바꾼다. 빈 page가 필요 없다.
- **hypervisor 쪽**
  - tier마다 guest NUMA node를 하나씩 보이고, node마다 balloon을 둔다(double balloon). 크기는 page 단위로 바꾼다.
  - VM 사이에 메모리를 어떻게 나눌지는 정하지 않았다.
- **결과**
  - 실제 workload 7개에서 TPP보다 기하평균 28% 빠르다. TPP는 Demeter 다음으로 좋은 guest 방식이다. 최대 2.2배까지 빨랐다.
  - hypervisor 방식보다는 기하평균 16% 빠르다.
  - node별 balloon은 일반 balloon보다 처리량이 68% 높다.
- **스스로 밝힌 한계**
  - huge page 안의 접근 치우침과 file page cache는 다루지 않는다.
  - 실험은 VM마다 tier 비율을 고정했다.
  - tier 크기를 정하는 정책은 future work다.
- **읽고 난 판단** [추정]
  - 두 주장은 근거가 직접적이다. "guest에 맡기면 TLB flush가 준다"(표 1)와 "tier별 balloon이 필요하다"(그림 6)이다.
  - 반면 평가 범위는 좁다.
    - VM마다 큰 process 하나가 수 분 동안 돈다.
    - CXL은 다른 소켓의 DRAM으로 흉내 냈다.
    - 실행 중 tier 크기를 바꾸는 실험이 없다. 그래서 제목의 "elastic"은 기능으로만 있고 실험으로 보이지 않았다(7절).

## 1. 용어

- **tier, FMEM, SMEM**
  - tier는 속도가 다른 메모리 층이다.
  - 본문은 빠른 층(DRAM)을 FMEM, 느린 층(Optane PMEM, CXL 메모리)을 SMEM이라 부른다.
- **demotion, promotion**: page를 빠른 tier에서 느린 tier로 옮기는 것이 demotion, 반대가 promotion이다.
- **TMM (tiered memory management)**: 어느 page를 어느 tier에 둘지 관리하는 일이다. 본문은 세 단계로 나눈다.
  - 접근 추적
  - hotness(얼마나 자주 쓰이나) 분류
  - 이동
- **TMP (tiered memory provisioning)**: VM에 tier별로 메모리를 얼마나 줄지 정하는 일이다.
- **gVA, gPA, hPA**: guest 가상 주소, guest 물리 주소, host 물리 주소.
- **GPT, EPT**
  - GPT는 guest page table이다. gVA를 gPA로 바꾼다.
  - EPT(Extended Page Table)는 gPA를 hPA로 바꾸는 하드웨어 표다.
  - VM의 메모리 접근은 두 표를 모두 걷는다(2단계 주소 변환).
- **TLB, TLB flush**
  - TLB는 주소 변환 결과를 담아 두는 CPU cache다.
  - page table 항목을 바꾸면 TLB에 남은 옛 변환을 지워야 한다. 이것이 TLB flush다.
  - TLB flush는 두 종류다.
    - 전체 무효화(`invept`): 그 EPT로 만든 항목을 모두 지운다.
    - 단일 주소 무효화(`invvpid`, `invpcid`, `invlpg`): gVA 하나의 항목만 지운다.
- **A/D bit**: CPU가 page에 접근하거나(Accessed) 쓸 때(Dirty) page table 항목에 켜는 비트.
- **PEBS (Processor Event-Based Sampling)**
  - 정한 CPU 이벤트가 N번 날 때마다 그때의 데이터 주소 등을 메모리 버퍼에 적는 Intel 기능이다.
  - N을 sampling period라 한다.
  - PMU는 이벤트를 세는 장치다.
  - PMI는 버퍼가 차면 나는 인터럽트다.
- **EPT-friendly PEBS**: guest가 PEBS를 쓰는 중에 EPT fault가 나도 안전한 PEBS. 본문은 PEBS version 5부터 된다고 쓴다.
- **balloon, inflate, deflate**
  - balloon은 guest 안 driver가 page를 잡아 host에 넘겨 guest가 쓸 메모리를 줄이는 장치다.
  - inflate(부풀리기)는 guest 메모리를 줄이는 쪽이고, deflate는 되돌리는 쪽이다.
- **overcommit**: VM들이 동시에 최대치를 쓰지 않는다고 보고, 물리 자원보다 많이 파는 것.
- **elasticity**: 수요에 따라 VM의 자원을 늘리고 줄이는 능력.
- **GUPS**: 메모리 여기저기를 무작위로 읽고 고쳐 쓰는 benchmark. 본문은 "hotset" 변형을 쓴다. 뜨거운 구역이 차가운 구역보다 10배 많이 접근된다.
- **MMU notifier**: host kernel이 page table을 바꿀 때 KVM에 알리는 장치. KVM은 이것으로 EPT의 A bit를 읽고 지울 수 있다.
- **PML (Page Modification Logging)**: EPT의 D bit가 켜질 때마다 gPA를 512칸 버퍼에 적는 Intel 기능. 버퍼가 차면 VM exit가 난다.
- **DAMON**: Linux kernel에 들어 있는 메모리 접근 패턴 분석 틀.

## 2. 문제 제기 (§1, §2)

### 2.1 왜 tiered memory인가 (§1)

- 지난 10년 동안 flagship 서버 CPU의 core 수는 15개에서 144개로 약 10배 늘었다.
- 같은 기간 최대 메모리는 1.5 TB에서 4 TB로 2.67배 늘었다. core당 최대 메모리가 약 1/3 줄어든 셈이다.
- Azure, Google, Facebook이 tiered memory로 옮기기 시작했다.
- PMEM이나 CXL 메모리는 DRAM을 더 꽂는 비용의 절반으로 용량을 두 배로 만든다고 쓴다(Dell 가격표 인용).
- kernel용 tiering 연구는 많다. VM용은 적고, 대부분 hypervisor가 관리한다. 본문은 이것을 "hypervisor 방식"이라 부른다.

### 2.2 배경: 2단계 변환과 overcommit (§2.1)

- VM의 메모리 접근은 GPT와 EPT를 모두 걷는다. 두 표가 5단계씩이면 변환 한 번에 메모리 접근이 최대 25번이라고 쓴다.
- TLB는 gVA를 hPA로 바로 바꾼 결과까지 담는다. TLB에 있으면 표를 걷지 않는다.
- page table 항목을 바꾸면 TLB flush가 필요하고, 그 뒤 접근은 다시 표를 걸어야 한다.
- cloud는 overcommit으로 이익을 낸다. 그래서 수요가 바뀌면 VM 자원을 조절할 수 있어야 하고, 몰릴 때는 등급(service tier)에 따라 QoS를 지켜야 한다.

### 2.3 기존 VM tiering: hypervisor 방식 (§2.2, 그림 1)

기존 VM용 시스템은 모두 A/D bit로 접근을 추적한다.

| 시스템 | 추적 방법 |
|---|---|
| HeteroVisor, HeteroOS | EPT가 없는 software 가상화다. GPT 수정을 모두 trap해 접근을 기록한다 |
| RAMinate | EPT의 A/D bit를 software로 훑는다 |
| vTMM | VM 전체 주소 공간이 크므로 EPT 대신 GPT의 A/D bit를 훑는다. guest module이 GPT page 주소를 hypervisor에 넘긴다 |

- 훑을 때마다 A/D bit를 지우고 TLB flush로 알린다. 그래야 다음 접근이 비트를 다시 켠다.
- 여러 번 훑은 결과로 hotness를 매긴다. vTMM은 접근 빈도로 정렬하고, HeteroVisor와 HeteroOS는 LRU 구조를 쓴다.
- 이동은 hypervisor가 직접 하거나(RAMinate, vTMM) guest에 알려 guest가 한다(HeteroOS).

### 2.4 동기 1: TLB flush 비용 (§2.3.1, 표 1)

- 본문은 추적 비용의 주범을 TLB flush로 본다.
  - A/D bit를 읽는 것은 CPU를 조금 쓸 뿐이다.
  - flush 뒤에는 TLB를 다시 채우느라 메모리 접근이 멈춘다.
- 기존 hypervisor 방식은 코드가 공개되지 않았다. 그래서 저자들이 비교 대상을 직접 만들었다.
  - **TPP-H (hypervisor 방식)**: kernel tiering인 TPP의 A bit 훑기를 KVM MMU notifier에 붙였다. 이렇게 하면 EPT의 A bit로 guest 접근을 본다.
  - **TPP-G (guest 방식)**: TPP를 guest에서 그대로 돌렸다.
- **조건**
  - GUPS, 총 126 GiB, thread 36
  - DRAM 36 GiB(hypervisor 방식은 부팅 때 제한, guest 방식은 VM에 36 GiB), PMEM은 무제한

| 방식 | 단일 주소 flush | 전체 flush | 실행 시간 |
|---|---|---|---|
| TPP-H (hypervisor) | 62,289,626 | 20,214,840 | 896.35 s |
| TPP-G (guest) | 17,707,154 | 0 | 353.91 s |
| Demeter | 9,305,363 | 0 | 299.57 s |

- **해석**
  - TPP-H는 TPP-G보다 flush 명령이 4.7배 많고 시간이 2.5배 걸린다.
  - 이유: hypervisor는 GPT와 EPT 항목에서 gPA·hPA만 볼 수 있고 gVA를 모른다. 다음 접근을 다시 잡으려면 전체 무효화를 해야 한다.
  - guest는 GPT를 처음부터 걸어 gVA를 알므로 단일 주소 무효화를 쓴다.
  - Demeter는 A/D bit 대신 PEBS를 쓴다. 그래서 TPP-G보다 flush가 47% 적고 실행이 15% 빠르다.

### 2.5 동기 2: guest PEBS를 이제 쓸 수 있다 (§2.3.2, 그림 2)

- **오해**
  - PEBS는 VM에서 못 쓴다고 여겨졌다. vTMM과 Memstrata가 그렇게 가정했다.
  - host 쪽 hypervisor는 PEBS로 guest 접근을 볼 수 없다.
- **오해의 원인**
  - 예전 CPU에는 구조 버그가 있었다. PEBS가 기록을 쓰다가 EPT fault를 맞으면 기계가 오작동할 수 있었다(Kleen, 2014 patch).
  - guest 메모리를 미리 모두 매핑하고 swap을 끄면 피할 수는 있다. 하지만 이것은 overcommit과 맞지 않는다. cloud는 첫 접근 때 EPT를 채우기 때문이다.
- **해결**: PEBS version 5에서는 이 버그가 없다. 근거로 Sapphire Rapids 이후를 다룬 KVM patch(Like Xu, 2022)를 든다.
- **격리**
  - 걱정은 PEBS 버퍼를 VM끼리 나눠 써 load/store 주소가 새는 것이었다.
  - 실제로는 VM 전환 때 하드웨어가 VMCS(VM 제어 구조)의 debug 제어 필드를 통해 guest 전용 PEBS 버퍼로 바꿔 낀다.
  - 버퍼 주소는 guest가 정한 gPA다. 그래서 VM마다 자기 버퍼에만 샘플이 쓰인다.
- **확장성 문제 (그림 2)**
  - 조건
    - 36코어, DRAM 36 GiB, PMEM 무제한
    - VM 1~9대
    - GUPS 81억 번, working set 126 GiB를 VM 수대로 고르게 나눴다.
  - 추적에 쓴 CPU
    - TPP(guest): core 4.5개 넘게
    - Memtis(PEBS 사용): 약 1.25개
    - Demeter: VM 수가 늘어도 0.2개 안
  - 결론: kernel용 설계를 guest마다 그대로 돌리면 VM 수만큼 비용이 쌓인다. cloud에서는 그 CPU를 고객에게 팔 수 있었으므로 손해다. 그래서 단계마다 다시 설계해야 한다.

## 3. 설계 (§3, 그림 3)

### 3.1 분업 (§3.1)

- **guest**: TMM 세 단계를 모두 한다. kernel module `demeter.ko`다.
- **hypervisor**: TMP만 한다. balloon 장치와 guest driver `balloon.ko`다.
- guest kernel만 바뀌므로 응용은 그대로다. cloud 업체가 자기 배포판(Amazon Linux, Azure Linux)에 넣으면 된다고 쓴다.

### 3.2 분류: guest 가상 주소 범위 (§3.2.1, 그림 4·5)

**왜 가상 주소인가**
- LibLinear(kdda 데이터)를 VM에서 돌리고 DAMON으로 두 주소 공간의 시간별 접근 열지도를 그렸다(그림 4).
  - 가상 주소에서는 뜨거운 곳이 작고 연속된 범위에 모인다.
  - 물리 주소에서는 뜨거운 곳이 전체에 흩어진다.
- 이유는 두 가지다.
  - kernel은 처음 접근할 때 물리 page를 준다(lazy allocation). 그래서 물리 배치는 공간 locality가 아니라 접근 순서를 따른다.
  - page allocator는 locality가 아니라 단편화를 줄이는 쪽으로 만들어졌다.

**범위 나누기 (split)**
- 시작 범위는 둘이다.
  - heap: `start_brk`에서 위로 자란다.
  - mmap 영역: `mmap_base`에서 아래로 자란다.
- code, data, stack은 뺀다. 늘 뜨겁고 크기가 수 MiB로 작기 때문이다.
- epoch마다 잎 범위를 본다. epoch는 t_split이라 부르고 기본 500 ms다.
  - 양쪽 이웃보다 확실히 많이 맞은 범위를 가운데서 반으로 나눈다.
  - 새 두 범위는 원래 횟수의 반씩 받는다.
- "확실히"의 기준은 α = Δaccess / (τ_split × vCPU 수)다.
  - Δaccess는 이웃과의 샘플 수 차이다.
  - vCPU 수로 나누는 이유는 샘플이 모든 core에서 오기 때문이다.
  - 기본값은 α = 2, τ_split = 15다.
- 2 MiB보다 작게는 나누지 않는다.
- 범위마다 나이 값이 둘 있다: 생긴 때, 마지막으로 접근이 잡힌 때.
- 매 epoch 모든 범위의 횟수를 반으로 줄인다(decay). 옛 접근은 점점 0이 된다.
- **합치기 (merge)**: 이웃 범위들의 횟수가 0까지 줄었고, 그 뒤 τ_merge번의 split이 지났으면 하나로 합친다.
- **손잡이의 뜻**
  - epoch 길이: 메모리를 얼마나 세게 쓰는지에 맞춘다.
  - α와 τ_split: 접근이 얼마나 치우쳤는지에 맞춘다.
  - 관리자가 workload에 맞게 바꿀 수 있다.

**순위 (hotness ranking)**
- 범위의 hotness는 횟수를 크기로 나눈 값이다. 이것으로 모든 범위를 정렬한다.
- 빠른 tier 용량에 들어가는 만큼 위에서부터 뜨겁다고 본다. HeMem처럼 고정 문턱으로 뜨거움과 차가움을 가르지 않는다.
- 값이 같으면 새로 생긴 범위를 앞에 둔다. 막 생긴 범위가 곧 더 맞을 것이라는 시간 지역성 가정이다.

**속도**
- 64 TiB 공간에서 2 MiB짜리 뜨거운 곳까지 가는 데 split 약 24번, 약 12초가 걸린다.
- 범위는 50개 미만이라 관리하고 정렬하는 비용이 무시할 만하다.
- 주소 공간이 성기다. 그래서 작은 범위는 깊은 가지 몇 개에만 생기고, 나머지는 큰 차가운 범위로 남는다.

### 3.3 추적: guest PEBS (§3.2.2)

**주소 변환 없이 gVA 그대로**
- PEBS는 guest 모드에서 gVA로 load/store 샘플을 남긴다.
- HeMem과 Memtis는 샘플마다 page table을 걸어 물리 주소로 바꾸고, 물리 page별 hotness를 따로 적는다. 이 변환이 효율과 확장성을 깎는다.
- Demeter는 gVA를 그대로 분류기에 넣는다.

**빈도와 수집 방법**
- 기존 방식(Memtis)은 CPU 예산 안에서 샘플 빈도를 높였다 낮췄다 한다.
- 저자들의 분석: 빈도가 높으면 polling 전에 버퍼가 넘친다. 그때마다 PMI가 나고, 그 PMI가 CPU 예산을 잡아먹는다.
- 그래서 두 가지를 바꿨다.
  - 빈도를 작은 고정값으로 둔다. sampling period는 4,093이다. load 4,093번에 한 번 기록한다는 뜻이다.
  - 수집 thread를 없앴다. 샘플을 낸 process가 CPU에서 내려가면(context switch) 곧바로 버퍼를 비운다.
- 비운 샘플은 lock 없는 다중 생산자·단일 소비자 channel로 분류기에 보낸다.
- HeMem 같은 전용 polling thread는 VM이 많으면 확장되지 않는다고 쓴다.

**이벤트 선택**
- `MEM_TRANS_RETIRED.LOAD_LATENCY` 하나만 쓴다.
- 기존의 `MEM_LOAD_L3_MISS_RETIRED`는 매체별 이벤트다.
  - DRAM과 PMEM만 지원한다.
  - tier가 둘이면 이벤트도 최소 둘 필요하다.
- 지연 이벤트 하나는 두 tier를 함께 잡고, CXL에도 그대로 쓸 수 있다.
- 약점은 cache hit도 잡힌다는 것이다. 그래서 지연 문턱 레지스터(`MSR_PEBS_LD_LAT_THRESHOLD`)를 64 ns로 둔다. 이 문턱보다 오래 걸린 load만 기록된다.

표 2(Intel Memory Latency Checker)가 그 근거다.

| 대상 | 지연 | 대역폭 |
|---|---|---|
| L2 cache | 53.6 ns | — |
| 같은 소켓 DRAM | 68.7 ns | 88,156.5 MB/s |
| 다른 소켓 DRAM (CXL 흉내에 씀) | 121.9 ns | 53,533.8 MB/s |
| 같은 소켓 PMEM | 176.6 ns | 21,414.5 MB/s |

### 3.4 이동: 균형 맞바꾸기 (§3.2.3)

순위에서 빠른 tier 용량을 넘지 않는 가장 긴 앞부분, 범위 번호 [0, f)를 구한다. 그다음 세 단계로 옮긴다.

1. **promotion 후보 모으기**: 뜨거운 범위 [0, f)의 page table을 걸어, 느린 tier에 잘못 놓인 page를 모은다. 그 수를 m이라 한다.
2. **demotion 후보 모으기**: 가장 차가운 범위부터 거꾸로 걸어, 빠른 tier에 잘못 놓인 page를 정확히 m개 모은다.
3. **batch로 맞바꾸기**: 두 목록을 짝짓는다.
   - 두 page의 매핑을 뗀다.
   - 내용을 직접 맞바꾼다.
   - 새 자리로 다시 매핑한다.
   - batch로 하므로 page table lock과 TLB flush 횟수가 준다고 쓴다.

**장점**
- 기존 방식(AutoTiering, vTMM, Memstrata 등)은 순서대로 옮긴다.
  - 먼저 빈 page로 demotion해 자리를 만든다.
  - 그 자리에 다른 page를 promotion한다.
- 그 사이 메모리 압박이 생기면 kernel 회수가 돈다. kswapd가 뒤에서 돌거나, 할당하던 thread가 직접 회수한다.
- 회수는 CPU를 쓰고, 뜨거운 page까지 연쇄로 demotion될 수 있다.
- 맞바꾸기는 임시 page가 없어 메모리 사용량이 그대로다.

### 3.5 공급: NUMA node와 double balloon (§3.3)

**tier 노출**
- VM 부팅 때 가상 ACPI 표로 guest NUMA node 둘을 보인다. 하나는 FMEM, 하나는 SMEM이다.
- 성능 차이는 NUMA 거리 값으로 알린다. 새 추상화도, 응용 수정도 필요 없다.

**Demeter balloon**
- guest NUMA node마다 balloon을 하나씩 둔다. page 단위로 부풀리고 줄인다.
- 기존 수단과의 차이
  - 메모리 hotplug는 단위가 굵다. x86-64는 128 MiB, aarch64는 1 GiB다.
  - 기존 balloon은 tier를 모른다. host가 느린 tier를 돌려 달라고 해도 빠른 tier page를 잡을 수 있다.
- node마다 최대 크기를 VM 전체 메모리의 100%로 잡는다.
  - 그래서 빠른 tier 100%부터 느린 tier 100%까지 어떤 비율로도 옮겨 갈 수 있다.
  - 낮은 등급 VM은 overcommit하고, 높은 등급 VM은 넉넉히 주는 데 쓸 수 있다고 쓴다.
- hypervisor가 흉내 내는 가상 장치다. guest에는 작은 driver만 있으면 된다.

**비동기 동작**
1. hypervisor가 virtio queue에 요청을 넣는다. guest에 virtio 인터럽트가 간다.
2. guest driver는 요청을 꺼내, page를 잡거나 돌려주는 실제 일을 kernel workqueue에 맡긴다.
3. 다 하면 page 주소를 virtio queue로 돌려보낸다.
4. hypervisor는 eventfd를 `epoll`로 지켜보다가 물리 backing을 바꾸고 확인을 보낸다.

**QoS**
- 전용 virtio 통계 queue로 guest 정보를 내보낸다. tier별 사용량, 접근 패턴, 메모리 압박 지표, 성능 자료다.
- machine 수준이나 cluster 수준 scheduler가 이것으로 VM 사이에 두 tier를 다시 나눌 수 있다고 쓴다.
- 정책은 일부러 정하지 않았다. 정책 설계는 future work다.

### 3.6 한계 (§3.4)

- **huge page 안의 치우침**
  - Memtis가 제기한 문제지만 다루지 않는다. 최소 단위가 2 MiB다.
  - 4 KiB로 줄이면 관리 비용이 는다.
  - VM에서는 huge page가 TLB가 덮는 범위를 크게 넓혀 주므로 TLB 효율을 앞에 뒀다.
  - 관리자가 split 최소 단위를 바꿀 수 있다.
- **file page cache**
  - page cache는 kernel이 물리 주소 공간에서 관리한다. 그래서 gVA 범위 방식이 닿지 않는다.
  - 저자들은 디스크 데이터를 느린 tier에 두기만 해도 I/O를 자주 하는 것보다 훨씬 낫다고 본다.
  - 파일 시스템 접근 패턴을 쓰거나 page cache 하위 시스템과 묶는 것은 future work다.

## 4. 구현 (§4)

- Linux 6.10, Cloud Hypervisor v36
- **hypervisor 쪽**
  - virtio balloon을 FMEM용과 SMEM용 두 벌로 늘렸다. 기존 balloon과 호환된다.
  - Rust 약 1,000줄(hypervisor)과 C 약 1,000줄(guest driver)이다.
- **guest 쪽**: 독립 kernel module 하나, C 약 8,000줄. kernel 버전이 달라도 적게 고쳐 넣을 수 있다고 쓴다.

## 5. 평가 (§5)

### 5.1 환경 (§5.1)

- **기계**
  - Xeon 8360Y(Ice Lake, 3.0 GHz, 36코어) 2소켓
  - 소켓마다 DDR4-3200 32 GiB 4개, Optane PMem 200 128 GiB 4개
  - hyper-threading을 끄고 주파수를 고정했다. VM의 vCPU는 한 NUMA node에서만 돌린다.
- **VM**: vCPU 4, 16 GiB. 빠른 tier 비율은 기본 1:5다.
  - 16 GiB 중 3.2 GiB가 빠른 tier다 [계산]. 9대 합 28.8 GiB(§5.4)와 맞는다.
- **메모리 구성 둘**
  - DRAM + 실제 PMEM
  - DRAM + 다른 소켓 DRAM으로 흉내 낸 CXL
  - 결과가 비슷해서 주로 PMEM 결과를 보인다. PMEM 쪽 용량이 커서(512 GiB 대 128 GiB) VM을 더 많이 띄울 수 있기 때문이다.
- **비교 대상**
  - guest 방식: TPP, Nomad, Memtis
  - hypervisor 방식: TPP-H

### 5.2 구성 요소별 실험 (§5.2)

**공급: balloon (§5.2.1, 그림 6)**
- 조건: VM 9대가 GUPS를 돌린다. Demeter balloon과 virtio balloon을 비교했다.
  - 두 경우 모두 tier 최대 크기를 VM 전체의 100%로 잡고, balloon으로 1:5를 맞췄다.
- 결과: Demeter balloon은 virtio balloon + TPP보다 처리량이 68% 높다. 고정 할당과 비슷하다.
- 이유
  - virtio balloon은 tier를 모르고, Linux 할당기와 충돌한다.
  - 그래서 SMEM을 줄이라 해도 FMEM을 먼저 잡는다. 결과적으로 빠른 tier가 크게 모자란다.
- TPP, Nomad, Memtis도 Demeter balloon 위에서 돌렸고, 모두 고정 할당과 비슷했다.
- 이후 실험은 모두 Demeter balloon을 쓴다.

**관리 비용 나눠 보기 (§5.2.2, 그림 7·8)**
- 조건: VM 9대 GUPS. tiering 관리에 쓴 CPU 시간(초)을 단계별로 나눴다.
- Demeter는 추적 3초, 분류 12초, 이동 27초를 썼다.
- **추적**
  - Demeter는 context switch 때 비우는 방식으로 3초를 썼다. 전용 수집 thread를 쓰는 Memtis(49초)의 1/16이다.
  - TPP와 Nomad는 page table을 모두 걸어 A/D bit를 훑는다. 그중 나은 TPP도 Memtis의 1.2배를 쓰고, hotness는 덜 정확하다.
- **분류**
  - 그림 8은 시간별 처리량이다. Demeter는 처음 80초 동안 가장 가파르게 오른다.
  - 중간에 잠깐 떨어지는 곳은 page 이동 때문이다.
  - Demeter가 가장 먼저 끝나고, 최고 처리량도 가장 높다.
  - 다음으로 좋은 방식의 2/3 비용으로 뜨거운 데이터를 더 많이 찾는다.
- **이동**
  - Demeter의 이동 비용은 TPP의 28%다. 옮긴 뜨거운 데이터는 더 많다.
  - TPP는 실행 시간의 거의 절반을 software page fault 처리에 쓴다.
  - Nomad는 shadow copy를 만들 때 나는 fault 때문에 더 많이 쓴다.
  - Memtis는 이동 비용이 거의 없다. 하지만 뜨거운 page를 충분히 찾지 못해 실행이 훨씬 길다.

**다른 추적 방식과 비교 (§5.2.3, 표 3)**
- vTMM은 PML로 추적한다. vTMM 코드가 없어서 추적 수단만 떼어 비교했다.
- 조건: VM 9대 GUPS, 합 126 GiB, DRAM만. 추적을 켰을 때와 껐을 때의 차이를 쟀다.

| 추적 수단 | 쓰는 시스템 | 늘어난 시간 | CPU |
|---|---|---|---|
| guest PEBS | Demeter | 5.9 s | 0.64% |
| A/D bit 훑기 | TPP-H | 27.8 s | 3.08% |
| PML | vTMM | 135.4 s | 14.61% |

- PML은 A/D bit 훑기보다 비용이 4.7배다.
- 이유: 512번 쓸 때마다 VM exit가 고정으로 난다. PEBS는 빈도를 정할 수 있고, 버퍼 크기가 유연하며, 샘플을 비동기로 처리한다.

**민감도 (§5.2.4, 그림 9)**
- 조건: VM 9대 GUPS의 평균 실행 시간을 봤다.
- 바꾼 범위
  - sampling period: 127~32,771
  - 지연 문턱: 48~128
  - split 문턱: 5~35
  - split 주기: 128~32,768 ms
- 결과: 넓은 범위에서 성능이 비슷하다. 크게 나빠지는 것은 끝값뿐이다.
  - 지연 문턱이 아주 높거나 sampling period가 아주 클 때
  - split 주기가 5,000 ms를 넘을 때나 500 ms보다 짧을 때
  - split 문턱이 17을 넘을 때
- 고른 값(period 4,093, 문턱 64 ns, τ_split 15, t_split 500 ms)이 거의 가장 좋다.

### 5.3 실제 workload (§5.3, 그림 10)

- **workload 7개**: Memtis 논문의 방법을 따랐다.
  - DB: btree, Silo(메모리 안 OLTP)
  - 과학 계산: bwaves(SPEC CPU 2017), XSBench
  - 그래프: graph500, PageRank(Twitter 그래프)
  - 기계 학습: LibLinear(kdda)
- 각 workload를 VM 용량을 넘지 않는 선에서 최대로 키웠다. VM은 1, 5, 9대다.
- **전체**: 최대 2.2배. 다음으로 좋은 TPP보다 기하평균 28% 빠르다.

| 접근 패턴 | workload | 결과 |
|---|---|---|
| 고른 접근 | btree, bwaves | 작은 뜨거운 곳(btree의 순회 중심, bwaves의 계산 구역)을 찾아 VM 여럿일 때 최대 20% |
| 고정된 뜨거운 곳 | XSBench, LibLinear | Nomad 대비 최대 6.6배. XSBench에서 Memtis보다 40% 넘게 빠르다 |
| 움직이는 뜨거운 곳 | Silo | 2위 Memtis보다 최소 10%, Nomad 대비 최대 4배 |
| 치우친 그래프 | graph500, PageRank | TPP에 근소하게 진 2위 |

- Nomad가 늘 나쁜 이유: hotness 관리보다 이동 thrashing을 줄이는 데 맞춰져 있다.
- 그래프에서 진 이유: 뜨거운 정점과 간선이 메모리 전체에 잘게 섞여 있다.

### 5.4 hypervisor 방식과 비교 (§5.4)

- **조건**: VM 9대가 같은 workload를 돌린다.
  - guest 방식에는 DRAM을 합 28.8 GiB 줬다.
  - TPP-H에는 hypervisor 쪽 여유를 위해 36 GiB를 줬다. TPP-H는 이 DRAM을 자기 정책대로 VM 사이에 마음대로 나눌 수 있다.
- **결과**
  - Demeter가 7개 중 6개에서 빠르다. 움직이는 뜨거운 곳에서 최대 2배, 고정된 뜨거운 곳에서 20%, 고른 접근에서 10%다.
  - PageRank에서만 60% 느리다.
  - 기하평균은 16% 빠르다.
- guest에서 돈 TPP도 TPP-H보다 늘 빠르다. 저자들은 이것을 guest 위임 자체의 이득이라고 본다.

### 5.5 CXL (§5.5, 그림 11)

- Pond의 방법대로 다른 소켓의 NUMA DRAM을 CXL로 흉내 냈다(128 GiB). VM은 1, 4, 7대다.
- CXL은 PMEM보다 빨라 두 tier의 차이가 작다. 그래서 tiering으로 보일 이득도 작아진다.
- 뜨거운 곳이 뚜렷한 Silo, LibLinear, XSBench에서 TPP보다 최소 10% 빠르다.

### 5.6 응답 지연 (§5.6, 그림 12)

- Silo에 YCSB를 돌려 transaction 지연 분포를 쟀다.
- 본문은 VM 5대라고 쓰고, 그림 12 설명은 9대의 평균이라고 쓴다. 둘이 다르다.
- 50~95 백분위에서는 다른 방식보다 최소 0.1 ms 낮다. 99 백분위는 TPP보다 23% 낮다.

## 6. 관련 연구와 논의 (§6, §7)

### 6.1 관련 연구 (§6)

- **kernel tiering**
  - 시스템별 기여
    - Thermostat: huge page hotness 관리
    - Nimble: huge page 이동
    - AutoTiering: tier 4개
    - TMO: swap을 느린 tier로 씀
    - TMTS: user와 kernel의 협력
    - TPP: 미리 demotion
    - Nomad: shadow copy로 thrashing을 줄임
    - Colloid: 접근 지연 최적화
    - PET: 큰 단위로 공격적 demotion
  - 대부분 Linux 회수와 A/D bit를 쓴다. 하드웨어 추적을 쓰는 것은 Memtis뿐이다.
  - 모두 VM용으로 만든 것이 아니다. 그래서 TLB flush와 확장성 문제를 안는다.
- **하드웨어 tiering**
  - HeMem이 PEBS를 hotness 출처로 처음 썼고, Memtis가 샘플링을 다듬었다.
  - 하드웨어가 배치를 다 하는 방식도 있다. Intel PMEM Memory Mode는 쓸 수 있는 용량을 잃는다. Flat Memory Mode는 VM 사이 성능 간섭이 있다.
- **DAMON**
  - DAMON 기반 tiering이 개발 중이다. VM에서는 한계가 셋 있다.
    - A bit 샘플이라 TLB flush가 많다.
    - 물리 주소 공간에서 분류한다.
    - guest PEBS를 쓰지 못한다.
  - Demeter에서 guest 쪽 대안으로 쓸 수는 있다고 쓴다.

### 6.2 논의 (§7)

- **tiering과 swap의 차이 (§7.1)**
  - swap은 page fault로 옮기므로 지역성을 저절로 본다.
  - tiering은 느린 tier도 OS를 거치지 않고 load/store된다. 그래서 접근을 따로 추적해야 한다.
- **cloud 상품과의 관계 (§7.2)**
  - cloud는 이미 core를 줄인 memory-optimized instance처럼 성능과 용량을 바꿔 판다.
  - guest 방식은 이런 상품에 그대로 맞는다.
- **안전과 보안 (§7.3)**
  - 전제: guest 코드는 믿지 않는다. KVM과 virtio는 안전하다고 본다.
  - 하드웨어 격리
    - guest PEBS 상태는 VM exit 때 격리되고 지워진다.
    - balloon도 VM마다 virtio channel을 따로 둔다.
  - 자원 한도: host가 tier별 상한(VM 전체 메모리의 100%까지)을 강제한다. 악성 guest가 메모리를 독차지하지 못한다.
  - 공정성
    - 이 논문은 단순하게 빠른 tier와 느린 tier의 비율을 고정했다.
    - 실제 배포에서는 tier별 token bucket으로 요청 속도를 제한하자고 쓴다. deflate를 되풀이하는 공격과 통계 위조를 막기 위해서다.
  - host 권한: 같은 등급 VM들과 다르게 구는 VM은 host가 끌 수 있다.
- **bare-metal 인스턴스 (§7.4)**
  - hypervisor가 메모리 배치를 못 하므로 hypervisor 방식은 쓸 수 없다.
  - guest 방식은 그대로 된다.
- **host에서 PEBS를 쓰면 (§7.5)**: 장벽이 둘 있다.
  - guest PEBS 설정은 VM entry 때만 실리는 guest 전용 VMCS 필드에 있다. 가로채기는 불안정하고 guest의 성능 감시를 망친다.
  - 샘플은 gVA다. hypervisor가 쓰려면 GPT를 계속 엿보거나 GPT 수정을 모두 trap해야 한다. 하드웨어 가상화의 이점을 잃는다.
- **PML로 훑을 page table만 고르기 (§7.6)**
  - vTMM은 PML이 기록한 바뀐 GPT page만 훑는다고 주장한다.
  - 본문은 평가 기계에서 이것이 안 된다고 쓴다. PML은 VMCS의 전역 비트로 켜져 page table page와 데이터 page를 가리지 못한다.
  - 고르는 기능이 생겨도 VM exit와 TLB flush 비용은 남는다고 쓴다.

## 7. 읽으며 본 점 [추정]

논문 자체에 대한 내 판단이다.

**근거가 직접적인 주장**
- **guest 위임이 TLB flush를 줄인다.** 표 1이 flush 횟수와 실행 시간을 함께 보인다.
- **tier를 아는 balloon이 필요하다.** 그림 6에서 일반 balloon은 빠른 tier를 잘못 잡아 68% 졌다.
- **guest PEBS 추적이 싸다.** 그림 2, 그림 7, 표 3이 같은 방향이다.

**범위가 좁거나 근거가 약한 곳**
- **"elastic"은 기능만 있고 실험이 없다.**
  - 모든 실험이 부팅 때 정한 1:5 고정 비율이다.
  - 실행 중 tier 크기를 바꾸는 실험도, VM 사이에 빠른 tier를 다시 나누는 정책 실험도 없다. §7.3이 고정 비율을 인정한다.
  - artifact의 실험 harness도 크기 변경 API를 부르지 않는다 [코드 확인].
- **VM 하나에 큰 process 하나다.**
  - 모든 workload가 VM 용량을 거의 채우는 단일 응용이고, 수 분 동안 돈다.
  - 여러 process, 짧게 사는 process, file I/O가 많은 경우는 평가하지 않았다. page cache를 다루지 않는 한계(§3.4.2)와 맞물린다.
- **자리 잡는 데 시간이 든다.**
  - 64 TiB에서 약 12초가 걸리고, 그림 8에서 처리량이 80초 동안 오른다.
  - 수 분짜리 benchmark에서는 문제가 안 되지만, 몇 초 안에 끝나는 일에는 크다.
- **hypervisor 방식의 비교 대상을 저자가 만들었다.**
  - 기존 hypervisor 시스템(vTMM 등)은 코드가 없어 TPP를 KVM에 붙인 TPP-H로 대신했다.
  - 기존 시스템의 최적화는 빠졌을 수 있다. PML 최적화가 안 된다는 이유는 §7.6에 썼다.
  - §5.4에서 TPP-H는 DRAM을 VM 사이에 자유롭게 나눌 수 있었는데도 졌다. 진 이유가 추적 비용인지 배분 정책인지는 나눠 보이지 않았다.
- **CXL은 흉내다.** 다른 소켓 DRAM(121.9 ns)을 썼다. 실제 CXL 장치는 지연이 더 크다.
- **보안 논증은 PEBS 버퍼만 다룬다.**
  - artifact의 KVM patch는 upstream이 막아 둔 guest adaptive PEBS를 다시 연다.
  - upstream이 막은 이유에는 guest가 host의 LBR(분기 기록)을 읽을 수 있다는 점이 들어 있다 [코드 확인].
- **작은 불일치**
  - §5.6 본문은 VM 5대, 그림 12 설명은 9대다.
  - §2.1은 5단계 2D 변환에 메모리 접근이 최대 25번이라고 쓴다. 흔히 쓰는 계산으로는 4단계가 24번, 5단계가 35번이다 [추정: 일반 지식].

## 8. artifact 코드에서 확인한 것 [코드 확인]

Zenodo artifact(record 16912877)를 읽었다. 본문에 없는 범위 제한과, 본문과 다른 곳을 적는다.

**추적 범위**
- 대상은 sysfs로 등록한 pid 하나다. 등록하면 2초 잠든 뒤 추적을 시작한다. 실행 스크립트는 첫 칸만 쓴다.
- 자식 process는 보이지 않는다.
  - perf 이벤트는 자식에게 물려진다.
  - 하지만 tgid가 다른 샘플은 버린다.
- 사용자 모드만 샘플한다. kernel이 대신 한 복사(`read()` 등)는 보이지 않는다.

**첫 맞바꾸기까지 걸리는 시간** [계산]
- 시작 범위 폭은 guest RAM의 2배다.
- balloon을 켠 16 GiB VM이면 시작 범위가 64 GiB가 된다. driver가 balloon page를 RAM 크기에서 빼지 않기 때문이다.
- 그래서 2 MiB까지 15번 나뉘어야 한다.
- 한 범위는 0.5초에 많아야 한 번 나뉜다. 순위 매기기와 맞바꾸기는 다음 두 조건이 맞을 때만 돈다.
  - 그 차례에 나뉨이 있었다.
  - 가장 작은 범위가 2 MiB 이하다.
- 따라서 첫 맞바꾸기까지 최소 7~7.5초가 걸리고, 등록 대기 2초가 더 붙는다.

**맞바꾸기 경로**
- **순위 매기기와 후보 고르기**
  - `mmap_lock` 읽기 잠금을 끝까지 잡은 채, 범위의 VMA를 4 KiB씩 걷는다.
  - folio마다 LRU lock을 잡는다.
- **맞바꾸기**
  - 두 folio의 lock을 잡는다.
  - PTE를 migration entry로 바꾼 뒤 8바이트씩 제자리에서 내용을 바꾼다. 임시 page가 없다.
  - TLB는 PTE마다 바로 flush한다. 짝마다 최소 2번이다.
  - EPT는 건드리지 않는다. host는 맞바꾸기를 모른다.
- 익명 page가 아닌 folio는 건너뛴다. 짝이 모자라 남은 page는 옮기지 않는다.
- 실험 guest는 transparent huge page를 끄고 부팅한다. 그래서 익명 page는 모두 4 KiB다.

**balloon**
- 기본 `virtio_balloon` 대신 자체 driver를 쓴다.
- 목표 크기는 host가 정한다. 부팅 인자로 주거나 `vm.resize` API로 바꾼다.
- guest가 빠른 tier를 더 달라고 하는 경로는 없다.
- OOM이 나면 느린 tier balloon을 1 MiB 줄인다.
- free page reporting은 협상만 하고, 처리 함수는 비어 있다.

**host 쪽**
- KVM patch가 guest adaptive PEBS를 다시 연다. upstream이 막아 둔 이유는 셋이다.
  - 기능이 깨져 있다.
  - guest가 host LBR을 읽을 수 있다.
  - event filter를 우회할 수 있다.

**본문과 다른 곳**

| 항목 | 본문 | 코드 |
|---|---|---|
| 범위 합치기 | 있다 (τ_merge) | 없다 |
| 맞바꾸기의 TLB flush | batch로 줄인다 | PTE마다 바로 한다. batching은 TODO 주석으로만 있다 |
| 샘플 이벤트 | load 지연 하나 | store도 65,535번에 1번 샘플한다 |
| 지연 문턱 | 64 ns | 기본값 60. 이 레지스터의 단위는 core cycle로 알고 있다 [추정: Intel 문서 일반 지식] |
| 막 나뉜 범위 | 값이 같으면 앞에 둔다 | 순위 꼭대기에서 잘라 내는 규칙이 더 있다 |

## 9. 우리 설계와 짧은 비교

- **우리 설계**: 아직 만들지 않았다.
  - guest가 page를 tier에 놓는다.
  - host는 한 host의 DRAM 예산에서 VM마다 DRAM 허용량을 준다.
  - 명령 중에 DRAM이 모자라면 guest가 "더 달라"고 요청한다.
  - 무거운 일은 명령이 끝나 LLM 대기가 시작될 때 몰아서 한다. 쓰이지 않은 page 판정, demotion, 반납이다.
- **가져올 것**
  - tier마다 node를 VM 전체 크기로 잡고 node별 balloon을 두는 공급 틀(그림 6).
    - 우리 허용량을 강제하는 수단으로 쓴다.
    - 크기를 정하는 방향은 반대다. host가 목표를 정하는 대신, guest가 요청하고 반납한다.
  - 맞바꾸기는 host 예산이 다 찼을 때만 쓴다.
  - 요청 남용은 tier별 token bucket(§7.3)으로 막는다.
- **가져오지 않을 것**: PEBS 추적과 gVA 범위 분류. 이유는 넷이다.
  - 우리 명령은 매번 새 process로 뜨고, page cache 비중이 크다 [기존 문서].
  - PEBS는 kernel이 대신 한 `read()` 복사와 cache에서 끝난 접근을 보지 못한다.
  - 우리 Firecracker는 guest에 PMU를 숨긴다 [코드 확인].
  - 자리 잡는 데 수 초가 걸린다.
- **시점**
  - Demeter는 명령 중에 계속 돈다.
  - 우리는 대기 시작에 몰아서 한다.
  - 그 비용은 VM당 약 55~95 ms로 추정한다. LLM 대기 중앙값은 SWE 1.7초, RL 7.7초다 [계산] [기존 문서].
- **새로움**
  - 아래 셋은 선행 연구가 있다.
    - guest가 배치하고 host가 tier별 크기를 정하는 것: HeteroOS, Demeter, TierVM
    - guest가 요청하고 host가 다른 VM에서 거두는 것: HeteroOS, Hyper-V
    - 쉬는 VM의 DRAM을 빌려주는 것: TierVM, VMware ESX
  - 찾지 못한 것은 두 가지다.
    - 무거운 일을 대기 시작에 몰고, 명령 중에는 허용량만 늘리는 시점 계약
    - 그 계약이 필요하다는 측정
- **Demeter 때문에 리뷰어가 물을 것**
  - "accessed bit 추적은 비싸다고 했는데 왜 쓰나?"
    - Demeter가 비싸다고 한 것은 hypervisor가 실행 중에 계속 비트를 지우며 VM 전체 TLB를 비우는 경우다.
    - 우리는 guest 안에서, 대기 중에 한 번 본다 [추정].
  - "§5.4에서 VM 사이 자유 배분(TPP-H)이 고정 몫에 졌다. 빌려주기가 필요한가?"
    - 그 실험의 workload는 쉬지 않는다. 진 이유가 추적 비용인지 배분 정책인지도 나눠 보이지 않았다.
    - 우리 workload로 견준 실측은 없다.
- 이전에 쓴 자세한 비교(이웃 연구 대조, 비용 추정 근거)는 [comparison-detail.md](comparison-detail.md)에 있다.

## 출처

- **Demeter 본문**
  - 사용자가 준 ACM PDF다. 원본은 `~/.claude/uploads/` 아래 `3731569.3764801.pdf`이고, repo에는 복사하지 않았다.
  - ACM DL은 bot 확인 화면 때문에 직접 받지 못했다.
- **artifact**: https://zenodo.org/records/16912877 (`sosp25-demeter.tar.gz`)
  - `patch/demeter.patch`
    - `mm/demeter/{core.c, range_tree.h, balloon.c, mpsc.h, sysfs.c, module.[ch]}`
    - `mm/exchange.c`
    - `arch/x86/kvm/{pmu.c, vmx/pmu_intel.c, vmx/vmx.c}`
    - `arch/x86/events/intel/ds.c`
  - `patch/hypervisor.patch`: balloon, PML
  - `bench/`, `script/demeter.py`
- **우리 쪽**
  - 비교의 근거와 이웃 연구 링크는 [comparison-detail.md](comparison-detail.md)의 9절에 있다.
  - Firecracker 1.17 PMU 숨김: `/home/ijkim/agent-sandbox-cxl-wt/27b/firecracker/src/vmm/src/cpu_config/x86_64/cpuid/intel/normalize.rs`
