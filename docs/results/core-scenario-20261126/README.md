# 좁힌 시나리오와 핵심 trace (2026-11-26, 진행 중. 7~8절은 같은 날 추가)

> **11-27:** 이 문서의 7~8절(운영 시각 trace와 "80 : 20" 계산)은 기록으로만 남긴다. 7절은 Copilot 기록의 시각을 호출의 시작으로 읽었는데 실제로는 끝이고, 8절의 비율은 목표가 아니다(사용자). 고른 trace·workload 묶음은 [workload-bundle-20261127](../workload-bundle-20261127/README.md), 고친 계산과 실측은 [core-trace-v2-20261126](../core-trace-v2-20261126/README.md)에 있다. 1~6절(두 수로 보는 판정, 실측 표)은 그대로 쓴다.

요청(사용자, 11-26, 원문): "이제 시나리오를 뭐랄까 실제에서도 적용가능하겠지만 우리 기법이 설 자리가 있을 만한 부분으로 좁히고 핵심 trace를 구성하자. 1. memory가 제한하는 상황 2. load imbalance가 발생하는 상황 3. 실제로 사용될 만한가 이 조건을 만족할만한 trace와 workload 그리고 실험 환경 준비를 해볼래?"

**표시**
- [실측]: bud05에서 잰 값이다.
- [계산]: 잰 값을 모형 없이 다시 센 값, 또는 정규 근사 식에 넣은 값이다.
- [sim]: 실측 입력을 넣은 simulator 결과다.
- [문헌]: 앞선 조사 문서에서 원문을 확인한 것이다. 이 문서에서 새로 연 원문은 없다.

**코드와 데이터**
- 판정 도구와 trace 정의: [`core_trace.py`](../../../experiments/core-trace/core_trace.py)
- 측정 순서: [`core_runs.sh`](../../../experiments/core-trace/core_runs.sh)
- 고정한 목록: [`core-v1.json`](../../../experiments/core-trace/core-v1.json) (원천 버전, set 정의, SWE trace 264개의 image와 guest 크기)
- sim 원자료: `experiments/bigvm/.local/v7-cua.jsonl` (git 밖)

## 0. 답

1. **우리 기법이 설 자리는 두 수로 정해진다.** workload마다 "바쁜 코어 하나당 메모리"와 "burst 크기"를 재면 된다(1절).
   - 메모리 조건: 바쁜 코어당 메모리가 host 코어당 DRAM의 1.25~2.8배 사이여야 한다. 이보다 작으면 CPU가 먼저 막힌다. 이보다 크면 CXL로 2.5배를 늘려도 CPU가 차지 않아 쏠림이 문제가 되지 않는다.
   - 쏠림 조건: burst 크기가 노드 크기에 비해 커야 한다. 넘친 CPU가 수요의 1%를 넘으려면 32 / 48 / 96 / 192코어 노드에서 burst 크기가 약 0.75 / 1.1 / 2.3 / 4.5코어 이상이어야 한다 [계산].
2. **지금까지 잰 입력 가운데 혼자서 두 조건을 다 채우는 것은 없다** [실측 입력, 계산]. 좁은 것은 쏠리지 않고, 넓은 것은 메모리가 막지 않는다(2절 표).
3. **핵심 trace는 두 계열로 잡았다.**
   - **A. computer use 혼합**: 데스크톱 session 70~80% + Android group(8개) 20~30%. 둘 다 full VM이 필요한 workload다. 데스크톱이 메모리를 채우고 Android가 넓은 burst를 낸다. 지금 가진 실측 입력으로 두 조건을 다 채운다(3.1절).
   - **B. 다언어 coding, vCPU 4~8개 microVM**: burst 크기가 vCPU 수에 비례해 커진다(vCPU 1 / 4 / 8에서 0.47 / 2.48 / 4.50 [계산, Docker profile]). microVM 실측은 대기열에 있다(3.2절).
4. **지금까지의 microVM SWE 입력은 대표성이 없었다.** 264개 가운데 root 이미지가 있던 12개만 재생했고, 그 12개는 전체보다 CPU 시간이 3.7배, 최고 메모리가 3배 작다 [계산]. 그래서 CPU 시간 순으로 고르게 뽑은 40개로 다시 잰다(4절).
5. **실험 환경은 도구와 대기열까지 준비했다.** 표본 40개의 root 이미지 빌드와 네 가지 측정(vCPU 4, 1, 8, 그리고 느린 LLM + group 8)이 bud05에서 다른 세션의 측정이 끝나면 이어서 돈다. 끝나면 변환과 판정까지 자동으로 한다(5절).
6. **운영 기록의 시각을 입히면 coding session이 두 조건을 함께 채우는 구간이 나온다(11-26 추가, 7절).** GitHub Copilot 운영 기록(평일 5일, session 28만 개)의 시각에 우리 microVM 실측의 CPU 폭을 입혔다. sandbox를 tool 사이에 1~15분 살려 두는 서비스에서 메모리가 먼저 막히고 CXL 1.2~2.4배로 CPU가 찬다. 그때 넘친 CPU는 32 / 64 / 96 / 192코어에서 4.5~4.9 / 2.4~2.7 / 1.5~1.7 / 0.5~0.8%다 [계산]. 실제 서비스의 기본 keep-alive가 5~15분이다 [문헌].
7. **시나리오의 무게를 pooling으로 옮겼다(11-26 사용자, 8절).** 같은 trace에서 DRAM만 → CXL pool → hand-off 순서로 채우면, 64코어 노드에서 늘어난 VM의 77~84%가 pool의 몫이고 16~23%가 hand-off의 몫이다 [계산]. 노드가 작으면 hand-off의 몫이 커지고(32코어 32~45%), 192코어에서는 0이다.

## 1. 세 조건을 수치로

**재는 두 수** (sandbox 1초 CPU·메모리 기록에서 낸다. CPU는 논리 CPU 기준이고, bud05는 SMT를 켜서 물리 코어 하나가 논리 CPU 둘이다.)
- **바쁜 코어당 메모리**: sandbox 평균 메모리 ÷ sandbox 평균 CPU. 노드 메모리가 다 찼을 때 CPU가 얼마나 쓰이는지를 정한다.
- **burst 크기 b**: sandbox 1초 CPU의 분산 ÷ 평균이고 단위는 코어다. sandbox들이 서로 독립이면 노드 CPU 합의 분산이 b × 평균이라, 노드의 상대 흔들림이 √(b ÷ 노드 평균 CPU)다. 같은 group을 한 노드에 모으면 group 합으로 다시 잰 값(b_group)을 쓴다.

**조건 1: 메모리가 막는다.** DRAM만 있을 때 메모리가 다 찬 시점의 CPU 사용률이 72%보다 낮아야 한다. 72%는 11-16·11-18 simulator에서 CPU 한계가 오는 사용률이다. 노드 DRAM의 90%를 sandbox가 쓴다고 두었다.

