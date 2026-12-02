# 메모리 간섭과 hand-off 실험 계획 (2026-11-04)

목적: 메모리 간섭(LLC, 메모리 대역폭, SMT sibling)으로 느려지는 sandbox가 있는지 확인한다. 그 느려짐을 **노드 안 재분배로 먼저 해결**해 보고, 해결되지 않는 몫이 남을 때만 노드 사이 hand-off의 몫으로 센다.

배경:
- CPU runqueue contention은 사용률이 0.5 이하일 때 비용이 작았다([실험 계획 v2](experiment-plan-tail-placement.md) 8장).
- 그런데 runqueue 대기가 0%인 조건에서도 명령은 단독 실행보다 1.21배 느렸다. 그 느려짐의 67%는 같은 일에 CPU 시간이 더 드는 몫(주파수, cache, 메모리 대역폭)이었다([virtual-node 결과](results/virtual-node-rl-20261026/README.md) 6번).
- 같은 socket 안의 POOL과 hand-off는 이 몫을 줄이지 못했다.

## 0. 질문

1. **MPKI가 낮은 sandbox도 메모리 간섭의 피해를 보나?** two-class 설계에서 hand-off할 수 있는 VM은 CXL tax가 작은 VM, 즉 대체로 MPKI가 낮은 VM이다. 피해 VM과 가해 VM이 모두 MPKI가 높다면 hand-off는 이 문제에 맞지 않는다.
2. **노드 안 재분배로 해결되나?** 대상은 다음 수단이다.
   - sibling을 고려한 배치, 코어 바꾸기
   - core scheduling
   - CAT/MBA
   - 가해 VM 동적 throttle, 가해 VM을 일부 코어로 모으기
3. **노드 안 수단으로 해결되지 않는 조건이 있나?** 있다면 그 조건이 실제로 얼마나 생기나. 다른 host로 옮겨 되찾는 몫이 hand-off 비용, LLC warm-up, 간섭 아래의 CXL tax를 넘나.

## 1. 먼저 잰 것: proxy microbenchmark (2026-11-04)

설정:
- bud05, NUMA 0만 쓴다. SMT 켬, turbo 꺼짐, governor `schedutil`.
- 피해 proxy를 CPU 4(sibling 68)에 고정하고, 조건마다 5회 중앙값을 잰다.
- 가해는 `be_load`(stream triad)이고, `--membind=0`으로 메모리를 NUMA 0에 둔다.
- 스크립트: [`mem_victim_probe.sh`](../experiments/contention/mem_victim_probe.sh)
- 원시 값: [mem-victim-probe-20261104.csv](results/virtual-node-rl-20261026/measured/mem-victim-probe-20261104.csv)

피해 proxy 두 개:
- `gcc`: `be_load.c` compile. solo LLC MPKI 0.07. 우리 trace의 trace 단위 LLC MPKI(중앙값 1.08)보다 훨씬 낮다.
- `py`: dict 150만 개를 만들고 정렬. solo LLC MPKI 1.95. 우리 trace 분포의 p90 근처다.

| 조건 | gcc IPC (solo 대비 cycle) | gcc LLC MPKI | gcc L3 miss stall | py IPC (solo 대비 cycle) | py LLC MPKI | py L3 miss stall |
|---|---|---|---|---|---|---|
| solo | 2.30 | 0.07 | 1.8% | 1.70 | 1.95 | 25% |
| sibling에 cpu 100% | 1.80 (×1.28) | 0.06 | 1.5% | 1.23 (×1.38) | 1.74 | 26% |
| sibling에 mem 100% | 1.54 (×1.49) | 0.22 | 5.6% | 0.92 (×1.85) | 2.82 | 36% |
| 다른 코어 48 thread에 mem 50% | 1.76 (×1.31) | 0.20 | 16% | 0.55 (×3.09) | 4.10 | 68% |
| 다른 코어 48 thread에 mem 100% | 1.62 (×1.42) | 0.22 | 22% | 0.46 (×3.70) | 3.63 | 69% |
| mem 50% + BE를 RDT로 제한(L3 4 way, MBA 30%) | 2.24 (×1.03) | 0.14 | 5.3% | 1.20 (×1.42) | 3.22 | 46% |
| mem 100% + BE를 RDT로 제한 | 2.20 (×1.05) | 0.10 | 5.4% | 1.07 (×1.59) | 2.33 | 48% |

