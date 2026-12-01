# trace: 실제 image 기반 workload와 실행 도구

이 디렉토리는 실장비 실험에 쓰는 workload를 만들고, 실행하고, 분석하는 도구를 모은다. 2026-11-30에 구성을 정했다.

## 1. 원칙

| 규칙 | 내용 |
|---|---|
| 실제 image만 쓴다 | 명령은 모두 실제 image 안에서 실제로 실행한다. 흉내 부하(CPU·RSS 재생)는 쓰지 않는다. 데스크톱·브라우저·Android는 실제 앱으로 돌 수 있을 때까지 뺀다. |
| 시간 모양은 실서비스 trace를 따른다 [가정] | 세션 길이, turn 수, turn 사이 사용자 쉼은 Azure의 GitHub Copilot agent trace 분포에서 가져온다. |
| VM 크기는 가정으로 정하고 표시한다 [가정] | vCPU 수와 guest 크기는 벤치마크 선언값이 아니라 아래 규칙으로 정한다. |
| 수용은 메모리로 정한다 | VM을 만들기 전에 host의 실제 빈 DRAM(예비분 제외)을 본다. 자리가 없으면 세션은 줄을 서서 기다린다. |
| 작업 종류가 아니라 특성으로 나눈다 | vCPU 규칙은 명령이 실제로 몇 코어까지 퍼졌는지(실측)로 정한다. |

## 2. 재료

| 재료 | 출처 | image | 내용 |
|---|---|---|---|
| coding | SWE-bench Multilingual, mini-SWE-agent trajectory 129개(저장소 21개) | 저장소마다 instance image 1개(ext4) | 한 세션은 한 저장소에 머물며 그 저장소의 trace를 차례로 이어 간다. |
| RL | 같은 SWE image에서 돈 RL rollout group(8개 복제) | SWE image | 동기 RL step처럼 10분마다 2 group이 함께 도착한다. |
| Terminal-Bench 2.0 | Terminus2(Claude Opus 4.6, Kimi K2.5) 리더보드 trajectory | tb2 image(ext4) | 네트워크 설치(apt/pip/npm/curl/wget)가 없는 trace만 쓴다. 빌드가 무거운 fix-ocaml-gc를 포함한다. |
| 세션 시간 모양 | AzurePublicDataset `ghcp-coding-agent-2026`(2026-06-06 하루치, 세션 10,674개) | 해당 없음 | 시간 정보만 있다. CPU·메모리·명령은 없다. |

**빠진 것.** `apt-get install`이나 `pip install`로 시작하는 Terminal-Bench trace는 microVM에 네트워크가 없어 설치가 실패하므로 뺐다. 2026-11-30 1차 실행에서 rc 100·127·255가 났다.

## 3. 규칙 [가정]

| 항목 | 규칙 | 근거 |
|---|---|---|
| vCPU | coding·RL: 해당 저장소의 명령이 vCPU 8 실행에서 3코어 이상 퍼졌으면 8, 아니면 2. Terminal-Bench: 녹화에서 명령 하나가 CPU 30초 이상이면 8, 아니면 선언값(1) | 2026-11-30 1차 실행(85대, 모두 vCPU 8)의 저장소별 최대 명령 폭. 퍼지는 저장소 10곳, 그 밖 11곳 |
| guest 크기 | coding 6 GiB(실측 최대 4.7 GiB), RL·Terminal-Bench 2 GiB | 2026-11-30 실측 |
| CXL pool 모양 | guest node 0 = 고정 비율 pool 상한 × 배율(`--cap-scale`). 배율 1이면 coding 1.5 GiB, RL 0.875 GiB, Terminal-Bench 0.625 GiB. 나머지는 공유 CXL node | 같은 workload의 DRAM 전용 실행 기록으로 `capacity.py`를 돌려 가장 많이 들어가는 배율을 고른다. 11-30 고정 대수 실행(149대)은 2, Azure 모양 trace는 1 |
| DRAM 전용 모양 | guest node 0 = guest 전체, CXL node는 128 MiB | 비교 기준 |
| 수용 | 빈 DRAM ≥ VM 요구량 + host당 예비(12 또는 16 GiB)일 때만 만든다 | 실행 중인 VM이 커질 몫 |

## 4. coding 세션 만드는 법 (`long_trace.py`)

1. Azure trace에서 세션 하나를 뽑는다. 세션은 turn 목록이고, turn마다 도구 호출 수와 그 앞의 사용자 쉼 시간이 있다.
2. 저장소 하나를 고르고, 그 저장소 trace의 명령을 차례로 꺼낸다.
3. turn 하나는 그 turn의 도구 호출 수만큼 명령을 실행한다. 명령 사이에는 녹화된 LLM 대기를 둔다.
4. 두 번째 turn부터는 첫 명령 앞에 Azure의 사용자 쉼 시간을 둔다. 이 동안 VM은 메모리를 들고 쉰다.
5. 세션은 Poisson 과정으로 도착하고, trace 끝 시각에서 자른다.

명령은 세션마다 하나의 묶음 파일(shell blob)에 담고, 각 행은 그 파일 안의 위치로 명령을 가리킨다.

