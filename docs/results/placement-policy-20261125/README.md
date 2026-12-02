# 첫 배치: "가장 덜 바쁜 노드"인가, locality인가 (2026-11-25)

질문 1(사용자, 11-25, 원문): "세션 하나 띄워서 sandbox 배치에 대한 연구나 실증 보고서 산업계 보고서 조사해줄래? 가장 적은 부하로 하는게 정말 맞는 정책인지 추가적인 실험을 해도 괜찮아"

질문 2(사용자, 11-25, 상위 세션이 전한 원문): "file 기반 배치나 혹은 비슷한 논리의 locality 기반 배치가 없냐 라는 질문이 었어 당연히 몰아주는거랑 비교하는 것보다는 좋지"

이 문서는 세 가지로 답한다.
- **문헌과 업계 사례 조사**(1절, 6.1~6.2절): 원문을 열어 문장과 수치를 확인한 것만 적었다.
- **simulator 실험**(3~5절, 6.3~6.6절): 입력은 실측 trace이고, CPU 경합 모형은 11-05 실측과 맞춰 본 것을 그대로 썼다. 부하 기준 배치 규칙 25개, locality 배치 규칙 12개를 비교했다.
- **실측**(6.7절): 같은 image를 처음 읽을 때(cold)와 형제가 먼저 읽어 둔 때(warm)의 명령 시간을 bud05에서 trace 9개로 쟀다.

부하 기준 규칙 사이 차이는 실측하지 않았다. bud05 NUMA 0에서 낼 수 있는 크기(노드 4개 × 7코어)에서는 규칙 사이 차이가 seed 사이 차이보다 작아, 재도 구분이 되지 않는다(5.6절).

용어
- **배치**: 새 sandbox를 처음 어느 노드에 띄울지 정하는 일이다. 이 문서는 배치 한 번만 다룬다. 띄운 뒤 옮기는 일은 hand-off다.
- **처리량**: SLO를 지키는 가장 많은 sandbox 수에서, 코어당 쓸모 있게 쓴 CPU다. SLO는 아래 세 조건이다.
  - CPU 가중 slowdown 1.10 이하
  - 무거운 명령의 p99 slowdown 2.0 이하
  - 메모리가 넘치는 노드 시간 1% 이하
  
  표의 값은 같은 메모리 구성에서 "2개 뽑아 지금 CPU가 낮은 쪽, 옮기기 없음"에 대한 비다.
- **CPU 가중 slowdown**: 각 명령의 시간을 혼자 돌 때의 시간으로 나눈 비율을, 명령의 CPU 시간으로 가중 평균한 값이다.
- **무거운 명령**: CPU를 1초 이상 쓰는 test·build 명령이다.
- **pool**: 16개 노드가 함께 쓰는 CXL 메모리다. **expander**: 노드마다 따로 붙은 CXL 메모리다.
- **hand-off**: VM 메모리를 pool에 둔 채, 실행하는 노드만 바꾸는 것이다.
  - 무거운 명령이 시작할 때 그 노드에 빈 코어가 모자라면, 빈 코어가 가장 많은 노드로 넘긴다.
  - 멈춤은 10 ms로 두었다. 실측 VM 멈춤 3.3~4.8 ms보다 길게 잡은 값이다.
- **k개 뽑기**(power-of-k choices): 노드 k개를 무작위로 뽑아, 그중 가장 덜 바쁜 곳에 둔다.
- **몰림**(herding): 여러 배치가 한꺼번에 같은 노드로 가는 현상이다. 배치 순간의 부하 값이 방금 놓은 sandbox를 아직 반영하지 못하면, 모두가 "가장 덜 바빠 보이는" 노드 하나를 고른다.
- **"직전과 같은 노드" 비율**: 연이은 두 배치가 같은 노드에 간 비율이다. 노드 16개에 무작위로 두면 1/16 = 0.06이다. 이보다 크면 몰리고 있다.
- **CV**(변동계수): 노드 16개의 값(CPU 사용, 메모리, sandbox 수)의 표준편차를 평균으로 나눈 것이다. 노드 사이 차이를 나타낸다.
- **바로 세기**(record-insert): 놓는 순간 그 노드의 부하 값을 올려 적는 것이다. 다음 배치가 방금 놓은 것을 바로 본다.
- **GRPO group과 형제**: 같은 문제로 동시에 띄운 sandbox 8개(group)와, 그 안의 다른 sandbox들(형제)이다.
- **locality 배치**: 필요한 file(image, package, snapshot, data)을 이미 가진 노드를 고르는 배치다. 이 문서에서는 같은 task의 형제가 있는 노드를 고르는 것이다. 같은 노드의 형제는 image의 page cache를 한 벌로 나눠 쓴다.
- **page cache**: 커널이 읽은 file을 메모리에 남겨 둔 것이다. 같은 image file을 읽는 sandbox들은 한 벌을 나눠 쓸 수 있다(microVM이면 host page cache를 DAX로 매핑할 때).
- **첫 읽기**: 노드에 아직 없는 image page를 저장소에서 처음 읽는 시간이다. cold는 page cache가 비어 있는 상태, warm은 이미 있는 상태다.
- **CH-BL**(consistent hashing with bounded loads): 열쇠(여기서는 task)를 hash해 정한 노드 순서대로 돌며, 평균의 (1+ε)배를 넘지 않은 첫 노드에 둔다.

## 0. 답

### 0.1 locality 배치와 hand-off (질문 2)

**locality 배치는 문헌과 업계에 있지만, 늘 부하 조건에 묶여 있다. GRPO 형제처럼 같은 task가 같은 때 도는 부하에서는, 옮기지 않는 locality 배치가 크게 손해다. hand-off를 더하면 그 손해가 사라진다. locality 배치를 기준으로 하면 hand-off가 더하는 몫은 +16%~4.5배다.** 자세한 것은 6절이다.

1. **있다. 다만 늘 부하에 묶여 있고, agent sandbox 업계는 대부분 쓰지 않는다** [문헌].
   - Kubernetes ImageLocality는 기본으로 켜져 있다. 다만 "node heating"을 막으려고 image가 퍼진 비율을 곱해 일부러 약하게 둔다.
   - Daytona는 snapshot이 있는 runner만 고른다. 대신 snapshot을 runner의 1/3에 미리 퍼뜨려 둔다.
   - FaaS 연구(CH-BL, PASch, Palette)와 data 분석(delay scheduling, Quincy)은 모두 부하 상한이나 시간 상한을 둔다.
   - E2B, DSec, Modal, Lambda는 locality로 배치하지 않고, cache 계층으로 어느 노드든 빨리 읽게 만든다. Vercel과 Sandman은 몰림 때문에 일부러 하지 않았다.
   - 목표는 거의 늘 시작 지연이다. 메모리를 아끼려고 같은 image를 모으는 배치는 찾지 못했다.
2. **옮기지 않으면 locality 배치는 크게 손해다** [sim].
   - 처리량(2개 뽑기, 형제 무시, 옮기기 없음 대비)은 pool에서 0.26~0.91, DRAM만에서 0.40~0.76이다. 32코어 DRAM만에서는 대부분 SLO를 못 지킨다.
   - Kubernetes 점수 0.55~0.87, CH-BL(평균의 1.1배 상한) 0.48~0.91도 마찬가지다.
   - 형제는 같은 명령을 같은 때 돌려 CPU와 메모리를 함께 쓴다. 그래서 형제가 모인 노드가 뜨거워진다. 대기 ×2에서는 형제 시작 간격을 60초로 벌려도 거의 같다.
   - 아끼는 것은 노드 메모리의 4~6%(page cache)와 sandbox당 첫 읽기다. 첫 읽기는 simulator 가정(1 GB/s)으로 약 0.1초, 실측(6.7절)으로 0.2~1.3초다.
3. **hand-off를 더하면 locality 규칙도 가장 좋은 규칙과 같아진다** [sim].
   - 같은 locality 규칙의 옮기기 없음 대비 32코어 2.1~4.5배, 96코어 +37~87%, 192코어 +25~47%, 메모리가 먼저 막힐 때 +16~36%다.
   - 값은 퍼뜨리는 규칙 + hand-off와 같다(1.02~1.24).
4. **hand-off는 locality를 일부 되돌린다. 목적지도 형제를 보면 대부분 지킨다** [sim].
   - 보통 hand-off는 옮긴 sandbox의 62~70%가 목적지에서 image를 다시 읽는다. 아낀 page cache가 절반쯤으로 준다.
   - 형제가 있는 노드를 먼저 보는 hand-off는 처리량을 그대로 두고, 다시 읽기를 17~39%로 줄인다.
   - 저장소가 느리면(0.25 GB/s) 무거운 명령 p99가 보통 hand-off에서 1.98~2.34(SLO 2.0)이고, 형제를 보는 hand-off에서 1.70~1.92다.
5. **locality와 hand-off를 함께 쓰는 이득은 메모리가 먼저 막힐 때만 있고 작다** [sim].
   - 그 구성에서 locality + 형제를 보는 hand-off는 1.05~1.09다. hand-off만이면 1.01~1.02, locality만이면 0.79~0.91이다(4개씩 묶기는 1.06).
   - 형제 간격이 60초면 1.03~1.05로 준다.
   - CPU가 먼저 막히는 구성에서는 locality가 hand-off에 더하는 것이 없다.
6. **실측: 형제가 읽어 둔 image page를 쓰면 아끼는 시간은 명령 시간의 약 2%다** [실측].
   - bud05에서 trace 9개를 image page cache를 비운 뒤(cold)와 차 있을 때(warm) 재생했다. 차이는 trace마다 +0.20~+1.28초(중앙값 +0.47초), 합으로 +2.3%다.
   - 실효 읽기 속도는 0.1~2 GB/s다. 중앙값(약 0.55 GB/s)은 simulator의 두 가정(1, 0.25 GB/s) 사이다.
   - 로컬 NVMe라 원격 저장소보다 빠르다. 그래서 이 값은 하한이다.

### 0.2 "가장 덜 바쁜 노드"가 맞나 (질문 1)

**"가장 덜 바쁜 노드"는 방향은 맞다. 다만 부하를 무엇으로 세고 어디서 고르느냐에 따라 결과가 달라진다. hand-off가 있으면 배치 규칙은 거의 상관없어진다.** 아래 수치는 따로 표시하지 않으면 모두 [sim]이다(16노드, 3 seed 평균). 문헌에서 온 것은 [문헌], trace에서 바로 계산한 것은 [계산]으로 표시했다.

1. **"지금 부하가 가장 낮은 노드를 전체에서 고르기"는 몰려서 손해다.**
   - 새 sandbox는 배치 순간 거의 보이지 않는다. 첫 무거운 명령은 중앙값 58초 뒤에 오고, 시작 때 메모리는 일생 최고점의 1/7이다 [계산].
   - 그 1분 동안 96코어 × 16노드 cluster에는 약 410개가 새로 온다 [sim]. 전체에서 가장 낮은 노드를 고르면 이들이 그 노드로 몰린다. "직전과 같은 노드" 비율이 0.06이 아니라 0.5~0.99다.
   - 옮기지 않을 때 처리량:

     | 부하 값(전체에서 고름) | 처리량 |
     |---|---|
     | 지금 CPU | 0.87~0.95 |
     | 10초 평균 CPU | 0.72~0.86 |
     | 지금 메모리 | 0.61~0.84 |
     | max(CPU, 메모리) | 0.65~0.86 |
     | CPU + 메모리(dot-product) | 0.73~0.87 |

   - 이론(Mitzenmacher 2000, "오래된 부하 정보로 가장 덜 바쁜 곳을 고르면 무작위보다 나쁘다")과 같은 결과다 [문헌].
2. **몰림만 피하면 "덜 바쁜 곳" 규칙들은 서로 같다.** 아래 규칙들은 처리량이 0.95~1.04로, 탐색 해상도(약 1.3%)와 seed 차이 수준에서 같다.
   - 지금 CPU로 2~4개만 뽑아서 고르기
   - 놓는 순간 바로 세는 값으로 전체에서 고르기
     - sandbox 수(= 요청량. Kubernetes 기본값)
     - E2B 점수(예약 vCPU + 지금 CPU, 3개 뽑기)
     - 지금 CPU + 방금 놓은 수
   - 무작위(0.91~0.98)와 돌아가며(0.94~1.03)도 크게 나쁘지 않다.
3. **몰아넣기는 이 부하에서 나쁘다.** 같은 SLO에서 처리량은 다음과 같다.

   | 규칙 | 처리량 |
   |---|---|
   | best-fit(노드당 평균 수의 1.25배 상한) | 0.78~0.85 |
   | best-fit(2배 상한) | 0.49~0.57 |
   | 두 자원 best-fit | 0.83~0.92 |
   | Hermod식("빈 코어가 있으면 몰고, 바빠지면 퍼뜨리기") | 0.17~0.30, DRAM만 구성에서는 대부분 SLO를 못 지킴 |

   문헌에서 몰아넣기는 machine 수를 줄이거나 큰 작업 자리를 남기려고 쓴다. 꼬리를 줄이려고 몰아넣는 근거는 없었다 [문헌].
4. **미래를 알아도 이득은 작다. 노드마다 메모리가 막히는 경우만 예외다.** 아래는 지금 상태로는 얻을 수 없는 상한 참고값이다.

   | 미리 아는 것 | pool·expander에서 처리량 | DRAM만 구성에서 처리량 |
   |---|---|---|
   | 같은 repo의 평균 CPU | 0.98~1.04 | 0.99~1.04 |
   | 자기 trace의 평균 CPU | 1.00~1.07 | 1.03~1.07 |
   | 다음 60초 CPU와 일생 최고 메모리(oracle) | 1.03~1.05 | 1.12~1.25 |

   DRAM만 구성에서는 노드마다 메모리가 막고, sandbox가 배치 뒤 자란다. 배치 때 이 증가를 모르는 것이 손해의 원인이다. pool은 이 손해를 cluster 전체로 흡수한다. 그래서 pool에서는 oracle의 이득이 3~5%로 준다.
5. **GRPO group(같은 문제의 sandbox 8개를 동시에 띄움): 형제를 떼어 두면 낫고, 모으면 크게 나쁘다.** 옮기지 않을 때 32·96코어 기준이다.

   | 배치 | 형제 규칙 | 처리량 |
   |---|---|---|
   | 전체에서 지금 CPU가 낮은 곳 | 형제 무시 | 0.57~0.74. 형제의 60~69%가 다른 형제가 있는 노드에 놓인다(무작위면 19%) |
   | 같은 규칙들 | 형제 떼어 두기 | 1.01~1.12 |
   | 같은 규칙들 | 8개 모두 모으기 | 0.19~0.71 |

   Lambda도 같은 함수의 slot을 일부러 퍼뜨린다 [문헌].
6. **hand-off가 있으면 배치 규칙은 결과를 거의 바꾸지 않는다.**
   - pool + hand-off에서는 규칙 24개(oracle 제외)의 처리량 차이가 칸마다 0.8~2.9% 안이다. 몰아넣기, Hermod식, 몰리는 규칙도 모두 들어간다. 이 차이는 탐색 해상도와 seed 차이 수준이다.
   - 값은 32코어에서 1.19~1.22, 96코어에서 1.08~1.10, 192코어에서 1.03~1.05다. 가장 좋은 배치 규칙보다 높고, 미래를 아는 oracle 배치(1.03~1.05)보다도 높거나 같다.
   - GRPO 형제를 모아도 손해가 없다(1.06~1.29). 그래서 page cache를 나누려고 형제나 같은 image를 모으는 배치를 CPU 비용 없이 쓸 수 있다.

**우리 설계에 주는 뜻**(7절)
- "2개 뽑아 덜 바쁜 쪽" 또는 sandbox 수로 퍼뜨리는 단순한 배치에, 무거운 명령이 시작할 때 hand-off를 더하면 충분하다. 이 설계는 업계 sandbox 시스템과 같은 배치를 쓴다.
- 배치를 더 똑똑하게 만들어서 얻을 몫은 hand-off 몫보다 작다.
- hand-off가 있으면 배치의 자유도를 CPU가 아닌 목적(같은 task·image를 모아 page cache 나누기)에 쓸 수 있다. 다만 그 이득은 메모리가 먼저 막힐 때만 있고 작다(+3~8%).
- 그렇게 쓸 때는 hand-off 목적지도 형제가 있는 노드를 먼저 봐야 한다.

## 1. 문헌과 업계 사례

