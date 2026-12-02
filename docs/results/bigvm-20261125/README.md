# 큰 VM agent sandbox: 정당화, 실측, 큰 코어 simulation (2026-11-25, 진행 중)

사용자 지시(11-25, 원문): "1. 큰 VM 환경을 먼저 정당화하고 2. 그걸 실제로 돌려서 특성을 살펴보고 3. 그거 기바능로 큰 코어 simulation 해봐"

배경: 지금까지 노드 쏠림 비교는 SWE 한 trace(Docker 재생, sandbox당 약 1 GiB)로만 했다. 그 결과 192코어 노드에서는 옮기기 이득이 +6%뿐이었다([expander-vs-pool](../expander-vs-pool-20261125/README.md)). 큰 VM은 다음 넷이 다르다. 그래서 실측해서 다시 본다.
- 크기가 크다.
- 종류마다 크기가 다르다.
- 무거운 동작을 시작 때 알기 어렵다.
- network로 옮기면 복사와 목적지 자리가 VM 크기만큼 든다.

## 1. 정당화: agent가 실제로 큰 full VM에서 도나 [문헌]

원문을 열어 확인한 것만 적었다. arXiv 번호는 arxiv.org/abs/<번호>다. (나눔)은 원문의 두 수를 우리가 나눈 값이다.

**RL 학습이 VM·emulator pool을 수천 개 단위로 쓴다**

| 누가 | 환경 | VM 하나 | 규모 | 원문 |
|---|---|---|---|---|
| UI-TARS-2(ByteDance, 2509.02544) | Windows, Ubuntu, Android cloud VM | 밝히지 않음 | "the VM cluster comprises several thousand instances" | 데스크톱 OS와 "the Android mobile OS"를 함께 돌린다 |
| ComputerRL(Tsinghua·Zhipu, 2508.14040) | Ubuntu, "qemu-in-docker" | 밝히지 않음 | "several thousands of concurrent environments", RL 동시 1,024 | "VMs are CPU-intensive and unstable under high concurrency" |
| Qwen-CUA(Qwen·XLang, 2608.02352) | Alibaba ECS 데스크톱 | 밝히지 않음 | "nearly 100,000 vCPUs … tens of thousands of concurrent computer-use environments" | "requires a substantial pool of isolated and stateful desktop environments" |
| EvoCUA(Meituan, 2601.15876) | Ubuntu, "QEMU-KVM virtual machines within Docker containers" | 밝히지 않음 | "over 100,000 concurrent sandboxes"(VM 몫은 밝히지 않음) | "strict kernel-level isolation" |
| CUA-Gym(XLang, 2605.25624) | OSWorld VM | 밝히지 않음 | "2,000 parallel OSWorld virtual-machine instances" | snapshot으로 되돌린 뒤 pool에 돌려준다 |
| MintAct(Apple, 2609.22083) | OSWorld 데스크톱, AndroidWorld | "10 CPU cores and 40 GB of memory" | 데스크톱 200개 넘게, Android 100개 넘게 | |
| MobileRL(Tsinghua·Z.AI, 2509.18119) | Android AVD | "more than 5 GB of memory and over 30 GB of storage" | "four CPU machines with 1 TB of memory each … up to 256 parallel rollouts" | 크기가 "restricts the number of rollouts that can be run concurrently" |
| MAI-UI(Alibaba, 2512.22047) | rooted AVD | 밝히지 않음 | 서버 10대에 "up to 512 concurrent" | "GUI environments are inherently stateful and resource-intensive" |
| ARPO, DART-GUI, Gym-Anything, DigiRL, DistRL | OSWorld, QEMU, Android emulator | | 256, 180, 400개 넘게(CPU 1,600개), 64(CPU 128개), 32(96 vCPU 서버 2대) | |

**벤치마크와 제품의 VM 크기**

