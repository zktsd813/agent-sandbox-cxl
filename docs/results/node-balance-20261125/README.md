# 노드 2개: 50:90으로 쏠린 배치와 70:70 배치 (2026-11-25)

질문(사용자, 11-25, 원문): "2개의 node가 있을 때 50 : 90 의 구조가 좋은지 70:70의 구조가 좋은 지 장단점이 뭔지? 둘 다 100은 안넘을꺼 아니야 이게 좀 중요한거 같어"

이 문서는 대기열 계산, simulator, 기존 실측, 문헌으로 답한다. 새 실측은 하지 않았다.
- 실측 근거는 [11-05 pool 이동 실측](../pool-mover-20261105/README.md)의 사용률별 slowdown이다. 이 곡선으로 두 노드를 50%와 90%에 둔 경우를 계산했다(2.1절).
- 직접 50:90과 70:70을 돌려 재는 실측은 하지 않았다(8절).
- 성능 밖의 요소(에너지, 자원 낭비, 장애, 열과 하드웨어, 옮기는 비용, 운영)는 논문과 산업 자료로 정리했다(4절, 7절). 원문을 열어 문장과 수치를 확인한 것만 인용했다.

용어
- **부하**: 노드에 놓인 sandbox가 혼자 돌 때 쓸 CPU를 그 노드 코어 수로 나눈 값이다. 50:90과 70:70은 sandbox 총수가 같다. 노드 사이에 나누는 방식만 다르다.
- **CPU 가중 slowdown**: 명령 시간을 같은 명령이 혼자 돌 때의 시간으로 나눈다. 이 비율을 명령의 CPU 시간으로 가중 평균한 값이다. 1.10이면 CPU를 쓰는 일이 평균 10% 늦다.
- **무거운 명령**: CPU를 1초 이상 쓰는 test·build 명령이다. SWE trace CPU의 98%가 여기에 있다 [계산].
- **expander**: 노드마다 따로 붙은 CXL 메모리다. **pool**: 여러 노드가 함께 쓰는 CXL 메모리다.
- **hand-off**: VM 메모리를 pool에 둔 채, 실행하는 노드만 바꾼다. 10 ms 멈춘다고 둔다(실측 VM 멈춤 3.3~4.8 ms [실측]보다 길게 잡았다).
- **넘침**: 노드 메모리(DRAM + 그 노드가 쓸 수 있는 CXL)보다 많이 쓰려는 상태다. 실제로는 OOM, swap, 또는 새 sandbox 거절로 나타난다.
- **stranding(남는 자원)**: 한 자원이 남는데 다른 자원이 모자라 못 쓰는 몫이다. 예를 들어 코어가 다 차서 남은 메모리를 못 쓰는 경우다.
- **전력 상한(capping)**: 랙이나 chassis에 전기를 실제 최대보다 적게 배정해 두고(oversubscription), 넘을 때 CPU clock을 낮춰 전력을 맞추는 일이다.
- **drain**: 정비나 kernel 갱신을 위해 노드의 VM을 모두 다른 노드로 옮겨 비우는 일이다.
- **TCO**: 서버를 사고 운영하는 총비용(장비, 전기, 냉각, network 등)이다.

## 0. 답

**옮길 수 없으면 70:70이 낫다. 싸게 옮길 수 있으면 배치는 거의 상관없다.** "둘 다 100을 안 넘는다"는 평균 이야기다. 실제 비용은 순간값과 꼬리에서 생긴다. 90% 노드는 순간적으로 자주 100을 넘는다.

1. **CPU: 평균이 100 아래여도 90% 노드는 자주 꽉 찬다.**
   - 무거운 명령은 CPU를 몰아서 쓴다. 48코어 노드에 평균 90%를 두면, 시간의 49% 동안 CPU가 꽉 찬다. 70% 노드는 11%다 [sim].
   - 대기는 사용률에 대해 볼록하게 늘어난다. 그래서 90% 노드가 잃는 몫이 50% 노드가 버는 몫보다 훨씬 크다.
     - 11-05 실측 곡선으로 계산하면 50%에서 1.54, 70%에서 2.03, 90%에서 3.50이다 [계산, 실측 곡선].
     - 70→90에서 +1.47 늘고, 70→50에서는 −0.49만 준다.
     - 일의 9/14가 90% 노드에 있으므로, CPU 가중 평균은 2.80 대 2.03이다 [계산].
   - simulator 결과
     - 48코어: 1.112 대 1.020. 무거운 명령 p99는 1.72 대 1.19다 [sim].
     - 16코어: 1.41 대 1.28이다 [sim].
     - 이 simulator는 실측보다 덜 볼록하게 나온다(1.2절).
2. **메모리: 90% 노드는 평균이 100 아래여도 꼬리가 100을 넘는다.**
   - VM은 한 번 쓴 최고점을 계속 잡는다. sandbox는 오고 가며 자란다. 그래서 노드 메모리가 흔들린다. 48코어 노드에서 p99는 평균보다 18~30%p 높다 [sim].
   - 평균 87~94%인 노드는 p99가 108~120%다. 그래서 노드별 CXL만 있으면 시간의 9~29% 동안 넘친다 [sim].
   - 70% 노드는 p99가 86~87%라 넘치지 않는다 [sim].
   - 예측할 수 없는 VM만 CXL에 두는 경우, 나머지 VM은 DRAM에만 있다. 이때 90% 노드의 무거운 명령 CXL tax는 +3.1%, 70% 노드는 +0.8%다 [sim].
3. **SLO 안에서 받을 수 있는 sandbox가 19% 줄어든다.**
   - SLO는 CPU 가중 1.10 이하, 무거운 명령 p99 2.0 이하, 메모리 넘침 1% 이하다.
   - 노드별 CXL만 있고 옮기기가 없을 때, 고르게 나누면 두 노드 합계 부하 141%까지 받는다. 5:9로 쏠리면 114%까지 받는다 [sim, 6 seed].
   - 쏠린 쪽 노드가 73%에서 메모리 넘침 1%에 닿는다. 그때 다른 노드는 41%로 놀고 있다.
4. **옮기면 50:90과 70:70이 같아진다.**
   - pool + hand-off에서 CPU 가중 slowdown은 48코어 기준 1.008 대 1.008이다. 받을 수 있는 부하는 156% 대 155%다 [sim].
   - hand-off가 몰린 노드의 VM을 넘겨서, 사용률이 67:72로 모인다.
   - **70:70도 옮기면 더 좋아진다**(1.020 → 1.008, p99 1.19 → 1.06) [sim]. 평균이 같아도 순간마다 한쪽이 몰리기 때문이다. 70:70에서 한 노드만 꽉 찬 시간이 19%다 [sim].
5. **50:90의 장점은 이 workload에서 거의 나타나지 않는다(4절).**
   - 큰 VM이 들어갈 빈자리: 가장 큰 sandbox도 18 GiB다 [계산, 실측 trace]. 노드 메모리(171 GiB)의 11%다. 70:70의 빈자리 30%에 들어간다.
   - 옮길 목적지: 70:70에서도 순간 쏠림이 목적지를 만든다. 옮기는 횟수는 50:90과 같다(초당 0.15~0.16회).
   - 전력: 두 노드가 모두 켜 있으므로 이득이 거의 없다.
6. **상위 질문(노드별 expander vs 공유 pool + hand-off)에 주는 뜻(6절).**
   - 쏠림의 비용은 노드를 높게 채울수록 커진다. CXL로 메모리를 늘려 sandbox를 더 받는 일이 곧 노드를 높게 채우는 일이다. 그래서 expander만 붙이면, 늘어난 용량의 일부를 쏠림이 먹는다.
   - 메모리 쏠림은 pool만 있어도 풀린다. 옮기지 않아도 50:90의 넘침이 29%에서 0%가 된다. CPU 쏠림은 옮겨야 풀린다. pool만 있을 때 CPU 가중은 1.16이고, hand-off를 더하면 1.01이다.
   - 평균 70~78% 수준에서는 expander에 network 이동을 더해도 거의 같다(복사 152%, 쉬는 VM 재배치 154%, pool + hand-off 156%). 단 network 비용을 0에 가깝게 본 낙관적인 값이다. pool의 고유 이득은 두 경우에 생긴다.
     - 모든 노드가 높아 목적지에 VM 전체 자리가 없을 때다. 85:85에서 넘침은 100G 복사 4~8%, pool + hand-off 2.1%다.
     - 옮기는 비용이 실제로 클 때다.
7. **성능 밖의 요소도 대부분 70:70 쪽이다(4절 표, 7절 문헌).**
   - **전력**: 2024년 공개 SPECpower 결과 5대(2소켓 Xeon 4·5세대)로 계산하면, 50:90이 70:70보다 서버 쌍 전력을 4~12% 더 쓴다 [계산, 문헌]. 부하가 70%를 넘으면 전력 곡선이 위로 휘기 때문이다.
   - **노드 끄기**: 몰아서 전력을 아끼려면 노드 하나를 꺼야 한다. 합계 140%에서는 어느 노드도 끌 수 없다. 합계 100% 이하에서 한 노드를 끄면 5~15% 아낀다 [계산, 문헌].
   - **전력 상한**: Azure는 blade마다 같은 몫의 전력 상한을 두고, 넘으면 socket 전체를 늦춘다 [문헌]. 상한에 먼저 닿는 것은 90% 노드다.
   - **장애**: 90% 노드가 죽으면 sandbox의 64%를 잃는다. 70:70은 50%다. 기대 손실은 같지만 최악이 크다 [계산].
   - **장애 대비 여유**: 운영자는 여유를 단위마다 둔다. AWS는 AZ마다 부하 시험 수준의 66%로 돌린다 [문헌]. 90% 노드는 이 선을 넘는다.
   - **50:90 쪽 근거**는 큰 VM 자리와 노드 끄기뿐이다. 둘 다 노드 하나가 거의 비어야 효과가 난다(Google LAVA, Azure Protean, Borg) [문헌].
   - **열, 하드웨어 수명, 고장률**은 어느 쪽도 뚜렷하지 않다. 문헌끼리도 엇갈린다 [문헌].
   - **agent sandbox 운영 사례**도 퍼뜨린다. DSec(DeepSeek)는 노드 k개 중 덜 바쁜 곳에 두고, 사내 사용률이 80%를 넘으면 cloud로 넘긴다. Sandman(Amazon)은 퍼뜨려서 생성 p99를 57초에서 8초로 줄였다 [문헌].