**MPKI가 낮아도 피해를 본다.**
- gcc는 LLC miss가 1,000 명령당 0.2개뿐인데도, 다른 코어의 대역폭 부하로 cycle이 31~42% 늘었다.
- miss 수는 거의 그대로이고, L3 miss stall이 cycle의 2%에서 16~22%로 늘었다. 대역폭이 포화되면 miss 하나의 지연(loaded latency)이 커지기 때문이다. 계산하면 miss 하나에 약 600 cycle, 2.5 GHz에서 약 240 ns다.
- 즉 피해는 MPKI × loaded latency 증가에 비례한다. solo MPKI만으로는 피해를 예측할 수 없다.

**SMT sibling 간섭은 LLC MPKI에 나타나지 않는다.**
- sibling이 CPU만 써도 gcc는 cycle이 28% 늘었다. LLC MPKI는 그대로다.
- sibling이 메모리를 쓰면 L2 MPKI가 2.1에서 4.7로 오른다. 실행 port, L1/L2, fill buffer를 공유하기 때문이다.
- 따라서 분류에 LLC MPKI만 쓰면 이 피해 VM을 놓친다.

**노드 안 RDT가 MPKI 낮은 피해의 대부분을 없앤다.**
- 가해 VM을 L3 4 way, MBA 30%로 제한하면 gcc는 ×1.03~1.05로 돌아온다.
- MPKI가 높은 py는 ×1.42~1.59가 남는다.
- 대가는 가해 VM의 처리량이다. 이번에는 재지 않았고, 본 실험에서 잰다.

**하드웨어 제약 두 가지:**
- **MBA `thread_throttle_mode`가 `max`다.** 두 sibling이 서로 다른 CLOS에 있으면 core에 더 강한 throttle이 걸린다. 가해 VM을 MBA로 조이면, 그 sibling에 있는 피해 VM도 같이 조여진다. MBA는 sibling 분리와 함께 써야 한다.
- **CLOS는 15개다.** sandbox마다 따로 격리할 수 없고 group 단위로만 나눌 수 있다. 모니터링 RMID는 256개다.

**측정 주의:**
- wall time은 `schedutil` 주파수 변화 때문에 왜곡된다. gcc는 가해가 있을 때 오히려 0.72~0.97배로 빨라졌다.
- 본 실험은 governor를 `performance`로 고정하고 cycle로 판단한다. 이전 결과와 비교하기 위해 `schedutil` 대조 run을 하나 둔다.

한계: proxy는 실제 tool call이 아니고, 가해는 합성 stream이다.

## 2. MPKI가 낮은 VM이 피해를 보는 경로

| 경로 | 보이는 counter | 노드 안 해결 | 노드 안에서 안 되는 경우 |
|---|---|---|---|
| loaded latency: 대역폭 포화로 miss 하나가 느려짐 | L3 miss stall, LLC MPKI는 거의 그대로 | MBA로 가해 throttle | 가해를 조일 수 없음(학습 job, 다른 LS). MBA `max` 모드로 sibling 피해 VM도 같이 조여짐 |
| LLC 축출: solo에서는 LLC에 들어가던 working set이 밀려남 | LLC MPKI가 간섭 아래에서 상승(gcc 0.07 → 0.22, py 1.95 → 4.1) | CAT으로 way 분할 | CLOS 15개. LS가 수백 개면 group으로 묶여 서로 다시 경쟁함. way를 나누면 모두의 LLC가 줄어듦 |
| SMT sibling: port, L1/L2, fill buffer 공유 | IPC 하락, L2 MPKI 상승, LLC MPKI 그대로 | sibling이 조용한 코어로 옮기기, core scheduling | 사용률이 높아 조용한 sibling이 없음. core scheduling은 쓸 수 있는 thread를 줄여 runqueue 대기로 바뀜 |
| host 쪽 경로: VMM thread, virtio I/O, host page cache | 피해 VM의 "그 밖(I/O)" 시간 | VMM thread pinning | host page cache 축출(base image 읽기)은 노드 메모리 압박에서 생김 |
| CXL 상주 VM의 tax 변화 | 간섭 아래 CXL tax | – | LLC 축출로 miss가 늘면 CXL의 긴 지연이 그만큼 더 드러남. "tax가 작은 VM"이라는 분류가 간섭 아래에서는 바뀔 수 있음 |
| 주파수(turbo, AVX license) | busy 주파수 | – | bud05는 turbo가 꺼져 있어 재현할 수 없음. 한계로 적음 |