| 누가 | VM 하나 | 원문 |
|---|---|---|
| OSWorld(코드 기본값) | 4 GB, 4코어, 디스크 32 GB. AWS는 t3.xlarge | `"RAM_SIZE": "4G", "CPU_CORES": "4"` |
| OSWorld-Verified blog | image 25~50 GB | 서버 하나에 "8 or even 16 environments … constrained by server performance" |
| Windows Agent Arena(Microsoft, 2409.08264) | 8 GB, 8코어, image 30 GB | 같은 host에서 "does not scale beyond a low, single digits number of agents … due to memory and CPU constraints" |
| AndroidWorld(Google) | "only 2 GB of memory and 8 GB of disk space" | MobileRL은 5 GB 넘게라고 쓴다 |
| macOSWorld | AWS mac2.metal(8코어, 16 GiB) | Apple EULA 때문 |
| E2B Desktop | template 8 vCPU, 8 GB(E2B 기본 sandbox는 2 vCPU, 512 MiB) | |
| Cua | 2코어 8 GB ~ 8코어 32 GB | Ubuntu, Windows 11, macOS |
| Orgo | 0.5 vCPU 4 GB ~ 6 vCPU 32 GB | "Every Linux and Windows computer is its own isolated virtual machine" |
| ChatGPT agent, Windows 365 for Agents, Copilot Studio Cloud PC, Project Mariner | 크기 밝히지 않음 | "its own virtual computer", "Cloud PC, a virtual Windows desktop", "run on virtual machines in the cloud" |

**반대 쪽**
- DSec(DeepSeek)는 full VM 계층을 둔다. Android, GUI, 상용 OS용이다. 그러나 "containers and microVMs dominate both instance count and resource consumption"이라고 쓴다. computer use는 microVM 계층에 둔다.
- Anthropic의 computer use 참고 구현은 VM이 아니라 container(Ubuntu + xvfb)다.
- Gemini Computer Use는 "primarily optimized for web browsers"다.

**정리**
1. computer-use·Android agent의 RL은 VM이나 emulator를 수천 개 단위로 돌린다. UI-TARS-2, ComputerRL, Qwen-CUA, CUA-Gym이 그렇다.
2. VM 하나가 크다. 메모리 4~8 GB(Android 2~5 GB 넘게, 큰 것은 40 GB), 4~10코어, 디스크 25~50 GB다. SWE sandbox는 0.5~8 GiB를 예약하고 실제로 0.2~1.6 GiB를 쓴다.
3. 운영자가 밀도 문제를 직접 쓴다.
   - Windows Agent Arena: 같은 host에서 "single digits"를 넘지 못한다.
   - OSWorld: 서버 하나에 8~16개다.
   - MobileRL: 256개에 4 TB가 들었다.
   - ComputerRL은 원인으로 CPU를 꼽는다("CPU-intensive").
4. 단 수로는 container와 microVM이 다수다(DSec). 큰 VM은 computer-use·Android·Windows 쪽의 별도 계층이다.

## 2. 실측 계획(bud05 NUMA 0)

| 종류 | 무엇을 돌리나 | 왜 |
|---|---|---|
| 데스크톱 Linux, 느린 agent | 11-22 실측(OSWorld, Claude 3.7, VM 4 GiB·4 vCPU) 그대로 | 이미 있음([mixed-node-vm 5.2](../mixed-node-vm-20261122/README.md)) |
| 데스크톱 Linux, 빠른 agent | CUA Speedrun 공개 기록(같은 OSWorld image, µs 시각, 최신 모델)을 기록 간격대로 재생 | ComputerRL이 말한 CPU 부담이 빠른 agent에서 나오는지 |
| Android | AndroidWorld emulator(Android 13 AVD)로 공개 rollout 재생. 같은 task 8개 묶음 | 크기가 다른 두 번째 종류. 묶음의 동시 burst |
| 섞기 | 데스크톱 + Android + SWE microVM을 한 노드에 | 종류가 섞일 때의 크기 차이와 간섭 |
| Windows | 뒤로. image 30 GB와 평가판 준비가 크다 | |

재는 것
- VM별 메모리: 부팅 뒤, 자라는 양, 최고점.
- CPU 시계열(1초, 가능하면 100 ms): burst의 폭과 길이.
- 같은 묶음 VM 사이 burst의 동시성.
- 무거운 동작을 시작 때 알 수 있는지.
- 30초 넘게 안 쓴 메모리.

### 2.1 Android 결과: 1 group × 8대, 30분 [실측, 11-25 06:51~07:22 UTC]