## 1. 방법

### 1.1 대기열 계산

노드는 c코어다. 명령 하나는 w코어를 쓴다. 명령이 n개면 각 명령이 min(1, k/n)의 속도를 받는다(k = c/w). 이것은 Linux CFS처럼 코어를 나눠 주는 모형(limited processor sharing)이다. 이 대기열에서는 명령 수의 분포가 명령 크기 분포와 상관없이 M/M/k와 같다. 그래서 이 모형 안에서는 평균 slowdown이 1 + ErlangC(k, kρ) / (k(1−ρ))로 정확히 나온다. 명령 폭이 모두 같고, sandbox 수가 무한하다고 보는 단순화다. 꼬리는 순간 늘어짐 max(1, N/k)의 p99로 본다.

trace의 무거운 명령 폭은 vCPU 4개일 때 CPU 가중 평균 3.0코어, 8개일 때 4.5코어다 [계산]. CPU 제한이 없는 11-05 실측에서는 넓은 sandbox가 8코어 이상을 쓴다.

### 1.2 simulator

[`fairsim.py`](../../../experiments/capsim/fairsim.py)를 복사해 [`nodebal.py`](../../../experiments/capsim/nodebal.py)를 만들었다. CPU, 메모리, tax, 이동 모형은 같다([expander vs pool 2절](../expander-vs-pool-20261125/README.md)). 바꾼 것은 세 가지다.

- **배치를 고정한다.** slot마다 정해진 노드가 있다. 새 sandbox는 받기 검사 없이 항상 그 노드에서 시작한다. 그래서 넘칠 수 있다. 옮긴 VM은 sandbox가 끝날 때까지 옮긴 곳에 있다. 다음 sandbox는 다시 원래 노드에서 시작한다.
- 노드별 통계(CPU, 꽉 찬 시간, 메모리 점유 분포, 넘침, tax)와 명령별 노드를 기록한다.
- 부하는 slot 수로 정한다. slot 하나의 CPU는 trace 전체에 대한 renewal-reward 평균이다. vCPU 4, 대기 ×2에서 0.42코어다 [계산].

| 항목 | 값 |
|---|---|
| workload | 다언어 SWE 264 trace의 10-14 Docker 재생(명령별 10 ms CPU, 시작 때와 최고점 메모리) [실측 입력] |
| 노드 | 2개. CPU만 보는 경우는 16/48/96코어다. 메모리를 함께 보는 경우는 48코어(CPU와 메모리 둘 다 같은 부하)와 96코어(같은 sandbox, CPU는 절반)다 |
| VM | vCPU 4(16코어는 8), LLM 대기 ×2(16코어는 ×1), guest 고정 0.1 GiB, 최고점 유지 |
| 메모리 | CPU만 보는 경우는 메모리 무한이다. 메모리를 보는 경우는 노드당 DRAM 85 GiB + CXL 85 GiB(코어당 1.8 + 1.8)다. 부하 70%일 때 점유가 약 70%가 되도록 맞췄다 |
| 구성 | 옮기기 없음 / pool + hand-off(10 ms) / expander + 100G 복사(멈추고 메모리 전체 복사) / expander + 쉬는 VM 재배치(1초마다 85% 넘는 노드에서 LLM 대기 중인 VM을 복사, VM에 비용 없음) / pool만 |
| 시나리오 | A: 모든 VM이 CXL을 쓰고 옮길 수 있다. B: 예측할 수 없는 VM(30%)만 그렇다. 나머지는 DRAM에만 있고 옮기지 않는다 |
| 실행 | 600초 데우기 + 2,400초. seed는 CPU만 보는 경우 6개, 메모리를 보는 경우 3개다. SLO 안 최대 부하는 6 seed 평균으로 이분 탐색했다(간격 0.5%p) |

**simulator를 실측과 맞춰 본 범위**: 15코어 노드 2개, 사용률 40%에서 확인했다. 노드를 나눠서 생기는 손실(고정 2노드와 공유 30코어의 차이)이 실측 0.10, simulator 0.11이다([expander vs pool 3절](../expander-vs-pool-20261125/README.md)). 다만 절대값은 실측이 약 0.2 높다(clock 저하 등). 사용률이 높은 쪽(65~95%)은 맞춰 보지 않았다. 실측 곡선(1.35/1.84/2.52/4.26)이 simulator보다 훨씬 가파르다. 그래서 simulator는 50:90의 손해를 **작게** 잡는 쪽이다.

## 2. CPU

### 2.1 계산: 사용률별 slowdown

| 노드 | 명령 폭 w (k = c/w) | 50% | 70% | 90% | 50:90 평균 | 70:70 | 90% 노드 순간 늘어짐 p99 |
|---|---|---|---|---|---|---|---|
| 48코어 | 3 (16) | 1.001 | 1.027 | 1.370 | **1.238** | **1.027** | 3.4 |
| 48코어 | 8 (6) | 1.033 | 1.187 | 2.234 | **1.805** | **1.187** | 7.7 |
| 96코어 | 3 (32) | 1.000 | 1.004 | 1.143 | **1.092** | **1.004** | 2.1 |
| 15코어 | 3 (5) | 1.052 | 1.252 | 2.525 | **2.000** | **1.252** | 9.2 |
| 15코어 | 8 (2) | 1.333 | 1.961 | 5.263 | **3.860** | **1.961** | 22 |
| 11-05 실측 곡선(15코어, 제한 없음) | – | 1.54 | 2.03 | 3.50 | **2.80** | **2.03** | – |

모두 [계산]이다. 마지막 줄은 [실측] 사용률 41/65/83/95%의 값(1.35/1.84/2.52/4.26)을 선형 보간했다. 50:90 평균은 CPU 가중이다((50·s(50) + 90·s(90)) / 140).

- 모든 줄에서 50:90이 70:70보다 나쁘다. 차이의 크기는 k = 코어 수 ÷ 명령 폭이 정한다. 노드가 크고 명령이 좁으면 차이가 작다(96코어, w=3에서 +9%). 노드가 작거나 명령이 넓으면 크다(15코어, w=8에서 2배).
- 90% 노드는 평균 대기만 늘지 않는다. 꼬리가 훨씬 크게 는다. 48코어, w=3에서 순간 늘어짐 p99가 70%에서 1.44, 90%에서 3.38이다.

### 2.2 simulator: 고정 배치

CPU만 본다(메모리 무한). 무거운 명령 p99는 노드 합계이고, 괄호는 쏠린 노드의 값이다.

| 노드 | 배치 | 옮기기 없음 | pool + hand-off | 100G 복사 | 옮기기 없음 p99 | hand-off p99 | 꽉 찬 시간 (찬 쪽/쏠린 쪽) | 다른 노드에 빈 코어가 있는데 기다린 CPU (수요 대비) |
|---|---|---|---|---|---|---|---|---|
| 48코어 | 50:90 | **1.112** | 1.008 | 1.009 | 1.72 (1.80) | 1.06 | 0% / 49% | 8.6% |
| 48코어 | 60:80 | 1.051 | 1.008 | 1.009 | 1.48 (1.55) | 1.06 | 2% / 29% | 3.8% |
| 48코어 | 70:70 | **1.020** | 1.008 | 1.009 | 1.19 | 1.06 | 11% / 11% | 1.3% |
| 48코어 | 30:70 | 1.018 | 1.004 | 1.004 | 1.22 (1.25) | 1.01 | 0% / 11% | 1.7% |
| 48코어 | 50:50 | 1.004 | 1.003 | 1.003 | 1.02 | 1.01 | 1% / 1% | 0.1% |
| 48코어 | 75:95 | 1.169 | 1.044 | 1.046 | 1.89 (1.97) | 1.29 | 13% / 64% | 6.7% |
| 48코어 | 85:85 | 1.097 | 1.047 | 1.048 | 1.60 | 1.31 | 34% / 37% | 3.4% |
| 16코어 | 50:90 | **1.410** | 1.156 | 1.161 | 3.08 (3.22) | 1.79 | 18% / 65% | 12.2% |
| 16코어 | 70:70 | **1.278** | 1.161 | 1.163 | 2.38 | 1.81 | 45% / 37% | 8.4% |
| 96코어 | 50:90 | **1.070** | 1.004 | 1.004 | 1.49 (1.55) | 1.02 | 0% / 51% | 6.5% |
| 96코어 | 70:70 | **1.007** | 1.004 | 1.004 | 1.06 | 1.01 | 4% / 3% | 0.4% |

모두 [sim]이다. 48코어 50:90 옮기기 없음의 seed 범위는 1.045~1.212, 70:70은 1.012~1.036이다. 16코어에서 60:80(1.259)은 70:70과 seed 차이 안이다.