**조건 1의 뒷면: CXL로 CPU가 찬다.** 메모리를 2.5배 이하로 늘려 CPU가 80%에 닿아야 한다. 닿지 않으면 CXL은 용량만 늘리고, CPU 쏠림을 푸는 hand-off(VM 메모리를 pool에 둔 채 실행 노드만 바꾸는 것)는 할 일이 없다.

**조건 2: 쏠린다.** CPU 사용률 90%에서 넘친 CPU 수요가 평균 수요의 1% 이상이어야 한다. 정규 근사로 낸다 [계산]. 11-26 sim과 견주면 sim이 조금 높다(꼬리가 두껍다).

| burst 크기 b | 32코어 | 48코어 | 96코어 | 192코어 |
|---|---|---|---|---|
| 0.5 | 0.5% | 0.2% | 0.04% | 0.00% |
| 1.0 | 1.5% | 0.8% | 0.2% | 0.04% |
| 2.5 | 3.9% | 2.6% | 1.2% | 0.4% |
| 4.5 | 6.5% | 4.6% | 2.4% | 1.0% |
| 10 | 11.7% | 8.7% | 5.1% | 2.6% |

(CPU 90%에서 넘친 수요 ÷ 평균 수요. `core_trace.py theory`)

**조건 3: 실제로 그렇게 쓴다.** VM 종류, vCPU와 메모리 크기, agent 속도, host의 코어당 DRAM이 공개된 운영 사례 안에 있어야 한다(3절의 각 계열에 적었다).

## 2. 지금 가진 입력의 판정 [실측 입력, 계산]

입력은 11-18~25에 bud05에서 잰 sandbox별 1초 기록이다(`experiments/bigvm/.local/inputs-v4.npz`). `core_trace.py check`로 다시 낸다.

| workload | 평균 CPU | 평균 메모리 | 바쁜 코어당 메모리 | b | 조건 1 (DRAM 4 / 6 / 8 GiB/코어에서 메모리 천장의 CPU) | CXL로 CPU 80%까지 필요한 배수 | 조건 2 (넘친 CPU 1% 이상인 가장 큰 노드) |
|---|---|---|---|---|---|---|---|
| SWE microVM, vCPU 1 (12개 trace) | 0.106 | 0.41 GiB | 7.7 GiB | 0.72 | 47 / 70 / 93% | ×1.7 / ×1.1 / – | 없음 (32코어 0.95%) |
| Python RL rollout, vCPU 1 | 0.012 | 0.15 GiB | 24 GiB | 0.43 (group 0.53) | 15 / 22 / 30% | ×5.4 / ×3.6 / ×2.7 | 없음 |
| 데스크톱, 빠른 agent | 0.21 | 3.5 GiB | 33 GiB | 0.93 | 11 / 16 / 22% | ×7.3 / ×4.9 / ×3.6 | 32코어 |
| 데스크톱, 기록 속도 | 0.14 | 3.4 GiB | 48 GiB | 1.07 | 8 / 11 / 15% | ×10.7 / ×7.1 / ×5.3 | 32코어 |
| Android (GPU 없음) | 1.98 | 3.5 GiB | 3.6 GiB | 4.7 (group 22) | 101 / 152 / 202% | – (CPU가 먼저 막힘) | 192코어 |
| **SWE microVM, vCPU 1 (표본 40개, 11-26)** | 0.186 | 0.64 GiB | 6.8 GiB | 0.72 | 53 / 79 / 105% | ×1.5 / – / – | 없음 (32코어 0.93%) |
| **SWE microVM, vCPU 4 (표본 40개, 11-26)** | 0.257 | 0.69 GiB | 5.4 GiB | 2.28 | 67 / 101 / 134% | ×1.2 / – / – | 96코어 (32 / 48 / 96 / 192코어 3.6 / 2.4 / 1.0 / 0.3%) |
| **SWE microVM, vCPU 8 (표본 40개, 11-26)** | 0.287 | 0.77 GiB | 5.4 GiB | 3.71 | 67 / 101 / 134% | ×1.2 / – / – | 96코어 (5.5 / 3.9 / 1.9 / 0.75%) |
| **SWE microVM, vCPU 4, LLM 대기 ×4, group 8 (11-26)** | 0.139 | 1.30 GiB | 18.7 GiB | 2.90 (group 21.8) | 19 / 29 / 38% | ×4.2 / ×2.8 / ×2.1 | 96코어 (4.5 / 3.1 / 1.4 / 0.5%). group을 모으면 192코어 (19 / 15 / 9.3 / 5.4%) |

11-26 실측 네 행은 `core_runs.sh`의 `code-v1`, `code-v4`, `code-v8`, `code-v4-rl`이다(sandbox 232 / 249 / 168 / 72개, 30초 넘게 산 것 모두, 기다린 시간 ÷ 실행 시간 0.0%, 네 실행 모두 rc 0). `code-v4-rl`은 sandbox가 4배 오래 살아 30분에 72개(group 9개)만 돌았다. 표본이 작다.

읽는 법
- **SWE vCPU 1**은 메모리 조건의 띠 안에 있다(DRAM 4~6 GiB/코어). 그러나 burst가 1코어에서 잘려 쏠리지 않는다.
- **Python RL과 데스크톱**은 메모리가 너무 세게 막는다. CXL로 2.5배를 늘려도 CPU가 40~70%에 머문다. 여기서는 CXL 용량만 의미가 있다.
- **Android**는 burst가 넓지만, 혼자서는 CPU가 먼저 막힌다.
- **SWE vCPU 4·8(표본 40개)**은 burst 크기가 계산과 맞게 커졌다(2.28, 3.71. 계산은 2.48, 4.50). 그러나 기록된 LLM 속도(turn당 3.5초)로 쉬지 않고 재생하면 CPU를 많이 써서, 메모리는 host DRAM이 코어당 4.3 GiB 아래일 때만 먼저 막힌다. 이 재생에는 사용자 대기와 keep-alive가 없다. 운영 기록의 시각을 입히면 달라진다(7절).
- **LLM 대기를 4배로 늘린 vCPU 4**는 반대로 메모리가 세게 막는다. 평균 CPU가 0.26 → 0.14로 줄고, 오래 살아서 평균 메모리가 0.69 → 1.30 GiB로 늘었다. DRAM 8 GiB/코어에서만 띠 안이다(CXL ×2.1). burst 크기는 2.90으로 유지되고, 같은 task 8개를 한 노드에 모으면 21.8이 된다(같은 trace를 복제한 group이라 상한이다).
- 두 재생 사이, 곧 LLM 대기 ×1과 ×4 사이에 띠가 있다. 7절의 운영 시각 trace가 그 사이에 놓인다.
- 그래서 두 조건을 함께 채우려면 **메모리를 채우는 VM과 넓은 burst를 내는 VM이 한 노드에 있거나, 한 VM이 평소엔 쉬다가 가끔 넓게 써야** 한다. 앞의 것이 계열 A, 뒤의 것이 계열 B다.