이 표에서 hand-off의 역할을 정리하면 다음과 같다.
- 피해 VM이 MPKI가 낮은 VM이라면, 그 VM이 바로 CXL에 상주시킬 수 있는 VM이다.
- 그러면 가해 VM(MPKI가 높고 DRAM에 고정)을 옮기는 대신, **옮기기 싼 피해 VM을 옮기는 비대칭 전략**이 가능하다.
- 다만 위 결과대로 노드 안 수단이 먼저 대부분을 해결하므로, hand-off는 오른쪽 열의 조건에서만 몫이 있다.

## 3. 가설과 판정

| 가설 | 판정 기준 |
|---|---|
| **H-M1** MPKI 낮은 명령도 피해를 본다 | MPKI 낮은 명령(solo LLC MPKI < 1, 또는 A4 tax < 5%)의 CPU 시간 중 cycle이 20% 이상 늘어나는 비율. socket 대역폭 50% 조건에서 10% 미만이면 기각한다. 기각되면 이 방향의 hand-off는 접는다 |
| **H-M2** 노드 안 재분배로 충분하다 | 노드 안 최선(N-best)에서 피해 VM의 rollout·group 지연 증가가 5% 미만이고, 가해 처리량 손실이 10% 미만이면 채택한다. 채택되면 hand-off는 필요 없다 |
| **H-M3** 노드 안에서 안 되는 조건에서 다른 host가 낫다 | H-M2가 기각된 조건에서, 조용한 host의 명령 시간에 hand-off 비용, LLC warm-up, 간섭 아래 CXL tax를 더해도 group 지연이 5% 이상 줄어야 한다. 그 조건이 실제 배치에서 생기는 빈도(사용률 0.7 이상, 조일 수 없는 가해)도 함께 보고한다 |

H-M2를 먼저 성립시키려고 노력한다. 노드 안 기준선을 약하게 잡으면 결과가 hand-off에 유리해지기 때문이다.

## 4. 실험

### S0. 환경 고정 (bud05 NUMA 0, bud04 NUMA 0)

- governor `performance`(bud05, bud04 둘 다). 조건마다 `schedutil` 대조 run 하나
- SMT 켬(재부팅하면 꺼지므로 실행 전에 확인), turbo 상태 기록
- 피해 측정: vCPU thread마다 perf counter(instructions, cycles, LLC miss, L2 miss, `cycle_activity.stalls_l3_miss`, topdown L1)
- RDT: MBM과 CMT(sandbox group 단위, RMID 256개 안)
- 가해 처리량: `be_load` JSON(종류별 작업량)

### S1. 명령 단위 민감도 (약 10시간)

- **대상**: tool 종류(test, build, install, script, 탐색)별로 CPU 시간 가중으로 고른 trace.
  - S1a: RL iter2 microVM 후보 20개(image 준비됨)
  - S1b: 264 trace 중 tool이 무거운 Docker trace 10개(lucene, tokio, rxjava 등. 1 CPU로 cpuset 고정)
- **실행**: `--schedule immediate`로 명령만 재생한다. 피해 sandbox 하나를 CPU 4에 둔다.
- **조건 7개 × 2회**:
  1. solo
  2. sibling cpu
  3. sibling mem
  4. socket mem 50%
  5. socket mem 100%
  6. LLC way 제한(피해 VM 2 way / 4 way)
  7. 5번 + BE RDT 제한