1. **옮기지 않으면 50:90이 나쁘다.** 48코어 기준으로 slowdown이 +9%(1.112 대 1.020)이고, 무거운 명령 p99가 1.72 대 1.19다. 손해는 거의 다 90% 노드에서 난다(그 노드 1.173, 50% 노드 1.004).
2. **합계가 같아도 높을수록 쏠림의 값이 크다.** 48코어에서 합계 100(30:70 대 50:50)은 +1.4%, 140은 +9%, 170(75:95 대 85:85)은 +7%다. 170에서는 고르게 나눠도 이미 둘 다 바쁘다.
3. **옮기면 배치가 상관없어진다.** hand-off와 100G 복사 모두 50:90을 70:70 + 이동과 같은 값으로 만든다. 메모리가 무한이라 목적지 자리를 따지지 않는 경우다. 이때 복사는 hand-off와 거의 같다(무거운 명령 p99 1.10~1.11 대 1.06).
4. **고르게 나눠도 옮길 일이 남는다.** 70:70에서 한 노드만 꽉 찬 시간이 19%(48코어), 49%(16코어)다. 옮기면 16코어 70:70이 1.278에서 1.161로 준다. 배치로 고르게 맞추는 것보다 옮기는 것이 더 큰 차이를 낸다.

## 3. 메모리

48코어 노드, DRAM 85 GiB + CXL 85 GiB다. "같이 봄"은 CPU와 메모리 부하가 같다. "메모리만"은 같은 sandbox를 96코어에 둬서 CPU가 절반이다. 시나리오 A(모든 VM이 CXL)이다. 넘침은 그 노드가 넘친 시간 비율이다.

| 경우 | 배치 | 점유 평균 (찬 쪽/쏠린 쪽) | 쏠린 쪽 p99 | expander 넘침 (찬 쪽/쏠린 쪽) | pool만 넘침 | pool + hand-off 넘침 | expander + 재배치 넘침 | expander + 100G 복사 넘침 |
|---|---|---|---|---|---|---|---|---|
| 같이 봄 | 50:90 | 49% / 94% | 120% | 0% / **29%** | 0% | 0% | 0% | 0.5% / 0.1% |
| 같이 봄 | 70:70 | 72% / 67% | 86% | 0.5% / 0% | 0% | 0% | 0% | 0% / 0.2% |
| 같이 봄 | 75:95 | 73% / 99% | 129% | 0.2% / **47%** | 6.2% | 1.6% | 3.1% | 5.5% / 4.3% |
| 같이 봄 | 85:85 | 84% / 87% | 112% | 8.8% / 20% | 2.8% | 2.1% | 2.6% | 8.2% / 4.4% |
| 메모리만 | 50:90 | 51% / 87% | 108% | 0% / **9.0%** | 0% | 0% | 0% | 같음(옮길 일 없음) |
| 메모리만 | 70:70 | 69% / 69% | 87% | 1.4% / 0% | 0% | 0% | 0% | 같음 |
| 메모리만 | 75:95 | 78% / 89% | 115% | 4.1% / 17% | 1.1% | 1.1% | 1.1% | 같음 |
| 메모리만 | 85:85 | 91% / 77% | 100% | 23% / 1.2% | 1.3% | 1.3% | 1.4% | 같음 |

모두 [sim], 3 seed 평균이다. "메모리만"에서는 CPU가 꽉 차지 않아 무거운 명령 시작 때 옮길 일이 없다. 그래서 hand-off와 복사가 옮기기 없음과 같다.

1. **메모리 넘침은 평균 점유에 대해 볼록하다.** 평균 70% 노드는 p99가 86~87%라 넘치지 않는다. 87%이면 p99 108%로 9% 넘친다. 94%이면 120%로 29%, 99%이면 129%로 47% 넘친다.
2. **CPU 쏠림이 메모리 쏠림을 키운다.** 같은 sandbox 수인데, 쏠린 노드의 점유가 96코어(CPU 여유)에서 87%, 48코어(CPU도 쏠림)에서 94%다. 느려진 명령이 메모리를 더 오래 잡고, sandbox가 더 오래 산다.
3. **노드별 CXL은 쏠린 노드의 넘침을 막지 못한다. pool은 옮기지 않아도 막는다.**
   - 쏠린 노드가 못 쓴 CXL을 다른 노드가 쓰지 못하는 것이 문제다. 50:90에서 넘침 29%가 pool이면 0%다.
   - 고르게 나눠도 노드마다 흔들리므로 pool이 낫다. 85:85에서 expander는 9~20%, pool은 2.8%다. [11-19 배치 불균형](../placement-imbalance-20261119/README.md)과 같은 결론이다.
4. **expander에서는 쉬는 VM을 network로 재배치하면 메모리 쏠림이 풀린다.** 50:90에서 넘침이 0%가 된다. 초당 0.09~0.10 GiB를 복사한다. 단 VM과 NIC에 비용이 없다고 본 값이다.
5. **CXL tax**
   - 시나리오 A에서는 쏠린 노드에서도 tax가 바닥값(+0.5%)이다. 이 모형은 DRAM에 돌고 있는 명령의 새 메모리를 먼저 두고, 명령 사이 상태를 CXL로 보낸다. 무거운 명령 하나가 새로 잡는 메모리(평균 0.63 GiB, p90 1.7 GiB)는 85 GiB DRAM에 들어간다([tax 규칙](../tier-ratio-20261124/EXPLAINER.md): 새 메모리 ÷ 남은 DRAM이 1 이하이면 tax가 거의 0).
   - 시나리오 B에서는 DRAM 전용 VM이 DRAM을 먼저 차지한다. 그래서 쏠린 노드에 남는 DRAM이 줄어 tax가 붙는다. 같이 봄 기준으로 무거운 명령 tax는 50:90의 쏠린 노드 +3.1%, 70:70 +0.8%, 75:95의 쏠린 노드 +7.8%다. 75:95에서는 DRAM 전용 VM만으로 DRAM이 넘치는 시간이 13%다.
   - VM마다 guest DRAM 크기(node 0)를 고정하는 설계에서는 사정이 다르다. 90% 노드가 남은 DRAM에 새 VM의 node 0을 넣지 못해, tax보다 받기 거절로 나타난다 [추정].

## 4. 장단점: 요소별 정리

근거 칸의 문헌은 7절에 링크, 수치, 조건과 함께 있다. "크기"는 agent sandbox 서버에서 얼마나 중요한지에 대한 판단이다. 판단이 들어간 칸은 [추정]이다.