## 3. 핵심 trace

### 3.1 계열 A: computer use 혼합 (데스크톱 + Android group)

| 항목 | 값 |
|---|---|
| 데스크톱 | OSWorld Ubuntu VM(QEMU/KVM, vCPU 4, 4 GiB). 동작은 CUA Speedrun 기록(HF `anonymousmypcbench/cua-speedrun-trajectories` rev `447ff4c`), image는 HF `xlangai/ubuntu_osworld` rev `a5d9c3e` |
| Android | AndroidWorld emulator(vCPU 4, 2 GB, GPU 없음). rollout은 HF `gavinlaw/androidworld-qwen3vl4b-rollouts` rev `6ee086b`, 같은 task 8개가 한 group |
| 비율 | 데스크톱 80 : Android 20(host DRAM 6~8 GiB/코어)과 70 : 30(4~6 GiB/코어). 수 기준이고, 두 VM의 메모리가 3.5 GiB로 같아 메모리 기준과 같다 |
| 손잡이 | 비율, group을 한 노드에 모으는지, agent 속도, 노드 크기 |

**조건 1과 2** [실측 입력, 계산 / sim]

| 비율 | 바쁜 코어당 메모리 | b (퍼뜨림 / group을 모음) | 메모리 천장의 CPU (DRAM 4 / 6 / 8) | CXL 배수 (80%까지) |
|---|---|---|---|---|
| 80 : 20 | 12.4 GiB | 4.5 / 15.8 | 29 / 44 / 58% | ×2.8 / ×1.8 / ×1.4 |
| 70 : 30 | 9.4 GiB | 4.9 / 17.9 | 38 / 57 / 76% | ×2.1 / ×1.4 / – |

16개 노드 sim(80 : 20, 배치는 sandbox 수 2개 뽑기)에서 넘친 CPU 수요는 아래와 같다 [sim]. "모음"은 group 8개를 한 노드에 두는 배치다. 메모리 11 GiB/코어는 DRAM 6 + CXL ×1.8, 또는 DRAM 8 + CXL ×1.4에 해당한다. sim은 메모리 종류를 구분하지 않아 CXL tax는 들어 있지 않다.

| 메모리(GiB/코어) | CPU 사용률 | 32코어 | 64코어 | 96코어 | 192코어 |
|---|---|---|---|---|---|
| 6 (DRAM만) 퍼뜨림 | 43~47% | 0.3% | 0.01% | 0.00% | 0.00% |
| 6 (DRAM만) 모음 | 43~47% | 8.1% | 1.6% | 0.8% | 0.05% |
| 8 (DRAM만) 퍼뜨림 | 58~62% | 1.2% | 0.1% | 0.06% | 0.00% |
| 11 (CXL로 늘림) 퍼뜨림 | 82~89% | 5.8% | 4.1% | 2.5% | 0.4% |
| 11 (CXL로 늘림) 모음 | 82~89% | 18.3% | 12.3% | 9.1% | 3.4% |

- DRAM만 있으면 메모리가 막아 CPU가 43~62%이고, 넘치는 CPU가 거의 없다. 이 단계에서는 hand-off가 할 일이 없다.
- CXL로 메모리를 1.4~1.8배 늘리면 CPU가 82~89%가 되고, 그때 넘침이 생긴다. 넘친 수요의 84~100%는 그 순간 다른 노드에 빈 코어가 있었다 [sim].
- 메모리 기준 배치(지금 메모리가 적은 쪽)로 바꿔도 값이 같다(5.8 → 6.4%, 2.5 → 2.5%).
- 70 : 30은 DRAM 8 GiB/코어에서 이미 CPU가 78~86%다. 넘친 CPU는 32 / 64 / 96 / 192코어에서 8.0 / 3.4 / 1.1 / 0.4%이고, 모으면 20 / 11 / 6.6 / 3.3%다.

**조건 3** [문헌, [큰 VM 문서 1절](../bigvm-20261125/README.md)]
- 데스크톱과 Android를 한 VM cluster에서 함께 돌리는 학습이 있다. UI-TARS-2는 Windows, Ubuntu, Android VM "several thousand instances"를 쓴다. MintAct(Apple)는 데스크톱 200개 이상과 Android 100개 이상을 쓴다(약 67 : 33).
- VM 크기: OSWorld 기본값 4 GB·4코어, AndroidWorld 2 GB(MobileRL은 5 GB 넘게).
- 밀도 문제를 운영자가 직접 쓴다. OSWorld는 서버 하나에 8~16개, Windows Agent Arena는 "single digits"다.
- host 코어당 DRAM: sandbox 운영자 4~8 GB, 범용 VM host 10~12 GB [문헌, [memory-first-servers](../memory-first-servers-20261125/README.md)].

**약한 곳**
- Android 입력은 GPU 없이 소프트웨어 렌더링으로 잰 것이다. GPU가 있는 emulator farm이면 burst가 작아진다.
- Android 실측은 group 3개(24대)뿐이다. b_group 22는 표본이 작다.
- 실제 farm의 데스크톱 : Android 비율은 공개된 것이 MintAct 하나다.

### 3.2 계열 B: 다언어 coding, vCPU 여러 개 microVM

| 항목 | 값 |
|---|---|
| trace | SWE-bench Multilingual 264개(GitHub `SWE-bench/experiments` `20260902_mini-v2.4.6_gemini-3-5-flash`, commit `8dcca98`). Go, Rust, Java, JS, PHP, Ruby, C |
| VM | Firecracker microVM, guest 메모리는 trace마다(2~24 GiB, 중앙값 2 GiB) |
| set | `code-v4`(vCPU 4, 기록된 LLM 대기), `code-v8`(vCPU 8), `code-v4-rl`(vCPU 4, LLM 대기 ×4, 같은 task 8개 group), `code-v1`(대조) |
| 손잡이 | vCPU 수, LLM 대기 배율(agent 속도), group 크기, 노드 크기 |

**왜 vCPU 수가 핵심인가** [계산, 10-14 Docker profile: CPU 제한 없이 264개를 잰 기록에 vCPU 상한을 씌움]

| vCPU 상한 | 평균 CPU | 1초 표준편차 | b |
|---|---|---|---|
| 1 | 0.49 | 0.48 | 0.47 |
| 2 | 0.63 | 0.85 | 1.17 |
| 4 | 0.71 | 1.33 | 2.48 |
| 8 | 0.75 | 1.84 | 4.50 |
| 16 | 0.77 | 2.28 | 6.78 |