- **출력**:
  - 명령마다 cycle 느려짐과 solo MPKI의 산점도
  - MPKI 낮은 명령의 피해 비율(H-M1)
  - 경로별(sibling, 대역폭, LLC) 민감도의 상관
- 명령당 0.5초 이상만 PMU 구간으로 쓴다. 짧은 명령은 trace 합계로만 본다.

### S2. rollout co-location, 노드 안 기준선을 먼저 (약 12시간)

- **노드**: bud05 NUMA 0, 노드 2개(코어 15 + sibling 15씩).
- **밀도**: LLM ×0.25 기준 사용률 0.5와 0.8 두 수준. 사용률 0.8은 앞의 fleet 재계산에서 차이가 커진 구간이다.
- **가해 mix**:
  - A: sandbox끼리. tool이 무거운 trace를 섞는다.
  - B: sandbox + BE mix 30%/50%(DSec식).
  - C(선택): 학습 host 흉내. 대역폭 burst를 phase에 맞춰 넣는다([GPU 노드 harvest 설계](gpu-node-harvest-design.md)와 연결).
- **노드 안 정책**(전부 같은 노드 안에서 재분배한다):

| ID | 정책 | 구현 |
|---|---|---|
| N0 | 없음 | – |
| N1 | sibling을 고려한 재배치 | 100 ms마다 sandbox group의 IPC·MBM을 보고, MPKI 낮은 sandbox의 vCPU를 대역폭이 큰 thread의 sibling에서 떼어 조용한 코어로 옮긴다(affinity 변경) |
| N2 | core scheduling | sandbox마다 cookie, BE는 cookie 하나 |
| N3 | 정적 RDT | BE·가해 group에 L3 4 way, MBA 30%. MBA `max` 모드 때문에 N1과 같이 쓴다 |
| N4 | 동적 throttle | 피해 쪽 L3 miss stall이 임계값을 넘는 동안에만 가해 MBA를 조인다(DSec 대안 a) |
| N5 | 가해 모으기 | 가해 thread를 일부 코어로 모아 sibling을 비운다 |
| N-best | N1 + N3 또는 N4 | 노드 안 최선 |

- **노드 사이**:
  - X0: N-best 위에서 피해 VM을 다른 노드로 옮긴다. 같은 socket 안의 노드라 LLC와 대역폭은 피하지 못한다. sibling과 runqueue만 피하는 대조군이다.
  - 다른 host 효과는 S3에서 잰다.
- **지표**:
  - 피해 명령 cycle 느려짐 분해(runqueue, CPU 시간, 그 밖)
  - rollout·group 지연
  - 가해 처리량
  - 사용률, CLOS 사용 수, affinity 변경 횟수
- **판정**: H-M2.

### S3. 다른 host의 상한 (bud04, 약 4시간)

- S2에서 H-M2가 기각된 조건만 다룬다. 같은 trace의 명령을 bud04의 조용한 NUMA 0에서 재생한다. 설정은 S0과 같다.
- (bud05 간섭 아래 시간 − bud04 조용한 시간)이 노드 사이 이동으로 되찾을 수 있는 상한이다.
- **빼는 비용**:
  - hand-off 10 ms
  - LLC warm-up: 옮긴 직후 첫 명령. CAT으로 cache를 비운 뒤 재서 흉내 낸다.
  - CXL tax(S4 전에는 A4 값으로 대신한다)
- **대안과 비교**:
  - 가해를 일반 migration으로 옮기는 비용(메모리 복사가 포화된 대역폭을 더 쓴다)
  - 가해를 CXL로 demotion하는 경우(S4)

### S4. CXL 조건 (조건부, dcdctl 할당 필요)

공유 DCD라 실행 전에 할당을 먼저 여쭙는다.
- 피해 VM 메모리를 CXL에 두고 S1의 4~6번 조건을 다시 잰다. 간섭 아래 tax가 solo tax보다 커지는지 본다.
- 가해 메모리를 CXL에 두면 DRAM 쪽 피해가 줄어드는지 본다.
- CXL 상주 VM끼리 장치 대역폭을 놓고 경쟁하는지 본다.

### S5. simulator (1일)