## 5. trace

### 5.1 11-30 trace (`wt48/long`): 너무 가벼웠다

| 항목 | 값 |
|---|---|
| 길이 | 120분(도착은 105분 동안) |
| 세션 | coding 1,386개(분당 13.3개), RL 22 group(176대), Terminal-Bench 31개 |
| 명목상 동시 VM [계산] | 45~90분 구간에 220~238대 |
| coding 세션 길이 [계산] | 중앙값 4.5분, 상위 10% 40분, 최장 109분 |
| coding VM 시간 중 사용자 쉼 | 76% (Azure 실측 82%) |
| 슬롯 | 373개(coding 300, RL 64, Terminal-Bench 9). 슬롯은 동시 실행 상한일 뿐이고, 실제 동시 수는 메모리 수용이 정한다 |
| CXL | 64 GiB 공유 영역(dcdctl tag 2ff17dc1…) = guest 데이터 52 GiB + VM별 EPT·상태표 6 lane(12 GiB) |
| 반복 | coding 명령은 저장소 안에서 평균 5.7번 반복된다(서로 다른 trace 129개). RL group은 15개를 돌려 쓴다 |

명목상 수치는 모든 세션이 도착하자마자 시작하고, 명령마다 녹화 대기 + 3초가 걸린다고 본 값이다(`nominal.py`).

12-01 DRAM 전용으로 52분 돌리고 멈췄다 [실측]. host당 실행 중 VM 최대 100~124대, DRAM 최대 79~81 GiB(VM용 한도 약 113 GiB), 바쁜 코어 평균 3.1~3.6개, 메모리 대기 0건. Azure 모양 세션은 VM 시간의 75%가 사용자 쉼이라 VM당 DRAM이 약 0.6 GiB이고 CPU를 거의 안 쓴다. 이 부하에서는 DRAM만으로 충분해서 pool·hand-off가 줄일 것이 없다. 같은 기록으로 `capacity.py`를 돌리면 node 0 상한 배율 2에서 CXL 이득은 +1%, 배율 1에서 +15%다 [계산].

### 5.2 12-01 trace (`wt48/long2`)

| 항목 | 값 |
|---|---|
| 생성 | `long_trace.py ... --minutes 120 --arrive-minutes 105 --coding-concurrency 300 --rl-groups-per-step 4 --tb-every-s 100 --reserve-gib 16 --cap-scale 1 --slots coding8=200,coding2=200,rl=6,tb8=3,tb1=9` |
| 세션 | coding 2,431개(분당 23.5개), RL 44 group(352대), Terminal-Bench 56개 |
| 명목상 동시 VM [계산] | 45~75분에 392~462대, 최대 465대 |
| 도착률 [가정] | DRAM 전용(약 360대 [계산])은 넘고 pool(약 410대 [계산])은 대체로 감당하도록 정했다 |
| 슬롯 | 508개(coding 400, RL 96, Terminal-Bench 12) |
| CXL | 64 GiB = guest 데이터 48 GiB + VM별 EPT·상태표 8 lane(16 GiB) |
| 수용 예비 | host당 16 GiB |
| 반복 | coding 명령은 서로 다른 7,279개가 평균 10.2번 반복된다. RL group은 13개를 돌려 쓴다 |

### 5.3 12-01 섞은 trace (`mix_trace.py`, `wt48/mix2`·bud04 `metal-mix1`)

12-01 trace는 사람이 붙은 세션뿐이라 CPU가 놀았고, hand-off가 할 일이 없었다. 그래서 세션을 작업 종류가 아니라 "VM 시간 중 명령을 실행하는 비율"로 나눠 섞었다. 목표는 DRAM 전용이 약 2시간 걸리는 정해진 일감이다.

| 세션 종류 | 만드는 법 | 실측 특성 | 맡는 단계 |
|---|---|---|---|
| 사람이 붙은 세션 (human) | Azure 세션 뼈대 + SWE 명령, 30분에서 자름 [가정] | 명령 실행 3%, VM당 0.02~0.07코어 | 메모리가 VM 수를 막는다, CXL이 늘린다 |
| 사람 없는 세션 (auto) | 한 저장소의 SWE trajectory 1~6개를 녹화된 LLM 대기로 이어 붙임 | 명령 실행 11~20%, vCPU 8이면 VM당 0.41코어 | hand-off가 CPU 불균형을 받는다 |
| RL group | 형제 8대를 10분마다 함께 시작 [가정: 학습과 서비스가 같은 cluster] | 형제가 한 host에 모인다, 옮기지 않는다 | pool이 메모리 불균형을 받는다 |
| Terminal-Bench | 네트워크 설치 없는 Terminus-2 trajectory | 빌드가 무거운 fix-ocaml-gc 포함 | CPU burst |