- 일의 양은 같고, vCPU가 많을수록 같은 일을 짧고 넓게 한다. 그래서 평균 CPU는 조금만 늘고(0.49 → 0.75) b는 거의 vCPU 수만큼 커진다.
- LLM 대기를 4배로 늘리면(자체 서빙 모델의 속도. 공개 GRPO rollout은 turn당 14.5초, 이 trace는 3.5초) 평균 CPU는 0.20~0.24로 줄고 b는 0.76 / 2.96 / 5.01(vCPU 1 / 4 / 8)로 조금 더 커진다. 메모리 조건은 더 세게 서고 쏠림 조건도 유지된다.
- 264개 중 157개는 CPU 시간의 10% 이상을 4코어 넘는 폭으로 썼다(139개는 8코어 넘는 폭). 전체 CPU 시간의 93%가 그 157개에 있다.
- 주의: 이 profile은 Docker로, 낮은 clock에서, 30코어를 열어 두고 잰 것이다. 같은 trace의 CPU 시간이 microVM vCPU 1 실측의 2.3배였다(중앙값, 12개 trace의 sandbox 548개). 그래서 평균 CPU의 절대값은 microVM 실측으로 다시 낸다(5절).

**조건 3** [문헌]
- session마다 Firecracker microVM을 쓰는 서비스: E2B, Vercel Sandbox, AWS AgentCore Runtime. 학습에 Firecracker를 쓰는 예는 AgentENV다. SWE 학습은 대부분 container다(Sandman, DSec) [[workload 선정](../workload-selection-20261125/README.md)].
- 크기: E2B 기본 2 vCPU·512 MiB, Sandman 2 vCPU·8 GiB, MiniMax는 Terminal-Bench용으로 "8 vCPU / 16 GB sandbox"를 쓴다.
- 반대 쪽: Terminal-Bench 2.0의 task 설정은 우리가 재생한 85개 중 80개가 CPU 1개다(메모리 2 GiB 68개, 4 GiB 15개, 8 GiB 2개) [계산, 재생 기록의 task 설정].
- 그래서 vCPU 1은 대조로, vCPU 4를 주 설정으로, vCPU 8을 넓은 쪽 끝으로 둔다.

**약한 곳**
- microVM 실측(2절 표의 11-26 행)이 나왔다. burst 크기는 계산과 맞았고(0.72 / 2.28 / 3.71), 평균 CPU는 Docker profile보다 낮다(0.19 / 0.26 / 0.29).
- group은 같은 trace를 8번 복제한 것이라 형제가 겹치는 정도의 상한이다.
- coding sandbox를 VM으로 돌리는 것은 서비스 쪽 근거가 강하고 학습 쪽은 약하다.

### 3.3 넣지 않은 것 (대조로만 쓴다)

- **Python RL rollout(vCPU 1)**: 메모리는 막지만 burst가 좁고, CXL로도 CPU가 차지 않는다. "CXL 용량만 의미가 있는 경우"의 대조다.
- **데스크톱만**: 같은 이유다.
- **Android만**: CPU가 먼저 막힌다. 메모리 이야기가 서지 않는다.
- **SWE vCPU 1**: 11-18 설정이다. 계열 B의 대조(`code-v1`)로 남긴다.

## 4. 지금까지의 SWE microVM 입력은 12개 trace였다 [계산]

11-18부터 쓴 microVM SWE 입력(sandbox 548~620개)은 264개 trace 가운데 root 파일 시스템이 만들어져 있던 12개를 되풀이해 재생한 것이다. 그 12개는 가볍다.

| | Docker CPU 시간 (중앙값 / 평균) | 최고 메모리 (중앙값 / 평균) | 길이 (중앙값) | guest 메모리 |
|---|---|---|---|---|
| Docker 재생이 기록과 맞은 211개 | 52 / 136초 | 0.4 / 1.3 GiB | 36초 | 2~24 GiB |
| 이번 표본 40개 | 54 / 133초 | 0.3 / 1.3 GiB | 40초 | 2~24 GiB |
| 지금까지 쓴 12개 | 15 / 37초 | 0.3 / 0.4 GiB | 16초 | 모두 2 GiB |

- 지금까지의 SWE 수치(sandbox당 0.11코어, 0.41 GiB, b 0.72, "코어당 5~6 GiB 아래에서 메모리가 먼저 막힌다")는 이 12개의 값이다. 전체는 CPU도 메모리도 3~4배 크다. 둘의 비는 비슷할 수 있지만 재 봐야 안다.
- 11-18 입력은 끝까지 돈 sandbox만 남겼다. 길고 무거운 trace가 빠지는 쪽이다. 이번 변환(`core_trace.py prep`)은 30초 넘게 산 sandbox를 모두 넣는다.
- 표본은 손으로 고르지 않았다. 211개를 CPU 시간 순으로 세우고, 정한 seed로 시작점을 잡아 일정 간격으로 40개를 뽑았다(`core_trace.py sample`). 11-05 실험이 "넓은 trace를 일부러 절반 넣었다"는 지적을 받은 것을 피하려는 것이다.

## 5. 실험 환경

**도구** (`experiments/core-trace/`)

| 명령 | 하는 일 |
|---|---|
| `core_trace.py sample` | 표본 40개와 전체의 CPU 시간·메모리 분포 비교 |
| `core_trace.py build` | 표본의 root 파일 시스템을 `/Serverless/agent-sandbox-cxl/core-trace/images`에 만든다. Docker image는 이미 이 host에 있다(지우지 않는다) |
| `core_trace.py fill SET` | set 하나를 재는 `fill.py` 명령 |
| `core_trace.py prep OUT.npz label=RUN ...` | 측정 결과를 판정과 simulator 입력으로 변환 |
| `core_trace.py check / mix` | 조건 1·2 판정 (label별, 또는 섞은 비율로) |
| `core_trace.py manifest` | 원천 버전과 set 정의를 고정한 목록 |
| `core_runs.sh` | 다른 VM 실행이 끝나기를 기다렸다가 측정 잠금을 잡고, 이미지 빌드 → 네 set 측정 → 변환을 차례로 한다 |

**sandbox 하나의 기록을 재는 환경** (bud05)
- NUMA 0만 쓴다. 노드 CPU는 4-31과 SMT 짝 68-95(물리 28코어), 제어용은 0-3.
- NUMA 0의 DRAM은 126 GiB, 물리 32코어라 코어당 3.9 GiB다. sandbox 운영자의 host(4~8 GB/코어) 아래쪽 끝과 같다.
- 살아 있는 sandbox는 24개(vCPU 8은 16개)로 두어 CPU가 모자라지 않게 한다. 기다린 시간(runqueue wait)을 함께 기록해 확인한다.
- 측정 중에는 `lab.lock`과 `quiet.lock`을 단독으로 잡는다.