- `fleet.py`에 메모리 간섭 항을 더한다. 명령마다 S1의 민감도 × 노드 대역폭·LLC 압박이다.
- 노드 안 정책(N1~N4의 효과를 S2에서 보정)과 hand-off를 같은 조건에서 비교한다.
- hand-off 회수율은 낙관적인 모델값(66%)이 아니라 실측 흉내(22%)를 기본으로 둔다.

## 5. 순서와 시간

1. S0과 S1의 구현: vCPU thread별 PMU, `performance` governor, 조건 대기열. 약 0.5일
2. S1(약 10시간) → H-M1 판정. 기각되면 여기서 멈춘다
3. N1·N4 구현 → S2(약 12시간) → H-M2 판정. 채택되면 여기서 멈춘다
4. S3(bud04 약 4시간), 필요하면 S4(CXL 할당 문의) → H-M3
5. S5

## 6. 한계

- turbo가 꺼져 있어 주파수 경로(AVX license, 다중 코어 turbo 하락)는 재현하지 못한다.
- NUMA 0 한 socket만 쓰므로 같은 서버 안의 다른 socket으로 옮기는 중간 선택지는 재지 않는다.
- 가해 BE는 합성 부하다. 학습 host의 실제 대역폭 패턴은 harvest 설계의 G1 측정이 필요하다.
- 1 vCPU sandbox 기준이다. 2 vCPU이면 sibling 경로가 VM 자기 자신과의 공유가 된다.

## 7. CLOS 부족 실험: sandbox 수백 개를 CLOS 15개로 나눌 때 (2026-11-04)

질문:
- CLOS는 15개이고 sandbox는 노드당 수십~수백 개다. sandbox마다 따로 격리할 수 없다.
- 그러면 CAT/MBA를 어떻게 나눠 써야 노드 안에서 피해 VM을 지키나?
- 이 방법이 안 통하는 조건이 hand-off의 몫이 되나?

### 7.1 설정

- bud05 NUMA 0만 쓴다. SMT 켬, turbo 꺼짐, run 동안 governor `performance`(끝나면 `schedutil`로 되돌림).
- **sandbox 집단**: [`clos_emu`](../experiments/contention/clos_emu.c)의 thread 120개다. 하나가 sandbox 하나이고 CPU 2-3, 5-31, 64-95 위에서 자유롭게 움직인다.
  - 각 sandbox는 LLM wait(지수 분포, 평균 4 s)과 tool call(lognormal, 중앙값 0.3 s, σ 1.2, 최대 20 s)을 번갈아 실행한다.
  - tool call 종류는 세 가지다.
    - light 70%: L1/L2 안의 정수 hash(compile 흉내)
    - mid 20%: 24 MiB buffer 무작위 읽기(LLC에 민감)
    - heavy 10%: 192 MiB stream triad(대역폭)
  - 평균 동시 heavy는 약 1.6개, 동시 mid는 약 3.3개다.
- **시나리오 두 개**:
  - within: 모든 sandbox가 매 tool call마다 10% 확률로 heavy를 뽑는다. 가해 여부가 tool call의 성질이다.
  - between: sandbox 20%만 heavy를 뽑고(50%), 나머지는 heavy를 뽑지 않는다. 가해 여부가 sandbox의 성질이다.
- **피해 VM**: 1절의 gcc(LLC MPKI 0.08)와 py(1.93)를 CPU 4에 고정한다. sibling 68은 집단이 쓸 수 있다. 집단을 40 s warm-up한 뒤 45 s 동안 반복 실행하고 cycle/instruction을 solo와 비교한다.
- 조건마다 seed 2개, 피해 측정 36~50회. 스크립트는 [`clos_scarcity.sh`](../experiments/contention/clos_scarcity.sh), 요약은 [`clos_report.py`](../experiments/contention/clos_report.py)다.

