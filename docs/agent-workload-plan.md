# agent 종류별 workload 특성 분석 계획 (2026-11-12)

지금까지 sandbox 특성은 주로 SWE trace를 수명 전체로 평균 내서 봤다. 평균 코어, 최대 메모리, LLM 대기 같은 값이다([workload-diversity-plan.md](workload-diversity-plan.md) 2절, [trace 성격](results/trace-character-20261109/README.md)).

11-12에 10-14 DRAM/CXL 측정을 명령 단위로 다시 나눴다(211 trace, 명령 10,807개).
- CXL tax는 test·build 명령에 몰려 있었다. 두 종류가 CPU의 94%를 쓰고, 시간 합계로 +23% 느렸다.
- 탐색·git·편집 명령은 +1~5%였다.
- tax 5% 미만인 명령은 CPU의 12%만 쓴다.

그래서 이야기를 다음 순서로 세우려 한다.
1. 코어당 메모리 한계 때문에 밀도는 메모리가 정한다. 그래서 sandbox를 평소 CXL에 둔다.
2. 무거운 단계만 local DRAM에서 돌린다.
3. 무거운 단계가 한 노드에 몰리면 hand-off로 다른 노드에서 시작한다.

이 이야기가 서려면 위 성질이 SWE 밖 agent에서도 성립해야 한다. 이 계획은 SWE가 아닌 agent까지 넓혀, 단계 단위로 메모리, CPU, CXL 민감도, 이동 제약을 잰다.

## 0. 요약

- **묶음 8개:** SWE(기준), terminal, code interpreter, 데이터 분석, browser, desktop(computer-use), mobile, 범용 assistant·deep research. GPU가 필요한 ML engineering은 뺀다.
- **단계 단위로 본다.** 단계는 tool call 하나다. 명령, 코드 셀, browser action, GUI action이 각각 한 단계다.
- **새로 재는 것 세 가지**
  - (1) LLM을 기다리는 동안 쓰지 않는 메모리의 비율. CXL에 두어도 tax가 없는 몫이다.
  - (2) 기다리는 동안 도는 배경 CPU. desktop, emulator, browser에서 0이 아닐 수 있다.
  - (3) 단계 종류별 CXL tax.
- **데이터:** 공개 trajectory를 bud05에서 재생해 잰다. 재생할 trace가 없는 묶음만 API LLM으로 직접 돌리고, 그 기록을 다시 재생한다.
- **승인이 필요한 것:** CXL tax 측정은 DCD 할당이 필요하다. 직접 실행은 API 비용이 든다(10절).

## 1. 지금까지 본 것과 빈 곳

| 묶음 | 지금까지 | 빈 곳 |
|---|---|---|
| SWE | 명령 종류별 CPU, 수명 평균, Docker 1회 CXL tax(anon만), page 집합, image 비중(시간 평균 0.44) | 대기 중 메모리 접근, 메모리 구성, 반복한 tax |
| terminal | Terminal-Bench 2.0 profile 계획(11-06 F5)만 세우고 아직 돌리지 않음 | 전부 |
| 그 밖 | 문헌 값뿐(3절 표) | 전부 |