**대기열 (11-26 02:17 UTC 기준)**
- 다른 세션의 tax 측정이 bud05에서 돌고 있다. 끝나면 `core_runs.sh`가 시작한다.
- 순서: 이미지 빌드(약 30분) → `code-v4` → `code-v1` → `code-v8` → `code-v4-rl`(각 30분). 모두 약 2시간 30분이다.
- 끝나면 `experiments/core-trace/.local/core-v1.npz`와 `core-v1-check.json`이 생긴다.
- 11-26에 걸어 두었던 "기존 12개로 vCPU 4와 1 비교"는 이 측정으로 바꿨다. 같은 가벼운 12개를 다시 재는 것이기 때문이다.

**노드 여러 개** 
- simulator: `experiments/bigvm/bigvm_sim.py`(bud04 NUMA 0). 16개 노드, 노드 32 / 64 / 96 / 192코어, 메모리와 CPU 목표를 바꿔 돌린다. 계열 A는 `cua-80-20`, `cua-70-30`으로 넣었다. 계열 B는 실측이 나오면 넣는다.
- 실제 두 host: bud04와 bud05가 같은 CXL 장치를 나눠 쓰고, 두 host 사이 hand-off가 11-23에 통과했다. 계열 A·B의 VM을 두 host에 올려 hand-off를 켜고 끄는 실험은 아직 구동기가 없다(6절).

## 6. 남은 일과 한계

1. ~~계열 B 실측~~ 끝났다(2절 표의 11-26 네 행).
2. **계열 B의 큰 노드 sim.** 실측 입력을 `bigvm_sim.py`에 넣어 계열 A와 같은 표를 만든다.
3. **두 host 실측 구동기.** 지금 hand-off 시험은 VM 하나씩이다. 핵심 trace를 두 host에 채우고, 명령이 올 때 노드를 다시 고르는 구동기가 필요하다. QEMU(데스크톱·Android)와 Firecracker(coding) 둘 다 필요해 일이 크다.
4. **조건 1의 문턱(72%, 노드 DRAM의 90%)은 가정이다.** 문턱을 바꾸면 띠의 경계(1.25~2.8배)가 함께 움직인다.
5. **조건 2의 표는 정규 근사다.** burst 꼬리가 두꺼워 sim이 조금 높다. 판정의 1% 선도 임의로 잡은 것이다.
7. **운영 시각 trace를 실제로 재생한다.** 7절은 시각과 자원을 따로 가져와 계산으로 합쳤다. Copilot session의 turn 구조에 재생 명령을 채워 넣는 session 조립기를 만들어 microVM에서 재고, 두 host에서 pool만 / pool + hand-off를 비교해야 한다.
6. **경쟁 기법은 이 문서에서 다루지 않았다.** 메모리 조건이 서는 곳에서는 압축·중복 제거·snapshot이 같은 메모리를 놓고 경쟁한다([sandbox 메모리·CPU 실측](../sandbox-footprint-20261118/README.md) 결론 3~4).

## 7. 운영 기록에 맞춘 trace (11-26 추가)

요청(사용자, 11-26, 원문): "실제 production trace는 진짜 힘들겠지만 최대한 유사하게, 그 중에서도 우리 시나리오에 맞는 상황을 조금 더 고려해볼래?"

### 7.0 답

1. **agent session의 시각을 담은 공개 운영 기록은 GitHub Copilot coding agent 기록 하나다.** 자원 사용은 없다. 그래서 시각(session 도착, tool이 도는 때와 길이, tool 사이 대기)은 이 기록에서 가져오고, 자원(명령의 CPU 폭, sandbox 메모리)은 우리 microVM 실측에서 가져와 합쳤다. 평일 5일, session 279,223개다.
2. **두 조건이 함께 서는 상황은 sandbox를 tool 사이에 1~15분 살려 두는 서비스다.** 실제 서비스의 기본값이 5~15분이다 [문헌].
   - session 끝까지 살려 두면 메모리가 너무 세게 막는다(CXL ×3.3 이상). pause가 꼭 필요하다.
   - 15초 안에 pause하면 CPU가 먼저 막힌다. 메모리 이야기가 없다.
   - 그 사이(1~15분)에서 메모리가 먼저 막히고, CXL 1.2~2.4배로 CPU가 찬다.
3. **쏠림은 운영 시각에서도 같은 크기다.** vCPU 4개에서 burst 크기가 2.6~2.8이다. session을 실제 도착 시각대로 노드에 올리면 CPU 90%에서 넘친 CPU가 32 / 64 / 96 / 192코어에서 4.5~5.0 / 2.3~2.7 / 1.5~1.7 / 0.5~0.8%다 [계산]. 정규 근사(4.2 / – / 1.3 / 0.45%)와 맞는다.
4. **혼합 비율을 우리가 고르지 않아도 된다.** 기록 자체가 읽기·편집만 하는 가벼운 session과 build·test를 도는 무거운 session의 혼합이다(tool을 쓴 session의 72%만 실행 tool을 썼다).
5. **가장 큰 불확실성은 긴 tool 호출이다.** 실행 tool 시간의 91%가 60초 넘는 호출에 있는데, 그동안 CPU를 쓰는지는 기록에 없다. 두 가정(처음 60초만 / 처음 600초만 CPU를 쓴다)이 평균 CPU를 2.2배 바꾼다.

### 7.1 무엇을 어디서 가져오나

| 항목 | 원천 | 표시 |
|---|---|---|
| session 도착 시각, 하루 중 모양 | Copilot 기록의 첫 event 시각 | [계산] |
| tool이 도는 때와 길이 | Copilot 기록의 tool 묶음 시각과 호출별 `duration_ms` | [계산] |
| tool 종류 | 이름으로 나눔. 실행 tool은 `run_command_in_terminal`, `run_build`, `run_tests`. 나머지(파일 읽기·검색·편집)는 가벼운 tool | [계산] |
| 실행 tool의 CPU 폭 | 길이가 비슷한 재생 명령(6개 길이 구간)의 평균 코어 수에서 뽑는다. `code-v1/4/8` microVM 실측 | [실측]을 입힘 |
| 가벼운 tool의 CPU | 0.14코어. 0.3초 미만 재생 명령의 평균 | [실측]을 입힘 |
| sandbox 메모리 | 살아 있는 동안 고정. 0.7(재생 평균) / 1.0(재생 최고점 평균 0.96) / 2.8 GiB(최고점 p90) | [실측]을 입힘, 고정은 [추정] |
| keep-alive | tool이 끝나고 T초까지 메모리를 쥔다. 더 길게 쉬면 pause(메모리 0)로 본다. T = 끝까지, 900, 300, 60, 15초 | 가정 |