| 정책 | CLOS 수 | 배정 |
|---|---|---|
| none | 0 | RDT 없음 |
| static k (2, 4, 8) | k | sandbox i를 group i mod k에 둔다. 15 way를 k개로 나누고 MBA는 없다. 피해 VM은 group 0이다. 분류 없이 "나누기만" 하는 경우 |
| class | 2 | heavy-prone sandbox(20%)를 throttle group(L3 2 way, MBA 20%)에, 나머지와 피해 VM을 보호 group(13 way, MBA 100%)에 둔다. 생성 시 분류(Pond식) |
| dyn L (0, 100, 1000 ms) | 2 | 모두 보호 group에 둔다. heavy tool call이 시작되고 L ms 뒤에 그 sandbox를 throttle group으로 옮기고, call이 끝나면 되돌린다. tool call 단위 재분배 |

### 7.2 결과

피해 VM의 solo 대비 cycle/instruction(중앙값, py는 p90도)과 집단의 busy 1초당 처리율(none 대비)이다.

| 시나리오 | 정책 | gcc | py | py p90 | py LLC MPKI | mid 처리율 | heavy 처리율 | group 이동 |
|---|---|---|---|---|---|---|---|---|
| within | none | 1.019 | 1.194 | 1.447 | 2.70 | 1.00 | 1.00 | 0 |
| within | static2 | 1.023 | 1.202 | 1.458 | 3.11 | 1.11 | 0.98 | 0 |
| within | static4 | 1.025 | 1.303 | 1.500 | 3.83 | 1.01 | 0.96 | 0 |
| within | static8 | 1.047 | 1.401 | 1.816 | 4.94 | 0.99 | 0.97 | 0 |
| within | class | 1.021 | 1.178 | 1.362 | 2.79 | 1.02 | 0.83 | 0 |
| within | dyn0 | 1.004 | 1.088 | 1.263 | 2.57 | 1.33 | 0.17 | 232 |
| within | dyn100 | 1.010 | 1.115 | 1.298 | 2.58 | 1.28 | 0.30 | 198 |
| within | dyn1000 | 1.016 | 1.141 | 1.370 | 2.71 | 1.05 | 0.75 | 42 |
| between | none | 1.024 | 1.183 | 1.529 | 2.70 | 1.00 | 1.00 | 0 |
| between | static2 | 1.020 | 1.188 | 1.312 | 3.03 | 1.05 | 0.98 | 0 |
| between | static4 | 1.032 | 1.303 | 1.627 | 3.82 | 0.99 | 0.96 | 0 |
| between | static8 | 1.046 | 1.408 | 1.823 | 4.96 | 0.95 | 0.98 | 0 |
| between | class | 1.006 | 1.099 | 1.293 | 2.59 | 1.28 | 0.17 | 0 |
| between | dyn0 | 1.006 | 1.088 | 1.280 | 2.63 | 1.26 | 0.17 | 236 |
| between | dyn100 | 1.009 | 1.109 | 1.290 | 2.58 | 1.27 | 0.30 | 184 |
| between | dyn1000 | 1.017 | 1.138 | 1.362 | 2.71 | 1.04 | 0.73 | 36 |

light 처리율은 모든 정책에서 0.998~1.003이다. gcc의 p90은 1.05~1.35 사이에서 정책과 관계없이 흔들려 표에서 뺐다(heavy 두 개가 겹치는 순간에 걸리는지가 갈랐다).

**분류 없이 CLOS로 나누기만 하면 오히려 나빠진다.**
- static k에서 피해 VM의 group에는 sandbox가 120/k개(15~60개) 들어간다. 그 안에 heavy와 mid가 늘 섞여 있다. 격리는 생기지 않고 LLC만 15/k way로 줄어든다.
- py LLC MPKI는 2.70(none)에서 3.11, 3.83, 4.94로 오르고, py 느려짐은 ×1.19에서 ×1.20, ×1.30, ×1.40으로 커진다.
- CLOS가 부족하다는 제약의 실제 의미는 이것이다. "sandbox마다 나눌 수 없다"가 문제가 아니다. **나누는 기준이 없으면 나눌수록 손해**다.