**문헌에서 확인한 값.** 출처마다 설정이 달라 서로 비교하지 않는다.
- **[Aries](https://arxiv.org/html/2607.29069)** (OpenClaw류 harness, sandbox 100개 이상): CPU는 시간의 80% 이상, 메모리는 50% 이상 놀았다. tool 실행 중에는 노는 시간이 20% 미만으로 떨어졌다.
- **[AgentSysBench](https://arxiv.org/abs/2608.15127)** (agent 10종, tool call 118,274개)
  - sandbox 최대 메모리는 중앙값 약 0.8 GB였고, compile·unit test 때는 28 GB까지 갔다.
  - GUIAgent는 desktop sandbox가 실행 시간의 70% 이상을 차지했다.
  - 운영 중인 coding agent는 세션이 수명의 20%(중앙값)만 실행했다. 쉬는 구간은 대부분 1~10분이었다.
  - 코드는 공개 예정이고, 아직 받을 곳이 없다.
- **["Not All AI Agents Are Equal"](https://arxiv.org/html/2609.19947)**
  - 검색 기반 QA는 공유 tool container에 index 98 GB를 상주시키고 CPU를 꾸준히 쓴다.
  - coding은 요청별 container이고 burst가 크다.
- **code interpreter RL:** [rStar2-Agent](https://arxiv.org/html/2508.20722)는 동시 tool call 4.5만 개를 평균 0.3초에 돌려준다.
- **mobile:** [MobileGUI-RL](https://arxiv.org/pdf/2507.05720)은 emulator 하나에 메모리 3,072 MB, 2코어를 준다.
- **desktop:** [CUA-Gym](https://arxiv.org/pdf/2605.25624)은 OSWorld VM 2,000개를 병렬로 돌렸다. [ComputerRL](https://arxiv.org/html/2508.14040v2)은 desktop VM이 CPU를 많이 쓰고 동시성이 높으면 불안정하다고 쓴다.
- **browser:** [WebServ](https://arxiv.org/abs/2510.16252)는 한 host에 container 200개 이상을 띄웠다. Chromium 하나의 메모리 수치는 신뢰할 출처를 찾지 못했다.

## 2. 질문

| ID | 질문 | 이야기의 어느 단계 |
|---|---|---|
| Q1 | sandbox 메모리는 무엇으로 이루어지나(실행 환경 기본, image·page cache, 작업 데이터, 단계 중 일시 사용). LLM 대기 동안 그중 얼마가 쓰이지 않나 | 1: 평소 CXL |
| Q2 | 단계별 CPU 분포, 무거운 단계의 몫, 기다리는 동안 배경 CPU | 1: 메모리가 밀도를 정하나 |
| Q3 | 단계 종류별 CXL tax. tax가 CPU를 많이 쓰는 단계에 몰리나 | 2: 무거운 단계만 DRAM |
| Q4 | 무거운 단계를 시작 시점 정보(명령 문자열, tool 이름, GUI action 종류)로 알아볼 수 있나. 그 단계가 DRAM으로 올리는 시간보다 충분히 긴가 | 2: 도착 때 올리기 |
| Q5 | sandbox 밖에 붙은 상태(TCP 연결, 화면, emulator, 공유 tool server, 같이 도는 서비스). 옮기면 무엇이 끊기나 | 3: hand-off 가능 여부 |
| Q6 | 실행 환경(desktop image, browser, emulator image)을 sandbox끼리 얼마나 같이 쓰나. RL group은 어떤 모양인가 | 1: 밀도 |

## 3. 묶음

| ID | 종류 | 대표 benchmark·RL 사례 | sandbox 형태 | 가설 | 데이터와 재현 | 순서 |
|---|---|---|---|---|---|---|
| W0 | SWE (기준) | iter2 Python RL, 다언어 264개 | container, microVM | 이미 앎: CPU와 tax가 test·build에 몰림 | 기존 profile에 4절 지표를 더함 | 기준 |
| W1 | terminal | Terminal-Bench 2.0 | container + tmux | 빌드, compile, 작은 학습, 서버 띄우기가 섞여 SWE보다 단계가 길고 무겁다. 명령이 다음 대기 동안 계속 돈다 | 공식 제출의 ATIF `trajectory.json`(단계별 timestamp)을 tmux로 재생 | 1 |
| W2 | code interpreter (수학·추론 RL) | ReTool, rStar2-Agent, ToRL | 상태를 가진 Python kernel, 또는 호출마다 새 process | 단계가 아주 짧고 많다. kernel 상주 메모리가 밀도를 정한다. 무거운 단계는 드물다(큰 numpy·sympy 계산) | [ReTool-SFT](https://huggingface.co/datasets/JoeYing/ReTool-SFT), [PyMath-AgentRL-4K](https://huggingface.co/datasets/SimonSun/PyMath-AgentRL-4K)의 코드 셀을 kernel에서 순서대로 실행. LLM 대기는 token 수로 만든다 | 1 |
| W3 | 데이터 분석 | [DA-Code](https://arxiv.org/html/2410.07331v2)(500 task, Docker), DSBench | container + pandas·sklearn + 데이터 파일 | 데이터를 메모리에 올려 되풀이해 읽는다. 가벼운 단계도 tax가 클 수 있다 | 공개 trajectory를 찾지 못함. API LLM으로 40 task를 직접 돌리고 그 기록을 재생 | 2 |
| W4 | browser | WebArena(사이트 self-host), BrowserGym·AgentLab | Chromium(Playwright) + 웹 서버 container(sandbox 밖, 공유) | Chromium 기본 메모리가 크고 대부분 차갑다. page load 때 burst. 사이트와의 TCP 연결이 이동 제약 | [AgentLab 공개 trace](https://huggingface.co/datasets/agentlabtraces/agentlabtraces)(약 207 GB, 단계별 profiling이 있다고 소개됨, 필드 확인 필요) 중 WebArena shopping·gitlab·reddit 일부를 재생 | 2 |
| W5 | desktop (computer-use) | OSWorld(-Verified), ComputerRL, CUA-Gym | Ubuntu VM (Docker 안 QEMU, KVM) | VM 메모리 수 GB 중 대부분이 차갑다. 단계마다 screenshot·app 실행 burst. 기다리는 동안에도 desktop 배경 CPU | [xlangai/ubuntu_osworld_verified_trajs](https://huggingface.co/datasets/xlangai/ubuntu_osworld_verified_trajs)(모델 15종 이상, episode 1,000개 이상, screenshot·action. timestamp 여부 확인 필요)를 OSWorld VM에서 재생 | 2 |
| W6 | mobile | AndroidWorld, MobileGUI-RL | Android emulator (QEMU, KVM) | emulator는 쉬어도 CPU를 쓴다. "기다리는 동안 CPU 0"이 깨질 수 있다 | 공개 trajectory 확인 필요. 없으면 기다리는 emulator의 배경 CPU·메모리만 잰다 | 3 |
| W7 | 범용 assistant·deep research | OpenClaw, Claude Code류, GAIA | shell·search·MCP container, 공유 검색 서버 | sandbox는 가볍고 분~시간 단위로 오래 산다. 상주 메모리가 비용의 대부분이다 | 문헌 값 위주. 필요하면 open-source deep research agent 10~20개를 API로 | 3 |

**빼는 것**
- ML engineering(MLE-bench, RE-Bench): GPU가 필요하다.
- 보안·CTF(Cybench): 서비스가 여러 container에 걸쳐 있어 다음 차례로 미룬다.

## 4. 측정 설계: CPU, 메모리, cache

### 4.1 시간 축

수명 전체의 평균만으로는 이야기의 세 단계(평소 CXL, 무거운 단계만 DRAM, 몰리면 hand-off)를 판단할 수 없다. 그래서 같은 자료를 다섯 시간 축으로 나눠 본다.

| 축 | 범위 | 보는 것 | 이야기와의 관계 |
|---|---|---|---|
| 단계 안 | 10 ms~수 초 | burst 모양. 몇 코어까지 얼마나 빨리 오르고 얼마나 버티나. 그동안의 대역폭과 miss | DRAM으로 올리는 시간, 이동 시간과 단계 길이를 비교한다 |
| 단계 시작 직후 | 0~500 ms | cache·TLB가 데워지는 비용. IPC가 정상에 이르는 시간 | 옮긴 뒤에는 cache가 비어 있다. hand-off의 숨은 비용이다 |
| LLM 대기 | 수 초~분 | 메모리가 식는 속도(쓰이지 않은 page 비율), LLC 점유가 빠지는 속도, 배경 CPU | 대기 중 CXL에 둬도 되는가, 언제 내리나 |
| 단계 사이 | 단계 k → k+1, 같은 종류끼리 | page를 다시 쓰는 비율과 간격. 단계 CPU·memory-bound의 자기상관 | 올린 page를 다음에 다시 쓰나. 다음 무거운 단계를 미리 아나 |
| 수명 | 분~시간 | 기본 메모리가 쌓이나. 무거운 단계가 수명의 어디에 오나 | 배치할 때 알 수 있는 것과 없는 것 |

### 4.2 지표, 도구, 주기

모든 시각은 CLOCK_MONOTONIC으로 남기고, harness가 남긴 단계 시작·끝 이벤트로 자른다. 측정 process는 controller 코어(CPU 0-1)에서 돈다.

**CPU**

| 지표 | 도구 | 주기 | 쓰임 |
|---|---|---|---|
| 사용 코어(user, system 나눔) | cgroup `cpu.stat` | 20 ms | burst 모양, 배경 CPU. system 몫이 크면 fork·파일 I/O가 많은 단계다 |
| 실행 대기 | cgroup `cpu.pressure` | 100 ms | 단독 실행에서는 0이어야 한다. 0이 아니면 측정이 오염된 것이다 |
| clock | perf `cycles` ÷ `ref-cycles` | 100 ms | burst 중 clock 변화. 11-05에서 clock 하락이 느려짐의 한 몫이었다 |
| process 생성·종료 | bpftrace `sched_process_fork/exec/exit` (cgroup id 포함) | 이벤트마다 | 단계 안에서 몇 process가 동시에 도나. 폭의 원인 |
| VM의 thread 나눔 | thread별 `/proc/<tid>/stat` | 20 ms | vCPU와 QEMU I/O thread를 나눈다 |

**메모리**

| 지표 | 도구 | 주기 | 쓰임 |
|---|---|---|---|
| 양과 구성 | cgroup `memory.stat` (anon, file, file_mapped, file_dirty, shmem, slab, pagetables, sock) | 단계 중 100 ms, 대기 중 1초 | 기본 메모리, 단계 중 증가와 반납, 쌓임 |
| 단계별로 쓴 page(작업 집합) | idle page tracking. 단계 시작에 sandbox page를 idle로 표시하고 끝에 읽는다 | 단계마다, 대기 중 5초마다 | 무거운 단계가 DRAM에 올려야 할 양 |
| 쓰이지 않은 page 비율 | 같은 scan. page마다 마지막으로 쓰인 시각(5초 해상도) | 5초 | 대기 중 CXL에 둬도 tax가 없는 몫과 식는 속도 |
| 다시 쓰는 간격 | 같은 기록으로 계산 | – | 단계 k에서 쓴 page가 언제 다시 쓰이나 |
| sandbox page 목록 | `/proc/kpagecgroup`, `/proc/kpageflags` | 10초 | idle 표시를 sandbox page에만 한다 |
| page fault | `memory.stat`의 pgfault, pgmajfault | 100 ms | 새로 올리는 속도 |
| 메모리 대역폭 | resctrl MBM (`mbm_total_bytes`, `mbm_local_bytes`) | 100 ms | 대역폭을 많이 쓰는 단계. CXL tax 후보 |
| 파일 page의 출처 | `fincore`로 image layer와 workspace 디렉터리를 나눠 센다 | 10초, 비용을 본 뒤 결정 | image 공유로 줄일 수 있는 몫 |
| VM guest 안 구성 | guest agent가 보내는 `/proc/meminfo` | 1초 | host에서는 guest 메모리가 QEMU anon 하나로만 보인다 |

**cache**

| 지표 | 도구 | 주기 | 쓰임 |
|---|---|---|---|
| LLC 점유 | resctrl `llc_occupancy` (sandbox마다 monitor group) | 100 ms | 단계 중 LLC를 얼마나 차지하나, 대기 중 얼마나 빨리 빠지나 |
| IPC, LLC MPKI, L2 MPKI | perf cgroup 모드 `-I 100`: `instructions`, `cycles`, `mem_load_retired.l3_miss`, `mem_load_retired.l2_miss` | 100 ms | 단계 종류별 cache 성격 |
| 메모리 때문에 멈춘 비율 | topdown `topdown-mem-bound` ÷ `slots`, `cycle_activity.stalls_l3_miss` ÷ `cycles` | 100 ms | CXL tax를 CXL 없이 가늠하는 값. T3에서 실제 tax와 맞춰 본다 |
| page walk | `dtlb_load_misses.walk_active` ÷ `cycles` | 100 ms | page table·EPT가 CXL에 있을 때의 비용과 연결 |
| 데우기 비용 | 단계 시작 뒤 0~500 ms의 IPC를 그 단계의 정상 구간과 비교 | 단계마다 | 두 조건으로 잰다. (a) 대기 동안 그대로 둠. (b) 단계 직전에 다른 코어에서 LLC 두 배 크기를 훑어 LLC를 비움. (b)는 옮긴 뒤 시작하는 상황을 흉내 낸다 |

### 4.3 bud05에서 확인한 것 (11-12)

- **perf 6.8:** topdown(memory-bound 포함), `mem_load_retired.l3_miss`·`l2_miss`, `cycle_activity.stalls_l3_miss`, `dtlb_load_misses.walk_active`가 있다. NUMA 0 코어 하나에서 topdown 값이 읽혔다.
- **resctrl:** `llc_occupancy`, `mbm_total_bytes`, `mbm_local_bytes`를 지원하고 RMID는 256개다.
  - 시험 process를 monitor group에 넣자 LLC 점유와 대역폭이 읽혔다. 코어 하나가 200 MB를 훑을 때 약 27 GB/s였다.
  - 시험 group은 지웠다. process는 group에 넣은 뒤 만든 자식만 따라오므로, sandbox의 첫 process를 시작할 때 넣는다.
- **idle page tracking**
  - 2 GiB 시험 process에서 절반만 다시 쓰자 "쓰인 비율"이 50.0%로 나왔다.
  - 비용은 4 KiB page에서 표시 0.09초, 읽기 0.13초다(GiB당 약 0.11초). THP에서는 수 ms다.
  - **함정:** THP는 머리 page만 추적한다. 꼬리 page는 늘 "쓰임"으로 읽힌다. 처음에 이를 몰라 99.8%가 나왔다. 꼬리 page는 머리 page의 값으로 판단한다.
  - node 0 전체(128 GiB)의 page 주인과 flag를 읽는 데 1.6초가 걸렸다. 10초 주기면 controller 코어 하나로 감당한다.
  - idle 표시는 그 page의 accessed bit를 지운다. 그래서 다른 process의 page는 표시하지 않고 sandbox page에만 한다.
- **KVM EPT A/D bit가 켜져 있다**(`eptad=Y`). guest 메모리도 idle page tracking에 잡힐 것으로 보지만, VM에서 직접 확인한다.
- **남은 확인** → 파일럿에서 확인했다([결과](results/agent-workload-20261112/README.md) 2~3절).
  - cgroup 모드 perf(`--for-each-cgroup`)에서도 topdown이 읽힌다. 지금 event 묶음은 multiplexing 없이(100%) 읽힌다.
  - `perf stat -I`의 구간 끝 시각은 실제보다 130~150 ms 늦게 찍힌다. cgroup CPU와 맞춰 옮긴다.
- **파일럿에서 새로 안 것**
  - **MGLRU 함정.** bud05 커널은 MGLRU를 쓴다. read()·write()로 접근한 page cache는 PG_idle이 지워지지 않아 idle tracking에 안 잡힌다. MGLRU는 전역 설정이라 끄지 않고, `folio_mark_accessed` kprobe(sandbox cgroup만)로 따로 잡는다.
  - **container page cache도 CXL에 둘 수 있다.** 실행 전에 image 파일의 page cache를 `posix_fadvise(DONTNEED)`로 비우면, 파일 page가 sandbox cgroup에 잡히고 묶은 node에 올라간다.
  - node 0 전체 page 목록을 동기로 훑으면(1.7초) 명령 시작이 늦어진다. 배경 thread가 3초마다 훑고, 단계 경계에서는 알려진 page만 표시·읽는다.
  - **LLC 비우기.** LLC(60 MB)보다 훨씬 큰 buffer를 훑으면 LLC가 그 접근을 흘려보내 거의 비워지지 않는다. 미리 만들어 둔 256 MB·1 GB buffer를 읽거나 써도 50 MB 중 28~52 MB가 남았다. LLC보다 조금 큰 72 MB buffer를 8번 읽으면 30 ms에 0 MB까지 비운다. DRAM과 CXL 메모리 모두 같다.

### 4.4 시간 축 분석과 그림

1. **sandbox 타임라인:** 묶음마다 대표 sandbox 2~3개를 한 장씩 그린다.
   - 위에서부터 CPU 코어, 메모리(anon·file을 쌓아서), 단계별 작업 집합, LLC 점유, MPKI와 memory-bound, 대역폭을 둔다.
   - 단계 구간은 종류별 색으로 칠한다.
2. **단계 시작에 맞춘 곡선:** 단계 종류마다 시작을 0으로 맞춰, CPU, 대역폭, MPKI, LLC 점유의 중앙값과 p90을 0~10초 그린다. 끝 시각에도 맞춰 그린다.
3. **대기에 맞춘 곡선:** 단계가 끝난 뒤 경과 시간에 따라 쓰이지 않은 메모리 비율, LLC 점유, 배경 CPU를 그린다. 그 묶음의 LLM 대기 CDF를 겹친다.
4. **다시 쓰기**
   - 단계 k에서 쓴 page가 다시 쓰이기까지 걸린 시간의 CDF.
   - 연속한 단계 사이, 같은 종류 단계 사이의 작업 집합 겹침(Jaccard).
5. **수명:** 수명을 10등분해 기본 메모리, 작업 집합, CPU 몫, 무거운 단계가 놓인 위치를 본다.
6. **데우기:** 단계 시작 뒤 IPC가 모자란 만큼을 cycle로 더한 값을 조건 (a)와 (b)로 비교한다.
7. **단계 단위 상관:** CPU, memory-bound 비율, 대역폭, (T3) CXL tax를 서로 비교한다.

### 4.5 선행 측정과의 차이

| 연구 | 주기 | 잰 것 | cache·대역폭 | 메모리가 식는 속도 |
|---|---|---|---|---|
| [AgentCgroup](https://arxiv.org/html/2602.09345) (Claude Code, SWE-rebench 144개) | 1초 | CPU, 메모리, tool call 종류·시각 | 없음 | 없음 |
| [AgentSysBench](https://arxiv.org/abs/2608.15127) | 적혀 있지 않음(cAdvisor) | CPU, 메모리, 디스크, 네트워크, GPU | 없음 | 없음 |
| ["Not All AI Agents Are Equal"](https://arxiv.org/html/2609.19947) | 평균·peak | CPU, 메모리, throttling, 디스크 | 없음 | 없음 |
| 이 계획 | CPU 20 ms, 메모리·cache 100 ms, 작업 집합은 단계마다 | 4.2 전부 | LLC 점유, MPKI, memory-bound, 대역폭 | 5초 해상도 |

AgentCgroup은 시간 축을 가장 자세히 본 연구다.
- 메모리 burst는 1~2초였다. 1초 사이에 최대 2.9 GB가 변했다.
- peak는 평균의 최대 15.4배였다.
- Haiku에서는 메모리 burst의 98.5%가 tool call 안에서 생겼다.
- 메모리 peak는 진행의 약 65% 지점에 몰렸다.

burst가 1~2초인데 1초마다 재면 burst 모양이 보이지 않는다. 그래서 CPU는 20 ms, 메모리·cache는 100 ms로 잰다. cache, 대역폭, 메모리가 식는 속도는 위 연구들 어디에도 없다.

## 5. 방법 단계

| 단계 | 내용 | 기계 |
|---|---|---|
| T0 | 문헌·공개 수치 정리(1절 확장) | 없음 |
| T1 | 공개 trajectory 오프라인 분석: 묶음별 단계 분류 규칙(명령 정규식, GUI action 종류, tool 이름), 단계 수·길이·LLM 대기 분포 | 없음 |
| T2 | bud05 재생 측정: 묶음당 30~50 episode를 하나씩, 기록된 LLM 대기를 넣어 돌린다. 4절 지표 전부 | 묶음당 2~4시간 |
| T3 | CXL tax: T2 중 묶음당 15 episode를 DRAM과 CXL에서 3회씩, 순서 무작위, clock 고정. VM 묶음은 QEMU memory backend를 node 2에 bind해 guest 메모리 전체를 CXL에 둔다. container는 기존 MPOL helper(anon만) | 묶음당 2~3시간, DCD 필요 |
| T4 | 직접 실행: 재생할 trace가 없는 묶음(W3, 필요하면 W6·W7)만. API LLM으로 돌리고 기록을 남겨 T2·T3에서 재생 | 묶음당 수 시간, API 비용 |

## 6. 산출물

- **묶음별 카드:** 4절 지표를 요약한 한 장
- **그림:** 4.4의 일곱 가지. 묶음마다 같은 형식으로 만들어 나란히 비교한다.
- **이동 제약 표:** 묶음마다 "옮길 수 있음 / 연결을 다시 맺으면 됨 / 사실상 못 옮김".
- **결과 위치:** `docs/results/agent-workload-<날짜>/`. 측정 코드는 `experiments/workload-char/`.

## 7. 판단 기준 (실행 전에 고정)

| 결과 | 이야기에 주는 영향 |
|---|---|
| 기다리는 동안 배경 CPU가 작고(sandbox당 0.05코어 미만) 메모리가 큰 묶음이 대부분 | "메모리가 밀도를 정한다"가 일반화된다. 배경 CPU가 큰 묶음(desktop·emulator 예상)은 CPU가 먼저 찰 수 있어 따로 둔다 |
| 기다리는 동안 sandbox 메모리의 70% 이상이 10초 넘게 쓰이지 않음 | "평소 CXL"이 tax 없이 된다 |
| 가벼운 단계 tax 5% 미만이고, 무거운 단계가 CPU의 80% 이상 | 명령 단위 설계가 SWE 밖으로 일반화된다 |
| 가벼운 단계도 tax 10% 이상(데이터 분석 예상) | 그 묶음은 DRAM 고정 후보다. 섞인 fleet에서 local DRAM 몫을 정하는 입력이 된다 |
| 무거운 단계를 시작 정보로 알아보는 정확도 90% 이상이고, 길이가 DRAM으로 올리는 시간의 10배 이상 | "도착 때 올리기"가 선다 |
| 이동 제약 | 묶음마다 "옮길 수 있음 / 연결을 다시 맺으면 됨 / 사실상 못 옮김"으로 나눈다 |

## 8. 순서

1. **T0, T1 전부.** 기계를 쓰지 않는다.
2. **측정 도구:** idle page 스캐너(THP 처리 포함), sandbox별 resctrl monitor group, cgroup perf. W0 trace 3개로 시험한다. 4.3의 남은 확인(cgroup topdown, multiplexing)과 스캔 부담도 이때 잰다. → **11-12 완료**([결과](results/agent-workload-20261112/README.md)). W0 3개의 T3(DRAM/CXL 3회씩)도 같이 했다.
3. **T2:** W2(가볍고 빠름) → W1 → W5 → W4 → W3(T4 먼저) → W6.
4. **T3:** W0, W1, W2, W3을 먼저 하고, W4·W5는 그다음이다. DCD 승인 뒤에 한다.
5. 묶음별 카드와 비교 그림을 만든다.

**디스크**
- Docker 저장소는 253 GB가 남았다(11-12).
- OSWorld VM image, WebArena 사이트 image, Android image는 받은 이름을 목록에 남긴다. 끝나면 목록에 있는 것만 지운다.
- 한 번에 받는 양은 100 GB 이하로 둔다. `/Serverless`와 OpenWhisk 쪽은 건드리지 않는다.

## 9. 한계

- **재생하는 것은 평가용 agent·모델의 행동이다.** RL policy는 다르게 움직일 수 있다.
- **GUI·browser 재생은 갈라질 수 있다.** 화면 상태가 기록과 달라지면 그 뒤가 갈라진다. 갈라진 비율을 표시하고, 갈라진 뒤 단계는 따로 센다.
- **CXL tax는 bud05 DCD 하나에서 잰 값이다.**
- **container의 page cache는 실행 전에 image page cache를 비워야 CXL에 올라간다(4.3).** 다른 container와 공유하는 page cache는 이 방법으로 옮길 수 없다. VM 묶음(W5, W6)은 guest 메모리 전체가 CXL에 있어 더 정확하다.
- **동시 실행 경합은 범위 밖이다.** 이 계획은 단독 실행 특성만 잰다. 경합은 이 특성을 넣어 simulator로 본다.

## 10. 정해 주실 것

- **API LLM 비용:** W3 40 task, 선택적으로 W6·W7. 모델과 예산.
- **T3의 DCD 할당:** node 2, region 0, 약 16~32 GB. → 11-12에 16 GB를 할당해 쓰는 중이다(tag `...0206`).
- **디스크:** WebArena·OSWorld image용. 크기는 T1 때 확인한다.