- 기록: GitHub `Azure/AzurePublicDataset` release `ghcp-coding-agent-2026`의 `date.2026-06-01`~`06-05` (CC-BY). SHA-256은 [workload 선정](../workload-selection-20261125/README.md)에 적은 값과 다섯 개 모두 맞았다. 논문은 arXiv 2608.00101이다(v2에서 제목이 "Agents in the Wild: Characterizing and Optimizing Coding Agents Workload at GitHub Copilot"로 바뀌었다).
- 다섯 평일을 같은 시계에 겹쳤다. 날마다 같은 모집단에서 고르게 뽑은 표본이라, 겹치면 하루 중 모양은 그대로이고 표본만 5배 두꺼워진다.
- 논문도 같은 가정으로 container 대기를 냈다. "we define and estimate idle time from the perspective of each resource, assuming tool execution occurs inside sandbox containers"(v1 9.1절) [문헌].
- 재생 명령의 CPU 폭 [실측, `cmdtable.py`]

  | 명령 길이 | vCPU 1 | vCPU 4 | vCPU 8 |
  |---|---|---|---|
  | 0.3초 미만 | 0.14 | 0.14 | 0.15 |
  | 0.3~1초 | 0.51 | 0.67 | 0.68 |
  | 1~3초 | 0.75 | 1.21 | 1.31 |
  | 3~10초 | 0.85 | 2.14 | 2.75 |
  | 10~30초 | 0.73 | 1.31 | 1.97 |
  | 30초 이상 | 0.93 | 2.80 | 3.02 |

  (길이로 가중한 평균 코어 수. 재생은 명령을 60초에서 끊어 30초 이상 구간의 표본이 19 / 50 / 4개뿐이다.)

### 7.2 운영 기록의 모양 [계산, 평일 5일]

| 항목 | 값 |
|---|---|
| session | 279,223개. tool을 한 번이라도 쓴 것 189,608개(68%), 실행 tool을 쓴 것 136,491개 |
| session 길이(첫 event~마지막 event) | 중앙값 1,126초(19분), 평균 5,812초(97분), p90 16,750초(4.7시간) |
| tool이 도는 시간 ÷ session 길이 | 모든 tool 10.1%, 실행 tool 8.4% |
| 실행 tool 호출 | 172만 번. 길이 중앙값 1.2초, p90 30초, p99 469초 |
| 긴 호출의 몫 | 실행 tool 시간의 91%가 60초 넘는 호출, 75%가 600초 넘는 호출 |
| 하루 중 모양 | 가장 바쁜 4시간이 UTC 9시와 12~14시. 그때 살아 있는 sandbox는 하루 평균의 1.6배 |

- 논문의 값과 맞는다. "terminal commands have a median duration of 0.51 s but a P99 of 514 s", "the longest 1% of calls account for 68.6% of total tool time" [문헌]. 6월 2일의 `run_command_in_terminal`은 중앙값 0.40초, p99 473초였다 [계산].
- 논문은 turn 안 대기가 P50 5.8초, P95 46초이고 turn 사이가 P50 241초, P95 5,575초라고 쓴다. "Intra-turn idle periods are typically too short to justify sleeping containers" [문헌]. 이 대기 동안 쥐고 있는 메모리가 CXL로 내릴 대상이다.

### 7.3 조건 1: 메모리가 막는가 [계산]

가장 바쁜 4시간, vCPU 4개의 CPU 폭, sandbox당 1.0 GiB다. 값은 DRAM 4 / 6 / 8 GiB/코어 순서다.

| keep-alive | 바쁜 때 살아 있는 sandbox | 긴 호출 60초 가정: 평균 CPU | 메모리 천장의 CPU | CXL 배수 | 긴 호출 600초 가정: 평균 CPU | 메모리 천장의 CPU | CXL 배수 |
|---|---|---|---|---|---|---|---|
| 끝까지 | 20,460 | 0.030 | 5 / 8 / 11% | ×15 / 10 / 7.4 | 0.066 | 12 / 18 / 24% | ×6.7 / 4.5 / 3.3 |
| 900초 | 7,484 | 0.084 | 15 / 23 / 30% | ×5.3 / 3.5 / 2.6 | 0.186 | **33 / 50 / 67%** | **×2.4 / 1.6 / 1.2** |
| 300초 | 5,126 | 0.125 | 23 / **34 / 45%** | ×3.5 / **2.4 / 1.8** | 0.276 | **50** / 74 / 99% | **×1.6** / 1.1 / – |
| 60초 | 3,144 | 0.204 | **37 / 55** / 74% | **×2.2 / 1.5** / 1.1 | 0.450 | 81 / 121 / 162% | CPU가 먼저 |
| 15초 | 2,284 | 0.281 | **51** / 76 / 101% | **×1.6** / 1.1 / – | 0.619 | 111% 이상 | CPU가 먼저 |

- 굵은 칸이 띠 안이다(DRAM만으로는 CPU 72% 아래, CXL 2.5배 이하로 80%).
- sandbox가 2.8 GiB이면 띠가 짧은 keep-alive 쪽으로 옮겨 간다. 긴 호출 600초 가정에서 60초가 ×2.8 / 1.8 / 1.4, 15초가 ×2.0 / 1.3 / 1.0이다.
- vCPU 1개의 폭을 입히면 평균 CPU가 0.05~0.07로 떨어져 CXL 3배 이상이 필요하다. vCPU 8개는 4개와 비슷하다(300초·60초 가정에서 ×3.0 / 2.0 / 1.5).
- **실제 서비스의 keep-alive** [문헌, 11-26 공식 문서 확인]

  | 서비스 | 기본값 | sandbox 크기 |
  |---|---|---|
  | E2B | 5분(생성부터, 지나면 kill). pause는 RAM 1 GiB당 약 4초, resume 약 1초 | – |
  | AWS AgentCore Runtime | idle 15분, 최대 8시간 | microVM |
  | Vercel Sandbox | 5분 | 기본 2 vCPU, vCPU당 2 GB |
  | Daytona | 15분 뒤 정지(메모리 사라짐). pause를 지원하는 종류는 60분 뒤 pause | 기본 1 vCPU·1 GB |
  | GitHub Codespaces | idle 30분 | – |
  | Claude Code on the web | "a few minutes" 뒤 pause | 4 vCPU·16 GB |
  | GitHub Copilot cloud agent | session 최대 59분 | Actions runner 2 CPU·8 GB(private), 4 CPU·16 GB(public) |

  기본값이 5~15분에 모여 있어, 위 표의 300~900초 행이 운영에 가깝다. vCPU 4개도 운영 크기 안이다.

### 7.4 조건 2: 쏠리는가 [계산]

session을 도착 시각 순서로 노드에 올렸다. 노드 2개를 뽑아 살아 있는 sandbox가 적은 쪽에 둔다. 가장 바쁜 4시간의 1초 단위 노드 CPU를 본다. 노드 수는 CPU 목표에 맞게 정했다. vCPU 4개, keep-alive 900초, 긴 호출 600초 가정이다.