**CLOS 2개로 충분하다. 문제는 개수가 아니라 분류의 단위다.**
- 가해가 sandbox의 성질이면(between), 생성 시 분류 class가 tool call 단위 dyn0과 거의 같다(py ×1.099 vs ×1.088). py 초과분을 18.3%에서 9.9%로 46% 줄인다.
- 가해가 tool call의 성질이면(within), class는 heavy call의 20%만 잡아 거의 효과가 없다(py ×1.178, 초과분 −8%). dyn0은 여전히 ×1.088(초과분 −55%)이다.
- 이것은 HANDOFF Q8(생성 시 한 번 분류하면 되지 않나)에 대한 노드 안 버전의 답이다. within 분산이 크면 정적 분류가 실패한다. **같은 tool call 단위 분류를 노드 안 CLOS 재배정에 쓰면 hand-off 없이도 이 실패를 피한다.**

**탐지 지연 비용**:
- 100 ms 지연은 거의 공짜다. py 초과분을 dyn0 −55% 대신 −41%(within) 줄인다.
- 1 s 지연이면 heavy call 대부분(중앙값 0.3 s)이 throttle 전에 끝난다(이동 40회 / heavy call 약 240개). 초과분 감소는 −27%로 떨어진다.
- 1 s 안에 끝나는 heavy call은 노드 안에서도, hand-off로도 잡을 수 없다. hand-off는 탐지 지연에 이동 비용까지 더해지므로 더 불리하다.

**MPKI 낮은 피해(gcc)는 노드 안에서 거의 다 지켜진다.** dyn0·class(between)에서 ×1.004~1.006이다. 1절의 결론과 같다.

**남는 py 초과분(약 9%)은 throttle 대상이 아닌 이웃에서 온다.**
- mid sandbox(LLC 민감, 24 MiB)는 피해 VM과 같은 보호 group에 남는다. dyn에서 mid 처리율이 1.26~1.33으로 오른 것을 보면, mid도 heavy의 피해자였다.
- sibling 68 공유가 남아 있다. MBA `max` 모드에서는 throttle된 heavy가 sibling에 오면 피해 VM도 같이 조여진다. 이번 run은 이 효과를 따로 떼어 재지 않았다.

**대가는 가해의 처리율이다.** L3 2 way + MBA 20%의 throttle에서 heavy call의 busy 1초당 처리율이 0.17배로 떨어진다. 고정된 일을 하는 tool call이라면 약 6배 길어진다는 뜻이다. H-M2 기준(가해 처리량 손실 10% 미만)을 크게 넘는다. throttle 강도를 바꾼 trade-off는 7.3에서 본다.

### 7.3 throttle 강도 sweep

within 시나리오, dyn0(지연 0)이고 seed 2개다. throttle group의 CAT/MBA만 바꿨다. none은 이 sweep에서 다시 잰 값이다(7.2의 within none보다 py가 3%p 낮다. run 사이 차이가 이 정도다).

| throttle group | py | py p90 | gcc | mid 처리율 | heavy 처리율 |
|---|---|---|---|---|---|
| none(RDT 없음) | 1.160 | 1.339 | 1.023 | 1.00 | 1.00 |
| L3 2 way, MBA 100%(CAT만) | 1.149 | 1.304 | 1.012 | 1.28 | 0.99 |
| L3 2 way, MBA 50% | 1.101 | 1.250 | 1.008 | 1.29 | 0.40 |
| L3 2 way, MBA 20%(7.2의 dyn0) | 1.083 | 1.375 | 1.006 | 1.38 | 0.17 |
| L3 15 way, MBA 50%(MBA만) | 1.088 | 1.159 | 1.011 | 1.21 | 0.42 |
| L3 15 way, MBA 20%(MBA만) | 1.102 | 1.270 | 1.009 | 1.31 | 0.18 |

- **CAT은 mid를 지키고, MBA는 피해 VM을 지킨다.**
  - CAT만 걸어도 heavy 처리율은 그대로(0.99)이고, mid 처리율은 1.28배로 오른다. heavy의 stream이 LLC를 밀어내던 몫이 사라진 것이다.
  - 그런데 py는 1.160에서 1.149로 거의 그대로다. py의 피해는 LLC 축출보다 loaded latency(대역폭 경쟁) 쪽이다.