**구성**
- AndroidWorld AVD(Android 13, Pixel 6, RAM 2 GB, vCPU 4)다. GPU 없이 host 소프트웨어 렌더링(`-gpu off`)으로 돌렸다.
- bud05 NUMA 0(VM용 28코어, 56 논리 CPU)에서 lab·quiet lock을 배타로 잡았다.
- 재생한 기록은 Qwen3-VL-4B AndroidWorld rollout이다. 같은 task 인스턴스 8개를 함께 시작했다(GRPO 모양). 행동 사이 대기는 기록된 모델 응답 시간이다.
- emulator 8대가 에피소드 38개씩, 모두 304개를 돌렸다. 오류는 0이다.
- 코드: `experiments/bigvm/android_vm.py`, `android_inputs.py`. 결과: `/Serverless/agent-sandbox-cxl/bigvm/android/runs/fill-1x8`.

| 항목 | 값 |
|---|---|
| 메모리(QEMU 익명) | 부팅 직후 2.3~2.4 GiB → 30분 뒤 3.9~4.1 GiB. 시간 평균 3.5 GiB |
| CPU(프로세스 전체, emulator당 평균) | 2.26코어(설정 구간을 쉬는 값으로 바꾼 값). 그대로 재면 2.97코어 |
| 재생 중 CPU | 4.9코어. 쉬는 동안 0.43코어 |
| 순간 폭 | emulator 하나가 1초 p99 11.9코어, 최고 12~14코어(100 ms 기준 15~18코어). vCPU 몫은 최대 4코어이고 나머지는 host 렌더러다 |
| 같은 group 8대의 합 | 1초 p99 74코어 |
| 쓰는 코어당 메모리 | 1.5 GiB |

**읽는 법**
- 설정 구간(시간의 47%)은 하네스가 에피소드마다 AndroidWorld에 다시 연결하는 비용이다(약 20초, 70~85코어초). 실제 RL은 한 번만 연결하므로 기본값에서는 쉬는 값으로 바꿨다.
- 실제 RL이라면 에피소드가 이보다 촘촘하게 이어진다. 그러면 emulator당 CPU는 더 크다.
- 8대 합(p99 74코어)이 노드의 56 논리 CPU를 넘었다. 그래서 측정한 시계열은 경합으로 눌린 값이다. 실제 수요는 이보다 크다.
- **이 Android는 메모리가 아니라 CPU가 먼저 막는다.** 쓰는 코어당 1.5 GiB로, 데스크톱 VM(느린 agent 17 GiB, 빠른 agent ×0.3 6.4 GiB)이나 SWE microVM(약 8 GiB)과 반대쪽이다. GPU 없이 화면을 그리는 비용이 크고, 작은 정책 모델이라 대기가 짧기 때문이다.
- **같은 group 8대가 한 노드에 있으면 순간 74코어를 쓴다.** 노드가 96코어(192 논리 CPU)여도 group 셋이 겹치면 넘친다. 큰 코어에서도 쏠림이 생길 수 있는 입력이다.

### 2.2 측정 중 끼어든 일(기록)

- 데스크톱 fill24(빠른 agent)는 07:49 UTC에 시작했다.
- 07:55~07:58 UTC에 배치 세션이 quiet.lock 없이 bud05 NUMA 0에서 simulator 프로세스 1개(nice 19)를 돌렸다고 알려 왔다.
- 그때는 VM이 20초 간격으로 부팅하던 앞부분이다. 영향은 56 논리 CPU 중 많아야 1개 몫이다. 분석할 때 이 구간을 빼고도 값이 같은지 확인한다.
- **Android emulator가 CPU pin을 벗어났다(규칙 위반 가능성).**
  - fill-1x8(06:51~07:22 UTC)과 fill-2x8(08:45~09:26 UTC)에서 emulator를 `sched_setaffinity`로 4-31, 68-95(56 논리 CPU)에 묶었다.
  - 그런데 emulator들의 CPU 합이 초당 73~81코어였다. 하네스의 1초 기록과 따로 돈 100 ms 기록(`/proc/pid/stat`)이 같은 값을 보였다.
  - 남는 몫은 controller CPU 8개로 설명되지 않아, NUMA 1(다른 사용자) 코어에서 돌았을 가능성이 높다. 어느 CPU였는지는 확인하지 못했다.
  - 추정 원인은 GPU 없이 그리는 host 렌더러의 thread pool이 affinity를 모든 CPU로 다시 설정한 것이다. 데스크톱 QEMU는 묶은 범위 안이었다(최대 20코어). 메모리는 node 0에 묶여 있었다.
  - user systemd에는 cpuset이 위임되어 있지 않다. 그래서 다시 잴 때는 affinity 호출을 허용 CPU로 줄이는 LD_PRELOAD shim이나 root cpuset scope로 가두고, 모든 thread의 `Cpus_allowed_list`를 확인한다.