| 노드 | CPU 목표 80%: 넘친 CPU | 넘친 노드에서 돈 수요 | CPU 목표 90%: 넘친 CPU | 넘친 노드에서 돈 수요 | 그때 다른 노드에 빈 코어 | 메모리(GiB/코어, 평균 / p99 노드) |
|---|---|---|---|---|---|---|
| 32코어 × 24~27대 | 2.4% | 23%, 평균 1.13배 | 5.0% | 39%, 1.16배 | 99% | 9.7 / 10.9 |
| 64코어 × 12~14대 | 0.9% | 13%, 1.08배 | 2.5% | 30%, 1.10배 | 98% | 9.7 / 10.5 |
| 96코어 × 8~9대 | 0.25% | 5%, 1.05배 | 1.7% | 26%, 1.08배 | 97% | 9.7 / 10.4 |
| 192코어 × 4대 | 0.02% | 2%, 1.03배 | 0.7% | 16%, 1.05배 | 92% | 9.7 / 10.2 |

- "넘친 노드에서 돈 수요"는 수요가 노드 코어를 넘은 노드·초에 떨어진 CPU 수요의 몫과, 그때 수요 ÷ 코어의 평균이다.
- 다른 가정에서도 비슷하다. keep-alive 300초·긴 호출 60초는 90%에서 4.7 / 2.5 / 1.7 / 0.8%, vCPU 8개는 5.5 / 2.9 / 2.2 / 1.0%다.
- vCPU 1개의 폭이면 burst 크기가 0.85~0.96이고, 32코어에서만 1.2~1.4%다 [계산, 정규 근사].
- sandbox 크기를 모두 같게 두었는데도 p99 노드의 메모리가 평균보다 5~12% 많다. 살아 있는 수가 노드마다 다르기 때문이다.

### 7.5 우리 시나리오에 맞는 상황과 안 맞는 상황

| 상황 | 맞는가 | 이유 |
|---|---|---|
| tool 사이에 1~15분 살려 두는 coding session 서비스 | **맞다** | pause하기엔 짧은 대기가 DRAM을 쥔다. CXL 1.2~2.4배로 CPU가 찬다 |
| sandbox가 vCPU 4개 이상 | **맞다** | burst 크기 2.6~3.3. vCPU 1개면 쏠림이 없다 |
| 노드 96코어 이하, CPU 목표 80~90% | **맞다** | 넘친 CPU 1% 이상 |
| 하루 중 바쁜 4시간 | **맞다** | 용량은 이때에 맞춘다. 나머지 시간은 평균의 0.6배라 여유가 있다 |
| session 끝까지 살려 두기, 또는 큰 sandbox에 긴 keep-alive | 용량만 | CXL 3배 이상이 필요하다. pause·snapshot의 몫이다 |
| 15초 안에 pause(학습용 AgentENV식) | 안 맞다 | CPU가 먼저 막힌다 |
| 192코어 노드 | 용량만 | 넘친 CPU 1% 미만 |

### 7.6 한계

- **자원은 운영 값이 아니다.** CPU 폭은 길이로 맞춘 재생 명령에서, 메모리는 고정값에서 왔다. 운영 sandbox의 메모리와 CPU를 담은 공개 기록은 없다.
- **긴 호출의 CPU를 모른다.** 60초와 600초 가정 사이에서 띠가 keep-alive 한 칸씩 옮겨 간다. 기록에는 6일 가까이 이어진 호출도 있다(멈춘 호출이나 서버 실행으로 보인다).
- **tool이 사용자 기기에서 돈 기록이 섞여 있다.** 논문은 "Tools may execute directly on the user's workspace or within isolated sandbox environments"라고 쓴다. 길이는 그 기기의 코어 수로 잰 값이다.
- **비기업 사용자의 한 주(2026-06-01~05)다.**
- **노드 계산은 유체 근사다.** 밀린 일이 다음 초로 넘어가지 않는다. pause한 sandbox는 같은 노드에서 다시 깬다고 보았다. CXL tax는 넣지 않았다.
- **192코어는 노드가 2~5대뿐이다.**
- **computer use 혼합(3.1절)에는 운영 시각 기록이 없다.** 그쪽은 공개 benchmark 기록의 시각 그대로다.

### 7.7 다시 내는 법

```
# bud04, 받은 파일과 코드를 다른 디렉터리에 둔다. 압축은 풀지 않고 stream으로 읽는다.
python3 copilot_prep.py RAW/date.2026-06-02.tar.gz OUT/day0602.npz --names OUT/names0602.tsv
python  cmdtable.py replay-cmds.npz swe4=RUNS/code-v4/sim.npz swe1=RUNS/code-v1/sim.npz swe8=RUNS/code-v8/sim.npz
python3 copilot_check.py two   DAY1.npz,...,DAY5.npz replay-cmds.npz swe4 --long 60,600 --hold inf,900,300,60,15
python3 copilot_check.py nodes DAY1.npz,...,DAY5.npz replay-cmds.npz swe4 --long 600 --hold 900 --mem 1 --util 0.5,...,0.95
```

결과 원본은 `experiments/core-trace/.local/copilot/`(git 밖)과 bud04 `/Serverless/ijkim-vnode-sim/copilot-20261126/out/`에 있다.

## 8. 고쳐 쓴 시나리오: 대부분은 CXL pooling, 나머지는 hand-off (11-26)

요청(사용자, 11-26, 원문): "그러면 시나리오를 이렇게 고쳐쓰자. 대부분(80%)의 경우 CXL pooling으로 풀고 나머지 20% 정도를 hand off로 해결. 그래도 이 handoff 파트를 버리기에는 아까울꺼 같어, pooling 쪽을 조금 더 강조하자"

### 8.0 한 문단으로

agent sandbox VM은 tool 사이 대기 동안 메모리만 쥐고 있어서, 서버는 CPU가 절반쯤 놀 때 메모리가 먼저 찬다. 여러 서버가 같이 쓰는 CXL pool에 쉬는 상태를 내려 두면 같은 서버에 VM을 1.2~2.6배 넣을 수 있다(DRAM 4~8 GiB/코어, 8.1의 "DRAM만" 대 "+ pool"). 이것이 이득의 대부분(약 80%)이다. VM을 그만큼 넣으면 CPU가 차면서 가끔 한 노드만 넘친다. 그때 VM의 메모리는 이미 pool에 있으므로, 무거운 명령이 시작될 때 실행 노드만 바꾸는 hand-off로 나머지(약 20%)를 받는다. hand-off는 pool이 있어야만 싸게 되는 두 번째 단계다.

### 8.1 80 : 20이 나오는 계산 [계산, 7절의 운영 시각 trace]