| 항목 | 2-host (`wt48/mix2`) | 1-host (bud04 `metal-mix1`) |
|---|---|---|
| 생성 | `mix_trace.py ... --shares human=0.5,auto=0.32,rl=0.15,terminal=0.03 --load 1.6 --arrive-minutes 58 --seed 12 --hosts 2` | 같음, `--hosts 1` |
| 세션 | human 1,228, auto 434, RL 30 group, TB 116 | human 598, auto 216, RL 12 group, TB 67 |
| 도착 | 58분 동안 Poisson. 메모리 수요 = DRAM 전용 용량의 1.6배 [가정] | 같음 |
| 끝나는 시간 [계산, 경합 없음] | DRAM 전용 120분, pool(용량 1.2배 가정) 104분 | 119분, 106분 |
| 슬롯 | 410 (lane 7개, CXL 데이터 50 GiB) | 214 |
| 반복 | 서로 다른 trace 151개에서 명령 129,299행 | 65,618행 |

- 용량: DRAM 전용 실행이 막힌 순간 VM DRAM 합은 host당 약 90 GiB였다(12-01 long2, 11-30 wide150 [실측]). 비율과 도착률은 이 값과 종류별 VM당 DRAM [실측]으로 정했다.
- 섞는 비율(사람 50 : 사람 없음 32 : RL 15 : TB 3, 동시 VM 기준)은 가정이다. 사람 없는 세션 비중은 pool 실행의 host당 바쁜 코어가 11-30 wide150 실행(평균 11~15코어, 32코어 넘는 시간 14~22%, 반대 host가 받을 수 있는 초과분 37% [실측])과 비슷해지도록 골랐다.
- 1-host 판은 bud04 한 대에서 CXL 없이(`--one-host --memory dram`) DRAM 전용 시간을 확인하는 용도다.

## 6. 실행

실행기는 `harness/trace-replay`의 `--sessions steady`에 manifest의 `steady.queue: true`를 더한 "정해진 일감" 방식이다(branch `wide-queue`).

- 처음에는 VM이 없다. 각 슬롯은 자기 모양의 줄에서 다음 세션을 꺼내 도착 시각까지 기다린다.
- 메모리 수용이 되면 snapshot template으로 VM을 만들어 세션을 돌리고, 끝나면 지운다.
- 줄이 비면 그 슬롯은 멈춘다. 모든 슬롯이 멈추면 실행이 끝난다. `--duration`은 상한이다.

`physical/run.sh LABEL MANIFEST POLICY DURATION_S`로 실행하고, `physical/chain.sh`가 아래 세 실행을 차례로 돌린다(각 상한 3시간). build root는 `/Serverless/agent-sandbox-cxl/wt48/long2`(bud05)와 `/Serverless/agent-sandbox-cxl/metal-long2`(bud04)다(11-30 trace는 `long`, `metal-long`).

| 실행 | manifest | 정책 |
|---|---|---|
| DRAM 전용 | `long-dram.json` | static(이동 없음) |
| CXL pool | `long-pool.json` | static |
| CXL pool + hand-off | `long-pool.json` | adaptive: 명령이 무겁고, 출발 host의 vCPU 대기가 문턱을 넘고, 도착 host가 한가할 때 노드 간 context switch |

## 7. 분석

| 스크립트 | 내용 |
|---|---|
| `long_analyze.py` | 실행끼리 비교: 끝나는 시간, 세션 줄 서기와 완료 시간, 같은 명령의 실행 시간 비율, host별 메모리·CPU·vCPU 대기, hand-off 횟수, 명령 시간 초과(240초) |
| `wide_analyze.py`, `wide_overflow.py` | host별 수요 코어, 32코어 초과 시간, VM별 burst 크기, 명령 폭 |
| `capacity.py` | DRAM 전용 실행의 VM별 DRAM 기록으로, DRAM만 쓸 때와 CXL을 더했을 때 들어가는 VM 수 [계산] |
| `tax.py` | 같은 명령의 CPU 시간 비율(pool ÷ DRAM) |
| `handoff_gain.py` | 실측 1초 기록으로 hand-off가 없앨 수 있는 vCPU 대기의 상한 [계산] |
| `ghcp_stats.py`, `ghcp_sessions.py` | Azure trace의 도구별 시간과 세션 모양 |
| `wide_mix.py` | 고정 대수 실행용 manifest(2026-11-30 1~4차) |
| `mix_trace.py` | 섞은 정해진 일감 manifest와 크기 계산(5.3) |

## 8. 한계

- 사용자 쉼 시간은 실서비스 분포지만, 그 사이에 들어가는 명령은 SWE-bench 과제 trajectory다. Azure의 도구 호출 하나를 우리 명령 하나로 본다.
- 명령 내용이 반복된다. 줄이려면 같은 image에 맞는 다른 모델의 trajectory(SWE-bench Multilingual 공개 제출)를 더 받아야 한다.
- VM별 EPT·상태표를 guest 선언 크기 기준으로 미리 잡는다(VM당 32 MiB). 2 GiB lane 하나로 줄이려면 EPT 실제 사용량을 재고 구현을 바꿔야 한다(미구현).
- 첫 hop 뒤 guest가 손상되는 버그(약 1/260 hop)가 아직 열려 있다. hand-off 실행에서 손상된 VM은 따로 센다.