## 3. 큰 코어 simulation (v4, 고친 입력) [sim]

**v2에서 고친 것**
- **CPU 시계열의 칸 겹침**
  - 예전 입력(`analyze.py`의 `to_sim`, 첫 `android_inputs.py`)은 샘플마다 CPU 증가분을 그 시각의 정수 초 칸에 넣었다. 샘플이 늦으면 한 칸에 약 2초 몫이 들어가 순간값이 부풀었다(Android 8대 합이 초당 125코어).
  - [`vm_inputs.py`](../../../experiments/bigvm/vm_inputs.py)는 누적 CPU 시간을 1초 격자로 보간한 뒤 차분한다. 합은 그대로이고 겹침이 없다. 데스크톱 입력도 같은 방식으로 다시 만들었다.
- **Android 입력**: 1×8과 2×8 측정을 합쳐 group 3개, emulator 24대, 에피소드 920개가 되었다.
- **빠른 agent 데스크톱**: CUA Speedrun을 재생한 VM 248대다. VM당 3.4 GiB, 프로세스 전체 0.37코어, 쓰는 코어당 9.2 GiB [실측].

**배치**: sandbox 수로 2개를 뽑아 적은 쪽에 둔다. 같은 group은 퍼뜨리거나 모은다. 3 seed 평균이고, 괄호는 그 순간 다른 노드에 빈 CPU가 있던 몫이다.

**192코어(384 논리 CPU) 노드에서 넘친 CPU 수요**

| 입력 | 퍼뜨리기 CPU 75% | 퍼뜨리기 CPU 90% | 모으기 CPU 75% | 모으기 CPU 90% |
|---|---|---|---|---|
| SWE microVM(vCPU 1) | 0.00% | 0.01% | 같음(group 없음) | 같음 |
| RL group | 메모리가 먼저 막힘(CPU 31~63%) | | | |
| 데스크톱, 빠른 agent | 메모리가 먼저 막힘(논리 CPU당 8 GiB에서도 CPU 46%) | | | |
| Android | 0.05% | 1.2% (94%) | **1.6%** (100%) | **5.2~5.4%** (98%) |
| 데스크톱 + Android | 0.10% | 2.0% (87%) | **2.1%** (100%) | **6.6%** (97%) |
| 데스크톱 + Android + SWE | 0.06% | 1.8% (89%) | **1.8%** (100%) | **6.3%** (97%) |

**노드 크기별 Android**(CPU 75%)

| 노드 | 퍼뜨리기 | 모으기 | 모을 때 노드가 용량을 넘은 시간 |
|---|---|---|---|
| 32코어 | 3.8% | 18.1% | 30% |
| 64코어 | 1.3% | 8.4% | 23% |
| 96코어 | 0.50% | 5.0% | 18% |
| 192코어 | 0.05% | 1.6% | 10% |

**결론**
- 192코어에서 퍼뜨려 놓으면, 여기서 잰 어떤 workload도 CPU 75%에서 쏠림이 거의 없다(0.1% 이하). CPU 90%까지 채우면 Android가 섞인 경우에만 1~2%가 남는다.
- 같은 group을 한 노드에 모으면(locality 배치) 192코어에서도 Android가 섞인 경우 넘친 CPU가 1.6~2.1%(75%)와 5~7%(90%)다. 거의 다 그 순간 다른 노드에 빈 CPU가 있었다. 96코어에서는 5%(75%)다.
- 데스크톱 VM과 RL은 큰 노드에서도 메모리가 먼저 막힌다. 여기서 hand-off가 할 일은 CPU가 아니라 메모리 쪽(pool 용량 공유)이다.

**메모리 기준 배치(v5, 11-25 밤) [sim]**

위 결과는 sandbox 수와 CPU로 고른 배치다. 메모리가 먼저 막히는 환경에서는 메모리를 보고 고르는 배치가 더 현실적이라, 같은 입력과 같은 설정으로 두 규칙을 더 돌렸다.
- 규칙 1: 지금 쓰는 메모리가 적은 노드 2개 중 하나를 고른다.
- 규칙 2: 지금 메모리 비율과 최근 10초 CPU 비율의 합으로 고른다.
- 실행: bud04 NUMA 0에서 1,152개.