| 묶음 | 요소 | 50:90 | 70:70 | 유리한 쪽 | agent sandbox에서 크기 | 근거 |
|---|---|---|---|---|---|---|
| 성능 | CPU 평균 | 실측 곡선 계산 2.80 [계산]. 48코어 1.112, 16코어 1.41 [sim] | 2.03 [계산]. 1.020, 1.28 [sim] | 70:70 | 큼. 노드가 작고 명령이 넓을수록 커진다 | 2절, 11-05 실측. 대기열 이론(Mitzenmacher 2001: 평균 시간 1/(1−λ)) |
| 성능 | 꼬리(무거운 명령 p99) | 1.72. 쏠린 노드는 시간의 49%가 꽉 참 [sim] | 1.19. 11% [sim] | 70:70 | 큼. 동기 RL step은 가장 늦은 rollout이 정한다 | Tail at Scale(Google), Tales of the Tail, AWS Firecracker RL 글(코어당 microVM이 1개를 넘으면 p99 급등) |
| 성능 | LLC·메모리 대역폭 간섭 | 거의 같음 | 거의 같음 | 중립 | 작음. 사용률 83%에서 socket 대역폭이 peak의 11%였다. L3를 나눠도 slowdown이 같았다 [실측] | 11-06 실측. Borg(CPU 10% 늘 때 CPI 2% 미만, 선형). CPI2(간섭은 machine 부하와 무관) |
| 성능 | CXL tax와 CXL 장치 대역폭 | 쏠린 노드 무거운 명령 tax +3.1%(시나리오 B) [sim]. 장치 대역폭 경합은 sim에 없음 | +0.8% [sim] | 70:70 | 중간~큼. CXL 장치 읽기 10.3 GB/s, build 하나가 4~10 GB/s [실측] | tier-ratio, 11-12 실측. Demystifying CXL(부하가 오를수록 CXL p99 차이가 10%→105%). Melody(CXL 꼬리가 대역폭 30~70%부터 벌어짐) |
| 성능 | clock | 쏠린 노드가 낮은 all-core clock으로 돈다 | 둘 다 중간 | 70:70(조금) | 작음~중간. 바쁜 코어가 늘면 4.02 → 3.3 GHz [실측] | 11-05, 11-06 실측. DSec, Heracles도 turbo 저하를 간섭 원인으로 꼽는다 |
| 자원 | 메모리 넘침 | 쏠린 노드 p99 108~120%. 노드별 CXL이면 9~29% 넘침 [sim] | p99 86~87%. 넘침 없음 [sim] | 70:70 | 큼. 메모리가 먼저 막히는 workload다 | 3절. Pond(Azure: 할당 코어 75%에서 메모리 6%, 85%에서 10% 넘게 남음) |
| 자원 | 남는 자원(stranding) | 다른 노드가 비어 있는데 기다린 CPU가 수요의 8.6% [sim] | 1.3% [sim] | 70:70 | 중간 | Google SRE(쏠림 때문에 CPU 1,000개 중 약 700개만 씀). Kraken(Meta: 뜨거운 서버 몇 대를 풀자 한계 70% → 90%) |
| 자원 | 큰 VM 자리·단편화 | 50% 노드에 85 GiB 빈자리 | 노드마다 51 GiB | 50:90(조건부) | 작음. 가장 큰 sandbox가 18 GiB(노드의 11%)다 [계산] | Borg(best fit은 큰 task 자리를 남기나 bursty load에 나쁨). LAVA(Google: 빈 host 1%p = 용량 1%). Protean(Azure: 큰 VM failover용 빈 machine) |
| 자원 | 통계적 다중화 | 쏠린 노드가 peak 한계에 먼저 닿음 | 양쪽 여유가 같음 | 70:70 | 중간. 같은 GRPO group은 한 workload처럼 움직인다 [추정] | Firecracker(AWS: oversubscription은 통계적 내기, 효율은 √N로 개선). Bashir(Google: task peak 합이 machine peak보다 약 50% 큼) |
| 에너지 | 서버 전력 | 서버 쌍 +4~12% [계산] | 기준 | 70:70 | 작음~중간. 전기요금 몫(13%)만 보면 TCO의 0.5~1.6% [계산] | SPECpower 2024 결과 5개. Hamilton(AWS 2011: 월 비용 중 전력 13%) |
| 에너지 | 노드 끄기 | 끌 수 없음(합계 140) | 끌 수 없음 | 중립 | 이 질문에서는 없음. 합계 100 이하라면 0:100으로 5~15% 아낌 [계산] | Barroso·Hölzle(Google: 거의 놀 때도 최대 전력의 약 절반). Meisner(서버가 완전히 노는 일은 드묾) |
| 에너지 | 전력 상한(capping) | 상한에 먼저 닿고 socket 전체가 느려짐 | 덜 닿음 | 70:70 | 전력 oversubscription을 할 때만 큼 [추정] | Kumbhare(Azure: blade마다 같은 몫, RAPL이 socket 전체를 늦춤). Dynamo(Meta: 24시간에 7번, 600~900대). Thunderbolt(Google: 130일에 3번) |
| 장애 | 영향 범위 | 노드 하나에 sandbox의 64% | 50% | 70:70(조금) | 작음. 기대 손실은 같다 [계산] | AWS shuffle-sharding(영향 범위를 줄이는 설계) |
| 장애 | 장애 대비 여유 | 쏠린 노드 여유 10% | 양쪽 30% | 70:70 | 중간 | AWS static stability(AZ마다 66%로 운영). Google SRE(N+2를 고른 분산으로 계산). Twine(Meta: 흩어진 buffer를 모아 이용률 약 3% 향상) |
| 장애 | 정비·drain | 쏠린 노드 메모리 약 154 GiB를 옮겨야 함 | 약 120 GiB | 70:70(조금) | 옮기는 방식이 정한다. 100G 복사면 순수 전송만 10~13초, hand-off면 VM당 ms [계산] | Google VEE'18(매달 100만 번 넘는 live migration, 멈춤 중앙값 50 ms, p99 300 ms). Azure 정비 문서(대부분 10초 미만 정지). Narya(Azure: 할당 막기가 용량 압박을 만듦) |
| 하드웨어 | 온도·고장 | 뚜렷하지 않음 | 뚜렷하지 않음 | 중립 | 없음 | El-Sayed(온도로 DRAM 오류·교체가 늘지 않음). Pinheiro(Google disk: 사용률과 고장의 상관이 약함). Vishwanath(Microsoft: workload는 고장 지표가 아님) |
| 하드웨어 | 메모리 오류 | 바쁜 노드에 몰림 | 고르게 | 중립 | 없음 | Schroeder(Google: 사용률 높으면 고칠 수 있는 오류 2~3배). Meza(Meta: 상관 없음). 서로 엇갈린다 |
| TCO | 비용 구성 | 메모리 넘침·stranding 손해가 큼 | – | 70:70 | 메모리가 전력보다 크다 [추정] | Firecracker(메모리가 server capital cost의 약 40%). Hamilton(server 57%, 전력 관련 31%). TMO(Meta: DRAM이 server cost의 33%로 갈 전망) |
| 이동 | 옮기는 횟수 | 초당 0.15회 [sim] | 0.16회 [sim] | 중립 | – | 2.2절 |
| 이동 | network로 옮기는 비용 | 쏠림을 풀려면 옮길 일이 생김 | 같음(순간 쏠림) | 중립 | 큼(network), 작음(hand-off 멈춤 3.3~4.8 ms [실측]) | Clark(NSDI'05: 100 Mbit/s 제한에 CPU 12%, 부하 높은 서버 71초, 쓰기 많으면 정지 3.5초). QEMU(수렴 안 되면 guest CPU를 20%부터 최대 99%까지 줄임). Azure(brownout 1~30분). Maelstrom(Meta: 복구 전송이 평소 10배로 network 포화) |
| 운영 | 예측 가능성·SLO | 노드마다 여유가 달라 SLO 관리가 노드별로 갈림 | 같음 | 70:70 | 중간 [추정] | Kubernetes(기본 LeastAllocated, MostAllocated는 노드를 줄일 때). Borg 2019(80% 넘는 machine이 준 것을 개선으로 봄). Resource Central(Azure: 다른 server가 받을 수 있으면 oversubscribe하지 않음) |
| 운영 | sandbox 생성 burst | 한 노드에 몰림 | 퍼짐 | 70:70 | 큼(생성 경로) | Sandman(Amazon: 퍼뜨리면 생성 p99 57초 → 8초). DSec(power-of-k, 80% 넘으면 cloud로) |
| 운영 | 일부러 모으는 이유 | 같은 image의 page cache 공유 | – | 50:90(조건부) | page cache 39~80% 감소 [계산]. 대신 group이 몰리면 step p99 1.49배 [sim] | [11-18 image 배치](../image-placement-20261118/README.md), [11-13 시나리오 3.8절](../motivation-scenarios-20261113/README.md) |

**요소별로 보면**
- 70:70이 이기는 요소: 성능(평균, 꼬리, CXL tax, clock), 메모리 넘침과 stranding, 통계적 다중화, 전력, 전력 상한, 장애 대비 여유, 생성 burst, 운영 예측 가능성이다.
- 50:90이 이기는 요소: 큰 VM 자리, 노드 끄기, 같은 image 모으기다. 셋 다 이 조건(합계 140%, 가장 큰 sandbox가 노드의 11%)에서는 효과가 없거나 작다.
- 중립: LLC·메모리 대역폭 간섭, 온도·고장, 옮기는 횟수다.
- 크기 순서[추정]: 메모리 넘침과 꼬리 > CPU 평균과 생성 burst > 전력·전력 상한 > 장애 대비 여유 > 나머지.

**CPU 쪽 정리.** 50:90은 CPU 쪽에서 장점이 없다. 50% 노드의 여유는 90% 노드의 burst를 받지 못하면 그냥 논다. 48코어 50:90에서는 CPU 수요의 8.6%가, 다른 노드에 빈 코어가 있는데도 코어를 넘쳐 기다렸다. 70:70은 1.3%다 [sim]. 장점이 생기는 것은 옮길 수 있을 때다. 그런데 그때는 70:70도 옮기면 같은 값이 된다.

**메모리 쪽 정리.** 50:90이 나은 경우는 VM 하나가 노드의 30%보다 클 때뿐이다(70:70의 빈자리에 안 들어가는 크기). 이 SWE sandbox에서는 없다. 다른 곳에서 쏠림이 일부러 생길 수는 있다. 같은 image sandbox를 한 노드에 모아 page cache를 나눠 쓰는 경우다([image 배치](../image-placement-20261118/README.md)). 그 비용이 위 표의 50:90 열이다.

**어차피 고를 수 없다.** 배치는 지금 쓰는 CPU와 메모리만 보고 한다. 그런데 burst와 메모리 증가는 배치 뒤에 온다([11-05 4절](../pool-mover-20261105/README.md): 넓게 쓰는 sandbox의 40%는 수명의 1/4이 지난 뒤 처음 넓게 쓴다). 그래서 sandbox 수를 70:70으로 맞춰도 순간 부하는 50:90처럼 갈린다. 70:70 실행에서도 seed에 따라 메모리 점유가 91:77로 갈렸다(메모리만, 85:85). "50:90을 고를까 70:70을 고를까"보다 "생긴 쏠림을 어떻게 푸나"가 실제 질문이다.

## 5. 옮기기와의 관계: SLO 안에서 받을 수 있는 부하

두 노드 합계 부하(노드 하나 = 100)의 최대값이다. SLO는 CPU 가중 1.10, 무거운 명령 p99 2.0, 넘침 1% 이하이고, 6 seed 평균으로 판정했다. 같이 봄(48코어, DRAM 85 + CXL 85 GiB) 조건이다.

| 시나리오 | 구성 | 1:1 | 5:9 (50:90 비율) | 5:9 ÷ 1:1 |
|---|---|---|---|---|
| A | expander | 141 | **114** (41:73) | 0.81 |
| A | expander + 쉬는 VM 재배치 | 155 | 154 | 0.99 |
| A | expander + 100G 복사 | 150 | 152 | 1.01 |
| A | pool | 155 | 139 | 0.89 |
| A | pool + hand-off | 155 | **156** (56:100) | 1.00 |
| B | expander | 138 | 114 | 0.83 |
| B | expander + 쉬는 VM 재배치 | 155 | 140 | 0.90 |
| B | expander + 100G 복사 | 148 | 134 | 0.90 |
| B | pool | 154 | 125 | 0.81 |
| B | pool + hand-off | 154 | 134 | 0.87 |

모두 [sim]이다.
- **무엇이 막나.** 한계보다 2%p 높은 부하에서 다시 돌려 봤다. 1:1은 모든 구성에서 메모리 넘침(1%)이 먼저 막는다. 5:9는 expander가 쏠린 노드의 넘침으로, pool만 있을 때는 CPU(1.10)로 막힌다. 재배치는 CPU와 넘침이 함께 한계 근처다.
- **잡음.** 이분 탐색 간격은 0.5%p다. 그러나 seed 잡음 때문에 부하에 대해 단조롭지 않다. 한계 +2%p에서도 SLO를 지킨 구성이 B에 셋 있었다. 같은 탐색을 seed 3개씩 둘로 나눠 돌리면 같은 구성이 최대 14 차이 났다. 6 seed로 합쳐 줄였지만, 10 안팎의 차이는 구별하지 않는다.

1. **옮기지 못하면 쏠림은 그대로 용량 손실이다.** expander만 있으면 5:9는 1:1의 81%만 받는다. 쏠린 노드가 한계(평균 약 73%)에 닿을 때 다른 노드는 41%다. 노드가 실제로 버티는 평균은 100%가 아니라 70~78%다. 이 메모리 크기에서는 주로 메모리 꼬리가, 메모리가 넉넉하면 CPU burst가 그 선을 정한다(2.2절). 50:90은 그 선을 넘은 노드를 만든다.
2. **옮길 수 있으면 배치가 상관없다.** 시나리오 A에서 pool + hand-off, expander + 복사, expander + 재배치 모두 5:9가 1:1과 같다. pool + hand-off는 쏠린 노드에 100%를 놓아도 SLO를 지킨다.
3. **옮기지 않는 VM이 있으면 다 되찾지 못한다.** 시나리오 B에서는 VM의 70%가 처음 놓인 노드에 남는다. 그래서 어떤 방식으로도 5:9는 1:1의 0.87~0.90이다. 이 경우에는 배치 때 고르게 나누는 것이 여전히 중요하다.
4. **1:1에서도 pool과 옮기기가 용량을 늘린다.** expander 141%에서 pool + hand-off 155%다(+10%, 잡음보다 조금 큰 정도). 1:1을 막는 것이 메모리 넘침이므로, 대부분 노드마다 흔들리는 메모리를 pool이 함께 받는 몫이다(3절 3).

## 6. 상위 질문에 주는 뜻: expander로 메모리만 늘리면 되지 않나

1. **노드를 높게 채울수록 쏠림이 비싸진다.** CXL을 붙이는 목적은 노드당 sandbox를 늘리는 것이다. 그러면 노드는 70%가 아니라 80~90%대에서 돈다. 2절과 3절의 볼록함 때문에, 같은 크기의 쏠림이 낮은 부하에서는 거의 공짜다. 높은 부하에서는 slowdown과 넘침으로 바로 나타난다. 48코어 합계 100에서 쏠림의 값은 +1.4%이고, 140에서는 +9%다.
2. **메모리 쏠림과 CPU 쏠림은 푸는 방법이 다르다.**
   - 메모리 쏠림은 pool이 옮기지 않고 푼다. 노드가 못 쓴 CXL을 다른 노드가 쓴다.
   - expander는 VM 메모리를 network로 복사해야 같은 효과를 낸다.
   - CPU 쏠림은 pool만으로는 풀리지 않는다. 실행 위치를 옮겨야 한다.
3. **이 크기의 쏠림(합계 140~155%)에서는 network 이동도 pool + hand-off와 거의 같다.** 상위 세션 pilot의 "쉬는 VM 재배치로 expander가 따라온다"는 단서와 같은 방향이다. 단 network 쪽은 낙관적으로 잡혀 있다.
   - 복사는 NIC를 다른 일과 나누지 않는다.
   - 출발 노드의 복사 CPU가 없다.
   - 재배치는 VM을 멈추지 않는다.
4. **pool의 이득이 남는 곳**
   - 모든 노드가 높아 목적지에 VM 전체가 들어갈 자리가 없을 때다. 85:85에서 넘침은 100G 복사 4~8%, pool + hand-off 2.1%다.
   - 노드별로 흔들리는 메모리를 함께 받을 때다. 85:85에서 넘침은 expander 9~20%, pool만 2.8%다.
   - 옮기는 비용이 실제로 클 때다. 이것은 이 문서가 재지 않았다.
5. **사용자 질문의 핵심 "어느 노드도 100%를 넘지 않으면 쏠림이 문제인가"에 대한 답**
   - 평균으로는 넘지 않아도 순간과 꼬리로는 넘는다. 50:90은 90% 노드가 시간의 절반 가까이 CPU가 꽉 차 있고, 메모리 p99가 100%를 넘는 상태다.
   - 문제가 안 되는 것은 쏠린 노드도 평균 70% 아래일 때다. 30:70 대 50:50이 +1.4%다. 또는 싸게 옮길 수 있을 때다.

## 7. 문헌 근거

원문(PDF 또는 공식 페이지)을 열어 문장과 수치를 확인한 것만 적었다. 모두 [문헌]이다. "조건"은 그 수치가 나온 환경이고, "뜻"은 이 질문에 대한 우리 판단이다. PDF는 repo 밖(이 세션의 scratchpad)에 두었고, 그 안의 어떤 코드도 실행하지 않았다.

### 7.1 성능: 꼬리, 간섭, CXL

**우리 실측을 먼저 본다.**
- 사용률별 CPU 가중 slowdown은 41/65/83/95%에서 1.35/1.84/2.52/4.26이다. 무거운 명령 p99는 65%에서 4.64, 95%에서 13.9다 [실측, [11-05](../pool-mover-20261105/README.md) 5.2절, 15코어 pool 2개, 다언어 SWE 48 trace, CPU 제한 없음].
- LLC와 메모리 대역폭은 경합 원인이 아니었다. 사용률 83%(K=120)에서 socket 대역폭은 40.5 GB/s로 peak의 약 11%였다. L3를 pool마다 나눠도 slowdown이 3.02 대 2.99로 같았다 [실측, [11-06](../microvm-system-20261106/README.md) 6절].
- CXL 장치는 지연 661 ns, 읽기 10.3 GB/s다(DRAM 119 ns, 116 GB/s). lombok `ant test` 하나가 4~10 GB/s를 쓴다 [실측, [11-12](../agent-workload-20261112/README.md)]. 그래서 한 노드에 무거운 명령이 몰리고 그 메모리가 CXL로 넘치면, 장치 대역폭을 두고 다툴 수 있다. 이 경합은 simulator에 없다.
- 무거운 명령의 tax는 (새 메모리 ÷ 남은 DRAM)으로 정해진다. 1 이하 +0.5%, 2~3 +18%, 5 초과 +50%다 [실측, [tier-ratio](../tier-ratio-20261124/EXPLAINER.md)].

**문헌**

| 출처 | 수치 | 조건 | 뜻 |
|---|---|---|---|
| Dean & Barroso, "The Tail at Scale", CACM 2013 (Google) [링크](https://www.barroso.org/publications/TheTailAtScale.pdf) | 같은 cluster에 terasort를 함께 돌리면 BigTable 읽기 p50 19 → 24 ms(+26%), p99 67 → 108 ms(+61%), p99.9 98 → 159 ms | Google cluster, BigTable 읽기 benchmark, 거의 빈 cluster와 비교 | 부하가 오르면 꼬리가 중앙값보다 두 배 넘게 빨리 는다. 70:70 쪽 |
| Li et al., "Tales of the Tail", SoCC 2014 [링크](https://www.comp.nus.edu.sg/~lijl/papers/latency-socc14.pdf) | "The 99th percentile increases by 10x as we go from 50% utilization to 95%" | worker 하나 FIFO, 서비스 50 µs 고정, Poisson 도착의 대기열 모형. worker가 많으면 곡선이 완만해짐 | 70:70 쪽. 코어가 많으면 효과가 줄어든다 |
| Mitzenmacher, "The Power of Two Choices", IEEE TPDS 2001 [링크](https://www.eecs.harvard.edu/~michaelm/postscripts/tpds2001.pdf) | 선택이 하나면 평균 시간 1/(1−λ). 둘 중 고르면 "exponential improvements" | 서버마다 대기열 하나인 이론 모형 | 평균 지연이 볼록하다는 배경. DSec가 이 방식을 sandbox 배치에 쓴다 |
| Verma et al., "Borg", EuroSys 2015 (Google) [링크](https://research.google.com/pubs/archive/43438.pdf) | "increasing machine CPU usage by 10% increases CPI by less than 2%". 퍼뜨리는 E-PVM은 "headroom for load spikes"를 남기고, best fit은 "hurts applications with bursty loads" | prod task 약 12,000개, 1주 | 평균 간섭은 선형이라 배치와 상관없다. burst에는 퍼뜨리기가 낫다 |
| Zhang et al., "CPI2", EuroSys 2013 (Google) [링크](https://research.google.com/pubs/archive/40737.pdf) | "Antagonism is not correlated with machine load" | Google fleet | 간섭은 누구와 같이 도느냐의 문제다. 중립 |
| Lo et al., "Heracles", ISCA 2015 (Google) [링크](https://static.googleusercontent.com/media/research.google.com/en//pubs/archive/43792.pdf) | "If the load for the LC workload exceeds 85% of its peak on the server, the controller disables the execution of BE workloads" | 지연 민감 서비스와 batch를 함께 돌림. CAT, 코어 분리, DVFS를 다 써도 85%에서 물러남 | 90%는 정교한 격리가 있어도 다루기 어렵다. 70:70 쪽 |
| Mars et al., "Bubble-Up", MICRO 2011 (Google) [링크](https://static.googleusercontent.com/media/research.google.com/en//pubs/archive/37675.pdf) | "The sensitivity curves generally flatten after the Bubble-Up pressure goes beyond 20MB" | Nehalem/Opteron, 작은 LLC | cache 압력의 피해는 어느 선에서 포화한다. 50:90 쪽으로 약간 |
| Delimitrou & Kozyrakis, "Paragon", ASPLOS 2013 [링크](https://www.csl.cornell.edu/~delimitrou/papers/2013.asplos.paragon.pdf) | 간섭을 모르고 가장 덜 바쁜 서버에 두면 "48% average slowdown" | EC2 1,000대, workload 2,500개 | 부하만 맞추는 배치로는 간섭을 못 막는다. 주의점 |
| DSec, arXiv 2609.22978, 2026 (DeepSeek) [링크](https://arxiv.org/pdf/2609.22978) | "power-of-k-choices … selects the least loaded, avoiding herding and reducing interference among bursty RL environments". 남은 성능 저하는 "reduced CPU turbo frequency under high multicore load, memory bandwidth and shared last-level cache (LLC) contention"에서 온다 | agent RL sandbox 운영 시스템 | 가장 가까운 운영 사례가 퍼뜨린다. 70:70 쪽 |
| AWS Compute Blog, "Scaling RL rollouts with Firecracker on Amazon EC2 metal", 2026 [링크](https://aws.amazon.com/blogs/compute/scaling-rl-rollouts-with-firecracker-on-amazon-ec2-metal/) | 코어당 microVM 0.94개면 rollout p99 8,035 µs, 1.04개면 8,601 µs, 1.44개면 15,601 µs. p50은 7.7 ms로 그대로다. "The latency cliff occurs at the same 1.0x density threshold" | EC2 metal 96코어, SMT 끔, 모든 guest가 동시에 바쁨 | 순간 수요가 코어를 넘는 노드에서 꼬리가 절벽처럼 오른다. 70:70 쪽 |
| Sun et al., "Demystifying CXL Memory", MICRO 2023 [링크](https://arxiv.org/pdf/2303.15375) | "CXL 100% results in 10%, 73%, and 105% higher p99 latency than DDR 100% at 25 K, 45 K, and 85 K target QPS" | Redis YCSB-A, Xeon 6430, CXL-A 장치 | 부하가 오를수록 CXL의 꼬리 손해가 커진다. 70:70 쪽 |
| Liu et al., "Melody", ASPLOS 2025 [링크](https://people.cs.vt.edu/huaicheng/p/asplos25-melody.pdf) | CXL에서 p99.9와 p50의 차이가 대역폭 사용률 30%, 70%부터 벌어진다. workload 7%가 대역폭 때문에 1.5~5.8배 느려진다 | workload 265개, CXL 장치 4종, CPU 5종 | 노드별 CXL 장치는 바쁜 노드에서 먼저 막힌다. 70:70 쪽 |
| Zhong et al., "Memstrata", OSDI 2024 [링크](https://par.nsf.gov//servlets/purl/10516024) | 이웃 VM 때문에 "73% of the workloads experience more than 10% slowdown because of local DRAM conflicts". 격리로 최악을 35%에서 6% 미만으로 줄임 | Intel Flat Memory Mode, workload 115개, 이웃은 6-thread MLC VM | 함께 도는 VM이 많을수록 tier 충돌이 는다. 70:70 쪽으로 약간 |
| Li et al., "Pond", ASPLOS 2023 (Microsoft Azure) [링크](https://arxiv.org/pdf/2203.00241) | CXL 지연 +182%에서 workload 158개 중 26%는 1% 미만, 21%는 25% 넘게 느려짐 | Azure workload | CXL tax는 workload마다 크게 다르다 |

### 7.2 자원 낭비: stranding, 단편화, 다중화

| 출처 | 수치 | 조건 | 뜻 |
|---|---|---|---|
| Pond, ASPLOS 2023 (Azure) [링크](https://arxiv.org/pdf/2203.00241) | "In clusters where 75% of CPU cores are scheduled for VMs, 6% of memory is stranded". 약 85%면 10% 넘음, p95 25%. "stranding is an artifact of highly utilized nodes" | Azure cluster 100개, 75일 | 바쁜 노드에서 자원이 남는 몫이 가파르게 는다. 70:70 쪽 |
| Reidys et al., "Coach", ASPLOS 2025 (Microsoft) [링크](https://arxiv.org/pdf/2501.11179) | CPU를 oversubscribe하면 병목이 "CPU (69% to 33%) to memory (29% to 49%)"로 옮겨 간다. stranding 평균 CPU 8%, memory 18% | Azure server에 4 GB/core 가상 VM을 채워 계산 | sandbox처럼 CPU를 overcommit하면 메모리가 먼저 막힌다 |
| Google SRE Book 20장 [링크](https://sre.google/sre-book/load-balancing-datacenter/) | "you may be reserving 1,000 CPUs … but be unable to actually use more than, say, 700 CPUs" | 가장 바쁜 task가 용량을 정하는 예시 | 쓸 수 있는 용량은 가장 바쁜 단위가 정한다. 70:70 쪽 |
| Veeraraghavan et al., "Kraken", OSDI 2016 (Facebook) [링크](https://www.usenix.org/system/files/conference/osdi16/osdi16-veeraraghavan.pdf) | "Our initial tests stopped at about 70% of theoretical capacity, but now routinely exceed 90%, providing a 20% increase in request serving capacity". 원인은 "a few cache machines that had significantly higher than average load" | Facebook 운영 부하 시험 | 뜨거운 서버 몇 대가 전체 한계를 묶는다. 70:70 쪽 |
| Hadary et al., "Protean", OSDI 2020 (Azure) [링크](https://www.usenix.org/system/files/osdi20-hadary.pdf) | "even 1% in fragmentation reduction can lead to cost savings in the order of $100M per year". 일부 machine은 "for failover of large VMs" 비워 둔다 | Azure VM 할당 서비스 | 큰 VM이 있으면 machine을 몰아 채우고 일부를 비운다. 50:90 쪽(조건부) |
| Ling et al., "LAVA", MLSys 2025 (Google) [링크](https://arxiv.org/pdf/2412.09840) | 빈 host를 2.3~9.2%p 늘림. "1 pp of increase in empty hosts directly corresponds to 1% more capacity" | Google 운영 VM 배치 | 몰기의 이득은 host가 완전히 빌 때 생긴다. 50% 노드는 비지 않는다 |
| Agache et al., "Firecracker", NSDI 2020 (AWS) [링크](https://www.usenix.org/system/files/nsdi20-paper-agache.pdf) | oversubscription은 "a statistical bet"이고 그 비율은 "drops approximately with √N when running N uncorrelated workloads". "Memory makes up roughly 40% of the capital cost" | AWS Lambda 운영 | 같은 application(같은 GRPO group)은 하나처럼 움직여 이득이 준다 |
| Bashir et al., "Take it to the Limit", EuroSys 2021 (Google) [링크](https://noman-bashir.github.io/assets/pdf/EuroSys-2021-Overcommit.pdf) | 중앙값에서 task peak 합이 machine peak보다 "almost 50% higher". overcommit으로 쓸 수 있는 CPU 10~16% 증가 | Google 2019 trace와 운영 배치 | 받기 한계는 machine별 peak 예측이 정한다. 쏠린 노드가 먼저 닿는다 |
| Zhong et al., "Octopus", NSDI 2026 (Azure) [링크](https://arxiv.org/pdf/2501.09020v3) | "Even groups of 25-32 servers would still need about 1.5× memory capacity to handle peaks" | Azure VM trace, cluster 10개, 2주 | 서버 2대짜리 pool은 다중화 이득이 작다. 우리 sim의 2노드 결과에도 해당 |
| Huang et al., "DSec", arXiv 2609.22978 (DeepSeek) [링크](https://arxiv.org/pdf/2609.22978) | "approximately 90% of both container and microVM sandboxes use no more than 5% of their requested CPU capacity on average". 노드 하나에 microVM 최대 800개. "When on-premise utilization exceeds 80%, the placement engine offloads …" | DeepSeek agent RL sandbox | 운영자가 사용률 80%를 넘기지 않는다. 70:70 쪽 |
| Yan et al., "Sandman", arXiv 2610.39711 (Amazon) [링크](https://arxiv.org/pdf/2610.39711) | "a c5d node fits 21 sandboxes by memory but 46 by CPU". 퍼뜨리면 "Create-to-Ready p99 was 8 s with spreading and 57 s without" | 96 vCPU 노드 378대, sandbox 310만 개 | 메모리가 먼저 막히고, 생성 burst는 퍼뜨려야 한다. 70:70 쪽 |

### 7.3 에너지와 전력

**SPECpower 곡선으로 계산한 서버 쌍 전력** [계산, 문헌]. load는 ssj 처리량의 비율이다. OS CPU 사용률과 같지 않다. 10% 사이는 선형으로 보간했다. 코드는 [`nodebal_power.py`](../../../experiments/capsim/nodebal_power.py), 결과는 [`power.csv`](power.csv)다.

| 서버(SPEC 결과) | 50:90 대 70:70 | 30:70 대 50:50 | 75:95 대 85:85 | 0:100(한 대 켜 둠) 대 50:50 | 0:100(한 대 끔) 대 50:50 |
|---|---|---|---|---|---|
| [Dell HS5620, 2×Gold 6548Y, 256 GB](https://www.spec.org/power_ssj2008/results/res2024q2/power_ssj2008-20240408-01396.txt) | 913 대 846 W, **+7.9%** | +3.9% | −2.7% | +10.2% | −8.8% |
| [Fujitsu RX2540 M7, 2×8592+, 512 GB](https://www.spec.org/power_ssj2008/results/res2024q2/power_ssj2008-20240312-01381.txt) | +6.6% | +2.2% | +0.6% | +7.2% | −8.9% |
| [HPE DL380 Gen11, 2×8592+, turbo 끔](https://www.spec.org/power_ssj2008/results/res2024q1/power_ssj2008-20240223-01375.txt) | +4.1% | +1.8% | +1.1% | +13.2% | −12.3% |
| [Fujitsu TX2550 M7, 2×6538Y+, 512 GB](https://www.spec.org/power_ssj2008/results/res2024q2/power_ssj2008-20240408-01397.txt) | +11.9% | +1.0% | −3.5% | +2.2% | −15.0% |
| [Supermicro 741GE-TNRT, 2×8592+, 1 TB](https://www.spec.org/power_ssj2008/results/res2024q1/power_ssj2008-20231120-01340.txt) | +4.4% | +5.8% | +2.0% | +13.3% | −4.9% |

- 50:90은 다섯 서버 모두에서 70:70보다 4~12% 더 쓴다. 70% 위에서 전력 곡선이 위로 휘기 때문이다. turbo를 끈 서버가 가장 덜 휜다(+4.1%).
- 합계 170(75:95 대 85:85)에서는 −3.5~+2.0%로 방향이 섞인다. 몇 서버는 90→100%에서 전력이 거의 늘지 않는다.
- 몰아서 아끼려면 노드를 꺼야 한다. 한 대를 켠 채 놀리면(0:100) 오히려 2~13% 더 쓴다. 꺼야 5~15% 아낀다. 합계 140%에서는 끌 노드가 없다.
- 이 서버들은 SPECpower용으로 메모리를 적게 달고 BIOS를 줄였다. sandbox 서버처럼 DRAM이 크면 고정 전력이 커서, 차이는 1 TB 서버(+4.4%) 쪽에 가까울 것이다 [추정].
- 우리 서버(Gold 6548Y+)는 표의 Dell(Gold 6548Y)과 같은 계열이다. 바쁜 코어가 늘면 clock이 4.02 GHz에서 3.3 GHz까지 떨어졌다 [실측, 11-05].

| 출처 | 수치 | 조건 | 뜻 |
|---|---|---|---|
| Barroso & Hölzle, "The Case for Energy-Proportional Computing", IEEE Computer 2007 (Google) [링크](https://static.googleusercontent.com/media/research.google.com/en//pubs/archive/33387.pdf) | 서버는 대부분 최대 사용률의 "between 10 and 50 percent"에서 돈다. "Even an energy-efficient server still consumes about half its full power when doing virtually no work" | Google 서버 5,000대 넘게, 6개월 | 놀리는 노드도 전력을 쓴다. 노드를 꺼야 몰기가 이득이다 |
| Meisner et al., "Power Management of Online Data-Intensive Services", ISCA 2011 [링크](https://users.ece.utexas.edu/~ljohn/teaching/382m-15/reading/meisner.pdf) | 서버는 "rarely fully idle, even at fine time scales" | Google 검색 계열 서비스 | 50% 노드도 깊은 idle에 들지 못한다. 중립 |
| Fan, Weber, Barroso, "Power Provisioning for a Warehouse-sized Computer", ISCA 2007 (Google) [링크](https://static.googleusercontent.com/media/research.google.com/en//archive/power_provisioning.pdf) | cluster 수준에서 실제 최대 전력과 이론 최대 사이 "(7 - 16%)" 차이 | Google cluster 수천 대 | 전력 oversubscription의 근거. 서버들이 동시에 최대가 되지 않는다 |
| Kumbhare et al., "Prediction-Based Power Oversubscription", ATC 2021 (Azure) [링크](https://www.usenix.org/system/files/atc21-kumbhare.pdf) | "each blade in the chassis is allocated its even share of the chassis budget; uneven blade budgets are infeasible". "RAPL throttles the entire socket (slowing down all cores equally)". "Better placements have a balanced distribution of power draws" | Azure chassis 전력 상한 | 상한은 서버마다 같은 몫이라 90% 노드가 먼저 걸린다. 70:70 쪽 |
| Wu et al., "Dynamo", ISCA 2016 (Facebook) [링크](https://research.facebook.com/file/839762320242991/dynamo_facebook_s_data_center-wide_power_management_system.pdf) | "Within 24 hours, power capping was triggered seven times, with each time lasting from 10 minutes to 2 hours, and each time throttling 600 to 900 servers slightly" | turbo를 켠 Hadoop cluster | 전력 상한은 실제로 자주 걸릴 수 있다 |
| Li et al., "Thunderbolt", OSDI 2020 (Google) [링크](https://www.usenix.org/system/files/osdi20-li_shaohong.pdf) | oversubscription 이득 9~25%. 반응형 상한은 "activated three times … in the first 130 days of year 2020" | Google 운영 cluster 3개 | oversubscription이 없거나 여유가 있으면 상한은 드물다 |
| Zhang et al., "Flex", ISCA 2021 (Microsoft) [링크](https://fontoura.org/papers/Flex+MA%20DCs%20ISCA21.pdf) | 방 단위 최대 전력이 "65% to 80% of the nonreserve provisioned power" | Microsoft datacenter 방 128개, 2020 | 전력도 여유를 두고 운영한다 |

### 7.4 장애, 정비, 옮기는 비용

**계산** [계산]
- 영향 범위: 50:90이면 한 노드에 sandbox의 9/14 = 64%가 있다. 70:70은 50%다. 노드가 부하와 무관하게 죽는다면 기대 손실은 같다. 최악이 다르다.
- 정비: 합계 140%면 어느 배치든 한 노드를 비워 다른 노드로 다 옮길 수 없다. 노드가 많으면 비울 때 옮길 메모리가 쏠린 노드에서 더 크다. 노드 171 GiB의 90%는 154 GiB, 70%는 120 GiB다. 100 GbE(11.6 GiB/s)로 순수 전송만 13초와 10초다. hand-off는 VM 하나 멈춤이 3.3~4.8 ms다 [실측].

| 출처 | 수치 | 조건 | 뜻 |
|---|---|---|---|
| AWS Builders' Library, "Static stability using Availability Zones" [링크](https://builder.aws.com/content/3K9SiqiJ369TGkkGzqPM95BuYWI/static-stability-using-availability-zones) | "we overprovision such that each Availability Zone is operating at only 66 percent of the level for which we have load-tested it" | AZ 3개 | 여유는 장애 단위마다 둔다. 90% 노드는 이를 어긴다. 70:70 쪽 |
| AWS Builders' Library, "Workload isolation using shuffle-sharding" [링크](https://builder.aws.com/content/3F06NpJ8YeoIGP8VHTw4n81pFn8/workload-isolation-using-shuffle-sharding) | "A 25 percent impact is much better than a 100 percent impact" | 설계 원칙 | 영향 범위를 줄이는 쪽이 낫다. 70:70 쪽(조금) |
| Google SRE Book 22장 [링크](https://sre.google/sre-book/addressing-cascading-failures/) | 고장점 5,000 QPS, 최대 19,000 QPS면 "the load is evenly spread across clusters … approximately six clusters are needed to run the service at N + 2" | capacity 계획 예시 | N+2 계산 자체가 고른 분산을 가정한다 |
| Tang et al., "Twine", OSDI 2020 (Facebook) [링크](https://www.usenix.org/system/files/osdi20-tang.pdf) | 정비·장애·성장용 buffer를 모아 "improving utilization by ≈3%" | Facebook 공유 cluster | 여유는 한 곳에 몰기보다 함께 쓰는 쪽이 싸다 |
| Veeraraghavan et al., "Maelstrom", OSDI 2018 (Facebook) [링크](https://www.usenix.org/system/files/osdi18-veeraraghavan.pdf) | switch를 "75% utilization"으로 계획. 복구 때 전송이 "more than 10× the steady-state rate"로 network를 채움 | Facebook datacenter 비우기 | network로 상태를 옮기면 다른 일과 network를 다툰다 |
| Ruprecht et al., "VM Live Migration At Scale", VEE 2018 (Google), 초록 [링크](https://conf.researchr.org/event/vee-2018/vee-2018-research-papers-vm-live-migration-at-scale) | "over 1,000,000 migrations monthly … with 50ms median blackout, 300ms 99th percentile blackout" | Google Compute Engine 운영 | 정비 때문에 어차피 VM을 옮긴다. 옮기는 수단은 이미 필요하다 |
| Azure 문서, "Maintenance and updates" [링크](https://learn.microsoft.com/en-us/azure/virtual-machines/maintenance-and-updates) | 정비는 "almost always be completed through a VM pause for less than 10 seconds". "Memory-preserving maintenance works for more than 90 percent of Azure VMs" | Azure 운영 | host 갱신은 대부분 비우지 않고 한다. 중립 |
| Azure blog, "Improving Azure VM resiliency with predictive ML and live migration", 2018 [링크](https://azure.microsoft.com/en-us/blog/improving-azure-virtual-machine-resiliency-with-predictive-ml-and-live-migration/) | live migration brownout이 "1-30 minutes", blackout "0.1 to 1.6 seconds" | Azure 흔한 VM 크기 | network 이동은 초 단위 burst를 따라가지 못한다 |
| Levy et al., "Narya", OSDI 2020 (Azure) [링크](https://web.eecs.umich.edu/~ryanph/paper/narya-osdi20.pdf) | VM 중단을 26% 줄임. "Blocking allocation results in capacity pressure" | Azure 고장 예측과 대응 | 노드를 비우려면 다른 곳에 여유가 있어야 한다 |
| Clark et al., "Live Migration of Virtual Machines", NSDI 2005 [링크](https://www.usenix.org/legacy/events/nsdi05/tech/full_papers/clark/clark.pdf) | 100 Mbit/s로 제한해도 CPU 12%를 쓰고 서버 처리량이 870 → 765 Mbit/s로 준다. "a heavily (90% of maximum) loaded server is migrated … total migration time of seventy-one seconds". 쓰기가 많으면 "a downtime of 3.5 seconds" | Xen, 800 MB VM, SPECweb99 | network로 옮기는 비용은 출발 CPU, 대역폭, 수십 초다 |
| QEMU QMP 문서 [링크](https://www.qemu.org/docs/master/interop/qemu-qmp-ref.html) | auto-converge는 guest CPU를 "The default value is 20"%부터 줄이고 최대 "Defaults to 99" | QEMU live migration 설정 | burst 중인 VM을 network로 옮기면 그 VM을 늦춘다 |
| Kubernetes 문서, Scheduler Configuration [링크](https://kubernetes.io/docs/reference/scheduling/config/), Resource Bin Packing [링크](https://kubernetes.io/docs/concepts/scheduling-eviction/resource-bin-packing/) | "LeastAllocated (default), MostAllocated and RequestedToCapacityRatio". MostAllocated는 "prepare for scale-down of the least utilized nodes" | Kubernetes 기본 scheduler | 기본은 퍼뜨리기다. 몰기는 노드를 줄일 때 쓴다 |
| Tirmazi et al., "Borg: the Next Generation", EuroSys 2020 (Google) [링크](https://www.cs.cmu.edu/~harchol/Papers/EuroSys20.pdf) | "there are fewer machines with CPU utilization >80% than in 2011" | Google 2019 trace | Google은 80% 넘는 machine이 준 것을 개선으로 본다 |
| Cortez et al., "Resource Central", SOSP 2017 (Azure) [링크](https://www.microsoft.com/en-us/research/wp-content/uploads/2017/10/Resource-Central-SOSP17.pdf) | "the rule avoids oversubscribing a server if another server can accommodate the new VM without oversubscribing resources". "each server receives fewer VMs as oversubscription decreases, so the likelihood of multiple concurrent utilization spikes decreases" | Azure VM 배치 simulation, server 880대 | bursty VM은 퍼뜨려 동시 spike를 줄인다. 70:70 쪽 |

### 7.5 열, 하드웨어, TCO

| 출처 | 수치 | 조건 | 뜻 |
|---|---|---|---|
| El-Sayed et al., "Temperature Management in Data Centers", SIGMETRICS 2012 [링크](https://www.cs.toronto.edu/~bianca/papers/temperature_cam.pdf) | "We do not observe evidence for increasing rates of uncorrectable DRAM errors, DRAM DIMM replacements or node outages caused by DRAM problems as a function of temperature" | Google, LANL, SciNet 자료 | 뜨거운 노드의 신뢰성 손해가 뚜렷하지 않다. 중립 |
| Schroeder, Pinheiro, Weber, "DRAM Errors in the Wild", SIGMETRICS 2009 (Google) [링크](https://www.cs.toronto.edu/~bianca/papers/sigmetrics09.pdf) | "the correctable error rates are by a factor of 2–3 higher for high utilization compared to low utilization". 사용률에 대해 "roughly logarithmically" | Google fleet 2.5년. high = 중앙값 위 | 오류가 바쁜 노드에 몰리지만 고칠 수 있는 오류다. 중립 |
| Meza et al., "Revisiting Memory Errors", DSN 2015 (Facebook) [링크](https://users.ece.cmu.edu/~omutlu/pub/memory-errors-at-facebook_dsn15.pdf) | "we do not find a correlation between either CPU utilization or memory utilization and failure rate" | Facebook fleet | 앞 연구와 엇갈린다. 중립 |
| Pinheiro, Weber, Barroso, "Failure Trends in a Large Disk Drive Population", FAST 2007 (Google) [링크](https://static.googleusercontent.com/media/research.google.com/en//archive/disk_failures.pdf) | "a much weaker correlation between utilization levels and failures than previous work has suggested" | Google disk 대규모 집단 | 중립 |
| Vishwanath & Nagappan, SoCC 2010 (Microsoft) [링크](https://www.cs.swarthmore.edu/~kwebb/cs91/f14/papers/Vishwanath_CharacterizingCloudReliability.pdf) | "workload run on the machine, none of these were found to be a significant indicator of failures" | Microsoft datacenter 서버 | 중립 |
| Hamilton, Stanford Computer Forum 2011 (AWS) [링크](https://mvdirona.com/jrh/TalksAndPapers/JamesHamilton_StanfordComputerForum2011.pdf) | 월 비용 중 server 57%, 전력 분배·냉각 18%, 전력 13%, network 8%. "31% costs functionally related to power" | 8 MW 시설, server 46,000대, PUE 1.45, $0.07/kWh, server 3년 상각 | 전력 차이 4~12%는 전기요금 기준 TCO의 0.5~1.6%다 [계산] |
| Weiner et al., "TMO", ASPLOS 2022 (Meta) [링크](https://www.cs.cmu.edu/~dskarlat/publications/tmo_asplos22.pdf) | DRAM 비용이 server cost의 "33%"로 갈 전망. offload로 메모리 20~32% 절약 | Meta 서버 수백만 대 | 메모리 쪽 낭비가 전력보다 비싸다 |

### 7.6 확인하지 못한 것

- "The Datacenter as a Computer"(3판), PowerNap(ASPLOS 2009): 원문을 열지 못해 인용하지 않았다.
- Alibaba 불균형 분석(Lu et al. BigData 2017, Guo et al. IWQoS 2019): 원문을 열지 못했다. 제3자 분석(Cheng et al., arXiv 1808.02919)은 "the actual CPU and memory usage … are imbalanced across all machines"라고 쓴다. 이것도 Alibaba 자체 자료는 아니다.
- Google VEE 2018 live migration 논문은 초록만 열었다.
- 서버 수명 연장(Microsoft, Google, Amazon, Meta 공시): SEC 사이트가 자동 접근을 막아 직접 확인하지 못했다. 그래서 인용하지 않았다. 문헌 조사에서도 수명과 사용률을 잇는 자료는 없었다.
- Xeon의 바쁜 코어 수별 turbo 표: Intel 공식 표를 열지 못했다. 우리 실측(4.02 → 3.3 GHz)만 쓴다.

## 8. 한계

- **실측 없이 계산과 simulator다.** simulator는 사용률 40%에서만 실측과 맞춰 봤다. 그보다 높은 쪽에서는 실측 곡선이 훨씬 가파르다. 그래서 CPU 차이는 실제로 더 클 가능성이 높다(48코어 sim +9%, 15코어 실측 곡선 계산 +38%). 직접 확인하려면 bud05 NUMA 0을 15코어 pool 2개로 나눈다. 같은 sandbox 수를 50:90과 70:70으로 고정해 옮기기 없음 / 60 ms 이동으로 돌리면 된다(11-05 harness, 조건당 약 40분). 상위 세션의 sweep이 끝나고 lab.lock을 잡을 수 있을 때만 가능하다.
- **노드 2개다.** 노드가 많으면 쏠린 노드 하나가 갈 곳이 많아진다. 반대로 모든 노드가 높으면 갈 곳이 없다.
- **network 이동은 낙관적이다.** NIC 공유, 출발 노드 CPU, 재배치 중 VM 멈춤이 없다. pool의 대역폭 경합과 hand-off 때 cache write-back도 빠졌다(pool에 불리한 쪽도 빠졌다).
- **SWE 다언어 trace 하나다.** 명령이 넓고 무거운 workload다. Python RL처럼 sandbox당 CPU가 작은 workload는 k가 커서 CPU 차이가 작다. 대신 메모리 쪽이 먼저 막힌다.
- **입력의 CPU 시간은 낮은 clock(schedutil)에서 쟀다.** LLM 대기 ×2가 4 GHz에 가까운 경우다([expander vs pool 2절](../expander-vs-pool-20261125/README.md)).

## 9. 파일과 재현

| 파일 | 내용 |
|---|---|
| [`queue.json`](queue.json) | 2.1절 대기열 계산(코어 15/48/96 × 폭 1/3/8 × 사용률, 배치 쌍, 실측 곡선 보간) |
| [`summary.csv`](summary.csv) | 2.2절과 3절. 배치·구성·시나리오별 seed 평균 |
| [`capacity.csv`](capacity.csv) | 5절. SLO 안 최대 부하(6 seed) |
| [`power.csv`](power.csv) | 7.3절. SPECpower 곡선으로 계산한 서버 쌍 전력 |

코드는 [`nodebal.py`](../../../experiments/capsim/nodebal.py)(fairsim 사본, 고정 배치), [`nodebal_grid.py`](../../../experiments/capsim/nodebal_grid.py), [`nodebal_report.py`](../../../experiments/capsim/nodebal_report.py), [`nodebal_cap.py`](../../../experiments/capsim/nodebal_cap.py), [`nodebal_queue.py`](../../../experiments/capsim/nodebal_queue.py), [`nodebal_power.py`](../../../experiments/capsim/nodebal_power.py)다. bud05 NUMA 0에서 프로세스 4개, nice 19, quiet.lock 공유로 돌렸다. grid 528회가 100초, 최대 부하 탐색이 약 4분 걸렸다. 원시 결과는 `experiments/capsim/.local/node-balance-20261125/`에 있다(Git 제외).

```bash
PY=<numba venv>/bin/python
C=experiments/capsim
python3 $C/nodebal_queue.py > docs/results/node-balance-20261125/queue.json
python3 $C/nodebal_power.py > docs/results/node-balance-20261125/power.csv
$PY $C/nodebal_grid.py --jobs 4                     # runs.jsonl
$PY $C/nodebal_report.py                            # summary.csv와 표
$PY $C/nodebal_cap.py --jobs 4 --seeds 1,2,3,4,5,6 --out $C/.local/node-balance-20261125/cap-s6.jsonl
```