원문(논문 PDF, 공식 문서, 공식 repo 코드)을 열어 문장과 수치를 확인한 것만 적었다. 모두 [문헌]이다.
- 확인은 이 세션의 조사 subagent 둘이 원문을 내려받아 했다.
- PDF와 clone한 repo는 repo 밖에 두었고, 그 안의 코드는 실행하지 않았다.
- [node-balance 7절](../node-balance-20261125/README.md#7-문헌-근거)에서 이미 확인한 출처(Borg, Resource Central, Protean, LAVA, Coach, Pond, DSec, Sandman, AWS RL blog 등)는 표에 한 줄로만 다시 쓴다.

### 1.1 정책별 표

| 정책 | 누가 쓰나 | 무엇을 최적화하나 | 근거(원문 문장, 수치, 조건) |
|---|---|---|---|
| **2개(k개) 뽑아 덜 바쁜 쪽** (power-of-k) | DSec(DeepSeek), E2B(K=3), Sparrow | 평균·꼬리 지연, 오래된 부하 정보에 강함 | Mitzenmacher, TPDS 2000 [초록](https://www.eecs.harvard.edu/~michaelm/abstracts/tpds2000.html), [확장판](https://www.eecs.harvard.edu/~michaelm/NEWWORK/postscripts/oldinfo-jver-submit.pdf): "having incoming tasks choose the least loaded of two randomly chosen processors is extremely effective over a large range of possible system parameters". 조건: Poisson 도착, 지수 서비스, 서버 100대, 부하 0.5·0.9 |
| **전체에서 가장 덜 바쁜 곳** (global least-loaded) | Daytona(상위 10개 중 무작위로 완화) | 지금 값이 정확할 때의 평균 지연 | 같은 논문: "having tasks go to the apparently least loaded server can significantly hurt performance". 부하 정보가 T초 늦으면 "for even very small values of T the strategy performs worse than randomly selecting a queue, especially under high loads". 원인은 "all the tasks that arrive over those T seconds will go only to the small set of servers that appear lightly loaded … herd behavior". 고치는 법은 배치하는 순간 그 서버의 부하를 올려 적는 것("record-insert") |
| **요청량으로 퍼뜨리기** (LeastAllocated) | Kubernetes 기본값 | 나중에 늘어날 사용량 대비 | [Kubernetes 문서](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/): "although actual memory or CPU resource usage on nodes is very low, the scheduler still refuses to place a Pod on a node if the capacity check fails. This protects against a resource shortage on a node when resource usage later increases". [점수 문서](https://kubernetes.io/docs/reference/scheduling/config/): "LeastAllocated (default), MostAllocated and RequestedToCapacityRatio". 점수는 요청량 ÷ 용량이다([source](https://github.com/kubernetes/kubernetes/blob/master/pkg/scheduler/framework/plugins/noderesources/least_allocated.go)) |
| **퍼뜨리기(같은 함수 떼어 두기)** | AWS Lambda Placement service | 고른 사용률, 상관된 burst 줄이기 | [Firecracker, NSDI 2020](https://www.usenix.org/system/files/nsdi20-paper-agache.pdf) 4.1.1절: "ensuring that the utilization of resources including CPU, memory, network, and storage is even across the fleet and the potential for correlated resource allocation on each individual worker is minimized". 같은 application의 여러 workload는 "behave as a single workload". 배치 시간 "typically takes less than 20ms" |
| **퍼뜨리기(sandbox 업계)** | E2B, Daytona, AgentENV(Kimi), Modal, DSec, Sandman | 부하 균형, 생성 지연 | [E2B `placement_best_of_K.go` @30723ed](https://github.com/e2b-dev/infra/blob/30723eda26cb06e4a85c5c8c189101617de393f5/packages/api/internal/orchestrator/placement/placement_best_of_K.go): "sample K ready nodes, score by the higher of CPU load and hugepage-pool load, pick the lowest". CPU 점수 = (예약 vCPU + 생성 중 + 0.5 × 바쁜 코어) ÷ (R × 코어), 기본 K=3, R=4. [Daytona v0.190.0](https://github.com/daytonaio/daytona/blob/v0.190.0/apps/api/src/sandbox/services/runner.service.ts): image가 있는 runner만 남기고 가용 점수 상위 10개 중 무작위. CPU 90%, 메모리 75% 위는 지수 벌점. [AgentENV `strategy.go`](https://github.com/kvcache-ai/AgentENV/blob/c19d0e8eb94934874e3e2f10fe798dc1b2dac403/services/scheduler/internal/strategy.go): 기본 `"strategy": "round_robin"`, 문턱을 넘는 노드는 먼저 거른다. [Modal blog](https://modal.com/blog/scaling-to-1-million-concurrent-sandboxes-in-seconds): "looks more like load balancing than traditional container scheduling", "Workers accept the scheduling request if they have free resources, or otherwise reject it". DSec power-of-k, Sandman 퍼뜨려 생성 p99 57초 → 8초([node-balance 7.2절](../node-balance-20261125/README.md#72-자원-낭비-stranding-단편화-다중화)) |
| **묶어 보내기와 늦은 결정** (batch sampling, late binding) | Sparrow | 여러 task로 된 job의 완료 시간(가장 늦은 task) | [Sparrow, SOSP 2013](https://www.andrew.cmu.edu/user/gaurij/18-847F-Readings/sparrow.pdf): "The power of two choices performs poorly for parallel jobs because job response time is sensitive to tail task wait time". "server queue length is a poor indicator of wait time". 부하 80%에서 batch sampling은 task마다 뽑기의 0.73배, late binding은 다시 0.55배로 omniscient의 5%(4 ms) 안. 조건: 4코어 machine 10,000대 simulation, 100-task job, task 평균 100 ms |
| **몰아넣기** (best-fit, MostAllocated, binpack) | Nomad 기본값, ECS binpack, Kubernetes MostAllocated(선택), classic Swarm binpack(선택) | 쓰는 machine 수, 큰 작업 자리 | [Nomad](https://developer.hashicorp.com/nomad/docs/concepts/scheduling/how-scheduling-works): "Scoring is primarily based on bin packing, which is used to optimize the resource utilization and density of applications", 같은 job끼리는 anti-affinity로 "reducing the probability of correlated failures". [ECS](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task-placement-strategies.html): binpack은 "minimizes the number of container instances in use", 서비스 기본은 AZ에 spread. [classic Swarm](https://github.com/docker-archive/classicswarm/blob/master/docs/scheduler/strategy.md): "binpack … leaves room for bigger containers on unused machines", 기본은 spread. Borg: best fit은 "hurts applications with bursty loads"([node-balance 7.1절](../node-balance-20261125/README.md#71-성능-꼬리-간섭-cxl)) |
| **낮은 부하에서만 몰기** (hybrid) | Hermod(OpenWhisk 위 연구), Trimaran TargetLoadPacking(Kubernetes 확장, alpha) | 낮은 부하에서 server 수·cold start, 높은 부하에서 꼬리 | [Hermod, SoCC 2022](https://www.cs.columbia.edu/~kkaffes/papers/hermod-socc22.pdf): "both random and locality-based load balancing across servers are ineffective at high load; least-loaded balancing is necessary". "At low loads, the spreading of function invocations leads to the usage of more servers than necessary and more function cold starts". 무작위·locality 기반은 부하 0.55부터 slowdown이 오르고 least-loaded는 0.8까지 낮다. [TargetLoadPacking](https://github.com/kubernetes-sigs/scheduler-plugins/blob/master/pkg/trimaran/targetloadpacking/README.md): "Implements a packing policy up to a configured CPU utilization, then switches to a spreading policy among the hot nodes". 기본 목표 40%. 성능 수치는 공개하지 않았다 |
| **여러 자원을 함께 보기** (dot-product, L2, balanced) | Tetris, Microsoft VMM, Kubernetes BalancedAllocation, E2B(max), Daytona(가중합) | 단편화, 자원 하나만 차는 것 막기 | [Tetris, SIGCOMM 2014](https://home.cse.ust.hk/~weiwa/teaching/Fall15-COMP6611B/reading_list/Tetris.pdf): "The alignment score is a weighted dot product between the vector of machine's available resources and the task's peak usage of resources". YARN 250노드에서 makespan과 job 완료 시간 30% 넘게 개선. 단 task의 최고 사용량을 미리 안다고 둔다(이전 실행에서 추정). [Panigrahy 외, MSR 2011](https://microsoft.com/en-us/research/wp-content/uploads/2011/01/VBPackingESA11.pdf): "the benefit is small when the dimensions are positively correlated … the benefit increases when the dimensions are negatively correlated", 가장 좋을 때 bin "up to ten percent" 적게. "Microsoft's Virtual Machine Manager uses the Dot-Product and Norm-based Greedy" |
| **같은 image·함수 함께 두기** (locality) | OpenWhisk(home invoker), Daytona(image 필터), Kubernetes ImageLocality(약하게), 연구(package-aware, CH-RLU) | warm container, image·package cache 적중 | [OpenWhisk](https://github.com/apache/openwhisk/blob/master/core/controller/src/main/scala/org/apache/openwhisk/core/loadBalancer/ShardingContainerPoolBalancer.scala): "the chance to get a warm container is the best on the home invoker", 단점 "two heavy workloads landing on the same invoker can override each other". [ImageLocality source](https://github.com/kubernetes/kubernetes/blob/master/pkg/scheduler/framework/plugins/imagelocality/image_locality.go): 점수를 image가 퍼진 노드 수로 줄여 "node heating problem"을 막는다. [Package-aware, ICPE 2018](https://research.spec.org/icpe_proceedings/2018/companion/p101.pdf): "66% performance improvement at the cost of a (manageable) higher node imbalance". [CH-RLU, HPDC 2022](https://afuerst.github.io/assets/lbfaas.pdf): "locality alone is insufficient: server load is also an important parameter", 함수 지연 2배 넘게 감소. Lambda는 배치가 아니라 chunk cache로 locality를 얻는다: worker cache 적중 중앙값 67%([ATC 2023](https://www.usenix.org/system/files/atc23-brooker.pdf)) |
| **같은 group 함께 두기(메모리 공유)** | VenusRL(연구) | 노드당 sandbox 수 | [VenusRL, arXiv 2610.03286](https://arxiv.org/pdf/2610.03286): 같은 prompt에서 띄운 sandbox끼리 page를 나눈다. 400 GB 노드에서 E2B 방식 100개 → 실제 메모리로 받기 743개 → page 공유 905개. 운영 노드 메모리 사용은 약 8%였다 |
| **예측 사용량 기반** | Resource Central(Azure), Owl·Golgi(Alibaba Function Compute), Jiagu(Huawei), Gsight | oversubscription 밀도, 같은 SLO에서 비용 | Resource Central은 예측 p95로 "avoids oversubscribing a server if another server can accommodate the new VM"([node-balance 7.4절](../node-balance-20261125/README.md#74-장애-정비-옮기는-비용)). [Jiagu, ATC 2024](https://www.usenix.org/system/files/atc24-liu-qingyuan.pdf): random forest 예측으로 Kubernetes보다 밀도 +54.8%. [Golgi, SoCC 2023](https://cse.hkust.edu.hk/~weiwa/papers/golgi-socc23.pdf): 비용 −42%(EC2). [Gsight, SC 2021](https://ynyang1.github.io/pdf/Gsight-SC-21.pdf): best-fit 대비 밀도 +18.79%, worst-fit 대비 +48.48%. [Owl, SoCC 2022](https://cse.hkust.edu.hk/~weiwa/papers/owl-socc2022.pdf): 함께 둔 sandbox의 간섭 profile로 배치, VM 비용 −43.80%. 모두 같은 함수가 여러 번 불려 profile이 쌓인다는 전제다 |
| **oversubscription을 보는 배치** | Borg, Protean, Coach(Azure) | 받기 한계와 단편화 | [node-balance 7.2절](../node-balance-20261125/README.md#72-자원-낭비-stranding-단편화-다중화). Protean은 큰 VM의 failover용으로 machine 일부를 비워 둔다. Coach는 CPU를 oversubscribe하면 병목이 메모리로 옮겨 간다고 쓴다 |
| **배치는 빨리, 고치기는 따로** | Twine(Meta) | 배치 속도, 나중 재배치 | [Twine, OSDI 2020](https://www.usenix.org/system/files/osdi20-tang.pdf): "we optimized the allocator to make quick decisions … ReBalancer runs asynchronously and continuously to improve upon the allocator's allocation decisions" |

**배치 정책이 없다고 확인한 것**
- Serverless in the Wild(ATC 2020)는 keep-alive 연구다. OpenWhisk 부하 분산은 설명만 한다.
- RunD(ATC 2022)는 노드 하나의 밀도 연구다.
- Kimi·MiniMax 기술 보고서, AReaL, SkyRL, slime, SWE-smith, R2E-Gym에서는 sandbox를 어느 노드에 두는지 밝힌 문장을 찾지 못했다.

**확인하지 못한 것**: 아래는 인용하지 않았다.
- Aumala 외 CCGrid 2019(package-aware, consistent hashing with bounded loads): 검색 요약만 봤다.
- Autopilot(EuroSys 2020), Medea(EuroSys 2018): 원문을 열지 못했다.

질문에 적힌 "Hermes"는 위 표의 Hermod(SoCC 2022)를 가리키는 것으로 보고 Hermod를 확인했다.

### 1.2 문헌이 말하는 것

1. **운영 중인 sandbox 시스템은 모두 퍼뜨린다.**
   - E2B(3개 뽑기), DSec(k개 뽑기), Daytona(상위 10개 중 무작위), AgentENV(돌아가며), Modal, Sandman, Lambda가 그렇다. 배치 때 몰아넣는 곳은 찾지 못했다.
   - 밀도는 배치가 아니라 노드의 받기 규칙에서 나온다. E2B의 CPU 4배 overcommit, AgentENV의 balloon 9.6배, VenusRL의 실제 메모리 받기가 그 예다.
2. **"전체에서 가장 덜 바쁜 곳"은 부하 값이 늦으면 무작위보다 나쁘다.**
   - 이론(Mitzenmacher)과 운영 구현이 같은 쪽을 가리킨다.
   - 운영 구현은 모두 "방금 놓은 것이 아직 안 보이는" 문제를 피하는 장치를 둔다.
     - E2B는 뽑기에 예약량을 더한다.
     - Daytona는 상위 10개 중에서 무작위로 고른다.
     - Kubernetes는 요청량을 본다.
     - Trimaran은 최근에 놓인 pod의 요청량을 지금 값에 더한다.
3. **몰아넣기는 목적이 다르다.**
   - machine 수를 줄이거나(Nomad, ECS, MostAllocated), 큰 작업 자리를 남기려는 것이다(Swarm, Protean, LAVA).
   - 높은 부하에서는 Hermod도 least-loaded로 바꾼다.
   - 꼬리 지연을 줄이려고 몰아넣는 근거는 없다.
4. **여러 자원 점수는 자원 사이 상관이 음일 때만 크게 듣는다**(Panigrahy). Tetris의 30%는 최고 사용량을 미리 아는 batch job의 결과다.
5. **함께 두기는 늘 부하 조건과 같이 쓴다.**
   - locality만 보면 노드가 뜨거워진다(OpenWhisk 단점, Kubernetes node heating, Hermod 측정).
   - Lambda는 같은 함수를 일부러 떼어 둔다. 같은 group을 모으면 메모리를 아낀다(VenusRL).
   - CPU 쪽에서 GRPO group을 떼어 두라는 규칙을 밝힌 문헌은 찾지 못했다.
6. **예측 기반 배치는 같은 함수가 수없이 반복되는 FaaS에서 나왔다.**
   - agent sandbox 시스템은 지금 상태만 쓴다.
   - 예외는 VenusRL의 메모리 증가 예측(같은 template profile)인데, 배치가 아니라 받기에 쓴다.

## 2. agent sandbox에서 "부하"를 무엇으로 셀까

### 2.1 새 sandbox는 배치 순간 거의 보이지 않는다

264 trace를 LLM 대기 ×2, vCPU 4로 혼자 돌린다고 보고 계산했다 [계산].

| 값 | 중앙값 | 범위 |
|---|---|---|
| sandbox 수명 | 396초 | |
| 첫 명령이 CPU를 쓰기 시작하는 때 | 5.1초 | |
| 첫 무거운 명령(CPU 1초 이상)이 시작하는 때 | 58초 | p25 25초, p75 123초 |
| 첫 무거운 명령 전에 지나는 수명 비율 | 15% | 29%의 sandbox는 수명의 1/4이 지난 뒤 |
| 시작 때 메모리 | 0.10 GiB | |
| 일생 최고 메모리 | 0.72 GiB | p90 4.8 GiB, 시작의 7.2배(중앙값) |
| 혼자 돌 때 평균 CPU | 0.21코어 | 평균 0.39, p90 0.99 |

[11-05 실측](../pool-mover-20261105/README.md) 4절도 같다. 넓게 쓰는 sandbox의 40%는 수명의 1/4이 지난 뒤에야 처음 넓게 쓴다.

그래서 "지금 CPU"와 "지금 메모리"는 방금 놓인 sandbox를 약 1분 동안 세지 못한다. Mitzenmacher의 용어로는 부하 정보가 약 1분 늦은 것과 같다.
- 96코어 × 16노드를 SLO 지점(코어당 2.16개)으로 채우면 초당 7.1개, 58초에 약 410개가 새로 온다. 노드당 26개다 [sim].
- 192코어면 58초에 약 860개다 [sim].
- 전체에서 가장 낮은 노드를 고르면, 이 동안 온 sandbox가 같은 노드로 몰린다.

### 2.2 후보별 판단

| 부하 값 | 장점 | 문제 | 이 연구의 판단(5절 근거) |
|---|---|---|---|
| 지금 CPU | 실제 경합을 본다 | 새 sandbox는 약 1분 동안 0이다. 10 ms~1초 단위로 흔들린다. 부드럽게(10초 평균) 하면 더 늦어진다 | k개 뽑기와 함께라면 기준(1.00). 전체에서 고르면 0.87~0.95, 10초 평균이면 0.72~0.86 |
| 지금 메모리 | 메모리가 막는 구간의 실제 제약이다 | 새 sandbox는 시작 메모리만 보인다(최고점의 1/7). VM은 한 번 쓴 메모리를 놓지 않아 노드마다 천천히 벌어진다 | 2개 뽑기도 0.92~1.01로 CPU보다 조금 나쁘다. 전체에서 고르면 0.61~0.84로 가장 많이 몰린다 |
| 요청량 = sandbox 수 | 놓는 순간 바로 센다(record-insert). 흔들리지 않는다 | 크기가 제각각이면 큰 sandbox 몇 개가 한 노드에 몰리는 것을 못 본다([placement-imbalance](../placement-imbalance-20261119/README.md)에서 크기를 넓히자 이점이 거의 사라짐) | 전체에서 골라도 몰리지 않는다(0.95~1.03). agent sandbox는 요청이 template마다 같아 사실상 수다 |
| max(CPU, 메모리), CPU + 메모리 | 막히는 자원을 본다(E2B, dot-product) | 지금 값만 쓰면 위 두 문제를 다 가진다 | 전체에서 고르면 0.65~0.87. E2B처럼 예약량을 섞거나(0.99~1.04), 방금 놓은 수를 더하면(0.98~1.06) 몰림이 사라진다 |

결론적으로 "부하"는 **놓는 순간 바로 바뀌는 값**이어야 한다. sandbox 수, 예약량, 또는 "지금 값 + 방금 놓은 수 × 평균 증가"가 그렇다. 아니면 k개만 뽑아 몰림을 막아야 한다. 둘 중 하나면 어느 값을 써도 결과가 같다.

## 3. 실험 설정

simulator 분석이다.
- 입력은 실측 trace다.
- CPU 경합 모형은 [11-05 실측](../pool-mover-20261105/README.md)과 맞춰 본 [`fairsim.py`](../../../experiments/capsim/fairsim.py)를 그대로 쓴다(4절).
- [`placesim.py`](../../../experiments/capsim/placesim.py)는 그 사본에 배치 규칙만 바꿀 수 있게 한 것이다. 원본은 고치지 않았다.

| 항목 | 값 |
|---|---|
| workload | 다언어 SWE 264 trace의 10-14 Docker 재생 [실측 입력]. 명령별 10 ms CPU, 시작 때와 최고점 메모리를 쓴다. LLM 대기는 기록의 ×2이고, 민감도에서 ×1, ×4도 본다 |
| cluster | 16노드. 노드 코어 32/96/192. DRAM 2·4 GiB/코어 |
| 메모리 구성 | pool(16노드가 CXL을 함께 씀, DRAM과 같은 양), 노드별 expander(같은 양을 노드마다), DRAM만 |
| 옮기기 | 없음, 또는 hand-off(pool에서만). 무거운 명령이 시작할 때 그 노드에 명령 폭 + 1코어가 비어 있지 않으면, 빈 코어가 가장 많은 노드로 넘긴다. 멈춤 10 ms |
| VM | vCPU 4(민감도에서 2, 8). 한 번 쓴 최고점 메모리를 계속 잡는다. guest 고정 0.1 GiB [추정] |
| 받기 | 지금 쓰는 메모리로 받는다(overcommit). 쓸 수 있는 용량의 90% 안이면 받는다. pool은 cluster 전체로, expander와 DRAM은 노드마다 본다. 뽑은 후보가 모두 차면 전체 노드에서 같은 규칙으로 다시 고른다 |
| SLO | 3 seed 평균으로 CPU 가중 slowdown ≤ 1.10, 무거운 명령 p99 ≤ 2.0, 메모리 넘침 노드 시간 ≤ 1% |
| 비교 값 | SLO를 지키는 가장 많은 sandbox 수에서의 처리량. 같은 메모리 구성의 "2개 뽑아 지금 CPU가 낮은 쪽, 옮기기 없음"에 대한 비로 쓴다 |
| 실행 | 600초 데우기 + 2,400초 측정, seed 3개. sandbox 수는 0.3~8개/코어에서 log 이분 탐색 8번(해상도 약 1.3%) |

**배치 규칙**: 모두 배치 순간의 상태만 본다. 예측과 oracle은 참고용 상한이다.

| 이름 | 고르는 법 |
|---|---|
| 무작위 | 노드 하나를 무작위로 |
| 돌아가며 | 정해진 순서로 다음 노드(AgentENV 기본값) |
| CPU 지금, 2개/4개 뽑기/전체 | 직전 10 ms의 CPU 사용이 가장 낮은 노드 |
| CPU 10초 평균 | 같은 기준을 10초 지수 평균으로. 모니터링 값처럼 부드러운 신호다 |
| 메모리 지금 | 지금 쓰는 메모리 ÷ (DRAM + 그 노드 몫의 CXL)이 가장 낮은 노드 |
| sandbox 수 | 살아 있는 sandbox가 가장 적은 노드. 모든 sandbox가 같은 vCPU와 크기를 요청하므로 요청량 기준(Kubernetes LeastAllocated)과 같다 |
| max(CPU, 메모리) | 두 비율 중 큰 쪽이 가장 낮은 노드. CPU는 10초 평균 |
| CPU + 메모리 | 두 비율의 합이 가장 낮은 노드. 요청이 모두 같을 때 dot-product 점수와 같다 |
| E2B 점수, 3개 뽑기 | max((4 × sandbox 수 + 0.5 × 지금 CPU) ÷ (4 × 코어), 메모리 비율). E2B 코드의 기본값(K=3, R=4)이다. hugepage pool은 지금 쓰는 메모리로 대신했다 |
| Hermod식 | 10초 평균 CPU가 80% 아래인 노드가 있으면 그중 sandbox가 가장 많은 노드에 몰고, 없으면 CPU가 가장 낮은 노드 |
| 몰아넣기(best-fit) | 메모리가 가장 찬 노드부터 채운다. 노드 몫(DRAM + CXL)의 90%와 "노드당 평균 sandbox 수의 1.25배(또는 2배)"를 넘지 않는다. 뒤의 상한은 Kubernetes MostAllocated의 할당 가능량에 해당한다. 상한이 없으면 pool에서는 한 노드에 다 몰려 SLO를 지킬 수 없었다(CPU 가중 6.05) |
| 두 자원 best-fit(L2) | 놓은 뒤 남는 (1 − CPU, 1 − 메모리)의 길이가 가장 짧은 노드. 같은 1.25배 상한 |
| CPU 지금 + 바로 세기 | (지금 CPU + 평균 CPU × 최근 60초에 놓은 수) ÷ 코어가 가장 낮은 노드. 평균 CPU는 sandbox 하나의 평균(0.39코어)이다 |
| max(CPU, 메모리) + 바로 세기 | 위 CPU 값과 (지금 메모리 + 평균 증가 × 최근에 놓은 수) ÷ 용량 중 큰 쪽 |
| [참고] 예측 CPU | 노드의 sandbox마다 "같은 repo의 다른 trace 평균 CPU"를 더한 값이 가장 낮은 노드. 만들 때 아는 정보로 하는 현실적인 예측이다 |
| [참고] 자기 trace 평균 CPU | 위와 같되 자기 trace의 평균을 정확히 안다 |
| [참고] oracle | 노드의 sandbox들이 앞으로 60초 동안 혼자 돌 때 쓸 CPU, 그리고 그들의 일생 최고 메모리 합. 둘 중 큰 비율이 가장 낮은 노드 |

"바로 세기" 두 규칙은 main grid가 시작한 뒤에 더했다. 같은 코드로 따로 돌렸다(`extra`).

**GRPO group 실험**: 같은 trace의 sandbox 8개가 10초 안에 함께 시작한다. 8개가 모두 끝나야 그 group이 다음 task를 받는다(group마다 동기 step). 형제 규칙은 다섯이다.
- 형제 무시
- 형제 떼어 두기: 형제가 없는 노드가 후보에 있으면 그중에서 고른다. 무작위 배치에서는 형제가 없는 노드 중에서 무작위로 고른다.
- 2개씩 묶기, 4개씩 묶기: 묶음 안은 한 노드에, 묶음끼리는 떼어 둔다.
- 8개 모두 모으기

같은 노드에 형제가 있으면 image page cache 0.14 GiB를 아낀다고 둔다.
- 이 값은 task 전용 layer working set의 평균이다([image-placement](../image-placement-20261118/README.md)). DAX(파일을 guest page cache로 복사하지 않고 host 메모리에 직접 매핑하는 방식)로 같은 노드의 sandbox가 image page를 나눌 때의 값이다. 그래서 모으기에 유리한 쪽이다.
- 같은 trace를 복제한 재생이라, 형제의 burst가 실제보다 더 겹친다(떼어 두기에 유리한 상한).

## 4. 실측과 맞춰 본 범위

- **맞춰 본 것: 노드를 나눠서 생기는 손실.** 이 simulator의 CPU 모형은 [expander-vs-pool 3절](../expander-vs-pool-20261125/README.md#3-cpu-모형-확인-11-05-실측과-비교)에서 11-05 실측(15코어 pool 2개, 사용률 40%)과 비교했다.
  - 고정 2 × 15코어와 공유 30코어의 차이가 실측 0.10, simulator 0.11이다.
  - 절대값은 실측이 약 0.2 높다.
  - simulator의 hand-off(무거운 명령 시작 때만)는 실측의 반응형 이동보다 덜 되찾는다(실측 80%, simulator 60%). 그래서 hand-off의 이득은 여기서 작게 나오는 쪽이다.
- **맞춰 보지 않은 것: 배치 규칙 사이 차이.**
  - 11-05 실측 harness에는 "container가 가장 적은 pool"(위의 sandbox 수) 규칙만 있다.
  - 노드 16개에서 생기는 몰림은 실측한 적이 없다.
  - 그래서 5절의 규칙별 수치는 모두 [sim]이다. 몰림의 크기는 문헌(Mitzenmacher, Sparrow)의 이론·simulation과 방향만 맞춰 보았다.
- **입력의 한계.**
  - 10-14 profile은 낮은 clock(schedutil)에서 쟀다. 4 GHz 고정에 비해 CPU 시간이 약 2.1배다.
  - 그래서 대기 ×2가 기록된 LLM 속도에 4 GHz CPU를 쓴 경우에 가깝다([expander-vs-pool 2절](../expander-vs-pool-20261125/README.md)).
- **locality 모형(6절)에서 실측에 기댄 것과 아닌 것.**
  - task별 page cache 크기 u_t는 11-03 cold 재생 실측이다. 이번 6.7절 재생에서 1 MiB 안으로 다시 나왔다.
  - 첫 읽기 속도의 가정(1, 0.25 GB/s)은 6.7절 실측의 실효 속도 범위(0.1~2 GB/s) 안에 있다.
  - 같은 노드 형제끼리 page cache를 나누는 것은 Docker overlayfs에서는 커널이 그렇게 한다. microVM에서는 DAX가 있어야 하고, 이것은 재지 않았다.
  - locality 규칙 사이 처리량 차이와 형제가 모인 노드의 CPU 몰림은 [sim]이다. 형제 몰림의 방향은 [11-05 실측](../pool-mover-20261105/README.md) 5.1절(group 8개가 한 노드에 몰리면 tool 시간 2.87배)과 같다.

## 5. 결과

sweep은 다음과 같다. 모두 [sim]이다.
- bud04 NUMA 0: main 552칸 중 537칸, 같은 밀도 비교 600칸(15분)
- bud05 NUMA 0: GRPO 168칸, 민감도 104칸 중 98칸, 바로 세기 48칸
- 빠진 21칸은 모두 oracle이다. 표에서 빈칸으로 두었다.
  - oracle은 배치마다 노드의 모든 sandbox에 대해 앞으로 60초를 더한다. 그래서 sandbox가 많은 칸에서는 실행 한 번에 15분 넘게 걸렸다.
  - 다른 세션의 실측이 서버를 기다리고 있어 끝까지 돌리지 않았다.
  - 끝난 oracle 칸은 main 9칸, 민감도 2칸이다. oracle은 참고용 상한이라 빠진 칸이 답을 바꾸지 않는다.

전체 표는 [`main.csv`](main.csv), [`grpo.csv`](grpo.csv), [`robust.csv`](robust.csv), [`fixed.csv`](fixed.csv)에 있다.

### 5.1 독립 sandbox, 옮기기 없음: 처리량

값은 같은 메모리 구성의 "CPU 지금, 2개 뽑기"에 대한 비다. "D2"는 DRAM 2 GiB/코어를 뜻한다.

**pool, 옮기기 없음**

| 배치 | 32코어 D2 | 32코어 D4 | 96코어 D2 | 96코어 D4 | 192코어 D2 | 192코어 D4 |
|---|---|---|---|---|---|---|
| 무작위 | 0.91 | 0.91 | 0.97 | 0.96 | 0.97 | 0.97 |
| 돌아가며 | 0.94 | 0.95 | 0.98 | 0.97 | 0.99 | 0.98 |
| CPU 지금, 2개 뽑기 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| CPU 지금, 4개 뽑기 | 1.00 | 0.97 | 1.00 | 1.00 | 1.00 | 0.99 |
| CPU 지금, 전체 | 0.91 | 0.92 | 0.95 | 0.94 | 0.95 | 0.94 |
| CPU 10초 평균, 2개 뽑기 | 0.98 | 0.99 | 1.00 | 0.98 | 0.99 | 0.99 |
| CPU 10초 평균, 전체 | 0.72 | 0.76 | 0.83 | 0.80 | 0.84 | 0.86 |
| 메모리 지금, 2개 뽑기 | 0.92 | 0.93 | 0.94 | 0.94 | 0.94 | 0.94 |
| 메모리 지금, 전체 | 0.61 | 0.64 | 0.78 | 0.81 | 0.84 | 0.83 |
| sandbox 수, 2개 뽑기 | 0.95 | 0.99 | 0.98 | 0.99 | 1.00 | 0.99 |
| sandbox 수, 전체 | 0.95 | 0.98 | 1.00 | 0.99 | 0.99 | 1.00 |
| max(CPU, 메모리), 2개 뽑기 | 0.97 | 0.99 | 1.00 | 1.00 | 0.98 | 0.99 |
| max(CPU, 메모리), 전체 | 0.75 | 0.81 | 0.80 | 0.82 | 0.86 | 0.85 |
| CPU + 메모리(dot-product), 전체 | 0.75 | 0.78 | 0.83 | 0.85 | 0.87 | 0.87 |
| E2B 점수, 3개 뽑기 | 1.00 | 0.99 | 1.01 | 1.00 | 1.00 | 1.00 |
| Hermod식: 빈 코어 있으면 몰기 | 0.17 | SLO 불가 | 0.23 | 0.24 | 0.29 | 0.27 |
| 몰아넣기(best-fit), 노드당 평균의 1.25배까지 | 0.80 | 0.78 | 0.81 | 0.79 | 0.81 | 0.80 |
| 몰아넣기(best-fit), 평균의 2배까지 | 0.51 | 0.49 | 0.51 | 0.50 | 0.51 | 0.50 |
| 두 자원 best-fit(L2), 1.25배까지 | 0.84 | 0.84 | 0.88 | 0.87 | 0.89 | 0.88 |
| CPU 지금 + 바로 세기, 전체 | 0.99 | 1.00 | 1.01 | 1.00 | 1.01 | 1.00 |
| max(CPU, 메모리) + 바로 세기, 전체 | 0.98 | 0.99 | 1.02 | 1.00 | 1.00 | 1.00 |
| [참고] 예측 CPU(같은 repo 평균), 2개 뽑기 | 0.99 | 0.98 | 1.00 | 1.00 | 1.00 | 1.00 |
| [참고] 예측 CPU, 전체 | 0.99 | 0.99 | 1.00 | 1.00 | 1.00 | 1.00 |
| [참고] 자기 trace 평균 CPU, 전체 | 1.04 | 1.03 | 1.03 | 1.02 | 1.00 | 1.01 |
| [참고] oracle: 다음 60초 CPU·최고 메모리, 전체 |  | 1.05 |  | 1.04 |  | 1.03 |
| (기준 절대값: 코어당 쓸모 있게 쓴 CPU / 코어당 sandbox) | 0.79 / 1.85 | 0.79 / 1.85 | 0.90 / 2.16 | 0.90 / 2.16 | 0.95 / 2.28 | 0.95 / 2.28 |

**노드별 expander, 옮기기 없음**

| 배치 | 32코어 D2 | 32코어 D4 | 96코어 D2 | 96코어 D4 | 192코어 D2 | 192코어 D4 |
|---|---|---|---|---|---|---|
| 무작위 | 0.97 | 0.91 | 0.98 | 0.96 | 0.98 | 0.97 |
| 돌아가며 | 1.01 | 0.95 | 0.98 | 0.97 | 0.98 | 0.98 |
| CPU 지금, 2개 뽑기 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| CPU 지금, 4개 뽑기 | 1.04 | 0.97 | 1.01 | 1.00 | 1.00 | 0.99 |
| CPU 지금, 전체 | 0.92 | 0.92 | 0.88 | 0.94 | 0.92 | 0.94 |
| CPU 10초 평균, 2개 뽑기 | 1.03 | 0.99 | 1.00 | 0.98 | 1.00 | 0.99 |
| CPU 10초 평균, 전체 | 0.75 | 0.76 | 0.76 | 0.80 | 0.81 | 0.86 |
| 메모리 지금, 2개 뽑기 | 0.97 | 0.93 | 0.96 | 0.94 | 0.95 | 0.94 |
| 메모리 지금, 전체 | 0.64 | 0.64 | 0.73 | 0.81 | 0.78 | 0.83 |
| sandbox 수, 2개 뽑기 | 1.01 | 0.99 | 1.01 | 0.99 | 1.01 | 0.99 |
| sandbox 수, 전체 | 1.00 | 0.98 | 1.01 | 0.99 | 1.00 | 1.00 |
| max(CPU, 메모리), 2개 뽑기 | 0.99 | 0.99 | 1.00 | 1.00 | 1.00 | 0.99 |
| max(CPU, 메모리), 전체 | 0.77 | 0.81 | 0.79 | 0.82 | 0.85 | 0.85 |
| CPU + 메모리(dot-product), 전체 | 0.73 | 0.78 | 0.80 | 0.85 | 0.85 | 0.87 |
| E2B 점수, 3개 뽑기 | 1.04 | 0.99 | 1.01 | 1.00 | 1.01 | 1.00 |
| Hermod식: 빈 코어 있으면 몰기 | 0.18 | SLO 불가 | 0.24 | 0.24 | 0.28 | 0.27 |
| 몰아넣기(best-fit), 노드당 평균의 1.25배까지 | 0.81 | 0.78 | 0.82 | 0.79 | 0.83 | 0.80 |
| 몰아넣기(best-fit), 평균의 2배까지 | 0.54 | 0.49 | 0.51 | 0.50 | 0.52 | 0.50 |
| 두 자원 best-fit(L2), 1.25배까지 | 0.85 | 0.84 | 0.89 | 0.87 | 0.90 | 0.88 |
| CPU 지금 + 바로 세기, 전체 | 1.02 | 1.00 | 1.02 | 1.00 | 1.02 | 1.00 |
| max(CPU, 메모리) + 바로 세기, 전체 | 1.03 | 0.99 | 1.01 | 1.00 | 1.02 | 1.00 |
| [참고] 예측 CPU(같은 repo 평균), 2개 뽑기 | 1.04 | 0.98 | 1.01 | 1.00 | 1.00 | 1.00 |
| [참고] 예측 CPU, 전체 | 1.04 | 0.99 | 1.01 | 1.00 | 1.01 | 1.00 |
| [참고] 자기 trace 평균 CPU, 전체 | 1.07 | 1.03 | 1.03 | 1.02 | 1.02 | 1.01 |
| [참고] oracle: 다음 60초 CPU·최고 메모리, 전체 |  | 1.05 |  | 1.04 |  | 1.03 |
| (기준 절대값: 코어당 쓸모 있게 쓴 CPU / 코어당 sandbox) | 0.75 / 1.78 | 0.79 / 1.85 | 0.89 / 2.13 | 0.90 / 2.16 | 0.93 / 2.25 | 0.95 / 2.28 |

**DRAM만**

| 배치 | 32코어 D2 | 32코어 D4 | 96코어 D2 | 96코어 D4 | 192코어 D2 | 192코어 D4 |
|---|---|---|---|---|---|---|
| 무작위 | 0.91 | 0.95 | 0.97 | 0.97 | 0.97 | 0.98 |
| 돌아가며 | 0.97 | 1.00 | 1.03 | 0.98 | 0.98 | 0.98 |
| CPU 지금, 2개 뽑기 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| CPU 지금, 4개 뽑기 | 0.98 | 1.02 | 1.00 | 1.00 | 0.97 | 1.00 |
| CPU 지금, 전체 | 0.87 | 0.89 | 0.90 | 0.90 | 0.87 | 0.93 |
| CPU 10초 평균, 2개 뽑기 | 0.99 | 0.99 | 1.01 | 1.00 | 0.96 | 1.00 |
| CPU 10초 평균, 전체 | 0.74 | 0.77 | 0.79 | 0.79 | 0.76 | 0.82 |
| 메모리 지금, 2개 뽑기 | 1.01 | 0.96 | 0.96 | 0.95 | 0.94 | 0.94 |
| 메모리 지금, 전체 | 0.71 | 0.67 | 0.73 | 0.71 | 0.71 | 0.82 |
| sandbox 수, 2개 뽑기 | 0.97 | 0.99 | 1.03 | 1.00 | 1.01 | 1.01 |
| sandbox 수, 전체 | 0.97 | 1.01 | 1.03 | 1.01 | 1.01 | 1.01 |
| max(CPU, 메모리), 2개 뽑기 | 0.97 | 1.01 | 0.97 | 0.98 | 0.93 | 1.00 |
| max(CPU, 메모리), 전체 | 0.65 | 0.75 | 0.69 | 0.79 | 0.73 | 0.82 |
| CPU + 메모리(dot-product), 전체 | 0.75 | 0.78 | 0.76 | 0.80 | 0.79 | 0.86 |
| E2B 점수, 3개 뽑기 | 1.04 | 1.03 | 1.00 | 1.02 | 1.01 | 1.01 |
| Hermod식: 빈 코어 있으면 몰기 | SLO 불가 | SLO 불가 | SLO 불가 | 0.21 | SLO 불가 | 0.30 |
| 몰아넣기(best-fit), 노드당 평균의 1.25배까지 | 0.83 | 0.81 | 0.85 | 0.82 | 0.83 | 0.84 |
| 몰아넣기(best-fit), 평균의 2배까지 | 0.57 | 0.52 | 0.54 | 0.52 | 0.55 | 0.53 |
| 두 자원 best-fit(L2), 1.25배까지 | 0.83 | 0.87 | 0.85 | 0.89 | 0.86 | 0.92 |
| CPU 지금 + 바로 세기, 전체 | 0.99 | 0.99 | 1.02 | 1.02 | 1.00 | 1.02 |
| max(CPU, 메모리) + 바로 세기, 전체 | 1.04 | 1.02 | 1.06 | 1.03 | 1.03 | 1.02 |
| [참고] 예측 CPU(같은 repo 평균), 2개 뽑기 | 1.00 | 1.04 | 1.03 | 1.01 | 1.00 | 1.01 |
| [참고] 예측 CPU, 전체 | 0.99 | 1.02 | 1.00 | 1.02 | 1.03 | 1.01 |
| [참고] 자기 trace 평균 CPU, 전체 | 1.07 | 1.07 | 1.06 | 1.03 | 1.04 | 1.03 |
| [참고] oracle: 다음 60초 CPU·최고 메모리, 전체 | 1.25 |  | 1.12 |  |  |  |
| (기준 절대값: 코어당 쓸모 있게 쓴 CPU / 코어당 sandbox) | 0.33 / 0.76 | 0.76 / 1.81 | 0.43 / 1.01 | 0.90 / 2.16 | 0.48 / 1.14 | 0.94 / 2.25 |

### 5.2 pool + hand-off: 처리량

규칙 24개(oracle 제외)의 범위만 적는다. 규칙별 값은 [`main.csv`](main.csv)에 있다. 기준은 같은 pool의 "CPU 지금, 2개 뽑기, 옮기기 없음"이다.

| 칸 | 규칙 수 | 처리량 범위 | 가장 낮은 규칙 | 가장 높은 규칙 | 규칙 사이 차이 | 같은 규칙의 옮기기 없음 범위 |
|---|---|---|---|---|---|---|
| 32코어 D2 | 24 | 1.19~1.22 | CPU 지금, 2개 뽑기 | 두 자원 best-fit(L2), 1.25배까지 | 2.9% | 0.17~1.04 |
| 32코어 D4 | 24 | 1.20~1.22 | [참고] 예측 CPU(같은 repo 평균), 2개 뽑기 | 두 자원 best-fit(L2), 1.25배까지 | 1.9% | 0.49~1.03 |
| 96코어 D2 | 24 | 1.08~1.10 | CPU 지금, 4개 뽑기 | sandbox 수, 2개 뽑기 | 1.5% | 0.23~1.03 |
| 96코어 D4 | 24 | 1.08~1.09 | CPU 지금, 2개 뽑기 | max(CPU, 메모리) + 바로 세기, 전체 | 1.1% | 0.24~1.02 |
| 192코어 D2 | 24 | 1.04~1.05 | 두 자원 best-fit(L2), 1.25배까지 | 메모리 지금, 전체 | 0.8% | 0.29~1.01 |
| 192코어 D4 | 24 | 1.03~1.04 | 메모리 지금, 2개 뽑기 | sandbox 수, 2개 뽑기 | 1.1% | 0.27~1.01 |

- 몰아넣기(2배 상한, 옮기기 없음 0.49~0.51), Hermod식(0.17~0.29), 10초 평균 CPU 전체(0.72~0.86)도 hand-off를 더하면 모두 같은 값이 된다.
- 이 지점에서 cluster는 CPU와 메모리가 함께 찬다. 96코어 D2에서 CPU 사용률은 0.98~0.99, 메모리는 코어당 3.4~3.6 GiB다. 받기 한계 3.6 GiB 바로 아래다.
  - 이때 cluster는 큰 machine 하나처럼 움직인다.
  - 처음 둔 노드는 무거운 명령이 시작할 때마다 다시 정해진다. 96코어에서 hand-off는 초당 32~38회, 노드당 초당 약 2회다.

### 5.3 왜 몰리나: 같은 sandbox 수에서 본 노드 사이 차이

처리량은 sandbox 수를 규칙마다 다르게 맞춘 값이다. 그래서 원인을 보려고 모든 규칙을 같은 sandbox 수에 두고 다시 돌렸다. 그 수는 기준 규칙의 SLO 지점이다. 600칸 전체 값은 [`fixed.csv`](fixed.csv)에 있다. 아래는 96코어 D2의 pool과 DRAM만이다 [sim].

- **몰리는 규칙은 노드 사이 CPU 차이가 커져 꼬리가 길어진다.**
  - pool, 옮기기 없음 기준이다.
  - 기준(2개 뽑기)은 CPU 가중 1.080, 무거운 p99 1.46, 노드 CPU CV 0.21이다.
  - 전체에서 고르는 규칙들은 다음과 같다.
    - 지금 CPU: 1.166, p99 2.09, CV 0.32
    - 10초 평균 CPU: 1.291, 2.92, 0.47
    - 지금 메모리: 1.374, 3.58, 0.55
  - "직전과 같은 노드"는 0.74~0.99다. 연이은 배치가 거의 늘 같은 노드로 간다.
  - CPU가 막는 다른 칸(pool·expander 전부, DRAM 4 GiB)에서도 순서는 같다.
    - 기준: 1.07~1.10
    - 지금 CPU, 전체: 1.12~1.18
    - 10초 평균 CPU, 전체: 1.21~1.34
    - 지금 메모리, 전체: 1.28~1.38
- **sandbox 수가 고르다고 CPU가 고른 것은 아니다.**
  - 무작위와 돌아가며는 sandbox 수 CV가 0.04~0.08로 고르다. 그래도 CPU CV는 0.27~0.29이고 CPU 가중은 1.13~1.14다.
  - sandbox마다 CPU 차이가 크다(혼자 돌 때 평균 0.21코어, p90 0.99코어).
  - 지금 CPU를 보고 2개 중 고르면 이 차이를 일부 줄인다(1.080). sandbox 수(1.103)나 E2B 점수(1.096)보다 조금 낫다.
- **바로 세기는 전체에서 골라도 몰림을 없앤다.** "직전과 같은 노드"는 0.42~0.58로 아직 높다. 그래도 CPU 가중은 1.084~1.088로 기준과 같다. 같은 노드가 연이어 뽑혀도, 방금 놓은 수만큼 값이 올라 그 노드가 곧 밀려나기 때문이다.
- **hand-off가 있으면 같은 sandbox 수에서 모든 규칙이 1.010~1.013이다.**
  - Hermod식과 best-fit 2배도 이 범위에 들어간다.
  - 다른 칸까지 모두 보면 1.009~1.020이다.
- **DRAM만(메모리가 막는 쪽)에서는 차이가 넘침으로 나타난다.**
  - CPU 가중은 모두 1.00이다.
  - 넘침 노드 시간은 규칙마다 다르다.

    | 배치 | 넘침 노드 시간 |
    |---|---|
    | 기준 | 0.5% |
    | 지금 CPU, 전체 | 3.7% |
    | 10초 평균 CPU, 전체 | 9.3% |
    | 지금 메모리, 전체 | 10.1% |
    | max(CPU, 메모리), 전체 | 11.4% |
    | max(CPU, 메모리) + 바로 세기 | 0.2% |
    | oracle | 0% |

**96코어, DRAM 2 GiB/코어, pool: 모두 코어당 2.16개(CPU 지금 2개 뽑기의 SLO 지점), 옮기기 없음**

| 배치 | CPU 가중 | 무거운 p99 | 넘침 노드 시간 | 직전과 같은 노드 | sandbox 수 CV | 노드 CPU CV(1초) | 노드 메모리 CV | hand-off 때 CPU 가중 |
|---|---|---|---|---|---|---|---|---|
| 무작위 | 1.144 | 1.88 | 0.000 | 0.06 | 0.08 | 0.29 | 0.14 | 1.010 |
| 돌아가며 | 1.128 | 1.82 | 0.000 | 0.00 | 0.04 | 0.27 | 0.12 | 1.011 |
| CPU 지금, 2개 뽑기 | 1.080 | 1.46 | 0.000 | 0.08 | 0.09 | 0.21 | 0.08 | 1.011 |
| CPU 지금, 4개 뽑기 | 1.092 | 1.55 | 0.000 | 0.14 | 0.12 | 0.22 | 0.09 | 1.011 |
| CPU 지금, 전체 | 1.166 | 2.09 | 0.000 | 0.74 | 0.19 | 0.32 | 0.12 | 1.011 |
| CPU 10초 평균, 2개 뽑기 | 1.099 | 1.56 | 0.000 | 0.08 | 0.10 | 0.23 | 0.09 | 1.011 |
| CPU 10초 평균, 전체 | 1.291 | 2.92 | 0.000 | 0.99 | 0.27 | 0.47 | 0.17 | 1.011 |
| 메모리 지금, 2개 뽑기 | 1.151 | 1.82 | 0.000 | 0.08 | 0.14 | 0.30 | 0.10 | 1.012 |
| 메모리 지금, 전체 | 1.374 | 3.58 | 0.000 | 0.92 | 0.31 | 0.55 | 0.19 | 1.012 |
| sandbox 수, 2개 뽑기 | 1.103 | 1.60 | 0.000 | 0.06 | 0.01 | 0.23 | 0.10 | 1.012 |
| sandbox 수, 전체 | 1.103 | 1.57 | 0.000 | 0.06 | 0.00 | 0.23 | 0.10 | 1.010 |
| max(CPU, 메모리), 2개 뽑기 | 1.094 | 1.55 | 0.000 | 0.08 | 0.10 | 0.23 | 0.09 | 1.011 |
| max(CPU, 메모리), 전체 | 1.303 | 2.89 | 0.000 | 0.96 | 0.27 | 0.47 | 0.18 | 1.011 |
| CPU + 메모리(dot-product), 전체 | 1.268 | 2.78 | 0.000 | 0.98 | 0.26 | 0.45 | 0.16 | 1.013 |
| E2B 점수, 3개 뽑기 | 1.096 | 1.53 | 0.000 | 0.07 | 0.01 | 0.22 | 0.09 | 1.011 |
| Hermod식: 빈 코어 있으면 몰기 | 3.528 | 14.75 | 0.637 | 1.00 | 0.93 | 1.20 | 0.85 | 1.012 |
| 몰아넣기(best-fit), 노드당 평균의 1.25배까지 | 1.293 | 2.03 | 0.000 | 0.76 | 0.29 | 0.40 | 0.26 | 1.011 |
| 몰아넣기(best-fit), 평균의 2배까지 | 2.193 | 5.04 | 0.168 | 0.97 | 0.61 | 0.76 | 0.53 | 1.012 |
| 두 자원 best-fit(L2), 1.25배까지 | 1.181 | 1.81 | 0.000 | 0.86 | 0.22 | 0.32 | 0.17 | 1.010 |
| CPU 지금 + 바로 세기, 전체 | 1.088 | 1.51 | 0.000 | 0.58 | 0.11 | 0.21 | 0.08 | 1.011 |
| max(CPU, 메모리) + 바로 세기, 전체 | 1.084 | 1.48 | 0.000 | 0.42 | 0.10 | 0.20 | 0.07 | 1.011 |
| [참고] 예측 CPU(같은 repo 평균), 2개 뽑기 | 1.088 | 1.49 | 0.000 | 0.07 | 0.06 | 0.21 | 0.09 | 1.010 |
| [참고] 예측 CPU, 전체 | 1.087 | 1.47 | 0.000 | 0.27 | 0.06 | 0.21 | 0.09 | 1.011 |
| [참고] 자기 trace 평균 CPU, 전체 | 1.069 | 1.38 | 0.000 | 0.36 | 0.07 | 0.18 | 0.08 | 1.011 |
| [참고] oracle: 다음 60초 CPU·최고 메모리, 전체 | 1.078 | 1.44 | 0.000 | 0.40 | 0.08 | 0.20 | 0.05 | 1.011 |

**96코어, DRAM 2 GiB/코어, DRAM만: 모두 코어당 1.01개(CPU 지금 2개 뽑기의 SLO 지점), 옮기기 없음**

| 배치 | CPU 가중 | 무거운 p99 | 넘침 노드 시간 | 직전과 같은 노드 | sandbox 수 CV | 노드 CPU CV(1초) | 노드 메모리 CV | hand-off 때 CPU 가중 |
|---|---|---|---|---|---|---|---|---|
| 무작위 | 0.999 | 1.01 | 0.016 | 0.07 | 0.13 | 0.27 | 0.15 | – |
| 돌아가며 | 0.999 | 1.01 | 0.012 | 0.00 | 0.10 | 0.26 | 0.14 | – |
| CPU 지금, 2개 뽑기 | 0.999 | 1.01 | 0.005 | 0.08 | 0.11 | 0.25 | 0.12 | – |
| CPU 지금, 4개 뽑기 | 0.999 | 1.01 | 0.012 | 0.13 | 0.13 | 0.25 | 0.13 | – |
| CPU 지금, 전체 | 0.999 | 1.01 | 0.037 | 0.68 | 0.22 | 0.28 | 0.16 | – |
| CPU 10초 평균, 2개 뽑기 | 0.999 | 1.01 | 0.009 | 0.08 | 0.12 | 0.25 | 0.13 | – |
| CPU 10초 평균, 전체 | 0.999 | 1.01 | 0.093 | 0.98 | 0.30 | 0.35 | 0.22 | – |
| 메모리 지금, 2개 뽑기 | 0.999 | 1.01 | 0.017 | 0.08 | 0.17 | 0.29 | 0.14 | – |
| 메모리 지금, 전체 | 0.999 | 1.01 | 0.101 | 0.89 | 0.34 | 0.39 | 0.23 | – |
| sandbox 수, 2개 뽑기 | 0.999 | 1.01 | 0.007 | 0.07 | 0.05 | 0.25 | 0.13 | – |
| sandbox 수, 전체 | 0.999 | 1.01 | 0.013 | 0.13 | 0.03 | 0.24 | 0.14 | – |
| max(CPU, 메모리), 2개 뽑기 | 0.999 | 1.01 | 0.014 | 0.08 | 0.17 | 0.29 | 0.14 | – |
| max(CPU, 메모리), 전체 | 1.000 | 1.03 | 0.114 | 0.89 | 0.36 | 0.41 | 0.26 | – |
| CPU + 메모리(dot-product), 전체 | 1.000 | 1.01 | 0.075 | 0.95 | 0.31 | 0.35 | 0.20 | – |
| E2B 점수, 3개 뽑기 | 0.999 | 1.01 | 0.008 | 0.08 | 0.04 | 0.24 | 0.13 | – |
| Hermod식: 빈 코어 있으면 몰기 | 1.342 | 3.15 | 0.409 | 0.98 | 1.01 | 1.21 | 0.95 | – |
| 몰아넣기(best-fit), 노드당 평균의 1.25배까지 | 0.999 | 1.01 | 0.069 | 0.57 | 0.36 | 0.43 | 0.37 | – |
| 몰아넣기(best-fit), 평균의 2배까지 | 1.003 | 1.09 | 0.373 | 0.91 | 0.67 | 0.70 | 0.63 | – |
| 두 자원 best-fit(L2), 1.25배까지 | 0.999 | 1.01 | 0.068 | 0.48 | 0.37 | 0.45 | 0.37 | – |
| CPU 지금 + 바로 세기, 전체 | 0.999 | 1.01 | 0.006 | 0.53 | 0.13 | 0.24 | 0.12 | – |
| max(CPU, 메모리) + 바로 세기, 전체 | 0.999 | 1.01 | 0.002 | 0.21 | 0.14 | 0.26 | 0.10 | – |
| [참고] 예측 CPU(같은 repo 평균), 2개 뽑기 | 0.999 | 1.01 | 0.005 | 0.07 | 0.09 | 0.24 | 0.12 | – |
| [참고] 예측 CPU, 전체 | 0.999 | 1.01 | 0.010 | 0.32 | 0.09 | 0.24 | 0.12 | – |
| [참고] 자기 trace 평균 CPU, 전체 | 0.999 | 1.01 | 0.003 | 0.38 | 0.11 | 0.22 | 0.11 | – |
| [참고] oracle: 다음 60초 CPU·최고 메모리, 전체 | 0.999 | 1.01 | 0.000 | 0.41 | 0.11 | 0.24 | 0.08 | – |

### 5.4 노드마다 메모리가 막을 때(DRAM만)

DRAM 2 GiB/코어에 CXL이 없으면 노드마다 메모리가 먼저 막힌다 [sim].
- SLO 지점의 CPU 가중 slowdown은 1.00이다. 막는 조건은 넘침 노드 시간 1%다.
- 처리량 기준값은 0.33~0.48로, pool(0.79~0.95)의 절반 아래다.
- DRAM 4 GiB/코어에서는 다시 CPU가 막는다(기준값 0.76~0.94). 그래서 규칙 차이는 pool과 비슷하다.

메모리가 막을 때 규칙 차이는 노드 사이 메모리 차이에서 나온다. 96코어 D2 기준으로 보면 다음과 같다.

| 배치 | 처리량 | 노드 메모리 CV | 직전과 같은 노드 |
|---|---|---|---|
| max(CPU, 메모리), 전체 | 0.69 | 0.27 | 0.88 |
| 메모리 지금, 전체 | 0.73 | 0.26 | 0.88 |
| CPU 지금, 2개 뽑기(기준) | 1.00 | 0.12 | 0.08 |
| sandbox 수, 전체 | 1.03 | 0.13 | 0.13 |
| max(CPU, 메모리) + 바로 세기 | 1.06 | 0.10 | 0.21 |
| [참고] oracle | 1.12 | 0.08 | 0.45 |

- 메모리로 전체에서 고르면 가장 많이 몰린다. 새 sandbox는 시작 메모리 0.1 GiB만 보이고, 이후 일생 최고점(중앙값 0.72 GiB)까지 자라기 때문이다.
- 놓은 수에 평균 증가를 곱해 더하면(바로 세기) 몰림이 사라지고 +6%를 얻는다.
- 일생 최고 메모리를 아는 oracle은 노드 메모리를 가장 고르게 만들어 +12%다. 32코어에서는 +25%다. 노드가 작을수록 sandbox 하나의 증가가 노드 몫에서 차지하는 비율이 크기 때문이다.
- 이 이득은 지금 상태로는 얻을 수 없다. 같은 repo 평균 CPU로 예측해도 0.99~1.04다.
- pool에서는 넘침을 cluster 전체가 받는다. 그래서 같은 oracle의 이득이 +3~5%로 준다(7절 3항).

### 5.5 GRPO group

**GRPO group 8개, pool, 옮기기 없음: 처리량 ÷ 'CPU 지금 2개 뽑기 + 형제 무시 + 옮기기 없음' (괄호: group 완료 시간 ÷ 혼자)**

| 배치 | 형제 규칙 | 32코어 D2 | 32코어 D4 | 96코어 D2 | 96코어 D4 |
|---|---|---|---|---|---|
| 무작위 | 형제 무시 | 0.98 (1.03) | 0.93 (1.04) | 0.99 (1.03) | 0.98 (1.03) |
| 무작위 | 형제 떼어 두기 | 1.10 (1.03) | 1.06 (1.03) | 1.02 (1.03) | 1.04 (1.03) |
| 무작위 | 2개씩 묶기 | 0.88 (1.03) | 0.82 (1.02) | 0.94 (1.03) | 0.94 (1.03) |
| 무작위 | 4개씩 묶기 | 0.56 (1.02) | 0.54 (1.02) | 0.77 (1.02) | 0.82 (1.02) |
| 무작위 | 8개 모두 모으기 | 0.19 (1.01) | 0.22 (1.01) | 0.58 (1.01) | 0.61 (1.01) |
| CPU 지금, 2개 뽑기 | 형제 무시 | 1.00 (1.02) | 1.00 (1.02) | 1.00 (1.02) | 1.00 (1.02) |
| CPU 지금, 2개 뽑기 | 형제 떼어 두기 | 1.10 (1.03) | 1.01 (1.02) | 1.01 (1.02) | 1.04 (1.02) |
| CPU 지금, 2개 뽑기 | 2개씩 묶기 | 0.92 (1.02) | 0.91 (1.02) | 0.97 (1.02) | 0.98 (1.02) |
| CPU 지금, 2개 뽑기 | 4개씩 묶기 | 0.67 (1.02) | 0.59 (1.01) | 0.84 (1.02) | 0.86 (1.02) |
| CPU 지금, 2개 뽑기 | 8개 모두 모으기 | 0.24 (1.01) | 0.22 (1.01) | 0.66 (1.01) | 0.67 (1.01) |
| CPU 지금, 전체 | 형제 무시 | 0.57 (1.01) | 0.57 (1.02) | 0.74 (1.02) | 0.73 (1.02) |
| CPU 지금, 전체 | 형제 떼어 두기 | 1.12 (1.04) | 1.12 (1.02) | 1.04 (1.02) | 1.04 (1.01) |
| CPU 지금, 전체 | 2개씩 묶기 | 0.95 (1.02) | 0.89 (1.02) | 0.94 (1.02) | 0.96 (1.02) |
| CPU 지금, 전체 | 4개씩 묶기 | 0.62 (1.01) | 0.65 (1.02) | 0.80 (1.02) | 0.80 (1.02) |
| CPU 지금, 전체 | 8개 모두 모으기 | 0.30 (1.01) | 0.26 (1.01) | 0.56 (1.01) | 0.61 (1.01) |
| sandbox 수, 전체 | 형제 무시 | 1.01 (1.02) | 0.98 (1.02) | 1.01 (1.03) | 1.02 (1.02) |
| sandbox 수, 전체 | 형제 떼어 두기 | 1.10 (1.03) | 1.08 (1.03) | 1.04 (1.03) | 1.05 (1.02) |
| sandbox 수, 전체 | 2개씩 묶기 | 0.95 (1.03) | 0.90 (1.02) | 0.96 (1.02) | 0.97 (1.02) |
| sandbox 수, 전체 | 4개씩 묶기 | 0.67 (1.02) | 0.68 (1.02) | 0.84 (1.02) | 0.85 (1.02) |
| sandbox 수, 전체 | 8개 모두 모으기 | 0.36 (1.01) | 0.36 (1.01) | 0.66 (1.01) | 0.71 (1.01) |

**GRPO group 8개, pool, hand-off: 처리량 ÷ 'CPU 지금 2개 뽑기 + 형제 무시 + 옮기기 없음' (괄호: group 완료 시간 ÷ 혼자)**

| 배치 | 형제 규칙 | 32코어 D2 | 32코어 D4 | 96코어 D2 | 96코어 D4 |
|---|---|---|---|---|---|
| 무작위 | 형제 무시 | 1.22 (1.02) | 1.20 (1.01) | 1.07 (1.02) | 1.09 (1.01) |
| 무작위 | 형제 떼어 두기 | 1.21 (1.01) | 1.23 (1.01) | 1.07 (1.01) | 1.08 (1.01) |
| 무작위 | 2개씩 묶기 | 1.25 (1.01) | 1.18 (1.01) | 1.08 (1.02) | 1.09 (1.01) |
| 무작위 | 4개씩 묶기 | 1.23 (1.01) | 1.21 (1.01) | 1.10 (1.02) | 1.09 (1.01) |
| 무작위 | 8개 모두 모으기 | 1.29 (1.02) | 1.20 (1.01) | 1.09 (1.01) | 1.09 (1.01) |
| CPU 지금, 2개 뽑기 | 형제 무시 | 1.25 (1.02) | 1.21 (1.01) | 1.09 (1.03) | 1.10 (1.01) |
| CPU 지금, 2개 뽑기 | 형제 떼어 두기 | 1.22 (1.02) | 1.17 (1.01) | 1.10 (1.04) | 1.09 (1.01) |
| CPU 지금, 2개 뽑기 | 2개씩 묶기 | 1.25 (1.01) | 1.19 (1.01) | 1.08 (1.01) | 1.10 (1.01) |
| CPU 지금, 2개 뽑기 | 4개씩 묶기 | 1.27 (1.01) | 1.19 (1.01) | 1.08 (1.01) | 1.07 (1.01) |
| CPU 지금, 2개 뽑기 | 8개 모두 모으기 | 1.23 (1.01) | 1.19 (1.01) | 1.09 (1.02) | 1.10 (1.01) |
| CPU 지금, 전체 | 형제 무시 | 1.26 (1.02) | 1.21 (1.01) | 1.08 (1.02) | 1.07 (1.01) |
| CPU 지금, 전체 | 형제 떼어 두기 | 1.24 (1.01) | 1.22 (1.01) | 1.09 (1.03) | 1.10 (1.01) |
| CPU 지금, 전체 | 2개씩 묶기 | 1.21 (1.01) | 1.17 (1.01) | 1.07 (1.01) | 1.08 (1.01) |
| CPU 지금, 전체 | 4개씩 묶기 | 1.27 (1.01) | 1.21 (1.01) | 1.08 (1.01) | 1.10 (1.01) |
| CPU 지금, 전체 | 8개 모두 모으기 | 1.25 (1.01) | 1.22 (1.01) | 1.09 (1.03) | 1.08 (1.01) |
| sandbox 수, 전체 | 형제 무시 | 1.19 (1.01) | 1.21 (1.01) | 1.08 (1.01) | 1.08 (1.01) |
| sandbox 수, 전체 | 형제 떼어 두기 | 1.22 (1.01) | 1.15 (1.01) | 1.09 (1.02) | 1.07 (1.01) |
| sandbox 수, 전체 | 2개씩 묶기 | 1.21 (1.01) | 1.21 (1.01) | 1.10 (1.03) | 1.07 (1.01) |
| sandbox 수, 전체 | 4개씩 묶기 | 1.25 (1.01) | 1.21 (1.01) | 1.06 (1.01) | 1.10 (1.01) |
| sandbox 수, 전체 | 8개 모두 모으기 | 1.28 (1.01) | 1.22 (1.01) | 1.10 (1.01) | 1.10 (1.01) |

아래 수치는 모두 [sim]이다. "형제 동거"는 형제가 이미 있는 노드에 놓인 비율이다. 노드 16개에 무작위로 두면 약 0.19다.

- **형제를 무시하고 전체에서 지금 CPU가 낮은 곳을 고르면, group이 한 노드로 간다.**
  - 8개가 10초 안에 오는데, 그동안 모두 같은 노드가 가장 한가해 보인다.
  - 형제 동거가 0.60~0.69이고, 처리량은 0.57~0.74다.
  - 2개 뽑기, sandbox 수, 무작위는 형제를 무시해도 동거가 0.19~0.24로 무작위 수준이다. 처리량은 0.93~1.02다.
- **형제를 떼어 두면 어느 규칙이든 기준보다 +1~12%다.**
  - 32코어 D2에서 가장 크다(+10~12%).
  - 형제 8개 × vCPU 4 = 32 vCPU라, 32코어 노드 하나를 동시에 채울 수 있는 크기다.
- **모으면 크게 나쁘다.**
  - 2개씩 0.82~0.98, 4개씩 0.54~0.86, 8개 0.19~0.71이다.
  - group 완료 시간은 오히려 조금 짧다(1.01). 받는 sandbox 수가 크게 줄어 노드가 한가하기 때문이다.
- **group 완료 시간 ÷ 혼자는 모든 칸에서 1.01~1.04다.** SLO(CPU 가중 1.10)가 지켜지는 범위에서는 동기 step의 가장 늦은 형제가 크게 늦지 않았다. 동기 GRPO라고 배치 규칙을 따로 바꿀 이유는 이 범위에서 보이지 않는다.
- **hand-off가 있으면 형제 규칙과 배치 규칙 20가지가 모두 1.06~1.29다.** 같은 칸 안의 차이는 seed 수준이다.

### 5.6 민감도와 작은 cluster

**96코어, DRAM 2 GiB/코어, pool: 처리량 ÷ 'CPU 지금 2개 뽑기, 옮기기 없음' (옮기기 없음 / hand-off)**

| 배치 | vCPU 2, 대기 ×2 | vCPU 4, 대기 ×1 | vCPU 4, 대기 ×4 | vCPU 8, 대기 ×2 |
|---|---|---|---|---|
| 무작위 | 1.00 / 1.02 | 0.95 / 1.07 | 1.01 / 1.00 | 0.99 / 1.15 |
| 돌아가며 | 1.00 / 1.02 | 0.97 / 1.07 | 1.01 / 1.00 | 0.99 / 1.15 |
| CPU 지금, 2개 뽑기 | 1.00 / 1.02 | 1.00 / 1.07 | 1.00 / 1.00 | 1.00 / 1.15 |
| CPU 지금, 전체 | 0.96 / 1.02 | 0.94 / 1.07 | 0.98 / 1.01 | 0.96 / 1.15 |
| CPU 10초 평균, 전체 | 0.94 / 1.03 | 0.81 / 1.07 | 0.96 / 1.01 | 0.81 / 1.15 |
| 메모리 지금, 2개 뽑기 | 0.98 / 1.02 | 0.95 / 1.06 | 1.01 / 1.00 | 0.95 / 1.15 |
| sandbox 수, 전체 | 1.00 / 1.02 | 1.00 / 1.07 | 1.00 / 1.00 | 1.00 / 1.15 |
| max(CPU, 메모리), 전체 | 0.91 / 1.02 | 0.83 / 1.07 | 0.97 / 0.99 | 0.80 / 1.15 |
| CPU + 메모리(dot-product), 전체 | 0.95 / 1.02 | 0.84 / 1.07 | 0.97 / 1.00 | 0.80 / 1.15 |
| E2B 점수, 3개 뽑기 | 1.01 / 1.01 | 1.01 / 1.07 | 1.01 / 1.00 | 1.01 / 1.16 |
| 몰아넣기(best-fit), 노드당 평균의 1.25배까지 | 0.98 / 1.02 | 0.80 / 1.07 | 0.99 / 1.00 | 0.81 / 1.15 |
| [참고] 예측 CPU(같은 repo 평균), 2개 뽑기 | 1.01 / 1.02 | 0.99 / 1.07 | 1.00 / 1.01 | 1.00 / 1.15 |
| [참고] oracle: 다음 60초 CPU·최고 메모리, 전체 | – / – | 1.04 / 1.07 | – / – | – / – |

조건을 바꾸면 결과는 다음과 같다(96코어 D2, pool) [sim]. oracle은 "vCPU 4, 대기 ×1"만 끝났다.

| 조건 | 옮기기 없을 때 규칙 사이 범위 | hand-off 때 | 해석 |
|---|---|---|---|
| vCPU 2 | 0.91~1.01 | 1.01~1.03 | sandbox가 2코어까지만 써서 burst가 좁다. 배치도 hand-off도 차이가 작다 |
| 대기 ×1(LLM이 빠름) | 0.80~1.04 | 1.06~1.07 | sandbox당 CPU가 많다. main과 같은 순서 |
| 대기 ×4(LLM이 느림) | 0.96~1.01 | 0.99~1.01 | CPU보다 메모리가 먼저 막힌다. 배치도 hand-off도 상관없다 |
| vCPU 8 | 0.80~1.01 | 1.15~1.16 | burst가 넓다. 몰리는 규칙의 손해가 크고, hand-off 이득도 크다 |

- 순서는 어느 조건에서나 같다. 몰리는 규칙(10초 평균 CPU 전체, max 전체, dot-product 전체, best-fit)이 가장 나쁘다.
- 2개 뽑기, sandbox 수, E2B 점수는 기준과 1% 안이다.

**작은 cluster(노드 4개 × 7코어)**: 11-05 실측 harness와 같은 크기다. 대기 ×1, vCPU 상한 없음, 메모리 제한 없음, 코어당 1.0·1.5·2.0개, 3 seed로 돌렸다 [sim]. 아래는 코어당 1.5개일 때다.

| 배치 | CPU 가중 slowdown(3 seed 평균, 범위) | 직전과 같은 노드 |
|---|---|---|
| sandbox 수, 전체 | 2.38 (2.27~2.45) | 0.28 |
| CPU 지금, 전체 | 2.42 (2.35~2.53) | 0.61 |
| CPU 1초 평균, 전체 | 2.43 (2.34~2.57) | 0.70 |
| CPU 10초 평균, 전체 | 2.44 (2.28~2.58) | 0.79 |
| CPU 지금, 2개 뽑기 | 2.48 (2.21~2.99) | 0.29 |
| 무작위 | 2.72 (2.67~2.83) | 0.27 |

- 무작위만 뚜렷이 나쁘다. 코어당 1.0·2.0개에서도 같았다(1.75, 4.00).
- 나머지는 seed 범위가 겹친다. 전체에서 지금 CPU로 고르면 몰림 지표는 높지만(0.61~0.79, 무작위는 4노드에서 0.25), 손해로 이어지지 않았다.
- 그래서 16노드에서 보인 몰림 손해는 한 서버의 NUMA 0(32코어)를 나눠 재서는 구분할 수 없다. 실측하려면 노드가 많은 cluster나 많은 노드를 흉내 낸 harness가 필요하다. 이 문서에서 새 실측을 하지 않은 이유다.

## 6. locality 기반 배치

질문은 세 가지다.
1. 같은 image·task·package·snapshot을 이미 가진 노드를 고르는 배치(locality 배치)가 문헌과 업계에 있나?
2. 그것이 부하로 퍼뜨리는 배치보다 나은가?
3. locality 배치를 기준으로 삼으면 hand-off가 무엇을 더하나?

서버 사이 page cache 공유(CXL에 한 벌 두기)는 `~/cxl-page-cache` 프로젝트 몫이라 여기서는 노드 안 공유만 본다.

### 6.1 문헌과 업계 사례

1절과 같은 기준이다. 원문(논문 PDF, 공식 문서·blog, commit을 고정한 공식 코드)을 열어 확인한 것만 [문헌]으로 적었다.
- 확인은 이 세션의 조사 subagent 둘이 했다. 핵심 인용 몇 개(Sandman, Vercel, Kubernetes 코드)는 원문을 다시 내려받아 문장을 대조했다.
- 받은 PDF와 코드는 repo 밖 새 디렉터리에 두었고, 그 안의 코드는 실행하지 않았다.

**locality와 부하를 섞는 방식별 표**

| 방식 | 누가 | 아끼는 것 | 부하와 섞는 법 | 실패하는 때 | 근거 [문헌] |
|---|---|---|---|---|---|
| **점수에 locality 항 하나 더하기** | Kubernetes ImageLocality(기본 켜짐), 그 원조인 dependency scheduling, LRScheduler | image pull, 시작 지연, 디스크 | 가중합. Kubernetes 기본 가중치는 ImageLocality 1, NodeResourcesFit(LeastAllocated) 1, BalancedAllocation 1 | 한 노드로 몰림("node heating") | [image_locality.go @v1.31.0](https://github.com/kubernetes/kubernetes/blob/v1.31.0/pkg/scheduler/framework/plugins/imagelocality/image_locality.go): 노드에 있는 image마다 크기 × (그 image를 가진 노드 수 ÷ 전체 노드 수)를 더하고, 23 MB~1000 MB(컨테이너당)로 자른 뒤 0~100으로 맞춘다. 퍼진 비율을 곱하는 이유는 "to mitigate the undesirable 'node heating problem', i.e., pods get assigned to the same or a few nodes due to image locality". 가중치는 [default_plugins.go](https://github.com/kubernetes/kubernetes/blob/v1.31.0/pkg/scheduler/apis/config/v1/default_plugins.go). [Dependency scheduling(Fu 외)](https://people.eecs.berkeley.edu/~silvery/depsched.pdf): "Our implementation of image-match scheduling has been adopted into the mainline Kubernetes codebase". 시작 지연 1.4~21배 개선, layer 단위가 image 단위보다 최대 1.65배. 조건: 200노드 simulation, 노드당 컨테이너 16개, 사용률 약 80%, locality 가중치 최대. 부하 가중치를 올리면 "the speed-up … decreases, while the balance ratio increases". [LRScheduler, arXiv 2506.03694](https://arxiv.org/abs/2506.03694): layer 점수 가중치를 CPU 0.6 미만이고 부하 편차가 작을 때만 2로 올리고 아니면 0.5. edge 노드 4대에서 디스크 사용 −23% |
| **hash로 정한 집 노드 + 부하 상한** | consistent hashing with bounded loads(CH-BL: Vimeo HAProxy, Google Pub/Sub), OpenWhisk home invoker, PASch, CH-RLU, Palette | cache 적중, warm container, package | 집 노드가 상한을 넘으면 다음 노드로 넘긴다. CH-BL 상한은 평균의 (1+ε)배. PASch는 hash 후보 2개 중 덜 바쁜 쪽, 절대 문턱을 넘으면 전체에서 가장 덜 바쁜 곳 | 부하가 높으면 넘친 일이 다음 노드로 줄줄이 넘어간다. 같은 키가 뜨거우면 한 노드가 막힌다 | [Mirrokni 외, SODA 2018](https://arxiv.org/abs/1608.01350): 용량 ⌈c·m/n⌉, c = 1+ε, 꽉 찬 bin을 건너 "the first non-full bin"으로. 넣고 뺄 때 옮겨지는 공 수는 O(1/ε²)로 전체 크기와 무관. Google blog: Vimeo가 c = 1.25로 cache 대역폭을 "almost 8"배 줄였다. [Hiku, CCGrid 2025](https://arxiv.org/abs/2502.15534): "CH-BL can lead to cascaded overflows: In high-load scenarios, the next clockwise workers are likely to become sequentially overloaded". [PASch 코드](https://github.com/disel-espol/olscheduler)(`balancer/pkgAware.go`, 논문 본문은 열지 못함). OpenWhisk와 CH-RLU는 1.1절 표 |
| **집 노드 대신 색(hint)과 균형표** | Palette(EuroSys 2023) | 함수 사이 데이터 cache | 색을 instance에 고정. instance당 색 수가 2배를 넘지 않게 30분마다 bucket을 바꾼다 | consistent hashing만 쓰면 "load imbalance". 색당 instance를 늘리면 "diffuses locality" | [Palette](https://www.microsoft.com/en-us/research/wp-content/uploads/2022/10/palette-eurosys23.pdf): cache 적중 4% → 24%, Dask 실행 시간 −40~46%, NumS −37%. CPU가 많은 실행에서는 균형 방식 차이만으로 "more than 20% runtime difference" |
| **정해진 시간까지 data가 있는 노드를 기다리기** | delay scheduling(Hadoop Fair Scheduler), Quincy(Dryad) | 원격 읽기, network | job을 최대 D번 건너뛰며 data가 있는 노드를 기다린 뒤 아무 데서나 실행. Quincy는 locality·공정성·굶주림을 min-cost flow 비용으로 섞는다 | 많은 job이 같은 작은 파일을 읽는 hotspot. "no scheduling algorithm can achieve high locality without excessive queueing delays", 그래서 복제를 늘린다 | [Delay scheduling, EuroSys 2010](https://people.csail.mit.edu/matei/papers/2010/eurosys_delay_scheduling.pdf): 작은 job의 node locality 5% → 99~100%, 처리량 1.1~2배(동시 job 10~50개), 로컬 task는 "up to 2x faster". [Quincy, SOSP 2009](https://www.sigops.org/s/conferences/sosp/2009/papers/isard-sosp09.pdf): 243대에서 전송량 최대 3.9배 감소, 처리량 최대 +40% |
| **빈 worker가 일을 당겨 오기** | Hiku | cold start | 함수별 빈 worker 줄. 빈 worker가 없으면 least connections | 동시 요청이 적으면 다른 규칙과 차이 없음 | [Hiku](https://arxiv.org/abs/2502.15534): worker 5대, Azure trace 함수 40개. 평균 지연 481 ms 대 565~660 ms, cold start 30% 대 43~59%, 노드 부하 CV 0.27(CH-BL 0.31, least connections 0.26) |
| **자기 상태에만 묶기(넘치면 부하 배치)** | E2B resume, Daytona 재시작, Fly volume, Lambda warm slot | snapshot·volume 내려받기, warm 실행 환경 | 그 노드가 받을 수 있으면 거기, 아니면 보통 배치 | 노드가 차거나 고장 나면 풀어 준다 | [E2B `create_instance.go` @30723ed](https://github.com/e2b-dev/infra/blob/30723eda26cb06e4a85c5c8c189101617de393f5/packages/api/internal/orchestrator/create_instance.go#L592-L608): "Only a resume is pinned to the node its snapshot was taken on; any other start from a snapshot (a fork) is placed like a new sandbox". 그 노드가 요청을 못 받으면 best-of-K로. 새 sandbox 배치에는 template cache 항이 없다(노드가 보내는 layer build ID 목록은 있으나 이 commit의 API 쪽에서 쓰는 곳을 찾지 못함). [Fly volumes](https://docs.fly.io/volumes/overview/): volume은 "a slice of an NVMe drive on the same physical server as the Machine". Lambda는 같은 함수의 event를 "sticky-routed to as few workers as possible"하되 새 slot은 사용률을 고르게([Firecracker NSDI 2020](https://www.usenix.org/system/files/nsdi20-paper-agache.pdf) 4.1절) |
| **공유 snapshot·image를 거르는 조건으로** | Daytona | snapshot 내려받기 | snapshot이 준비된 runner만 남기고, 그중 가용 점수 상위 10개에서 무작위. snapshot은 공유 runner의 1/3에 미리 퍼뜨린다 | 가진 runner가 없으면 "No available runners". 미리 퍼뜨려야 거르기가 성립한다 | [runner.service.ts @01c502b](https://github.com/daytonaio/daytona/blob/01c502bb1f1ff8f2885d0cd490e043736083dca8/apps/api/src/sandbox/services/runner.service.ts#L328-L361), [snapshot.manager.ts](https://github.com/daytonaio/daytona/blob/01c502bb1f1ff8f2885d0cd490e043736083dca8/apps/api/src/sandbox/managers/snapshot.manager.ts): `BASE_PROPAGATION_FACTOR = 1 / 3` |
| **배치 대신 cache 계층으로 모든 노드를 데우기** | E2B, Modal, Lambda·SnapStart, DADI(Alibaba), Vercel Sandbox, GKE Agent Sandbox, Sandman | 시작 지연(pull, restore) | 배치는 부하만 보고, 노드 cache → 근처 cache·peer → 원격 저장소 순서로 읽는다. 미리 당겨 두기·image별 warm pool | 드물게 쓰는 image·snapshot은 노드 cache에서 밀려난다 | Lambda chunk 적중은 worker cache 중앙값 67%, AZ cache 32%, S3 0.1% 미만([ATC 2023](https://www.usenix.org/system/files/atc23-brooker.pdf)). [SnapStart](https://aws.amazon.com/blogs/compute/under-the-hood-how-aws-lambda-snapstart-optimizes-function-startup-latency/): 512 KB chunk, worker cache 약 1 ms, AZ cache "single digit milliseconds". [DADI, ATC 2020](https://www.usenix.org/system/files/atc20-li-huiba.pdf): "cold start 10,000 containers on 1,000 hosts within 4 seconds". [Modal](https://modal.com/blog/vm-sandbox-filesystem): "ImageFS lazily fetches file contents from a tiered content-addressed cache". [E2B](https://github.com/e2b-dev/infra/blob/30723eda26cb06e4a85c5c8c189101617de393f5/packages/orchestrator/chunks.proto): orchestrator끼리 snapshot chunk를 직접 준다. [GKE Agent Sandbox](https://cloud.google.com/blog/products/containers-kubernetes/accelerate-agentic-rl-with-gke-agent-sandbox): warm pool과 image streaming으로 첫 명령까지 최대 시간 7.5분 → 10초 미만(gVisor 노드 10대, SWE-bench image 500개) |
| **같은 노드에서 page cache 한 벌 나누기(메모리)** | DSec, VenusRL | host 메모리 | DSec은 배치를 부하로만 한다(k개 뽑기). 공유는 같은 노드에 우연히 함께 놓인 sandbox끼리 생긴다 | 공유하려면 microVM이 host page cache를 DAX로 매핑해야 한다 | [DSec](https://arxiv.org/html/2609.22978v1) 5.2절: virtio-pmem DAX로 "co-located microVMs to share one host page-cache copy". 8.4절: host 메모리 최고점 −40.2%(CPU 최고점은 26.5% → 41.4%). 배치 단계는 "randomly samples a few eligible nodes and selects the least loaded among them"(3.2절). VenusRL은 1.1절 표 |

**locality로 몰지 말라는 근거**
- **Sandman**(agent RL sandbox 운영 보고, [arXiv 2610.39711](https://arxiv.org/html/2610.39711)) 4.2절: "Concentrating requests on cached-image nodes instead accumulated address failures". Kubernetes image-locality 점수는 노드당 image 목록을 기본 50개까지만 본다.
  - 퍼뜨리기(노드당 최대 skew 2)는 생성 → Ready p99를 57초에서 8초로 줄였다. 퍼뜨린 쪽은 375노드 중 263노드에서 image를 새로 받았고, 기본 배치는 전부 cache에 있었다.
  - 조건은 1,000개를 초당 10개로 만든 한 쌍의 실행이다. 무작위로 나눈 비교는 아니다.
  - image를 받아야 할 때 생성 시간 중앙값은 17.4초, cache에 있으면 4.1초였다(1.3~8.4 GB SWE-Gym image).
- **Vercel Sandbox**([blog](https://vercel.com/blog/optimizing-vercel-sandbox-snapshots)): 노드 NVMe의 LRU cache 적중이 95%다. snapshot이 있는 machine으로 보내는 cache affinity는 만들지 않았다. 이유는 "that risks creating thundering herds and hotspotting certain machines"다.
- **Kubernetes**: 위의 "node heating" 보정.
- **Slacker**([FAST 2016](https://www.usenix.org/system/files/conference/fast16/fast16-papers-harter.pdf)): pull이 시작 시간의 76%이고 그중 6.4%만 읽힌다. 이전 실행의 cache로 99%를 받을 수 있지만 "repeated executions will be unlikely unless container placement is highly restricted. Also, other goals (e.g., load balancing and fault isolation) may make colocation uncommon".
- **Hermod**(1.1절 표): 부하가 높으면 무작위와 locality 기반 모두 효과가 없고 least-loaded가 필요하다.

**확인하지 못한 것**(인용하지 않음)
- PASch 논문의 수치(least-loaded 대비 평균 1.29배 등): 검색 요약만 봤다.
- Gear, LASA, FaaSnap: 원문을 열지 못했다.
- Fly의 image-aware placement: 커뮤니티 글은 읽었으나 글쓴이가 Fly 직원인지 확인하지 못했다.
- CodeSandbox: snapshot을 노드 NVMe에 두고 원격 메모리 읽기는 앞으로 할 일이라고 쓴다. 그래서 resume이 snapshot 노드로 간다고 짐작되지만, 배치 규칙을 밝힌 글은 없다.
- Morph Cloud, Runloop, Northflank: 공식 자료를 찾지 못했다.
- R2E-Gym·SkyRL은 image를 미리 당겨 둘 뿐 노드에 묶지 않는다. rLLM·SWE-smith에는 관련 코드가 없다.

### 6.2 문헌이 말하는 것

1. **locality만으로 노드를 고르는 곳은 없다.** 모두 부하 상한(CH-BL의 (1+ε)배, PASch 문턱, Daytona의 가용 점수 문턱), 가중치(Kubernetes 1:1에 퍼진 비율 보정), 시간 상한(delay scheduling)으로 묶는다.
2. **agent sandbox 업계에서 공유 image·template으로 노드를 고르는 곳은 Daytona 하나다.**
   - Daytona도 snapshot을 runner의 1/3에 미리 퍼뜨린 뒤 거르기로 쓰고, 그 안에서 가용 점수 상위 10개 중 무작위로 고른다.
   - 나머지는 자기 상태(resume, volume)에만 묶는다. 공유 image는 cache 계층, 미리 당기기, image별 warm pool로 처리해 어느 노드든 충분히 빠르게 만든다.
   - Vercel과 Sandman은 몰리는 것을 이유로 locality 배치를 일부러 하지 않았다.
3. **목표는 거의 늘 시작 지연이다.** image pull, snapshot restore, cold start가 대상이다. 메모리(page cache 한 벌 나누기)를 다룬 곳은 DSec과 VenusRL이다. DSec은 공유를 쓰지만 배치는 부하로만 한다.
4. **이득은 locality 지표에서는 크고, 끝단 지표에서는 중간이다.**
   - locality 지표: delay scheduling 5% → 99%, Palette 적중 4% → 24%.
   - 끝단 지표: 처리량 1.1~2배(delay scheduling), 실행 시간 −37~46%(Palette), cache 대역폭 1/8(Vimeo).
   - 시작 지연만 보면 1.4~21배다(dependency scheduling). 다만 locality 가중치를 최대로 둔 simulation이다.
   - 큰 이득은 모두 원격 읽기나 pull이 비싼 환경에서 나왔다. lazy loading과 노드 cache(DADI, Lambda, Modal)가 있으면 locality의 몫이 준다.
5. **실패는 늘 뜨거운 노드다.** Kubernetes node heating, Vercel thundering herd, Sandman 주소 실패, CH-BL의 연쇄 넘침, Hermod의 높은 부하가 그 예다.
6. **CPU가 몰리는 burst 부하에서 locality와 부하를 어떻게 섞어야 하는지 다룬 문헌은 찾지 못했다.** 위 연구들은 부하를 대부분 요청 수나 queue 길이로 센다. 같은 키(같은 task)의 일이 같은 때 CPU를 쓰는 경우(GRPO 형제)를 다룬 것은 없다.

### 6.3 실험 설정

3절의 simulator에 locality 모형과 규칙을 더했다([`placesim.py`](../../../experiments/capsim/placesim.py)의 `pcm`, 배치 16~19). 바꾸지 않은 부분은 3절과 같다. 새 기능을 끄면 기존 결과가 같은 seed에서 그대로 나온다(두 칸으로 확인).

| 항목 | 값 |
|---|---|
| 부하 | GRPO group 8개. 형제는 같은 trace를 10초 안에 시작하고, 8개가 모두 끝나야 group이 다음 task를 받는다(5.5절과 같음) |
| locality의 열쇠 | group의 지금 task. 다른 group은 다른 task로 본다. 데이터셋이 크면 같은 task가 같은 때 두 group에 나오는 일은 드물기 때문이다. 264 trace를 뽑다 생기는 우연한 겹침은 세지 않는다 |
| 아끼는 메모리 | task 전용 layer의 page cache u_t. trace마다 cold Docker 재생에서 잰 값이다(11-03 [실측], [image-placement 1절](../image-placement-20261118/README.md)). 평균 0.138 GiB, 중앙값 0.056, p90 0.363 GiB. 같은 노드의 같은 group은 한 벌을 나눠 쓴다. 그래서 둘째 형제부터 하나마다 노드 메모리가 u_t 준다. 여러 task가 함께 쓰는 layer(sandbox당 평균 0.10 GiB)는 어느 노드에나 늘 있다고 본다. 이 layer는 cluster 전체에서 한 벌이 2.9 GiB뿐이다(11-18) |
| 첫 읽기 | 그 group의 page가 없는 노드에 처음 놓인 형제는 첫 명령에서 u_t ÷ 1 GB/s를 기다린다. hand-off 목적지에 page가 없으면 같은 시간을 멈춤에 더한다. 0.25 GB/s도 본다. 1 GB/s는 11-18 가정과 같다. 6.7절 실측(실효 0.1~2 GB/s, 중앙값 약 0.55 GB/s)과 비교한다 |
| image 크기(Kubernetes 점수용) | trace마다 압축 image 크기(10-13 image 목록 [실측]). 평균 535 MB, 중앙값 474 MB |
| page cache가 남는 시간 | 그 group의 형제가 노드에 하나라도 있는 동안. 다음 step에 같은 task가 돌아오는 재사용은 넣지 않았다 |
| 메모리 구성 | pool(DRAM 2 + CXL 2 GiB/코어), DRAM만(2 GiB/코어). 노드 32·96·192코어. LLM 대기는 기록의 2배(3절과 같음)와 4배(96코어, 메모리가 먼저 막히는 쪽) |
| hand-off | 3절과 같다(무거운 명령 시작 때, 빈 코어가 가장 많은 노드로, 10 ms). **locality를 보는 hand-off**는 목적지로 형제가 있는 노드를 먼저 본다. 그 노드에 이 명령 폭 + 1코어가 비어 있을 때만 그렇게 하고, 아니면 보통 hand-off와 같다 |
| 처리량 | 3절과 같은 SLO에서 코어당 쓸모 있게 쓴 CPU. 같은 구성에서 "2개 뽑아 CPU 낮은 쪽, 형제 무시, 옮기기 없음"(기준)에 대한 비다 |
| 같은 밀도 비교 | 구성마다 기준이 SLO를 지키는 밀도에 모든 규칙을 놓고 메모리, 첫 읽기, 뜨거운 노드를 비교한다 |

**배치 규칙 12개**

| 규칙 | 내용 | 대응하는 문헌·업계 |
|---|---|---|
| 2개 뽑아 CPU 낮은 쪽, 형제 무시 | 기준. locality를 보지 않는다 | DSec, E2B(새 sandbox) |
| 2개 뽑기 + 형제 떼어 두기 | 형제가 없는 노드를 먼저 본다 | Lambda(같은 함수 떼어 두기), Sandman 퍼뜨리기 |
| 2개 뽑기 + 2개씩·4개씩 묶기 | 형제를 2개·4개 묶음으로 같은 노드에, 묶음끼리는 떼어 둔다 | 11-18 image 묶음 b |
| 형제 노드에 무조건 | 형제가 있는 노드가 받을 수 있으면(메모리) 늘 거기 | Daytona 거르기에서 부하 문턱을 뺀 것 |
| CH-BL(상한 평균의 1.1·1.25·2배) | (group, step)의 rendezvous hash 순서로 노드를 돌며, 놓은 뒤 sandbox 수가 평균의 (1+ε)배 이하인 첫 노드 | Mirrokni 외, Vimeo(1.25배) |
| 형제 노드 우선, sandbox 수 1.25배 상한 | 형제가 있는 노드 중 상한 안이면 CPU 낮은 곳, 아니면 2개 뽑기 | PASch·OpenWhisk식 "집 노드 + 문턱" |
| 형제 노드 우선, CPU 80% 미만일 때만 | 같은 방식, 문턱을 지금 CPU로 | Hermod식 문턱 |
| Kubernetes 점수 | ImageLocality(퍼진 비율 보정 포함) + LeastAllocated, 가중치 1:1, 전체 노드. 요청량은 sandbox마다 같게(평균 CPU, 평균 일생 최고 메모리) | Kubernetes 기본 scheduler, R2E-Gym |
| Kubernetes 점수, 퍼진 비율 보정 없음 | image 크기를 그대로 점수에 쓴다 | 보정이 없을 때의 "node heating" |

### 6.4 결과: 옮기지 않을 때

아래 수치는 모두 [sim]이다(16노드, 3 seed 평균). "locality 규칙"은 형제 노드에 무조건, CH-BL 3가지, 형제 노드 우선 2가지, Kubernetes 점수 2가지를 합친 8개를 말한다.

**옮기기 없음: 처리량 ÷ 같은 구성의 기준(2개 뽑기, 형제 무시)**

| 배치 | pool 32코어 | pool 96코어 | pool 192코어 | DRAM만 32코어 | DRAM만 96코어 | DRAM만 192코어 | pool 96코어 대기×4 | DRAM만 96코어 대기×4 |
|---|---|---|---|---|---|---|---|---|
| 2개 뽑아 CPU 낮은 쪽, 형제 무시 (기준) | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| 2개 뽑기 + 형제 떼어 두기 | 1.07 | 1.05 | 1.02 | 1.15 | 0.99 | 1.01 | 1.02 | 1.08 |
| 2개 뽑기 + 2개씩 묶기 | 0.92 | 0.95 | 0.98 | 0.72 | 0.98 | 0.99 | 1.04 | 0.92 |
| 2개 뽑기 + 4개씩 묶기 | 0.54 | 0.87 | 0.92 | 0.64 | 0.76 | 0.89 | 1.06 | 0.76 |
| 형제 노드에 무조건(받을 수 있으면) | 0.30 | 0.69 | 0.82 | SLO 불가 | 0.44 | 0.66 | 0.82 | 0.41 |
| CH-BL, 상한 평균의 1.1배 | 0.48 | 0.72 | 0.81 | 0.55 | 0.60 | 0.76 | 0.91 | 0.61 |
| CH-BL, 상한 1.25배 | 0.40 | 0.65 | 0.75 | SLO 불가 | 0.47 | 0.67 | 0.82 | 0.48 |
| CH-BL, 상한 2배 | 0.26 | 0.60 | 0.71 | SLO 불가 | 0.44 | 0.60 | 0.79 | 0.45 |
| 형제 노드 우선, sandbox 수 1.25배 상한 | 0.38 | 0.71 | 0.82 | SLO 불가 | 0.58 | 0.75 | 0.88 | 0.54 |
| 형제 노드 우선, CPU 80% 미만일 때만 | 0.31 | 0.69 | 0.83 | SLO 불가 | 0.40 | 0.60 | 0.91 | 0.48 |
| Kubernetes 점수(ImageLocality + LeastAllocated) | 0.58 | 0.80 | 0.83 | 0.55 | 0.63 | 0.72 | 0.87 | 0.58 |
| Kubernetes 점수, 퍼진 비율 보정 없음 | 0.34 | 0.68 | 0.81 | SLO 불가 | 0.48 | 0.69 | 0.89 | 0.51 |
| (기준 절대값: 코어당 쓸모 있게 쓴 CPU / 코어당 sandbox) | 0.71 / 1.72 | 0.85 / 2.11 | 0.92 / 2.25 | 0.28 / 0.68 | 0.39 / 0.95 | 0.46 / 1.14 | 0.63 / 2.90 | 0.24 / 1.01 |

**같은 밀도(96코어, pool, 대기 ×2, 코어당 2.11개), 옮기기 없음**

| 배치 | CPU 가중 | 무거운 p99 | CPU가 넘친 노드 시간 | 형제 동거 | 노드당 page cache GiB | 아낀 GiB/노드 | 첫 읽기 초/sandbox |
|---|---|---|---|---|---|---|---|
| 2개 뽑아 CPU 낮은 쪽, 형제 무시 (기준) | 1.07 | 1.50 | 0.31 | 0.23 | 23.7 | 7.0 | 0.117 |
| 2개 뽑기 + 형제 떼어 두기 | 1.06 | 1.42 | 0.33 | 0.06 | 29.7 | 2.0 | 0.146 |
| 2개 뽑기 + 4개씩 묶기 | 1.25 | 2.19 | 0.50 | 0.75 | 7.9 | 23.5 | 0.039 |
| 형제 노드에 무조건(받을 수 있으면) | 1.44 | 2.94 | 0.54 | 0.88 | 4.1 | 28.2 | 0.020 |
| CH-BL, 상한 1.25배 | 1.58 | 3.79 | 0.55 | 0.87 | 4.3 | 26.8 | 0.021 |
| 형제 노드 우선, sandbox 수 1.25배 상한 | 1.36 | 2.62 | 0.51 | 0.86 | 4.4 | 26.4 | 0.021 |
| Kubernetes 점수(ImageLocality + LeastAllocated) | 1.37 | 2.78 | 0.53 | 0.74 | 6.7 | 24.9 | 0.035 |
| Kubernetes 점수, 퍼진 비율 보정 없음 | 1.42 | 3.01 | 0.52 | 0.87 | 3.9 | 27.1 | 0.019 |

1. **locality 규칙은 모두 크게 손해다.**
   - pool에서 처리량은 32코어 0.26~0.58, 96코어 0.60~0.80, 192코어 0.71~0.83이다. 코어가 적을수록 크다.
   - 형제 8개 × vCPU 4 = 32 vCPU다. 형제는 같은 명령을 비슷한 때 돌리므로, 한 노드에 모이면 그 노드가 함께 뜨거워진다.
   - 같은 밀도(96코어, 코어당 2.11개)에서 CPU가 넘친 노드 시간 비율은 기준 0.31에서 locality 규칙 0.49~0.55로 오른다. CPU 가중 명령 시간은 1.07에서 1.32~1.73으로, 무거운 명령 p99는 1.50에서 2.62~4.83으로 오른다.
2. **Kubernetes의 약한 locality 점수도 손해다(0.55~0.87).**
   - 퍼진 비율 보정 때문에 첫 형제가 놓인 노드의 image 점수는 약 1점으로 작다. 그런데 형제가 여러 노드에 퍼질수록 점수가 커지고, 다음 형제를 그 노드들로 당긴다.
   - 형제 동거는 0.69~0.80으로, 무작위(약 0.19)보다 훨씬 높다.
   - 보정을 빼면(0.34~0.89) 더 모인다(동거 0.87).
3. **부하 상한은 이 부하에서 몰림을 막지 못한다.**
   - CH-BL 상한 1.1배도 0.48~0.91이다. 상한은 sandbox 수로 센다. 같은 수의 sandbox라도 같은 task 형제 8개는 다른 task 8개보다 CPU를 동시에 많이 쓴다.
   - CPU 80% 문턱도 0.31~0.91이다. 형제 8개는 10초 안에 오는데, 그동안 노드 CPU는 아직 낮게 보인다(2.1절에서 본 "보이지 않음"과 같다).
4. **DRAM만 구성에서는 메모리 쪽으로도 손해다(0.40~0.76, 32코어는 대부분 SLO 불가).**
   - sandbox당 메모리는 1~8% 줄어든다(96코어: 1.41 → 1.30~1.40 GiB).
   - 같은 task 형제는 메모리도 같은 때 늘린다. 그래서 96코어 같은 밀도에서 노드 사이 메모리 CV가 0.15에서 0.36~0.49로 오르고, 메모리가 넘친 노드 시간이 0.9%에서 6.7~12.2%로 오른다.
5. **아끼는 양은 문헌이 말하는 쪽과 같다.** 같은 밀도(96코어, 대기 ×2)에서 locality 규칙은 다음만큼 아낀다.
   - 노드당 page cache: 23.7 GiB → 3.9~8.2 GiB. 아낀 양은 7.0 → 22.6~28.4 GiB/노드다. 늘어난 몫(15~21 GiB)은 노드 메모리(코어당 4 GiB × 96 = 384 GiB)의 4~6%다.
   - 첫 읽기: sandbox당 0.117초 → 0.02~0.04초(1 GB/s 가정).
6. **부분 묶기는 메모리가 먼저 막힐 때만 득이다.**
   - pool, 대기 ×4(메모리가 먼저 막힘)에서 4개씩 묶기는 1.06, 2개씩 1.04다. 같은 구성에서 형제 노드에 무조건은 0.82다.
   - 대기 ×2(CPU가 먼저 막힘)에서는 2개씩 0.92~0.98, 4개씩 0.54~0.92다.
   - 형제 떼어 두기는 어디서나 0.99~1.15다(5.5절과 같은 결론).

### 6.5 결과: hand-off를 더할 때

**pool + hand-off: 처리량 ÷ 같은 구성의 기준(옮기기 없음). 칸은 hand-off / locality를 보는 hand-off**

| 배치 | 32코어 | 96코어 | 192코어 | 96코어 대기×4 |
|---|---|---|---|---|
| 2개 뽑아 CPU 낮은 쪽, 형제 무시 (기준) | 1.15 / 1.18 | 1.11 / 1.10 | 1.04 / 1.05 | 1.02 / 1.01 |
| 2개 뽑기 + 형제 떼어 두기 | 1.24 / 1.22 | 1.08 / 1.12 | 1.05 / 1.05 | 0.98 / 1.00 |
| 2개 뽑기 + 2개씩 묶기 | 1.20 / 1.18 | 1.11 / 1.11 | 1.03 / 1.04 | 1.05 / 1.06 |
| 2개 뽑기 + 4개씩 묶기 | 1.22 / 1.23 | 1.11 / 1.11 | 1.04 / 1.05 | 1.06 / 1.04 |
| 형제 노드에 무조건(받을 수 있으면) | 1.18 / 1.18 | 1.12 / 1.11 | 1.04 / 1.05 | 1.05 / 1.09 |
| CH-BL, 상한 평균의 1.1배 | 1.15 / 1.20 | 1.10 / 1.12 | 1.04 / 1.04 | 1.07 / 1.06 |
| CH-BL, 상한 1.25배 | 1.20 / 1.20 | 1.08 / 1.11 | 1.02 / 1.04 | 1.03 / 1.07 |
| CH-BL, 상한 2배 | 1.17 / 1.13 | 1.10 / 1.12 | 1.03 / 1.05 | 1.05 / 1.07 |
| 형제 노드 우선, sandbox 수 1.25배 상한 | 1.23 / 1.14 | 1.10 / 1.12 | 1.05 / 1.05 | 1.06 / 1.08 |
| 형제 노드 우선, CPU 80% 미만일 때만 | 1.22 / 1.19 | 1.11 / 1.10 | 1.05 / 1.04 | 1.06 / 1.06 |
| Kubernetes 점수(ImageLocality + LeastAllocated) | 1.22 / 1.20 | 1.10 / 1.11 | 1.03 / 1.05 | 1.06 / 1.05 |
| Kubernetes 점수, 퍼진 비율 보정 없음 | 1.17 / 1.22 | 1.12 / 1.10 | 1.03 / 1.05 | 1.04 / 1.09 |

**같은 밀도(96코어, pool, 대기 ×2, 코어당 2.11개), hand-off / 형제가 있는 노드를 먼저 보는 hand-off**

| 배치 | CPU 가중 | 무거운 p99 | 노드당 page cache GiB | 아낀 GiB/노드 | 첫 읽기 초/sandbox | 다시 읽은 hand-off 비율 | 첫 읽기 0.25 GB/s일 때 무거운 p99 |
|---|---|---|---|---|---|---|---|
| 2개 뽑아 CPU 낮은 쪽, 형제 무시 (기준) | 1.02 / 1.03 | 1.32 / 1.30 | 25.7 / 20.5 | 6.4 / 11.7 | 0.31 / 0.24 | 0.62 / 0.31 | 2.00 / 1.52 |
| 2개 뽑기 + 형제 떼어 두기 | 1.04 / 1.03 | 1.38 / 1.31 | 25.6 / 22.3 | 4.8 / 9.7 | 0.37 / 0.25 | 0.61 / 0.30 | 2.14 / 1.56 |
| 2개 뽑기 + 4개씩 묶기 | 1.04 / 1.04 | 1.39 / 1.37 | 19.2 / 15.4 | 12.0 / 16.6 | 0.28 / 0.23 | 0.68 / 0.39 | 2.09 / 1.82 |
| 형제 노드에 무조건(받을 수 있으면) | 1.03 / 1.03 | 1.35 / 1.27 | 17.5 / 11.9 | 13.8 / 18.7 | 0.26 / 0.15 | 0.69 / 0.37 | 2.19 / 1.82 |
| CH-BL, 상한 1.25배 | 1.03 / 1.02 | 1.38 / 1.24 | 17.2 / 11.3 | 13.9 / 19.6 | 0.24 / 0.13 | 0.69 / 0.33 | 2.06 / 1.91 |
| 형제 노드 우선, sandbox 수 1.25배 상한 | 1.02 / 1.04 | 1.27 / 1.36 | 16.2 / 13.4 | 15.0 / 18.6 | 0.20 / 0.19 | 0.70 / 0.39 | 2.33 / 1.92 |
| Kubernetes 점수(ImageLocality + LeastAllocated) | 1.04 / 1.02 | 1.44 / 1.20 | 19.0 / 12.4 | 11.8 / 19.5 | 0.31 / 0.13 | 0.67 / 0.27 | 2.33 / 1.82 |
| Kubernetes 점수, 퍼진 비율 보정 없음 | 1.03 / 1.02 | 1.36 / 1.24 | 17.7 / 11.3 | 13.6 / 20.2 | 0.27 / 0.13 | 0.69 / 0.32 | 2.04 / 1.70 |

1. **hand-off는 locality의 CPU 손해를 없앤다.**
   - pool에서 locality 규칙 8개는 hand-off만 더하면 32코어 1.15~1.23, 96코어 1.08~1.12, 192코어 1.02~1.05가 된다. 퍼뜨리는 규칙에 hand-off를 더한 값(1.15~1.24, 1.08~1.12, 1.04~1.05)과 같다.
   - 같은 locality 규칙의 옮기기 없음과 비교하면 32코어 2.1~4.5배, 96코어 +37~87%, 192코어 +25~47%, 대기 ×4에서 +16~36%다.
2. **대신 hand-off는 locality를 일부 되돌린다.**
   - 무거운 명령이 시작할 때 빈 코어가 가장 많은 노드로 옮기므로, 옮긴 곳에는 대개 형제가 없다. 옮긴 sandbox의 62~70%가 목적지에서 image page를 다시 읽고 한 벌을 더 만든다.
   - 96코어, 대기 ×2, 같은 밀도에서 노드당 page cache는 locality 규칙만 쓸 때 3.9~8.2 GiB에서 16.2~20.7 GiB로 다시 는다. 아낀 양은 22.6~28.4에서 9.9~15.0 GiB/노드로 준다.
   - 첫 읽기는 sandbox당 0.20~0.31초가 된다. 옮기지 않고 퍼뜨릴 때(0.12~0.15초)보다 길다.
3. **저장소가 느리면 다시 읽기가 꼬리를 만든다.** 첫 읽기를 0.25 GB/s로 두면 hand-off의 무거운 명령 p99가 1.98~2.34다(locality 규칙). SLO가 2.0이므로 그 경계에 걸린다. 옮기지 않는 기준은 1.50이다.
4. **형제가 있는 노드를 먼저 보는 hand-off가 대부분을 지킨다.**
   - 이 hand-off는 처리량이 보통 hand-off와 같다. 위 표의 오른쪽 값이고, 차이는 탐색 해상도 수준이다.
   - 다시 읽는 비율은 62~70%에서 27~39%로(대기 ×4에서는 17~23%로) 준다.
   - 96코어, 대기 ×2에서 노드당 page cache는 11.3~16.3 GiB이고, 아낀 양은 15.6~20.2 GiB/노드다. 첫 읽기는 0.13~0.19초다.
   - 0.25 GB/s에서 무거운 명령 p99는 1.70~1.92로 SLO 안에 든다.
5. **메모리가 먼저 막히면 locality와 hand-off를 함께 쓰는 쪽이 각각보다 낫다.** pool, 96코어, 대기 ×4에서의 처리량이다.

   | 조합 | 처리량 |
   |---|---|
   | hand-off만(locality 없음) | 1.01~1.02(떼어 두면 0.98~1.00) |
   | locality만(옮기기 없음) | 0.79~0.91(4개씩 묶기는 1.06) |
   | locality 규칙 + hand-off | 1.03~1.07 |
   | locality 규칙 + 형제가 있는 노드를 먼저 보는 hand-off | 1.05~1.09 |

   - 이 구성은 메모리가 막으므로 hand-off만으로는 늘 자리가 없다.
   - locality가 sandbox당 메모리를 줄여(1.29 → 1.16~1.27 GiB, 같은 밀도) 자리를 만들고, hand-off가 그 대가인 CPU 몰림을 없앤다.
   - 차이(3~8%)는 seed와 탐색 해상도(약 1.3%)보다 크지만 크지 않다. sandbox당 메모리 1.2~1.3 GiB 중 task 전용 page cache가 0.14 GiB(약 10%)뿐이기 때문이다.


### 6.6 형제가 덜 겹치면

형제는 같은 trace의 복제라서 명령과 시점이 실제보다 잘 겹친다. 형제 시작 간격을 10초 안에서 60초 안으로 벌려 96코어 pool에서 다시 돌렸다. 칸은 "10초 → 60초"이고, 각 간격의 기준(2개 뽑기, 형제 무시, 옮기기 없음)에 대한 비다.

| 배치 | 대기 ×2, 옮기기 없음 | 대기 ×2, locality hand-off | 대기 ×4, 옮기기 없음 | 대기 ×4, locality hand-off |
|---|---|---|---|---|
| 2개 뽑아 CPU 낮은 쪽, 형제 무시 (기준) | 1.00 → 1.00 | 1.10 → 1.09 | 1.00 → 1.00 | 1.01 → 0.98 |
| 2개 뽑기 + 형제 떼어 두기 | 1.05 → 1.04 | 1.12 → 1.09 | 1.02 → 0.98 | 1.00 → 0.96 |
| 2개 뽑기 + 4개씩 묶기 | 0.87 → 0.87 | 1.11 → 1.11 | 1.06 → 1.02 | 1.04 → 0.99 |
| 형제 노드에 무조건(받을 수 있으면) | 0.69 → 0.70 | 1.11 → 1.08 | 0.82 → 0.89 | 1.09 → 1.03 |
| CH-BL, 상한 1.25배 | 0.65 → 0.74 | 1.11 → 1.07 | 0.82 → 0.92 | 1.07 → 1.05 |
| Kubernetes 점수(ImageLocality + LeastAllocated) | 0.80 → 0.81 | 1.11 → 1.10 | 0.87 → 0.91 | 1.05 → 1.03 |

- **대기 ×2에서는 locality의 손해가 거의 그대로다(0.70~0.81).** 무거운 명령이 수십 초씩 이어져 60초를 벌려도 겹친다.
- **대기 ×4에서는 손해가 줄고(0.89~0.92), locality + hand-off의 이득도 준다(1.03~1.05, 기준 hand-off 0.98).** 형제가 덜 겹칠수록 locality의 CPU 비용과 hand-off가 되찾는 몫이 함께 작아진다.
- 실제 rollout은 LLM 출력이 달라 형제가 다른 명령을 돌린다. 그래서 locality의 CPU 손해는 이 표보다 작고, 메모리 이득(같은 image page)은 형제가 같은 파일을 읽는 만큼만 남는다.

### 6.7 실측: image page cache가 비었을 때와 차 있을 때

locality가 아끼는 시간은 형제가 먼저 읽어 둔 image page를 쓰는 데서 나온다. 11-18에는 이 값을 working set 크기로 어림만 했다. 이번에 bud05 NUMA 0에서 직접 쟀다 [실측].

**방법**([`coldwarm.py`](../../../experiments/locality/coldwarm.py))
- trace: 10-14 재생에서 비교 가능했고 기록 시간이 10~150초인 194개 중, working set 크기 순으로 층을 나눠 12개를 뽑았다. 35분 안에 끝내려고 중간 크기 3개를 뺀 9개를 썼다(`coldwarm-sample.json`).
- 재생: Docker, 대기 없음, CPU 2-31과 메모리 node 0. 10-14 측정과 같은 harness다. lab·quiet lock을 배타로 잡고, 다른 VM이 없는 상태에서 돌렸다.
- 조건: trace마다 4번 재생한다.
  - 첫 cold: image의 lower layer 파일을 page cache에서 비운 뒤(`posix_fadvise(DONTNEED)`, 파일 단위. 전역 drop은 하지 않음) 재생한다.
  - warm 2번: 바로 이어 재생한다. 형제가 같은 노드에서 먼저 돈 경우와 같다.
  - 둘째 cold: 다시 비우고 재생한다.
- 지표: 명령 시간의 합. 재생 뒤 image 파일 중 page cache에 남은 양을 mincore로 셌다.
- image는 로컬 NVMe(overlayfs)에 있다. 원격 저장소(registry pull, 3FS, lazy loading)라면 더 느리므로, 이 값은 첫 읽기 비용의 하한이다.

**결과**

| trace | 11-03 working set: 전체 / task 전용 (MiB) | 이번 working set (MiB) | 첫 cold (초) | warm, 2번 평균 (초) | 둘째 cold (초) | 둘째 cold − warm | 처음 3개 명령: cold / warm (초) |
|---|---|---|---|---|---|---|---|
| jordansissel__fpm-1829 | 32 / 17 | 32 | 7.17 | 7.05 | 7.32 | +0.27초 (+3.9%) | 0.14 / 0.13 |
| phpoffice__phpspreadsheet-4313 | 82 / 42 | 82 | 8.50 | 7.90 | 8.50 | +0.59초 (+7.5%) | 0.21 / 0.16 |
| briannesbitt__carbon-3103 | 129 / 93 | 129 | 25.09 | 24.07 | 25.35 | +1.28초 (+5.3%) | 1.29 / 0.22 |
| redis__redis-12472 | 148 / 85 | 148 | 34.17 | 33.57 | 34.04 | +0.47초 (+1.4%) | 0.15 / 0.14 |
| tokio-rs__tokio-4384 | 266 / 6 | 266 | 29.78 | 29.36 | 29.57 | +0.20초 (+0.7%) | 0.18 / 0.14 |
| caddyserver__caddy-5761 | 291 / 190 | 291 | 27.80 | 12.74 | 12.95 | +0.21초 (+1.6%) | 0.24 / 0.16 |
| preactjs__preact-3763 | 440 / 52 | 439 | 18.08 | 17.33 | 18.17 | +0.84초 (+4.8%) | 1.09 / 0.80 |
| caddyserver__caddy-6350 | 599 / 517 | 599 | 25.35 | 20.04 | 20.35 | +0.31초 (+1.6%) | 0.25 / 0.17 |
| tokio-rs__axum-1934 | 625 / 366 | 625 | 59.11 | 58.31 | 59.01 | +0.70초 (+1.2%) | 0.16 / 0.15 |
| 합 | | | 235.1 | 210.4 | 215.3 | +4.9초 (+2.3%) | |

명령 시간은 각 재생의 명령 시간 합이다. 모든 재생이 끝까지 돌았고 timeout은 없었다.

1. **image page를 처음 읽는 비용은 명령 시간의 약 2%다.**
   - 둘째 cold와 warm의 차이는 trace마다 +0.20~+1.28초(중앙값 +0.47초)다. 명령 시간 합 대비 +0.7~+7.5%, 전체 합으로 +2.3%다.
   - warm 두 번 사이 차이(0.01~0.74초)와 비슷한 크기의 trace도 있다.
   - 11-18 어림(명령 시간의 0.2~1.5%)보다 조금 크고, 같은 자릿수다.
2. **실효 읽기 속도는 0.1~2 GB/s(working set 1 GB당 0.5~9.4초, 중앙값 1.8초)다.**
   - 작은 파일을 흩어 읽는 trace일수록 느리다.
   - simulator의 두 가정(1 GB/s, 0.25 GB/s)이 이 범위 안에 든다. 중앙값(약 0.55 GB/s)은 둘 사이다.
   - 다만 실측은 image 전체(여러 task가 함께 쓰는 layer 포함)를 비웠고, simulator는 task 전용 layer만 다시 읽는다고 본다.
3. **working set은 11-03 cold 재생과 1 MiB 안에서 같다.** simulator가 쓴 u_t의 바탕이 그대로 재현된다.
4. **처음 한 번만 크게 느린 경우가 있었지만, image page 탓은 아니다.**
   - Go trace 2개의 첫 cold에서 `go build`가 +15초, `go get`이 +4초 더 걸렸다. 그래서 첫 cold의 합은 warm보다 +11.7%다.
   - 같은 방식으로 page를 비운 둘째 cold에서는 이 차이가 없었다. 그러니 image 파일의 page cache가 원인은 아니다.
   - Go module을 network로 받는 명령이라 그쪽일 수 있다. 원인은 가르지 못했다.
5. **함의.**
   - 같은 노드에 형제가 있어서 아끼는 시간은 sandbox당 0.2~1.3초(로컬 NVMe)다. 이것이 locality가 시간 쪽에서 얻는 몫이다.
   - hand-off가 목적지에서 image를 다시 읽는 비용도 같은 크기다. 무거운 명령(수십 초)에 비해 작지만, 6.5절처럼 저장소가 느리면 꼬리에서 보인다.
   - 원격 저장소의 첫 읽기는 재지 않았다. Sandman의 image pull(생성 17.4초 대 4.1초)은 image 전체를 받는 경우라 이것과 다르다.

### 6.8 정리: locality 배치를 기준으로 하면 hand-off가 더하는 것

1. **locality 배치는 있지만 늘 부하에 묶여 있고, agent sandbox 업계는 대부분 쓰지 않는다** [문헌].
   - 쓰는 곳: Kubernetes ImageLocality(기본 켜짐, 일부러 약하게), Daytona(snapshot 거르기), FaaS 연구(CH-BL, PASch, Palette), data 분석(delay scheduling, Quincy).
   - 쓰지 않는 곳: E2B, DSec, Modal, Lambda는 cache 계층으로 대신한다. Vercel과 Sandman은 몰림 때문에 일부러 하지 않았다.
   - 목표는 거의 늘 시작 지연이다. 메모리를 위해 같은 image를 모으는 배치는 찾지 못했다.
2. **GRPO 형제처럼 같은 task가 동시에 도는 부하에서, 옮기지 않는 locality 배치는 크게 손해다** [sim].
   - pool 처리량 0.26~0.91, DRAM만 0.40~0.76(32코어는 대부분 SLO 불가).
   - 원인은 형제가 같은 때 CPU와 메모리를 쓰는 것이다. 부하 상한(CH-BL 1.1배)과 Kubernetes의 퍼진 비율 보정으로도 막지 못한다.
   - 아끼는 것은 노드 메모리의 4~6%(page cache)와 sandbox당 첫 읽기다. 첫 읽기는 실측으로 0.2~1.3초, 명령 시간의 약 2%다(6.7절, 로컬 NVMe).
3. **hand-off는 locality의 CPU 비용을 없앤다.** locality 배치를 기준으로 하면 이것이 hand-off가 더하는 것이다.
   - 같은 locality 규칙의 처리량이 32코어 2.1~4.5배, 96코어 +37~87%, 192코어 +25~47%, 메모리가 먼저 막힐 때 +16~36% 오른다.
   - 결과는 퍼뜨리는 규칙 + hand-off와 같다(1.02~1.24). 즉 hand-off가 있으면 배치를 locality에 맞춰도 CPU 쪽 손해가 없다.
4. **hand-off는 locality를 일부 되돌린다. 목적지도 형제를 보면 대부분 지킨다.**
   - 보통 hand-off는 옮긴 sandbox의 62~70%가 목적지에서 image를 다시 읽는다. 아낀 page cache가 절반쯤으로 줄고, 첫 읽기가 옮기지 않고 퍼뜨릴 때보다 길어진다.
   - 형제가 있는 노드를 먼저 보는 hand-off는 처리량을 그대로 두고, 다시 읽기를 17~39%로 줄인다.
   - 저장소가 느리면(0.25 GB/s) 이 차이가 무거운 명령 p99에서 SLO 경계(2.0)를 넘느냐로 드러난다(1.98~2.34 대 1.70~1.92).
5. **locality와 hand-off를 함께 쓰는 이득은 메모리가 먼저 막힐 때만 있고, 크기는 작다.**
   - 메모리가 먼저 막히는 구성에서 locality + 형제를 보는 hand-off는 1.05~1.09다. hand-off만이면 1.01~1.02, locality만이면 0.79~0.91(4개씩 묶기 1.06)이다.
   - 형제 간격 60초에서는 1.03~1.05로 준다.
   - 크기가 작은 이유는 sandbox 메모리에서 task 전용 page cache가 약 10%뿐이기 때문이다.
   - CPU가 먼저 막히는 구성에서는 locality가 hand-off에 더하는 것이 없다.

## 7. 우리 설계에 주는 뜻

우리 설계는 "least-loaded 배치 + 무거운 명령 시작 때 hand-off"다.

1. **배치 규칙은 단순하게 둔다.**
   - "2개 뽑아 지금 CPU가 낮은 쪽" 또는 "sandbox 수가 가장 적은 노드"면 된다. E2B의 3개 뽑기 점수도 같은 결과다.
   - 피할 것은 두 가지다.
     - 전체에서 지금 값(특히 10초 평균 같은 부드러운 모니터링 값이나 지금 메모리)으로 고르기
     - 몰아넣기
   - 업계 sandbox 시스템(E2B, DSec, Daytona, AgentENV)과 같은 쪽이다. 그래서 비교 기준선(baseline)으로도 이 규칙이 맞다.
2. **배치를 더 똑똑하게 해서 얻을 몫은 hand-off 몫보다 작다.**
   - 지금 상태만 쓰는 가장 좋은 규칙은 기준과 1~3% 안이다.
   - 미래를 아는 oracle도 pool에서 +3~5%다.
   - hand-off는 같은 기준에서 +4~22%다. 코어가 적을수록 크다.
   - 이것은 [이전 결정](../placement-imbalance-20261119/README.md)(배치는 지금 상태만 쓰고, 생기는 쏠림은 pool과 hand-off로 푼다)을 뒷받침한다.
3. **pool이 배치 때 모르는 메모리 증가를 흡수한다.**
   - 노드마다 메모리가 막는 DRAM만 구성에서는 oracle이 +12~25%다. 일생 최고 메모리를 알면 노드 메모리 넘침을 피할 수 있기 때문이다.
   - pool에서는 이 몫이 +3~5%로 줄어든다. 넘침을 cluster 전체가 받아 주기 때문이다.
   - "배치 때 메모리 증가를 예측해야 한다"는 문제를 CXL pool이 없애 준다는 뜻이다. 이것은 pool의 이점으로 쓸 수 있다.
4. **hand-off가 있으면 배치를 다른 목적에 쓸 수 있다.**
   - 옮기지 않으면 GRPO 형제나 같은 image를 모으는 배치는 CPU를 크게 잃는다(형제 8개 모으기 0.19~0.71).
   - hand-off가 있으면 손해가 없다(1.06~1.29).
   - 그래서 page cache 공유(같은 image, 같은 task layer)를 위한 모으기를 배치 규칙으로 쓸 수 있다. [image-capacity 11-18](../image-placement-20261118/README.md)의 "같은 image b개 묶기는 hand-off가 있어야 CPU 비용이 사라진다"와 같은 결론이다.
   - 이 실험에서 모으기는 sandbox당 메모리를 약 6% 아꼈다(96코어 D2, hand-off) [sim].
     - 모으면 1.30~1.34 GiB, 떼어 두면 1.41~1.42 GiB다.
     - 다만 CPU가 먼저 막혀 sandbox 수는 늘지 않았다.
   - 6절에서 노드별 page cache를 직접 세어 다시 보았다.
     - 메모리가 먼저 막히는 구성(pool, 대기 ×4)에서는 locality + 형제를 보는 hand-off가 1.05~1.09로, hand-off만(1.01~1.02)보다 3~8% 낫다.
     - CPU가 먼저 막히는 구성에서는 차이가 없다.
   - 모으는 배치를 쓸 때는 hand-off 목적지도 형제가 있는 노드를 먼저 봐야 한다. 그래야 옮긴 sandbox가 image를 다시 읽는 비율이 62~70%에서 17~39%로 준다.
   - 이 공유는 microVM이 host page cache를 DAX로 매핑해야 생긴다(DSec 방식).
     - 그러면 hand-off 목적지에서는 다시 읽어야 한다.
     - guest가 page cache를 자기 메모리(CXL pool)에 두면 hand-off 때 그대로 따라가지만, 형제와 나눌 수 없다.
     - 두 방식 사이의 선택은 아직 재지 않았다.
5. **논문에서의 위치.**
   - 배치 규칙 자체는 contribution이 되기 어렵다. hand-off가 있으면 무엇을 써도 같기 때문이다.
   - 대신 "옮기지 못하면 배치가 중요하다"는 baseline 쪽에서 쓸 수 있다.
     - 몰림: 0.61~0.95
     - GRPO 형제 몰림: 0.57~0.74
   - 기준선은 업계와 같은 2개 뽑기로 두면 된다.

## 8. 한계

- **simulator만 썼다.** 규칙 사이 차이는 실측과 맞춰 보지 않았다(4절).
- **배치 때 sandbox 크기를 모른다고 두었다.** 요청이 모두 같다(vCPU 4, 같은 template).
  - 실제로 template마다 크기가 다르면 "sandbox 수"는 요청량 합으로 바꿔야 한다.
  - [placement-imbalance](../placement-imbalance-20261119/README.md)에서는 크기 차가 넓을 때 수 기준의 이점이 사라졌다.
- **받기는 지금 메모리 기준(overcommit)이다.**
  - [capacity-balance 11-18](../capacity-balance-20261118/README.md)은 guest 크기 전체를 예약해 받았다. 그래서 메모리가 막을 때 규칙 차이가 없었다.
  - 이 문서에서는 지금 메모리로 받는다. 그래서 메모리가 막을 때에도 몰림이 노드 넘침으로 이어져 규칙 차이가 난다. DRAM만에서 Hermod식을 빼면 0.52~1.06이다.
- **배치 지연과 정보 지연을 0으로 두었다.**
  - 실제 scheduler는 노드 상태를 수백 ms~수 초 늦게 본다. 그러면 "지금 CPU, 전체"의 몰림은 더 커진다.
  - k개 뽑기와 바로 세기는 이 지연에 강하다(Mitzenmacher).
- **GRPO는 같은 trace 복제다.** 형제의 burst가 실제보다 겹친다. 형제 떼어 두기의 이득(+1~12%)과 locality 배치의 손해(6절)는 상한이다. 형제 시작 간격을 60초로 벌려 본 결과는 6.6절에 있다.
- **노드 장애, 생성 지연(image pull), network는 넣지 않았다.**
  - 6절은 task 전용 page cache와 그 첫 읽기만 넣었다. image 전체를 받는 pull(Sandman: 받을 때 생성 17.4초, cache에 있을 때 4.1초)은 넣지 않았다.
- **locality 모형의 가정**(6절)
  - page cache는 그 group의 형제가 노드에 있는 동안만 남는다. 다음 step에 같은 task가 돌아올 때의 재사용은 넣지 않았다.
  - 여러 task가 함께 쓰는 layer는 어느 노드에나 늘 있다고 보았다.
  - 첫 읽기는 task 전용 working set을 한 번에 1 GB/s(또는 0.25 GB/s)로 읽는다고 보았다. 6.7절 실측의 실효 속도(0.1~2 GB/s)가 이 범위를 둘러싼다. 원격 저장소는 재지 않았다.
  - Kubernetes 점수는 요청량이 모두 같다고 두었다. 그래서 BalancedAllocation은 상수라 뺐다.
- **oracle 칸 일부가 빠졌다**(5절). 남은 칸으로 본 oracle은 pool·expander에서 1.03~1.05, DRAM만에서 1.12~1.25다.

## 9. 파일과 재현

| 파일 | 내용 |
|---|---|
| [`experiments/capsim/placesim.py`](../../../experiments/capsim/placesim.py) | `fairsim.py` 사본에 배치 규칙, GRPO group, 몰림 지표를 더한 simulator. 6절의 locality 규칙(16~19), 노드별 page cache와 첫 읽기(`pcm`, `rd_gbs`), 형제를 보는 hand-off(`mv_loc`)를 더했다. 이것들을 끄면 1~5절 결과가 같은 seed에서 그대로 나온다 |
| [`experiments/capsim/locprep.py`](../../../experiments/capsim/locprep.py) | trace별 task 전용 working set(11-03 cold 재생)과 image 크기(10-13 image 목록)를 `.local/loc-inputs.json`으로 묶는다 |
| [`experiments/locality/coldwarm.py`](../../../experiments/locality/coldwarm.py) | 6.7절 실측: image page cache를 비운 cold 재생과 warm 재생의 명령 시간 |
| [`experiments/capsim/placegrid.py`](../../../experiments/capsim/placegrid.py) | grid(`main`, `extra`, `grpo`, `grpo_fix`, `grpo_fix2`, `robust`, `fixed`, `loc`, `loc_fixed`, `loc_jit`)와 SLO 이분 탐색 |
| [`experiments/capsim/placereport.py`](../../../experiments/capsim/placereport.py) | 이 문서의 표와 CSV |
| [`main.csv`](main.csv) | 독립 sandbox: 규칙 × 메모리 구성 × 코어 × DRAM, SLO 지점의 값과 지표 |
| [`fixed.csv`](fixed.csv) | 같은 sandbox 수에서의 slowdown과 노드 사이 차이 |
| [`grpo.csv`](grpo.csv), [`robust.csv`](robust.csv) | GRPO group, 민감도 |
| [`locality.csv`](locality.csv) | locality 규칙 × 구성 × 옮기기(없음, hand-off, 형제를 보는 hand-off), SLO 지점의 값과 page cache·첫 읽기 지표 |
| [`locality-fixed.csv`](locality-fixed.csv) | 같은 밀도(기준의 SLO 지점)에서의 slowdown, 뜨거운 노드, page cache, 첫 읽기. 0.25 GB/s 포함 |
| [`locality-jitter.csv`](locality-jitter.csv) | 형제 시작 간격 60초 |
| [`coldwarm-runs.jsonl`](coldwarm-runs.jsonl), [`coldwarm-sample.json`](coldwarm-sample.json) | 6.7절 실측: 재생마다 명령 시간(명령별 포함)과 재생 전후 image page cache 양, 뽑은 trace |

원시 결과(`best.jsonl`, `runs.jsonl`)는 `experiments/capsim/.local/placepol-20261125/`(Git 제외)와 bud04 `/Serverless/ijkim-vnode-sim/placepol-20261125/`에 있다.

```bash
cd ~/agent-sandbox-cxl-latest/experiments/capsim
O=.local/placepol-20261125
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/main --set main --jobs 48
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/extra --set extra --jobs 48
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/grpo --set grpo --cores 32,96 --jobs 24
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/grpo_fix --set grpo_fix --cores 32,96 --jobs 24
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/robust --set robust --jobs 24
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/fixed --set fixed --ref $O/main/best.jsonl --jobs 48
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/grpo_fix2 --set grpo_fix2 --cores 32,96 --jobs 16
# 6절: .local/loc-inputs.json을 먼저 만든다(ws-per-trace.json은 bud04 imgplace-20261118, image 목록은 옛 checkout harness/trace-replay/data)
python locprep.py .local/inputs.npz .local/ws-per-trace.json image-size-inventory.json .local/loc-inputs.json
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/loc --set loc --jobs 56
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/loc_fixed --set loc_fixed --ref $O/loc/best.jsonl --jobs 56
flock -s ../../.codex-runs/quiet.lock nice -n 19 numactl -N 0 -m 0 python placegrid.py --out $O/loc_jit --set loc_jit --jitter 60 --jobs 24
python3 placereport.py --dir $O --out-dir ../../docs/results/placement-policy-20261125
```

6.7절 실측(bud05, NUMA 0, 약 18분):

```bash
cd ~/agent-sandbox-cxl-latest/experiments/locality
python3 coldwarm.py sample .local/coldwarm-20261125   # 12개를 뽑은 뒤 중간 크기 3개를 손으로 뺐다(sample.json의 trimmed)
flock -x ../../.codex-runs/lab.lock flock -x ../../.codex-runs/quiet.lock taskset -c 0,1 numactl -m 0 \
  python3 coldwarm.py run .local/coldwarm-20261125
python3 coldwarm.py report .local/coldwarm-20261125
```

6절 grid는 bud04 NUMA 0에서 56개 프로세스로 돌렸다. `loc` 26분, `loc_fixed` 3분, `grpo_fix2` 5분, `loc_jit` 6분이 걸렸다.

`python`은 numba가 있는 venv다. 입력 `.local/inputs.npz`는 [expander-vs-pool](../expander-vs-pool-20261125/README.md)과 같다.
- `grpo` 다음의 `grpo_fix`는 "무작위 + 형제 떼어 두기"의 첫 구현 오류를 고친 재실행이다. 첫 구현은 후보가 하나뿐이라 떼어 두기가 걸리지 않았다.
- `grpo_fix2`는 같은 수정이 "무작위 + 2개씩·4개씩 묶기"(묶음끼리 떼어 두기)에도 걸린다는 것을 나중에 찾아 다시 돌린 것이다. 이 수정으로 옮기기 없음 값이 0.01~0.09 올랐다(예: 32코어 D2 2개씩 0.79 → 0.88). 결론은 같다.
- 보고는 `grpo_fix`와 `grpo_fix2`가 `grpo`의 같은 칸을 덮어쓴다.