넘친 CPU 수요(논리 CPU당 DRAM 4 GiB, 퍼뜨리기, CPU 90%)

| 입력 | 노드 | sandbox 수 | 지금 CPU | 지금 메모리 | 메모리 + CPU |
|---|---|---|---|---|---|
| SWE microVM | 32코어 | 1.0% | 3.3% | **4.2%** | 3.5% |
| SWE microVM | 192코어 | 0.01% | 2.5% | **3.2%** | 2.7% |
| Android | 192코어 | 1.2% | 1.4% | 1.4% | 1.4% |
| 데스크톱 + Android | 192코어 | 2.0% | 1.9% | 2.1% | 2.1% |
| 데스크톱 + Android + SWE | 192코어 | 1.8% | 1.6% | 1.7% | 1.6% |

- **작은 SWE microVM에서는 메모리로 고르면 CPU가 쏠리고, 192코어에서도 줄지 않는다.**
  - CPU 90%에서 넘친 CPU 수요가 3.2%다. sandbox 수로 고르면 0.01%다. 넘친 몫은 모두 그 순간 다른 노드에 빈 CPU가 있었다.
  - CPU 75%에서는 0.06%로 작다.
  - 지금 CPU로 골라도 2.5%다.
  - 11-19의 설명과 같다. SWE의 메모리와 CPU는 명령마다 몇 초 단위로 튀었다 빠진다. 그래서 지금 값이 낮은 노드는 "잠깐 조용한" 노드이고, 그동안 도착한 sandbox가 그쪽으로 몰린다.
  - 노드가 커져도 줄지 않는 이유(해석): 노드가 크면 초당 도착도 그만큼 많다. 그래서 같은 조용한 순간에 몰리는 sandbox 수도 노드 크기에 비례해 늘어난다.
- **큰 VM(데스크톱 3.4 GiB, Android 3.5 GiB)에서는 메모리로 골라도 sandbox 수로 고른 것과 같다.** 차이가 0.2%p 안이다.
  - 이 VM들은 메모리가 거의 고정이다(데스크톱 CV 0.07). 그래서 지금 메모리가 곧 sandbox 수다.
  - 큰 VM의 CPU 쏠림은 배치 규칙이 아니라 넓은 burst(Android)와 group 모으기에서 온다. group을 모으면 192코어 CPU 90%에서 5.2~6.8%이고, 규칙과 관계없다.
- **거꾸로 CPU로 고르면 데스크톱 VM의 메모리가 넘친다.** 노드가 DRAM을 넘은 시간은 다음과 같다(논리 CPU당 4 GiB).
  - 지금 CPU로 고르면 32코어 26.8%, 192코어 6.4%다.
  - sandbox 수나 메모리로 고르면 32코어 6% 안팎, 192코어 0%다.
- 원자료: `experiments/bigvm/.local/v5-mem.jsonl`. `bigvm_sim.py run … --lean --rules mem-k2,memcpu-k2`로 다시 돌린다(`--rules` 옵션은 이번에 더했다).

**"큰 VM"은 메모리가 아니라 CPU burst로 재야 한다(v6, 11-26) [sim, 계산]**

사용자 지적(11-26): 이론상 큰 VM일수록 불균형이 커야 한다. 그렇지 않다면 큰 VM을 naive하게 고른 것이다.
- **이론.** VM들이 서로 독립이면, 노드 CPU 합의 상대 흔들림은 √(b ÷ 노드 평균 CPU)이다.
  - b = (VM 1초 CPU의 표준편차)² ÷ 평균 CPU이고, 단위는 코어다. VM이 한 번에 잡는 burst의 크기다.
  - 그래서 노드 코어가 2배면 같은 불균형을 내는 데 b도 2배가 필요하다.
- **입력별 b.** 데스크톱 VM은 메모리만 크고, CPU burst로는 SWE와 같은 작은 VM이다. v4·v5에서 "큰 VM"이라 부른 것이 맞지 않았다.

  | VM | 메모리 | 평균 CPU | 1초 표준편차 | b |
  |---|---|---|---|---|
  | SWE microVM(vCPU 1) | 0.36 GiB | 0.10 | 0.23 | 0.52 |
  | 데스크톱 VM | 3.4 GiB | 0.37 | 0.53 | 0.75 |
  | Android | 3.5 GiB | 2.0 | 3.1 | 4.7 |