세 지점의 CPU 사용률을 잰다. 넘친 CPU가 수요의 1%를 넘지 않는 선까지 채운다고 둔다.

1. **DRAM만**: 메모리 천장에서 멈춘다.
2. **+ CXL pool**: 메모리를 풀어, 넘친 CPU가 1%가 되는 사용률까지 채운다.
3. **+ hand-off**: 넘친 수요의 97~99%가 그 순간 다른 노드에 빈 코어가 있으므로 90%까지 채운다(90%를 운영 상한으로 두었다).

vCPU 4개, keep-alive 900초, 긴 호출 600초 가정, sandbox 1 GiB다.

| 노드 | DRAM/코어 | DRAM만 | + pool | + hand-off | pool의 몫 : hand-off의 몫 | 필요한 메모리(DRAM의 배수) |
|---|---|---|---|---|---|---|
| 32코어 | 4 GiB | 33% | 72% | 90% | 68 : 32 | ×2.7 |
| 32코어 | 6 GiB | 50% | 72% | 90% | 55 : 45 | ×1.8 |
| **64코어** | **4 GiB** | 33% | 81% | 90% | **84 : 16** | ×2.7 |
| **64코어** | **6 GiB** | 50% | 81% | 90% | **77 : 23** | ×1.8 |
| 64코어 | 8 GiB | 67% | 81% | 90% | 61 : 39 | ×1.35 |
| 96코어 | 4 GiB | 33% | 86% | 90% | 93 : 7 | ×2.7 |
| 96코어 | 6 GiB | 50% | 86% | 90% | 90 : 10 | ×1.8 |
| 96코어 | 8 GiB | 67% | 86% | 90% | 83 : 17 | ×1.35 |
| 192코어 | 6 GiB | 50% | 90% | 90% | 100 : 0 | ×1.8 |

- 몫은 늘어난 CPU 사용률(= 같은 서버에 더 넣은 VM)을 나눈 것이다.
- **80 : 20은 64코어 노드, DRAM 4~6 GiB/코어의 값이다.** 노드가 작으면 hand-off의 몫이 커지고(32코어 32~45%), 크면 줄어든다(96코어 7~17%, 192코어 0).
- 다른 가정에서도 64코어는 같은 자리다. keep-alive 300초·긴 호출 600초·DRAM 4는 80 : 20, keep-alive 300초·긴 호출 60초·DRAM 8은 84 : 16, vCPU 8개·DRAM 4는 79 : 21이다.
- 11-25 simulator(다른 입력: Docker 재생, DRAM 2 + CXL 2 GiB/코어)도 같은 쪽이다. CXL 용량이 ×1.97~2.38, 그 위에 hand-off가 +6~31%라, 몫으로 바꾸면 32 / 48 / 96 / 192코어에서 65 : 35 / 71 : 29 / 83 : 17 / 89 : 11이다 [sim, [expander 대 pool](../expander-vs-pool-20261125/README.md) 4.2절에서 계산].
- 시간으로 봐도 비슷하다. pool만 쓰고 CPU 80~85%로 돌리면, 64코어 노드에서 CPU 수요의 13~21%가 넘친 노드에서 돈다(7.4절). hand-off가 맡는 것이 이 부분이다.

### 8.2 pooling이 하는 일 (강조할 것)

1. **용량.** DRAM만으로는 CPU가 33~67%에서 멈춘다. pool로 81~86%까지 간다 [계산, 8.1].
2. **쉬는 상태를 내려도 느려지지 않는다.** step이 끝날 때 guest의 DRAM node를 CXL로 비우면, VM이 DRAM에 쥐는 양이 시간 평균 0.609 → 0.238 GiB로 61% 준다(자동 tiering보다 41% 적다). 무거운 명령은 자동 tiering 대비 +2.7%이고, 한 trace를 빼면 +0.5~1.9%다 [실측 25개 trace 한 번씩, [step 끝 demotion](../pv-demote-20261125/campaign/README.md)].
3. **pause가 못 받는 대기를 받는다.** turn 안 대기는 P50 5.8초, P95 46초다. E2B의 pause는 RAM 1 GiB당 약 4초다 [문헌]. 운영 서비스는 5~15분을 그냥 살려 둔다. 그동안 쥔 DRAM이 pool로 간다.
4. **노드 사이 메모리 쏠림을 받는다.** 노드마다 CXL을 따로 붙이면 가장 찬 노드에 맞춰야 한다. sandbox 크기가 모두 같아도 p99 노드가 평균보다 5~12% 많고(7.4절), 크기가 제각각인 SWE 입력에서는 노드마다 남길 여유 22~31%를 pool이 6~8%로 받았다 [sim 11-19, [배치 불균형](../placement-imbalance-20261119/README.md)].
5. **hand-off의 전제다.** VM의 메모리와 주소 변환표(EPT, guest 주소를 host 주소로 바꾸는 표)가 pool에 있어 옮길 메모리가 없다. network로 옮기려면 목적지에 VM 전체가 들어갈 자리가 있어야 하는데, 메모리가 빠듯한 구성에서는 그 자리가 없어 이득이 +4~10%에 그쳤다 [sim 11-25].

### 8.3 hand-off가 맡는 나머지

- **마지막 구간이다.** pool만으로 닿는 사용률(72~86%)에서 90%까지다. 노드가 작을수록 크다.
- **넘친 노드에서 도는 명령을 줄인다.** pool만 쓰고 CPU 80%로 돌려도 32 / 64 / 96코어에서 수요의 23 / 13 / 5%가 넘친 노드에서 돈다(7.4절).
- **비용이 VM 크기와 무관하다.** 실제 두 host에서 VM 정지가 3.3~4.8 ms였다 [실측 11-23·24].
- **버리지 않는 이유.** pool을 깔면 hand-off에 드는 추가 장치가 없다. 그리고 작은 노드나 vCPU가 많은 VM에서는 몫이 20%를 넘는다.

### 8.4 이 시나리오의 약한 곳

- **pool과 노드별 CXL expander의 용량 이득은 같다.** 옮기지 않으면 처리량 차이가 0~3%였다 [sim 11-25]. pool이어야 하는 이유는 8.2의 4와 5뿐이다. 4를 실제 크기 분포로 더 세게 보여야 한다.
- **용량의 경쟁자가 그대로 있다.** 압축, 중복 제거, snapshot이 같은 메모리를 놓고 다툰다(6절 6번).
- **80 : 20은 가정에 민감하다.** 긴 호출의 CPU, sandbox 메모리, 넘침 1% 선, 상한 90%가 모두 가정이다. 노드 크기에 따라 55 : 45에서 100 : 0까지 움직인다.
- **모두 계산이다.** 운영 시각 trace를 실제 두 host에 올려 pool만 / pool + hand-off를 잰 값이 없다.