- **MBA 50%와 20%는 피해 VM 보호가 run 사이 차이 안에서 같다**(py 1.083~1.102). heavy 처리율은 50%에서 0.40~0.42로, 20%의 0.17~0.18보다 2.4배 높다. CAT을 더해도 보호가 더 좋아지지 않는다.
- **그래도 가해 비용은 크다.** 피해 py 초과분을 16%에서 약 9%로 줄이려면, heavy call이 busy 1초당 일을 0.4배만 한다. 고정된 일의 heavy call이라면 2.5배 길어진다. MBA 60~90%는 재지 않았다. MBA 단위가 10%라, 보호가 남으면서 가해 손실이 10% 미만인 지점이 있는지는 다음 sweep에서 확인해야 한다.

### 7.4 7절의 결론과 hand-off에 대한 함의

- **"CLOS가 15개뿐이라 수백 개 sandbox를 나눌 수 없다"는 노드 안 재분배를 막는 제약이 아니다.**
  - 필요한 것은 CLOS 2개(보호, throttle)와 tool call 단위 재배정이다. 100 ms 지연까지는 효과가 거의 그대로다.
  - 실패하는 것은 분류 없이 group을 나누는 경우(static k)와 sandbox 단위 정적 분류가 within 분산을 놓치는 경우(class in within)다.
- **MPKI 낮은 피해 VM(gcc)은 이 집단에서 원래도 피해가 작다**(중앙값 ×1.02). 노드 안 재배정으로 ×1.01 이하가 된다. 1절에서 본 ×1.31~1.42는 48 thread가 socket 대역폭을 포화시킨 경우(DSec식 BE mix)였다. sandbox끼리 이 밀도에서는 그렇게 되지 않는다.
- **노드 안 재분배의 남는 문제는 가해의 처리량이다.** H-M2의 두 번째 조건(가해 처리량 손실 10% 미만)은 지금 설정으로는 성립하지 않는다.
  - 이 지점이 hand-off가 몫을 주장할 수 있는 유일한 자리다. 가해를 조이는 대신 피해 VM을 다른 host로 옮기면 가해는 제 속도로 돈다.
  - 다만 이 논리에는 세 조건이 모두 필요하다.
    - 피해 VM이 옮기기 싼 VM이어야 한다(MPKI 낮음, CXL 상주). 그런데 그런 VM(gcc)은 애초에 피해가 작다.
    - 피해가 큰 py류는 MPKI가 높아 CXL tax도 크다.
    - 탐지 지연 1 s에서 이미 효과가 절반 아래로 떨어진다. heavy call의 길이 분포(중앙값 0.3 s)를 보면, hand-off의 탐지와 이동 지연을 더한 뒤에는 잡을 수 있는 call이 더 적다.
- 따라서 지금까지의 결과로는 **메모리 간섭은 hand-off의 motivation으로 약하다.** 노드 안 2-CLOS 재배정이 기준선이다. hand-off가 이 기준선을 넘으려면 S1에서 다음 둘을 보여야 한다.
  - 실제 trace에서 "MPKI가 낮은데 피해가 큰" 명령의 비율이 크다.
  - 가해를 조일 수 없는 조건(학습 job, 다른 LS)이 실제로 생긴다.

### 7.5 한계

- 집단은 합성 부하다. tool call 종류의 비율과 길이는 가정이며, 실제 trace의 heavy 비율은 S1에서 재야 한다. RL iter2 rollout은 socket 대역폭 p99가 1.2 GB/s라, 이번 집단(평균 약 26 GB/s)보다 훨씬 조용하다.
- emulator는 heavy call을 시작한 순간에 정확히 안다(oracle 탐지 + 지연 L). 실제로는 MBM·L3 stall로 탐지해야 하며, 오탐이 있다.
- 피해 VM은 bare-metal 프로세스이고 microVM이 아니다. vCPU thread 하나를 group으로 옮기는 것은 같지만, VMM thread와 I/O 경로는 다루지 않았다.
- group 이동은 tid를 `tasks`에 쓰는 것이다. 비용은 재지 않았고, 이번 빈도(초당 약 2.6회)에서는 무시할 수 있다고 본다.