- **이론과 sim이 맞는다.** 아래는 넘친 CPU 수요를 정규 근사 / sim으로 비교한 것이다(sandbox 수로 퍼뜨림, CPU 90%).
  - SWE: 32코어 0.57 / 1.0%, 96코어 0.04 / 0.13%, 192코어 0.00 / 0.01%
  - Android: 32코어 6.7 / 7.9%, 96코어 2.5 / 2.7%, 192코어 1.1 / 1.2%
  - sim이 조금 높은 것은 burst 꼬리가 정규분포보다 두껍기 때문이다.
- **데스크톱 VM에 CPU가 찰 만큼 메모리를 주면**(논리 CPU당 16·24·32 GiB, CXL로 늘린 경우) 이론대로 작다.
  - sandbox 수로 퍼뜨리면 CPU 90%에서 32코어 1.4%, 192코어 0.04%다.
  - 지금 CPU로 고르면 192코어에서도 1.6%로, 흔들림을 쫓아 몰린다.
  - v4·v5에서 데스크톱이 0%였던 것은 메모리가 먼저 막혀 CPU가 23~46%에 머물렀기 때문이다.
- **192코어에서 CPU 90%에 2~3%가 넘치려면 b가 약 10코어여야 한다**(계산). 예를 들어 평균 2코어를 쓰면서 1초 표준편차가 4.5코어인 VM이다.
  - SWE microVM은 vCPU 1개로 재서 burst가 1코어에서 잘렸다(최대 0.95). 실제 sandbox는 vCPU 2~8개라 b가 더 클 것이다 [추정].
  - 같은 group을 모으면 형제의 burst가 겹쳐 b가 group 크기만큼 커진다. Android를 모은 결과(192코어 90%에서 5~6%)가 그 예다.
- **이어지는 실측(11-26).** vCPU를 여러 개 준 SWE microVM의 burst 크기는 [좁힌 시나리오와 핵심 trace](../core-scenario-20261126/README.md)에서 잰다. 지금까지의 SWE 입력이 264개 중 가벼운 12개 trace였다는 것도 거기에 적었다.
- 원자료: `experiments/bigvm/.local/v6-cpufill.jsonl`. `bigvm_sim.py run inputs-v4.npz OUT 60 --lean --rules count-k2,mem-k2,cpu-k2 --drams 16,24,32 --mixes desk-fast,desk+android,desk+android+swe`.

**남은 한계**
- **Android CPU pin 이탈**: Android 측정 때 emulator가 묶어 둔 56 논리 CPU를 넘어 돌았다(초당 최대 81코어, 2.2절). 그래서 CPU 값은 56 CPU로 눌리지 않은 수요에 가깝다. 다만 측정 조건이 규칙을 어겼다. 다시 잴 때는 CPU 가두기를 고친다.
- **open-loop**: 넘친 CPU 크기만 비교한다. 처리량 변화는 직접 나오지 않는다.

## 3.0 첫 결과 (v2, 11-25, 위 v4가 대체함) [sim]

**방법**
- 실측 VM의 1초 시계열(메모리, 프로세스 전체 CPU)을 놓인 노드에 그대로 더한다. 모형은 [`experiments/footprint/imbalance.py`](../../../experiments/footprint/imbalance.py)이고, 드라이버는 [`experiments/bigvm/bigvm_sim.py`](../../../experiments/bigvm/bigvm_sim.py)다.
- 구성: 16노드, 노드 64/128/192/384 논리 CPU(SMT 기준 32/64/96/192코어), 논리 CPU당 메모리 4·8 GiB.
- 부하: 평균 CPU 사용 75%·90%가 되도록 sandbox 도착률을 맞춘다. 메모리가 95%를 넘기면 메모리 쪽 한계에서 멈춘다.
- 배치: 노드 2개를 뽑아 지금 CPU(10초) 또는 sandbox 수가 적은 쪽에 둔다. 같은 group(RL·Android의 8개)은 두 방식으로 놓는다.
  - 퍼뜨리기: 각자 배치.
  - 모으기(locality): 첫 번째가 놓인 노드에 모두 둔다. page cache와 image를 나누려는 배치다.
- 옮기기는 없다. 늦어진 명령이 다시 부하로 돌아오지 않는다(open-loop).
- 지표
  - 넘친 CPU: 노드 CPU를 넘은 수요 ÷ 전체 수요.
  - 옮길 수 있던 몫: 그중 같은 초에 다른 노드에 빈 CPU가 있던 비율.
- 입력: Android 1 group × 8대(2.1절), 데스크톱 VM ×0.3(11-22), 11-18 RL group 39개(312개)와 SWE microVM 548개(vCPU 1).

**192코어(384 논리 CPU) 노드에서 넘친 CPU**(논리 CPU당 4 GiB, 3 seed. 괄호는 옮길 수 있던 몫)

| 입력 | 배치 | CPU 75% | CPU 90% |
|---|---|---|---|
| SWE microVM | sandbox 수 2개 뽑기 | 0.00% | 0.01% |
| SWE microVM | 지금 CPU 2개 뽑기 | 0.02% | 2.5% |
| RL group | 둘 다 | 메모리가 먼저 막힘(CPU 31~63%) | – |
| Android | 퍼뜨리기(sandbox 수) | 0.10% | 1.5% (91%) |
| Android | **group 모으기** | **2.2~3.0%** (100%) | **6.0~7.2%** (98%) |
| 데스크톱 ×0.3 + Android | 퍼뜨리기 | 0.3~0.8% | 2.5~3.8% |
| 데스크톱 ×0.3 + Android | **group 모으기** | **3.1~3.4%** (100%) | **7.0~7.6%** (91%) |

노드 크기별 Android(sandbox 수 2개 뽑기, CPU 75%)

| 노드 | 퍼뜨리기 | group 모으기 | 모을 때 노드가 용량을 넘은 시간 |
|---|---|---|---|
| 32코어 | 4.7% | 20.6% | 31% |
| 64코어 | 1.5% | 9.9% | 24% |
| 96코어 | 0.62% | 6.1% | 20% |
| 192코어 | 0.10% | 2.2% | 12% |

**읽는 법**
- 좁고 가벼운 sandbox(SWE vCPU 1, RL, 데스크톱)는 192코어에서 잘 퍼뜨리면 CPU 쏠림이 거의 없다. 노드 안에서 평균이 된다.
- 넓은 burst의 큰 VM(GPU 없는 Android)은 192코어에서도 남는다. 같은 group을 모으면 특히 크다.
  - 넘친 CPU가 2~7%이고, 거의 다 그 순간 다른 노드에 빈 CPU가 있었다.
  - 같은 정의로 보면 SWE가 32~96코어에서 보인 크기(3~7%)와 비슷하다. fairsim에서는 그 크기에서 옮기기가 처리량을 +11~31% 올렸다.
- 그래서 큰 노드에서 hand-off의 자리는 두 가지다.
  - 넓고 함께 오는 burst의 workload.
  - page cache와 image를 나누려고 같은 group을 모으는 locality 배치. locality의 이득을 지키면서 CPU 쏠림을 푼다.

**한계**
- Android 입력이 group 하나(같은 task 진행)뿐이다. 2×8 측정(다른 task 두 group)으로 다시 돌린다.
- Android 측정 때 8대 합이 노드 CPU를 넘어 burst가 눌렸다. 실제 폭은 더 크다.
- open-loop라 처리량 변화는 직접 나오지 않는다. 넘친 CPU 크기만 비교한다.

## 3.1 큰 코어 simulation 계획(처음 적은 것)

- 입력: 2절 실측 시계열을 그대로 쓴다.
- 구성: 16노드 × 96·192코어(비교로 32·48). 종류별 fleet과 섞인 fleet.
- 옮기는 때: 큰 VM은 무거운 동작을 시작 때 알기 어려워, CPU를 보고 실행 중에 옮긴다.
- 비교
  - network 이동: 복사 시간이 VM 크기에 비례하고, 목적지에 VM 전체 자리가 있어야 한다.
  - pool + hand-off: 목적지 자리가 필요 없다(FM²식).
  - 옮기지 않음.
- 질문: 192코어에서도 쏠림이 생기나. 생기면 network 방식과 pool이 갈리나.
