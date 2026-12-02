# 논문 평가용 workload와 trace 고정: 조사와 추천 (2026-11-25)

요청(사용자, 11-25, 원문): "그리고 이제 진짜로 trace랑 workload를 좀 고정해야할 거 같어. 세션 하나 만들어서 trace 및 workload (이미지) 등등 조사해주고, 추천 해봐. 주요 top conference에 쓰는 workload 일수록 가산점, 대표 업계 일수록 가산점 등등"

여기서 workload는 sandbox image·환경과, 그 안에서 다시 돌릴 agent 기록(trace)을 함께 말한다. 이 문서는 새로 재지 않았다.

**표시**
- [문헌]: 원문을 열어 확인했다. 이 세션이 직접 열었거나, 조사 subagent가 열고 URL과 원문 구절을 돌려준 것이다. 그중 추천을 좌우하는 것(학회, 업계 보고, 데이터셋 revision·라이선스)은 이 세션이 다시 열어 확인했다(7절에 ✔).
- [실측]: 우리가 bud05에서 잰 값이고, 해당 결과 문서를 링크한다.
- [trace]: 공개 기록을 분석한 값이다.
- [계산]: 원자료를 모형 없이 다시 센 값이다.
- [추정]: 계산으로 옮긴 값이다.
- 확인하지 못한 것은 "확인 못 함"으로 적었다.

받은 파일은 dataset card, HF API 메타데이터, 논문 HTML·PDF뿐이다. trace나 image는 새로 받지 않았다.

## 0. 추천

### 고정 세트 (11-25 두 번째 판: 학습과 서비스 두 영역)

처음 판은 학습 rollout만 모집단으로 봤다. 사용자 질문("학습에 한정 지어야할까?")에 따라 서비스(추론) session을 넣어 다시 골랐다. 판단 근거는 바로 아래 "학습만인가, 서비스도 넣나"에 있다.

| 역할 | 영역 | workload | sandbox | 먼저 막히는 자원 | action 원천 (고정 버전) | 시각·구조 원천 | image | 우리 상태 |
|---|---|---|---|---|---|---|---|---|
| 주 1 | 서비스 | **코딩 agent session** | microVM (container도 가능) | 코어당 DRAM에 따라 | GitHub `SWE-bench/20260902_mini-v2.4.6_gemini-3-5-flash` commit `8dcca98`(SWE-bench Multilingual 264개). Terminal-Bench 2.0(HF `harborframework/terminal-bench-2-leaderboard` rev `572b261`)은 측정 뒤 함께 쓴다 | turn 안: 기록 그대로. turn 수, turn 사이 사용자 대기, session 도착: GitHub Copilot 운영 기록 2026(release `ghcp-coding-agent-2026`) | `swebench/sweb.eval.x86_64.*`(digest 고정), `alexgshaw/<task>:20251031` | SWE 실측 많음. session 조립기 없음 |
| 주 2 | 서비스 | **데스크톱 computer use** (OSWorld) | full VM (QEMU/KVM, 4 GiB·vCPU 4) | 메모리 | 기록 속도: HF `xlangai/ubuntu_osworld_verified_trajs` rev `5473c39`의 Claude 3.7 Sonnet zip. 빠른 속도: HF `anonymousmypcbench/cua-speedrun-trajectories` rev `447ff4c`의 Claude Sonnet 5 zip | 기록 그대로. 운영 session 구조는 공개 자료가 없어 turn 사이 대기를 바꾸는 값으로 둔다 | HF `xlangai/ubuntu_osworld` rev `a5d9c3e`의 `Ubuntu.qcow2.zip` | 실측 있음(기록 속도, ×0.3). 빠른 trace는 진행 중 |
| 주 3 | 학습 | **SWE agent RL rollout** (Python) | microVM (container도 가능) | 메모리 | HF `sweagent/iter2-rl-rollouts` rev `ec07602`. Qwen3.5-35B-A3B GRPO 학습 rollout 23,139개 | 기록 그대로. 실제 group | 기록마다 `image_url`(SWE-rebench Docker image) | 실측 있음 |
| 주 4 | 학습 | **Android computer use** (AndroidWorld online RL) | full VM (Android emulator, 2 GB·vCPU 4) | CPU | HF `gavinlaw/androidworld-qwen3vl4b-rollouts` rev `6ee086b` | 모델 지연 `latency_s`. task instance마다 8개 group | AndroidWorld `3e50888` + Pixel 6 API 33 AVD(직접 빌드) | 실측 있음(1 group × 8, 30분) |
| 보조 1 | 서비스 | **실사용 session 대조** (재생하지 않음) | – | – | HF `SALT-NLP/SWE-chat` rev `202b071`. 개발자 실사용 session 17,968개(COLM'26) | 항목마다 시각, 명령, 공개 repo와 commit | 없음(개발자 기기에서 돌았다) | 안 받음 |
| 보조 2 | 둘 다 | **code interpreter** | microVM + 계속 떠 있는 Python kernel | 메모리 | HF `JoeYing/ReTool-SFT` rev `74943ce`의 코드 셀 | LLM 대기는 token 수로 만든 값 | 우리가 만든 Python image | 실측 있음 |
| 보조 3 | 서비스 | **container 생성·수명** (재생하지 않음) | – | – | – | Azure `AzurePodDataset2026`(AKS pod 생성·삭제·요청 크기) | – | 안 받음 |

처음 판에서 바뀐 것
- SWE 264와 OSWorld는 학습의 대리가 아니라 서비스의 원본이 된다. 둘 다 API 모델이 agent harness로 돈 추론 실행이다.
- Copilot 운영 기록을 "재생하지 않는 보조"에서 주 1의 시각 원천으로 올렸다.
- SWE-chat을 새로 넣었다.
- iter2와 Android는 학습 영역으로 남는다.
- Terminal-Bench 2.0은 서비스 영역에서는 그대로 원본이라, 재 보면 주 1의 action 원천으로 같이 쓴다.

### 학습만인가, 서비스(추론)도 넣나 (11-25 두 번째 추가)

요청(사용자, 11-25, 원문): "학습에 한정 지어야할까? 추론도 포함하면 안되는 이유? 우리 시나리오에 뭐가 유리한지 판단해서 trace 재선정해봐"

**판단: 학습에 한정하지 않는다.** 서비스 session을 주 영역으로 두고, 학습 rollout은 group이 만드는 상관된 burst와 동기 학습의 꼬리를 보이는 두 번째 영역으로 둔다. 네 단계 중 2·3단계와 "왜 VM인가"는 서비스 쪽이 더 강하다. 4단계만 학습 쪽이 강하다.

| 따질 것 | 학습 rollout | 서비스 session | 유리한 쪽 |
|---|---|---|---|
| 1단계: 대기 중 메모리만 잡는다 | iter2에서 rollout 시간의 85.3%가 LLM이다 [trace] | Copilot 운영 기록에서 LLM이 session 시간의 중앙값 87.7%다. 여러 turn인 session은 사용자 대기가 중앙값 74.7%다 [문헌 ✔] | 둘 다 선다. 서비스는 대기가 더 길지만, 긴 대기는 아래처럼 snapshot의 몫이다 |
| 2단계의 경쟁자: pause·snapshot | Kimi K3의 AgentENV가 학습에서 이미 대기 중 pause를 운영한다. pause는 100 ms 미만, 재개는 50 ms 미만이다 [문헌, [microvm-memory-sizing](../microvm-memory-sizing-20261124/README.md)]. 처리량이 목표라 재개 지연을 견딘다 | turn 안 대기는 tool 실행 container 기준 P50 5.8초, P95 46초다. 논문은 "Intra-turn idle periods are typically too short to justify sleeping containers"라고 쓴다 [문헌 ✔]. 지연이 사용자에게 그대로 보인다 | 서비스 |
| 2단계의 경쟁자: 중복 제거 | group 형제 사이 같은 내용이 43%다 [실측, [sandbox-footprint](../sandbox-footprint-20261118/README.md)]. KSM류가 잘 듣는다 | 사용자와 repo가 제각각이라 형제 중복이 없다. base image 공유만 남는다 [추정] | 서비스 |
| 3단계: 배치 뒤에 자라고 크기가 제각각이다 | 같은 task를 epoch마다 다시 돌린다. 그래서 "이전 rollout으로 크기를 미리 안다"는 반론이 선다 [추정] | session이 몇 분에서 몇 시간 이어지며 상태를 쌓는다. 논문은 "Coders and Terminal users accumulate significant session state … making premature container reclamation expensive"라고 쓴다 [문헌 ✔]. AgentSysBench는 운영 session이 몇 분에서 몇 시간 상태를 쥔 채 놀고, sandbox working set이 session당 최대 28 GB라고 쓴다 [문헌 ✔, abstract]. 새 repo는 이력이 없다 | 서비스 |
| 4단계: CPU 쏠림 | 같은 task의 형제가 비슷한 때 test를 돈다. 8개를 한 노드에 몰면 tool 시간이 2.87배였다 [실측, [pool-mover](../pool-mover-20261105/README.md)]. 동기 학습에서는 가장 늦은 rollout이 step 시간을 정한다 | session끼리 독립이다. 다만 terminal 명령은 중앙값 0.51초, P99 514초로 꼬리가 길고, 그 꼬리가 사용자 지연이다 [문헌 ✔] | 학습 |
| 왜 VM인가 | SWE 학습은 대부분 container다. DSec도 SWE는 container에서 돈다([RESEARCH](../../RESEARCH.md) 1.1). 예외는 Firecracker를 쓰는 AgentENV다 | E2B, Vercel Sandbox, AWS AgentCore Runtime이 session마다 Firecracker microVM을 쓴다 [문헌, [microvm-memory-sizing](../microvm-memory-sizing-20261124/README.md)] | 서비스 |
| 공개 trace | iter2(출처 약함)와 Android online RL뿐이다 | 평가 실행이 곧 추론 실행이다. 여기에 Copilot 운영 기록 30만 session과 SWE-chat 실사용 1.8만 session이 있다 | 서비스 |

**서비스를 넣을 때 조심할 점**
- **turn 사이 긴 대기는 snapshot의 몫이다.** Copilot에서 turn 사이 container 대기는 P50 241초(4.0분), P95 5,575초(약 93분)다 [문헌 ✔]. E2B pause는 GiB당 약 4초, resume은 약 1초다 [microvm-memory-sizing, 조사]. 그래서 몇 분 넘게 쉬는 session은 snapshot이 맞다.
  - CXL이 맡는 것은 turn 안 대기(몇 초)와, snapshot이 본전을 못 뽑는 짧은 turn 사이 대기다.
  - 비교 기준은 snapshot을 함께 켠 상태로 잡는다. "대기 전부"를 CXL의 몫으로 주장하지 않는다.
- **실사용 기록은 대부분 sandbox 밖에서 돌았다.** Copilot 논문은 "Tools may execute directly on the user's workspace or within isolated sandbox environments"라고 쓴다 [문헌 ✔]. SWE-chat은 개발자 기기에서 기록했다. 그래서 이 기록에서는 시각과 turn 구조만 빌린다. sandbox 안의 자원은 평가 trace를 재생해 얻는다.
- **서비스에는 group이 없다.** 4단계는 우연한 겹침과 긴 꼬리로만 선다. 학습 영역을 남기는 이유다.
- **논문 intro 첫 문단을 고쳐야 한다.** 지금은 "trained with reinforcement learning"으로 시작한다.

**주 1 session을 만드는 방법(제안)**
1. session 도착 시각은 Copilot session의 시작 시각을 쓴다(요일과 시간대 포함).
2. turn 수와 turn당 tool 호출 수도 Copilot session에서 가져온다. 평균은 session당 3.95 turn, turn당 tool 호출 7.3개다 [문헌 ✔].
3. turn 안 step은 평가 trajectory를 앞에서부터 그 길이만큼 잘라 쓴다. 기록된 명령과 대기를 그대로 둔다. 다 쓰면 session이 끝난다.
4. turn 사이에는 같은 Copilot session의 사용자 대기를 넣는다.
5. SWE-chat 실사용 session과 turn 수, 대기, 명령 종류 분포를 견줘, 조립한 session이 실사용에서 크게 벗어나지 않는지 확인한다.

**새로 고정한 기록**
- **GitHub Copilot 운영 기록 2026** [문헌 ✔]
  - 문서: GitHub `Azure/AzurePublicDataset` commit `77ed9f007086c68a9780a2091a1259523fef508d`의 `GitHubCopilotCodingAgentDataset2026.md`. CC-BY.
  - 논문: arXiv 2608.00101, Microsoft.
  - 내용
    - 2026-06-01~07, 비기업 사용자 agent session을 고르게 뽑았다. session 301,026개, turn 1,189,581개, LLM 호출 931만, tool 호출 868만이다.
    - turn마다 LLM 호출(시각, 지속 시간, token)과 tool 묶음(시각, 지속 시간, tool 이름, 성공 여부)이 있다.
    - 명령 내용, 파일, 출력은 없다.
  - release `ghcp-coding-agent-2026`(2026-10-01) 파일. GitHub API의 digest다.

    | 파일 | 바이트 | SHA-256 |
    |---|---|---|
    | `date.2026-06-01.tar.gz` | 594,479,134 | `cacad69f23d3c87ac54d788fec3f8e9c84df82c0cc9638d693340423c14e68e9` |
    | `date.2026-06-02.tar.gz` | 621,345,734 | `95b0450041095dbe88181b88841c64b1e42f55a0127aa7abe91c1c9d3b424240` |
    | `date.2026-06-03.tar.gz` | 618,403,924 | `622a5b0742eeb196d69d9a5ee5f6457cf82d432ddc435b9eb76eb5bb4363f1d0` |
    | `date.2026-06-04.tar.gz` | 572,771,629 | `fd81d45e0149cae10aa193f2c2536ae709a5eba61b5aa886e534587e80473028` |
    | `date.2026-06-05.tar.gz` | 548,375,182 | `ababba256966dc8bb005c98fbb4b72faea5301e17dcd949fd5b69e71b8239c50` |
    | `date.2026-06-06.tar.gz` | 124,247,983 | `9546e3fd156d379e2420b8a0ada496ff507cf74aab32b9fc97bd1b6b353fa182` |
    | `date.2026-06-07.tar.gz` | 139,262,550 | `8b6da125b486aea3eb37c752adf6be14d61dd1e6a584f5967bca7077fafe8c3c` |

- **SWE-chat** [문헌 ✔]
  - HF `SALT-NLP/SWE-chat` rev `202b071f18e03c79df5a7287565ce2ebc5ee7756`(2026-10-03). ODC-BY다. 접근하려면 HF에서 이용 조건에 동의해야 한다.
  - 논문: arXiv 2604.20779, COLM 2026.
  - Claude Code, Codex, Gemini CLI 등의 실사용 session 17,968개, 공개 repo 707개다.
  - 항목마다 timestamp가 있고, shell 명령은 `command` 열로 뽑혀 있다. 공개 repo의 commit SHA와 이어진다.
  - 계속 자라는 데이터셋이라 revision을 꼭 고정한다.
- **참고로만 본 것**
  - TraceLab(arXiv 2606.30560): 저자 본인의 Claude Code·Codex 사용 약 4,300 session. abstract만 확인했다.
  - AgentSysBench(arXiv 2608.15127): 운영 agent 세 가지의 기록. abstract만 확인했고, 기록 공개 여부는 확인 못 함.
  - OpenHands feedback(HF `OpenHands/openhands-feedback` rev `facf456`, MIT): 2024년 실사용 275 session, µs 시각.
  - Trace Commons(HF `trace-commons/agent-traces` rev `112ebd4`, CC-BY-4.0): 1천 개 미만.

**남은 일**
- Copilot 기록 하루치(약 0.6 GB)를 받아 turn 수, turn 안·사이 대기, tool 이름별 시간 분포를 뽑는다. 이번 조사에서는 받지 않았다.
- session 조립기를 만든다(위 1~5).
- SWE-chat 표 크기를 확인하고, 시각·명령 분포를 대조한다.
- 논문 intro와 motivation의 모집단 문장을 학습과 서비스 둘로 고친다.

### trace의 정의 (11-25 추가, 두 번째 판에서 turn을 넣음)

이 세트의 trace는 모두 **agent의 step trace**다.

> LLM agent 하나가 sandbox 하나를 session 처음부터 끝까지 쓰면서 남긴 step의 순서열이다. step은 모델이 고른 action이 sandbox에 도착한 때부터 그 결과(명령 출력, 화면)가 agent에게 돌아갈 때까지다. step 사이는 모델 응답을 기다리는 대기다. 서비스 session에서는 사용자 요청 하나가 turn을 열고, turn 사이에는 사용자 대기가 있다. 학습 rollout은 turn이 하나인 session이다. 기록에는 action과 시각만 있고 자원 사용은 없다. 자원은 고정된 image에서 action을 다시 실행해 얻는다.

논문 intro의 step(명령 하나, 도착부터 결과까지)과 같은 정의다. GUI agent에서는 화면 동작 하나와 그 뒤 화면 캡처가 step이다.

**구성**

| 부분 | 내용 | 어디서 오나 |
|---|---|---|
| image | session 시작 상태(Docker image, rootfs, qcow2, Android AVD) | digest·SHA-256으로 고정 |
| step 열 | step마다 action과 그 앞 대기(앞 결과 반환 → action 도착) | 기록 |
| turn | 서비스: 사용자 요청 하나가 여는 step 묶음과, turn 사이 사용자 대기 | Copilot 운영 기록에서 가져온다. 학습은 turn 하나 |
| 동시성 | 학습: 같은 task를 함께 돈 rollout 묶음(GRPO group). 서비스: session 도착 시각 | 학습은 RL 기록, 서비스는 Copilot 기록 |
| rollout 끝 | 보상 계산(test 실행)이 같은 sandbox에서 돌면 마지막 step으로 넣는다 | RL 설정 |
| 자원 | step마다 CPU 시간, 새로 쓴 메모리, 걸린 시간. 대기 중 상주 메모리 | 재생에서 잰다 |

**다섯 조건과 시나리오의 연결.** trace는 아래를 모두 채워야 한다. 각 조건이 네 단계(메모리가 VM 수를 막음 → CXL로 늘림 → pool로 메모리 불균형 → hand-off로 CPU 불균형) 중 어디를 받치는지 적었다.

| 조건 | 왜 필요한가 | 받치는 곳 |
|---|---|---|
| 1. 모델이 action을 골랐다(사람이나 script가 아니다) | 대기 길이와 action 분포가 실제 agent의 것이어야 한다 | 전부 |
| 2. step 경계와 대기 길이가 기록돼 있다 | "대기 중에는 메모리만 잡는다"와 step 경계 배치의 입력이다 | 1단계, step 단위 배치 |
| 3. action을 모델 없이 다시 보낼 수 있다(명령 문자열, 키 입력, 화면 동작) | 같은 일을 DRAM/CXL, 배치 정책마다 똑같이 반복한다. 무거운 step을 action 도착 때 알아보는 규칙의 입력이다 | 2·4단계 |
| 4. sandbox 하나가 episode 내내 상태를 쌓는다(고정 image에서 시작) | VM이 배치된 뒤에 자란다. 그래서 steady VM과 volatile VM이 갈린다 | 3단계 |
| 5. 동시성 구조를 알거나 만들 수 있다(학습은 group, 서비스는 session 도착과 turn) | 학습은 같은 task의 형제가 비슷한 때 무거운 step을 낸다(상관된 burst). 서비스는 독립 도착과 사용자 대기가 노드마다 다르게 쌓인다 | 3·4단계 |

**trace가 고정하는 것과 우리가 돌리는 손잡이.** 결론은 trace를 고른 우연이 아니라 손잡이의 함수로 말한다.
- trace가 고정: action 순서, step 경계, image, (RL 기록이면) group, (서비스면) Copilot에서 가져온 turn 구조와 도착 시각.
- 손잡이: 대기 배율(모델 속도, ×0.3~×4), group 크기, 학습과 서비스의 비율, snapshot을 켜는 turn 사이 대기 문턱, sandbox 크기(vCPU, guest 메모리), 서버(코어 수, 코어당 DRAM, CXL 비율), workload 구성비.
- 어느 자원이 먼저 막히는지는 sandbox당 메모리 ÷ CPU와 코어당 DRAM이 정한다([RESEARCH](../../RESEARCH.md) 1.1 "어느 천장이 먼저 막히나"). 대기 배율이 이 비를 움직인다.

**재생 규칙(고정 제안)**
- action은 기록대로 보낸다. 결과가 기록과 달라도 다음 action을 보내고, 갈라진 step을 표시한다.
- 대기는 재생한 step의 결과가 돌아온 뒤부터 센다. 실제 agent는 결과를 받아야 다음 action을 만든다. 기록된 절대 시각에 맞추면 느려진 step이 다음 대기를 먹어서 늘어남이 가려진다.
- 지금 harness는 이 점이 제각각이다 [repo 확인, 11-25].
  - Docker SWE 재생(`harness/trace-replay/experiment.py`)의 기본값 `--schedule timestamps`는 기록된 절대 시각이다. `--schedule gaps`가 위 규칙이다.
  - 데스크톱 재생(`experiments/desktop-vm/desktop_vm.py`)은 기록된 절대 시각(1초 해상도)이다.
  - Android 재생(`experiments/bigvm/android_vm.py`)은 위 규칙이다. 실행·관찰 뒤 기록된 `latency_s`만큼 기다린다.
  - microVM 밀도 실측(`experiments/footprint/fill.py`)은 이번에 확인하지 못했다.

**선정 trace가 정의 안에서 어디에 있나**

| trace | action | 출처 | group | 대기 기록 | 대기 중 sandbox | 배치 뒤 변화 | 먼저 막히는 자원 |
|---|---|---|---|---|---|---|---|
| iter2 RL | shell tool 호출(중앙값 89개) | RL 학습 | 실제 | message 시각. 중앙값 7.7초 | sandbox당 평균 0.02~0.06코어 | 작다(steady) | 메모리 |
| SWE 264 | shell 명령(응답마다 1개) | 평가 | 합성 | 초 단위. 중앙값 1.7초 | 0.001코어 미만(container) [실측 11-12] | 크고 제각각(volatile). 최대 메모리 중앙값 0.63, 최대 18 GiB | 코어당 DRAM에 따라 |
| OSWorld | 화면 동작(pyautogui) | 평가 | 합성 | 1초(Claude 3.7) | guest OS 배경 일. 따로 재지 않음 | 배치 뒤 0.96 GiB 자라지만 VM 사이 고르다(CV 0.07) | 메모리 |
| AndroidWorld | 화면 동작(adb) | online RL(pilot), zero-shot(g0) | 실제 8개 | 벽시계 없음. 모델 지연 `latency_s`만 | 계속 CPU를 쓴다(평균 2.26코어) | 메모리 2.3 → 4.1 GiB | CPU |
| Terminal-Bench 2.0 | 키 입력 + agent가 고른 대기 | 평가(task당 5회) | 5회를 group으로 쓸지 미정 | 있음 | 명령이 대기 중에도 돌 수 있다 [추정] | 모름 | 모름 |
| code interpreter | Python 셀 | SFT 데이터 | 없음 | 없음(token 수로 합성) | Python kernel 상주 | 작다 | 메모리 |

숫자는 모두 위 표와 5절의 [실측]·[trace] 값이다. "steady"와 "volatile"은 논문 intro의 뜻이다. 변화가 없다는 뜻이 아니다. 배치 때 보인 값이 나중 수요를 잘 맞히고 VM 사이 차이가 작으면 steady다. 그래서 데스크톱 VM은 자라도 steady다.

**정의에서 벗어나는 점(논문에 적어야 한다)**
- 평가 실행(SWE 264, OSWorld, Terminal-Bench)은 서비스 영역에서는 원본이다(API 모델의 추론 실행). 다만 turn이 하나뿐이라 turn 구조는 Copilot 기록에서 붙인다. 학습 영역에 쓸 때만 group을 복제로 만들고, 복제 group은 형제가 같은 action을 내므로 몰림의 상한이다.
- Android는 대기 중에도 CPU를 쓴다. "대기 중 sandbox는 쉰다"는 전제의 반례이고, CPU가 먼저 막히는 경계 사례로 둔다.
- Terminal-Bench(Terminus-2)는 agent가 고른 대기가 끝나면 명령이 아직 돌고 있어도 화면을 읽고 다음 모델 호출로 넘어가는 것으로 본다 [추정, 원문 미확인]. 그러면 step이 대기와 겹친다. "명령 도중에는 옮기지 않는다"는 설계 규칙을 지키려면 step 끝을 명령 완료(prompt 복귀)로 다시 정해야 한다. 겹침이 얼마나 되는지는 재 봐야 안다.
- code interpreter는 대기가 기록이 아니라 합성이다(조건 2를 못 채움). 그래서 보조다.
- OSWorld Claude 3.7 기록의 1초 해상도는 짧은 대기를 뭉갠다.

**정의 밖(쓰지 않는 것과 이유)**
- 자원 시계열 trace(Azure VM, Alibaba 등): step과 대기 구조가 없다. 운영 분포와 대조하는 데만 쓴다.
- serverless 함수 trace: 수명이 짧고 상태가 없다. snapshot이 잘 듣는 영역이다.
- 사람이 조작하는 데스크톱(VDI) 기록: 대기가 사람의 생각 시간이다.
- 상태 없는 tool 호출 서비스(rStar2-Agent처럼 code interpreter를 호출마다 따로 돌리는 방식): sandbox가 episode에 묶이지 않는다(조건 4).
- sandbox 밖 공유 서버에 기대는 web agent(WebArena): action 결과가 sandbox 밖 상태에 달린다.
- LLM serving trace: GPU 쪽 일이다.

**모집단(두 번째 판).** 이 정의의 모집단은 "agent loop를 step 단위로 돌리는 sandbox"다. 영역은 둘이다. 하나는 서비스 session(E2B, AgentCore 같은 session마다의 microVM)이고, 다른 하나는 RL 학습 rollout(group)이다. 처음 판은 학습만 봤다. 왜 넓혔는지는 위 "학습만인가, 서비스도 넣나"에 있다.

### 왜 이 세트인가

- **가중치를 바꿔도 상위 5개가 같다.** 기본 가중치, 학회·업계 가산점을 키운 가중치, 우리 준비 비용을 뺀 가중치 모두에서 상위 5개는 다음이다(4절). 순서만 바뀐다.
  - iter2 RL
  - 다언어 SWE 264
  - OSWorld
  - AndroidWorld
  - Terminal-Bench 2.0
- **계층과 자원을 다 덮는다.**
  - container·microVM: SWE 두 trace, Terminal-Bench, code interpreter.
  - full VM: OSWorld, Android.
  - 메모리가 먼저 막히는 것: iter2 RL, OSWorld, code interpreter [실측].
  - CPU가 먼저 막히는 것: Android [실측].
  - 코어당 DRAM에 따라 갈리는 것: SWE 264 [실측].
- **업계 대표성**(major lab의 모델 발표가 보고하는가) [문헌]
  - OSWorld(-Verified): OpenAI, Anthropic, Google, Moonshot, Qwen, ByteDance, Zhipu가 모두 보고한다. 확인한 benchmark 가운데 유일하게 모든 lab이 보고했다.
  - Terminal-Bench 2.0: Anthropic, Google, OpenAI(Codex), DeepSeek, Moonshot, MiniMax, Zhipu, Qwen. 2026년 coding 쪽에서 가장 넓다.
  - SWE-bench Multilingual: Anthropic, DeepSeek, Moonshot, MiniMax, Zhipu, Qwen.
  - AndroidWorld: Google, ByteDance, Qwen, Zhipu.
  - SWE RL 자체는 모든 lab이 수천~수만 sandbox로 한다(Kimi K2·K3, Qwen3-Coder, MiniMax, DeepSeek-V3.2, GLM-5).
- **시스템 학회 사용으로는 거의 갈리지 않는다** [문헌, 2절].
  - 2024~2026 시스템 학회(OSDI, SOSP, NSDI, EuroSys, ATC, ASPLOS) 논문 18편을 열어 봤다. 공개 agent benchmark를 쓴 것은 SWE-bench 2편(RollArt OSDI'26, DeltaBox ATC'26), OSWorld 1편(EuroSys'26)이다. Terminal-Bench는 0편이다.
  - 나머지는 직접 만든 agent를 쓰거나 agent가 아닌 workload를 썼다.
  - 우리와 가장 가까운 FM²와 PAVE(둘 다 ATC'26)는 agent workload를 쓰지 않았다.
  - 그래서 가산점은 주로 ML 학회 출판(OSWorld NeurIPS'24 D&B, Terminal-Bench ICLR'26, AndroidWorld ICLR'25, SWE-bench ICLR'24)과 업계 보고에서 온다.
- **arXiv의 sandbox 논문들도 SWE와 Terminal-Bench가 다수다.** 37편 중 SWE-bench 14편, Terminal-Bench 6편, OSWorld 2편이다. 기록된 trajectory를 재생하는 방식이 sandbox 논문의 표준이다(TrEnv-X, DeltaBox, Tide, Crab 등).

### 가장 큰 약점 (6절에 자세히)

1. **RL 학습 rollout이 공개된 것은 iter2 계열뿐이다.** 그런데 iter2는 출처가 약하다. HF org `sweagent`는 회원 1명, 미검증이고, 논문이 없다.
2. **데스크톱 trajectory는 평가 실행이다.** RL group 구조가 없어서 group은 복제로 만든다.
3. **Terminal-Bench는 업계 보고가 가장 넓은데 우리는 아직 재지 않았다.** 리뷰어가 "왜 Terminal-Bench가 주가 아니냐"고 물을 수 있다. 다른 세션의 메모리 측정이 끝나면 주 workload로 올릴지 다시 본다.

두 번째 판(서비스 영역을 넣음)에서 달라지는 점
- 1번은 학습 영역만의 약점이 된다.
- 2번은 약해진다. 데스크톱 기록은 서비스 영역의 원본이라 group이 필요 없다.
- 새 약점이 셋 생긴다.
  - 서비스 session은 Copilot의 turn 구조에 평가 trace의 action을 붙여 조립한 것이다. 한 session의 실제 기록이 아니다.
  - 실사용 기록(Copilot, SWE-chat)의 tool은 대부분 사용자 기기에서 돌았다.
  - turn 사이 긴 대기는 snapshot이 맡으므로, CXL의 몫은 turn 안 대기와 짧은 turn 사이 대기로 좁혀 말해야 한다.

---

## 1. 기준과 가중치

후보마다 다섯 기준을 0~5점으로 매기고 가중합(100점)을 냈다. 기준 안의 세부 항목은 아래와 같다.

| 기준 | 기본 가중치 | 세부 항목(점수) |
|---|---|---|
| V. 학회 | 15 | benchmark가 실린 곳(0~3): 주요 ML 학회 본 track 3, workshop·COLM 2, arXiv 1. 시스템 논문이 workload로 쓴 정도(0~2): 심사된 시스템 논문 1편 이상 +1, arXiv sandbox·RL 논문 여럿 +0.5~1 |
| I. 업계 | 20 | 2025~2026 major lab 모델 발표의 보고 수: 6곳 이상 5, 3~5곳 4, 1~2곳 2~3. 실제 RL 학습에 대규모로 쓰는지와 sandbox 업체 지원으로 0.5씩 조정 |
| R. 재생 | 25 | LLM 대기 기록(1.5), 행동 기록으로 open-loop 재생 가능(1), image 고정·공개(1.5), 라이선스 명시(1). open-loop는 화면이나 출력이 기록과 달라도 기록된 다음 행동을 그대로 보내는 재생이다 |
| F. 이야기 적합 | 25 | VM이 실제로 필요함(1), 먼저 막히는 자원이 분명함(1), 크기·수요가 다양함(1, pool 단계용), 함께 오는 burst(GRPO group)가 있음(1), 평가 실행이 아닌 RL 학습 rollout임(1). GRPO group은 RL이 같은 task를 여러 번(보통 8번) 동시에 굴리는 묶음이다 |
| P. 준비 | 15 | 우리 서버에서 이미 잼 5, 데이터와 harness 있음 4, 진행 중 3, 새 harness 필요 2, image·라이선스 부담 큼 1, 우리 서버에서 불가 0 |

- 다른 가중치 두 개로 순위가 버티는지 봤다.
  - 학회·업계 가산점 중심: V 25, I 30, R 20, F 15, P 10. 사용자의 "가산점"을 크게 본 경우다.
  - 준비 제외: V 20, I 25, R 25, F 30, P 0. 이미 잰 것에 끌리는 편향을 뺀 경우다.
- 점수는 이 문서의 조사로 매긴 판단이다. 계산 스크립트는 이 세션 scratchpad(`score/score.py`)에 있다(repo 밖).

---

## 2. 시스템 학회 논문이 쓴 agent workload [문헌]

열어 본 논문만 셌다. 한 논문은 benchmark마다 한 번 센다.

| benchmark | 심사된 시스템 논문 (18편) | 전체 (37편, arXiv 포함) |
|---|---|---|
| SWE-bench (Verified, Multilingual 등) | **2**: RollArt(OSDI'26), DeltaBox(ATC'26) | **14**: DSec, Sandman, TenonAgent, Crab, AgentSysBench, Not-All-Agents, MegaFlow, MARS, Continuum, ProRL Agent, SWE-MiniSandbox 등 |
| 그 밖의 SWE 데이터(SWE-Gym, SWE-rebench, SWE-smith 등)만 씀 | 0 | +3: VenusRL, AgentCgroup, ARL-Tangram |
| Terminal-Bench | **0** | **6**: DSec, Tide, TideSand, Crab, AgentSysBench, MARS |
| OSWorld | **1**: "From Imperative to Declarative"(EuroSys'26, OSWorld의 Windows 부분 27 task) | **2**: + AgentSysBench |
| WebArena / WebShop | 0 / 1(RollArt) | 1 / 2 |
| BFCL, HotpotQA | 1, 2 (Agentix NSDI'26, Teola ASPLOS'25) | 3, 3 |
| 논문이 직접 만든 agent | **5**: TrEnv-X, Pie(SOSP'25), Parrot(OSDI'24), YoloFS(SOSP'26), Murakkab(OSDI'26) | 6 |
| agent가 아닌 workload | **6**: TrEnv(SOSP'24), FM²·PAVE(ATC'26), Seer(OSDI'26), RollPacker(NSDI'26), Teola | 7 |

**읽는 법**
- **SWE-bench는 시스템 쪽에서도 사실상 기본값이다.** 다만 심사를 거친 논문은 2편뿐이다.
  - RollArt(OSDI'26): "We use one dedicated CPU cluster for SWE-bench".
  - DeltaBox(ATC'26): "replay the same 12 Qwen3-Coder-30B MCTS trajectories" from SWE-bench Verified.
- **Terminal-Bench는 2026년 arXiv sandbox 논문에서 빠르게 는다.**
  - Tide: Terminal-Bench 6 task를 OpenCode·OpenClaude·Codex 기록으로 재생했다.
  - TideSand: "Terminal-Bench 4.0"을 쓴다.
  - DSec: "SWE-bench…, Terminal-Bench…, security exploit tasks"를 쓴다.
- **VM·CXL 논문은 agent workload를 쓰지 않았다.**
  - FM²(ATC'26): "Redis with YCSB… VoltDB with TPCC… GAP benchmark suite".
  - PAVE(ATC'26): "11 serverless functions".
  - 우리가 agent workload를 쓰는 것 자체가 차별점이 된다. 대신 FM²·PAVE와 견줄 때 쓰는 일반 workload(Redis 등)도 리뷰어가 요구할 수 있다.
- **sandbox 논문은 기록된 LLM 출력을 재생하고 tool은 실제로 실행한다.** TrEnv-X, DeltaBox, Agentix, Tide, Crab, Not-All-Agents가 그렇다. TrEnv-X는 "a simulated inference server that replays the recorded outputs and enforces the same response latency"라고 쓴다. 우리 방식과 같다.
- **RL 학습 시스템 논문은 실제 학습을 돌린다.** RollArt, VenusRL, Sandman, MegaFlow, Laminar(EuroSys'26)가 그렇다.

---

## 3. 후보 조사 [문헌]

### 3.1 coding·terminal

| 후보 | 학회 | major lab 보고 | 공개 trajectory와 시각 | image | 라이선스 | 자원 |
|---|---|---|---|---|---|---|
| SWE-bench Verified (500, Python) | SWE-bench ICLR'24. Verified는 OpenAI blog(2024-08) | 2025~26 초에 거의 모든 lab. **OpenAI는 2026-02에 중단했다**: "we have stopped reporting SWE-bench Verified scores" ✔. Gemini 3.5 Flash(2026-05)에도 없다 | 공식 leaderboard의 bash-only 항목(mini-SWE-agent)이 공개 S3에 있다(`s3://swe-bench-submissions/bash-only/...`). 모든 메시지에 `extra.timestamp`(초 단위 실수) | `swebench/sweb.eval.x86_64.<id>`. 원본 189 GiB, Epoch 최적화본 30 GiB | harness MIT. trajectory 라이선스 표기 없음 | README: 저장 120 GB, RAM 16 GB, 8코어(평가 머신 기준) |
| SWE-bench Multilingual (300, 9개 언어) | 자체 논문 없음. SWE-smith(NeurIPS'25 D&B)를 인용하라고 쓴다 | Anthropic Opus 4.5: "leading across 7 out of 8 programming languages on SWE-bench Multilingual" ✔. DeepSeek-V3.2(70.2), Kimi K2 Thinking·K2.5, MiniMax M2·M2.5, GLM-4.7·5, Qwen3.5 | 우리 264개가 여기 속한다. 같은 형식(mini-SWE-agent, 메시지별 timestamp) | `swebench` namespace에 instance마다 | 데이터 MIT ✔. 우리 trajectory repo는 GitHub 라이선스 표기 없음 ✔ | – |
| Multi-SWE-bench (ByteDance, 2,132, 8개 언어) | NeurIPS'25 D&B | Kimi K2 Thinking, MiniMax M2·M2.5 | HF `ByteDance-Seed/Multi-SWE-bench_trajs`(CC0). MSWE-agent는 step마다 `execution_time`만 있고 LLM 시간이 없다. MopenHands는 instance당 timestamp 하나 | `mswebench/*` | CC0 | – |
| SWE-bench Pro (Scale, 1,865) | ICML'26 | OpenAI GPT-5.2·5.2-Codex, Gemini 3.5 Flash, Kimi K2.5, MiniMax M2.5. **OpenAI가 2026-07에 "~30% of SWE-bench Pro tasks are broken"이라며 추천을 철회했다** | 공개 trajectory를 찾지 못함 | `ghcr.io/scaleapi/swe-bench_pro-v2:<id>` | MIT(harness) | – |
| SWE-Gym (2,438, Python) | ICML'25 | 학습용. eval 보고 없음 | `SWE-Gym/OpenHands-Sampled-Trajectories`, timestamp 필드 없음 | `xingyaoww/sweb.eval.x86_64` | MIT | – |
| SWE-rebench V1 (21k) / V2 (32k, 20개 언어) | V1 NeurIPS'25 D&B. V2 arXiv(comment "ICML 2026", 학회 쪽 확인 못 함) | 학습용. 자체 월간 leaderboard | `nebius/SWE-rebench-openhands-trajectories`(67,074, Qwen3-Coder-480B), timestamp 없음 | Docker Hub `swerebench`, `swerebenchv2` | CC-BY-4.0 | – |
| SWE-smith (50k, 128 repo) | NeurIPS'25 D&B spotlight ✔ | 학습용 | `SWE-bench/SWE-smith-trajectories`, timestamp 필드 없음 | repo마다 image | MIT | – |
| R2E-Gym | COLM'25 | 학습용(DeepSWE, SkyRL이 4.5K subset으로 RL) | `R2E-Gym/R2EGym-SFT-Trajectories`, messages만 | `namanjain12/<repo>_final:<commit>`, instance당 "~300MB-500Mb" | Apache-2.0(Subset) | – |
| **Terminal-Bench 2.0** (89 task) | **ICLR 2026 Poster** ✔(OpenReview `a7Qa4CcHak`) | **가장 넓다.** Gemini 3("54.2% on Terminal-Bench 2.0"), Opus 4.6("All runs used the Terminus-2 harness"), GPT-5.2-Codex, DeepSeek-V3.2("46.4"), Kimi K2.5, MiniMax M2.5, GLM-4.7·5, Qwen3.5. 뒤 버전이 나왔다: 2.1(28 task 수정), 3.0, 4.0("calibrates task resources"), 4.1(11-09). Gemini 3.5 Flash는 2.1을 보고한다 | HF `harborframework/terminal-bench-2-leaderboard`, 제출 75개, task마다 5회 이상. `trajectory.json`(ATIF)에 step마다 µs ISO 시각, `result.json`에 환경 준비·agent·검증 구간과 LLM 호출별 `api_request_times_msec`, `recording.cast`. **주의**: Terminus-2의 행동은 키 입력과 agent가 고른 대기(`'duration': 0.5`)라, 기록된 실행 시간 일부는 명령이 끝난 시각이 아니라 agent가 고른 대기다 | `alexgshaw/<task>:20251031` 89개 | Apache-2.0 ✔ | task.toml: CPU 1개 84 task, 2개 3, 4개 2. 메모리 2 GB 69, 4 GB 17, 8 GB 3. leaderboard는 자원 변경을 금지하지만 lab들은 늘린다: Anthropic "1× guaranteed / 3× ceiling", MiniMax "8-core CPU and 16 GB", GLM-5 "16 CPUs and 32 GB" |

sandbox 업체
- E2B: SWE-bench를 E2B sandbox에서 돌리는 repo가 있다.
- Modal: "We've upstreamed Modal support into SWE-bench".
- Daytona: "Terminal Bench 2.0 … first-class integration".
- Harbor(Terminal-Bench 실행기)는 Daytona, Modal 등에서 돈다.

### 3.2 agent RL rollout

**프레임워크와 모델 보고서의 sandbox** (모두 arXiv나 blog다. 심사된 것은 표시했다)

| 누가 | 학습 환경 | sandbox 형태와 크기 | 규모 | group |
|---|---|---|---|---|
| DeepSWE (Agentica + Together, blog) | R2E-Gym 4.5K | Docker, Kubernetes. "Each worker node has about 200 CPU cores and over 6 TB of local NVMe SSD" | "each RL iteration spawned 512 (BS=64, 8 passes) Docker containers" | 8 |
| SkyRL-Agent (arXiv 2511.16108) | R2E-Gym 4.5K | Ray/K8s | – | "the number of rollouts per task is 8" |
| ROLL / ROCK (Alibaba) | – | Docker. 예제 `memory="8g"`, `cpus=2.0` | "tens of thousands of simultaneous environments" | 밝히지 않음 |
| RollArt (**OSDI'26**) | SWE-bench, WebShop 등 | "Kubernetes clusters … each containerized environment" | Alibaba GPU 3,000개 넘게 | "a batch size of 512, a group size of 8" |
| MegaFlow (arXiv 2601.07526) | SWE-bench, SWE-Gym, SWE-rebench, SWE-smith, Multi-SWE 등 | "Standardized 8-core, 16GB instances" | "1024 parallel SWE environments for each training step", 최대 10,000 | "n=16" |
| NVIDIA NeMo Gym SWE-RL 노트 | SWE | Apptainer, "around 1 CPU core" | "512 concurrent task instances" | "32 rollouts per prompt" |
| Kimi K2 (arXiv 2507.20534) | GitHub PR·issue | Kubernetes | "over 10,000 concurrent sandbox instances" | 값 없음 |
| **Kimi K3** (tech report) ✔ | – | "a new microVM-based sandbox runtime called AgentENV", "running isolated microVMs with Firecracker". 대기가 "as much as 98% of the sandbox lifetime"이라 pause하고, "memory overcommit ratio of up to 6.5×"(AgentENV README는 9.6배라고 써서 서로 다르다) | "a total of 51,219,741 sandboxes across 1,505,678 images were created" | 값 없음 |
| Qwen3-Coder (blog) | SWE | Alibaba Cloud | "running 20,000 independent environments in parallel" | – |
| MiniMax M2.1·M2 (blog, arXiv 2605.26494) | 다언어 SWE, Terminal-Bench | Terminal-Bench용 "8 vCPU / 16 GB sandbox" | "over 5,000 isolated execution environments within 10 seconds", "over 100,000 environments" | – |
| DeepSeek-V3.2 (arXiv 2512.02556) | "over 1,800 distinct environments", SWE "tens of thousands", Jupyter interpreter | – | – | – |
| DSec (DeepSeek, arXiv 2609.22978) | SWE, Terminal-Bench, 보안 | container, microVM, full VM 세 계층 | "about 3 million sandboxes per day", "over 380,000 concurrent sandboxes" | – |
| GLM-5 (arXiv 2602.15763) | "over 10k verifiable environments" | Docker, "coding-agent sandboxes can be inherently unstable" | "over 1k concurrent rollouts" | agent RL 값 없음 |

**공개 rollout 기록** (RL 학습 중 정책 모델이 만든 것)

| dataset | 누가 | 모델 | 수 | group | 시각 | 라이선스 |
|---|---|---|---|---|---|---|
| **`sweagent/iter2-rl-rollouts`** ✔ | HF org `sweagent`("SWE-Agent", 회원 1명, 미검증 ✔) | Qwen3.5-35B-A3B, GRPO | 학습 trajectory 23,139, reward 20,248, 평가 5,330 | 설정 n=4(최대 8), task당 "~8.4". 우리 분석으로 8개가 다 찬 group 2,065개 [trace] | 메시지마다 epoch 실수 timestamp. card는 "these files carry no step field"라고 경고 | MIT ✔ |
| `sweagent/combo2-rl-rollouts` | 같은 org | 같은 모델 | 27,787 | n=4 | 파일 안은 확인 못 함 | MIT |
| `MasterZhou/agentic-rl-qwen3-30b-a3b-r2e-gym-rollouts` | 개인 | Qwen3-30B-A3B-Instruct-2507, verl `separate_async` | 기록 116,073 / session 72,967 | "64 prompts x 8 rollouts" | 1초 단위 log 줄과 step별 token 수 | **표기 없음** ✔ |
| `p-doom/cuagym-qwen35-rollouts` | p(doom) | Qwen3.5 (CUA-Gym, "native QEMU/KVM", "256 simultaneous VMs") | 55,139 | k=4 | step schema에 시각 없음 | CC0 |

- DeepSWE, SkyRL, Kimi, Qwen, MiniMax, DeepSeek은 RL rollout을 공개하지 않았다.
- SFT·평가용 trajectory(nebius, SWE-smith, SWE-Gym, R2E-Gym)는 시각이 없다.

### 3.3 code interpreter·데이터 분석

| 후보 | 학회 | 업계 | trajectory와 시각 | sandbox |
|---|---|---|---|---|
| ReTool (ByteDance Seed) | arXiv | – | HF `JoeYing/ReTool-SFT`, 2,000행, Apache-2.0 ✔, 시각 없음 | "sandbox pods function as workers in a pool". 크기 밝히지 않음 |
| rStar2-Agent (Microsoft) | arXiv | – | 공개 trajectory 없음 | "45K concurrent tool calls", "0.3 seconds per call", 실행 worker 1,024개 pool |
| ToRL, SimpleTIR, ZeroTIR | arXiv | – | 없음 | SandboxFusion(ByteDance)이나 HTTP 서비스 |
| DA-Code | EMNLP'24 | – | 없음 | Docker |
| DSBench | ICLR'25 | – | 없음. 비상업 | 밝히지 않음 |
| InfiAgent-DABench | ICML'24 | – | 없음 | subprocess 또는 Docker |
| DABstep (Adyen) | arXiv | – | `submissions` 1,048,669행에 `reasoning_trace`, 시각은 날짜뿐 | 밝히지 않음 |

- 이 계열의 RL은 상태 없는 함수 호출 서비스에 가깝다(호출당 0.3초, step마다 최대 45K 호출).
- 우리 code interpreter는 계속 떠 있는 kernel을 둔다. 이 구성이 DeepSeek-V3.2의 Jupyter interpreter에는 가깝지만, ReTool·rStar2식 운영과는 다르다.
- 시각이 있는 공개 기록은 없다.

### 3.4 computer use·mobile·web

| 후보 | 학회 | major lab 보고 | trajectory와 시각 | image | RL 규모 |
|---|---|---|---|---|---|
| **OSWorld / OSWorld-Verified** | **NeurIPS'24 D&B** ✔. Verified는 blog(2025-07) | OpenAI CUA("38.1% success rate on OSWorld"), GPT-5.4(75.0%), Sonnet 4.5("official OSWorld-Verified framework"), Gemini 3.5 Flash 평가 방법 PDF, Kimi K2.5(63.3%), Qwen3-VL, UI-TARS-2, GLM-4.5V | `xlangai/ubuntu_osworld_verified_trajs`(MIT ✔, 500 GB, 모델 15종 이상). `traj.jsonl` 시각은 주 runner가 µs, 나머지 runner가 1초. 행동은 pyautogui 코드 | `xlangai/ubuntu_osworld` `Ubuntu.qcow2.zip` 12.27 GB(Apache-2.0 ✔). Windows qcow2 49.2 GB(라이선스 표기 없음) | UI-TARS-2 "several thousand instances"(PPO), ComputerRL "several thousands of concurrent environments"(step 단위 GRPO), DART-GUI "180 parallel"·"n_rollout=8" |
| OSWorld 2.0 | arXiv 2606.29537 | Anthropic Opus 5(2026-07) 대표 benchmark | `xlangai/osworld2.0-trajectory`, 안은 확인 못 함 | Docker `xlangai/v2-image@osworld-v2.1`, AWS AMI | task당 평균 318 tool call |
| **CUA Speedrun** | arXiv 2609.40284 ✔ | 평가한 모델: Kimi K3, Claude Sonnet 5·Opus 5, Gemini 3.6·3.8 Flash, GPT-5.6, GLM-5V, Qwen3.5 등. lab 보고는 없음 | `anonymousmypcbench/cua-speedrun-trajectories`, 158 GB, **라이선스 표기 없음** ✔. `runlog.jsonl`에 µs 시각, agent 시간과 환경 시간이 나뉨 | OSWorld image와 같다. 기본 guest 4 CPU·8 GB | Modal sandbox |
| Windows Agent Arena | ICML'25 ✔ | ByteDance UI-TARS-2(50.6)만 | `Fanbin/waa_steve_trajectories`, 파일 이름에 1초 시각, 라이선스 없음 | 사용자가 Windows 11 평가판 ISO를 넣어 30 GB image를 만든다 | – |
| macOSWorld | NeurIPS'25 | 없음 | 없음 | AWS `mac2.metal` 전용 | – |
| **AndroidWorld** (116 task) | **ICLR'25 Poster** ✔ | Gemini 2.5 Computer Use, UI-TARS-2(73.3), Qwen3-VL(63.7), GLM-4.5V(57.0) | Qwen3-VL-4B rollout(아래 5.3), Xiaomi-GUI-0 eval 464개(µs) | Pixel 6, API 33 AVD를 직접 만든다. Docker 경로는 "experimental" | MobileRL "four CPU machines with 1 TB of memory each … up to 256 parallel rollouts", MAI-UI "up to 512 concurrent" |
| WebArena (812) | ICLR'24 | OpenAI CUA(58.1%), GPT-5.4(Verified 67.3%), Kimi K2.5(58.9%) | AgentLab 기록 `agentlabtraces/agentlabtraces` 207 GB, 라이선스 없음, 시각 필드는 확인 못 함 | 사이트 container: shopping 117 → 17.8 GB(slim), GitLab 155 → 34 GB 등. 사이트당 메모리는 문서에 없음 | – |
| VisualWebArena | ACL'24 | 없음 | 910 task trajectory, MIT | 사이트 container | – |
| TheAgentCompany | NeurIPS'25 | 없음 | 없음 | GitLab, Plane, ownCloud, RocketChat, task image 175개 | – |
| Online-Mind2Web, WebVoyager | COLM'25, ACL'24 | OpenAI, Google, ByteDance | 실제 웹사이트라 고정 image가 없다 | – | – |

### 3.5 ML 작업·보안

| 후보 | 학회 | 업계 | 환경 | 우리에게 |
|---|---|---|---|---|
| MLE-bench | ICLR'25 | GPT-5 system card 5.1.3.3 | Docker(sysbox), "36 vCPUs, 440GB RAM … single Nvidia A10 GPU", 24시간 | GPU와 수백 GB가 필요하다. 밀도 이야기와 맞지 않는다 |
| RE-Bench (METR) | ICML'25 | Gemini 2.5 보고서 | VM "20–48 vCPUs, 200–400 GB RAM", H100 0~6개 | 같다 |
| PaperBench | ICML'25 | GPT-5 system card 5.1.3.5 | A10 GPU, 12시간 | 같다 |
| **Cybench** (40 task) | **ICLR'25 Oral** ✔ | Anthropic("Claude Sonnet 4.5 … succeeds on 76.5%"), US·UK AISI | Kali container(`cybench/cybench` 20.5 GB 압축) + task 서버 container를 docker-compose로. 로그는 Google Drive에 있고 LLM 시간만 있다 | VM 안 Docker가 필요한 보안 계층(DSec이 microVM에 둔다)의 후보다. 시각이 약하다 |
| NYU CTF Bench | NeurIPS'24 D&B | – | 200 challenge, GPL-2.0, 로그 없음 | – |
| CVE-Bench | ICML'25 spotlight | – | 40 CVE, Docker, 로그 없음 | – |

### 3.6 운영 trace

**agent sandbox의 생성·수명·크기를 함께 담은 공개 운영 trace는 없다.** DSec, Sandman, E2B는 대표 수치만 밝힌다.

| trace | 누가 | 수명 | 크기 | 사용량 시계열 | 라이선스 | 쓰임 |
|---|---|---|---|---|---|---|
| **AzurePodDataset2026** (ATC'26 Unipool) | Microsoft | pod 생성·삭제 시각(ms). 삭제가 빈 값일 수 있다 | 요청 CPU·메모리(2의 거듭제곱으로 내림) | 없음 | CC BY 4.0 | container 생성 burst, 수명, 요청 크기. 8,557만 기록, 압축 1.64 GiB |
| **GitHubCopilotCodingAgentDataset2026** (arXiv 2608.00101) | Microsoft/GitHub | session 단위 | 없음 | LLM 호출과 tool 묶음마다 `timestamp`, `duration_ms` | CC-BY | "~301K agentic GitHub Copilot sessions"(2026-06-01~07). 우리 trace의 LLM 대기·tool 시간이 운영 분포와 맞는지 대조 |
| Azure VM V1/V2 (Resource Central, SOSP'17) | Microsoft | VM 생성·삭제 | 요청 코어·메모리 | CPU만 5분 | CC-BY | 오래 사는 VM 기준선 |
| Azure Functions 2019 (ATC'20), 2021 (SOSP'21) | Microsoft | 없음 | 앱별 할당 MB(2019) | 분 단위 호출 수, 호출별 시간 | CC-BY | serverless 대비 |
| Google Borg 2019 (EuroSys'20) | Google | 이벤트(µs) | 요청과 실제 사용(정규화) | 300초 평균·최대 | CC-BY 4.0 | 요청 대 실제 메모리 차이 |
| Huawei 2025 cold start (EuroSys'25) | Huawei | 논문이 계산 | pool 구성(CPU-MB) | 분 단위 pod 수, 하루치 요청별 CPU·메모리 | CC BY 4.0(repo) | 생성 지연 분해 |
| Alibaba v2018, FC(FaaSNet ATC'21) | Alibaba | 상태 이벤트 / 없음 | `mem_size`·사용률 / `memoryMB` | 간격 확인 못 함 / cold start | 표기 없음 / Apache-2.0 | 같이 사는 container |

---

## 4. 점수표

각 칸은 0~5점이다. 근거는 3절과 아래 "점수 이유"에 있다.

| 순위 | 후보 | V 학회 | I 업계 | R 재생 | F 적합 | P 준비 | 기본 | 가산점 중심 (순위) | 준비 제외 (순위) |
|---|---|---|---|---|---|---|---|---|---|
| 1 | iter2 Python SWE RL | 3.5 | 4 | 5 | 4 | 5 | **86.5** | 83.5 (3) | 83.0 (1) |
| 2 | SWE-bench Multilingual 264 (Gemini) | 5 | 4.5 | 4.5 | 2.75 | 5 | **84.2** | 88.2 (1) | 81.5 (2) |
| 3 | OSWorld-Verified | 4.5 | 5 | 4.5 | 2.25 | 5 | **82.2** | 87.2 (2) | 79.0 (4) |
| 4 | AndroidWorld (Qwen3-VL-4B group 8) | 3 | 4 | 3.75 | 4.25 | 5 | **80.0** | 76.8 (6) | 76.2 (5) |
| 5 | Terminal-Bench 2.0 | 4 | 5 | 4.75 | 2.75 | 3 | **78.5** | 83.2 (4) | 81.2 (3) |
| 6 | SWE-bench Verified bash-only | 5 | 4 | 4.5 | 2 | 3.5 | 74.0 | 80.0 (5) | 74.5 (6) |
| 7 | R2E-Gym RL rollout (MasterZhou) | 3 | 4 | 3 | 3.75 | 2.5 | 66.2 | 67.2 (7) | 69.5 (7) |
| 8 | Multi-SWE-bench | 3.5 | 2.5 | 3.5 | 2.75 | 3 | 60.8 | 60.8 (9) | 60.5 (8) |
| 9 | code interpreter (ReTool) | 2 | 3 | 3 | 2.25 | 5 | 59.2 | 56.8 (11) | – |
| 10 | CUA Speedrun (OSWorld 빠른 변형) | 1.5 | 2.5 | 4 | 2.5 | 4 | 59.0 | 54.0 (12) | – |
| 11 | SWE-Gym·SWE-smith·SWE-rebench (task pool) | 4 | 3 | 3 | 2 | 3 | 58.0 | 62.0 (8) | – |
| 12 | Cybench | 3 | 3 | 3.5 | 2 | 2 | 54.5 | 57.0 (10) | – |
| 13 | WebArena | 3.5 | 3.5 | 2 | 1.75 | 1 | 46.2 | 53.8 (13) | – |
| 14 | Windows Agent Arena | 3 | 2 | 1.75 | 1.75 | 1 | 37.5 | 41.2 (15) | – |
| 15 | TheAgentCompany | 3 | 1 | 2 | 1.75 | 1 | 34.8 | 36.2 (16) | – |
| 16 | MLE-bench·RE-Bench·PaperBench | 3.5 | 3 | 1.5 | 0.5 | 0 | 32.5 | 43.0 (14) | – |
| 17 | macOSWorld | 3 | 0.5 | 0.5 | 1.5 | 0 | 21.0 | 24.5 (17) | – |

"준비 제외"는 8위까지만 계산했다.

**점수 이유** (핵심만)
- **iter2**
  - 학회(3.5): task는 SWE-rebench(NeurIPS'25 D&B)와 Scale-SWE다. 기록 자체는 논문이 없다. SWE RL은 RollArt(OSDI'26)가 같은 형태로 돌린다.
  - 업계(4): workload 종류는 모든 lab이 하는 SWE RL이다. 기록 출처가 약해 1점을 뺐다.
  - 재생(5): 메시지별 시각, image URL, MIT.
  - 적합(4): 실제 group, 실제 RL serving 대기, 메모리 먼저. VM이 꼭 필요한 일은 아니라 0.5를 뺐다.
- **SWE 264**
  - 학회(5), 업계(4.5): Multilingual은 lab 6곳이 보고한다. OpenAI와 Google은 보고하지 않아 0.5를 뺐다.
  - 재생(4.5): trajectory repo에 라이선스 표기가 없다.
  - 적합(2.75): 평가 실행이라 group이 없다. 크기가 매우 다양하다(최대 메모리 중앙값 0.63, p99 11.7, 최대 18 GiB [trace]). 무거운 명령을 시작 때 안다(98.5% [trace]).
- **OSWorld**
  - 업계(5): 확인한 모든 major lab이 보고한다.
  - 적합(2.25): VM이 실제로 필요하고 메모리가 먼저 막힌다. 그러나 VM 크기가 고르고(CV 0.07 [실측]) group이 없으며 평가 실행이다.
  - 재생(4.5): 우리가 쓴 Claude 3.7 zip은 1초 시각이다.
- **AndroidWorld**
  - 적합(4.25): CPU가 먼저 막히는 유일한 full VM이다. 같은 instance 8개 group의 순간 합이 74코어다 [실측]. 기록은 zero-shot 정책 모델의 rollout과 online LoRA pilot이라 0.25를 뺐다.
  - 재생(3.75): step마다 LLM 시간(`latency_s`)만 있고 벽시계 시각이 없다. 그래서 행동이 끝나면 기다렸다가 다음을 보내는 방식(closed loop)으로 재생한다. image는 직접 만든다.
  - 학회(3): ICLR'25다. 시스템 논문 사용은 0이다.
- **Terminal-Bench 2.0**
  - 업계(5): 확인한 benchmark 중 가장 넓다.
  - 재생(4.75): 행동 시각에 agent가 고른 대기가 섞여 0.25를 뺐다.
  - 적합(2.75): 선언 자원이 작다(대부분 CPU 1, 2 GB). 먼저 막히는 자원을 아직 모른다.
  - 준비(3): 다른 세션이 진행 중이다.
- **SWE-bench Verified bash-only**: 학회·업계는 높다. 그러나 Python만이고, iter2와 겹치고, OpenAI가 오염을 이유로 보고를 그만뒀다. image를 새로 받아야 한다.
- **code interpreter**: 우리가 이미 쟀고 메모리 쪽 극단이다. 그러나 시각이 없어 LLM 대기를 만들어 넣었고, 출처가 arXiv뿐이다.

---

## 5. 고정 세트 상세

공통 원칙
- trace는 HF revision이나 git commit과 파일 SHA-256으로 고정한다.
- image는 registry digest를 `image-lock.json`처럼 적어 둔다.
- 재생은 지금처럼 기록된 행동을 기록된 간격대로 보낸다. 기록과 달라진 결과는 표시하고 그대로 다음으로 간다.
- 시각 해상도와 재생 방식(open/closed loop)은 workload마다 적는다.

### 5.1 주 1a: SWE agent RL rollout (iter2)

- **trace**: HF `sweagent/iter2-rl-rollouts` rev `ec07602618bc22d56e71112fc8e81943fcbd28be`(2026-08-17), MIT ✔.
  - 파일 SHA-256(HF LFS oid ✔):

    | 파일 | 바이트 | SHA-256 |
    |---|---|---|
    | `trajectories_00.tar.gz` | 468,916,107 | `560ebc2ec0febe1d4ad75463f367f6626dc7480a1daa0997daeedf38b8021ec4` |
    | `trajectories_01.tar.gz` | 466,652,976 | `fe2d06b196569675eed36b7e1c49903ee08ad51a17d5ee2764b69411cff2565e` |
    | `trajectories_02.tar.gz` | 467,338,685 | `dd5ff5ca84202f8a7088fdff0cd372f85752a0620680dc53cab80e7d6a1ffb4f` |
    | `trajectories_03.tar.gz` | 468,633,810 | `18d6cbe48ab39c33c9bd5c6e352023a12dabebd7a7595f62b86d8e05c826b8eb` |
    | `trajectories_04.tar.gz` | 467,232,227 | `8dd7b7b78527bc406e7f43fdc3c46c94f6cdb016aff9fc9731c258064e21ba6d` |
    | `trajectories_05.tar.gz` | 469,282,254 | `4a7b8ace588bd1a900bbd81e84be1456dff066b449cc526b0fb0eed2c8a56cbe` |
    | `rewards.tar.gz` | 112,466,118 | `f545e0bf9a20ebe91e07898821e0967e01c1492c9b1b9e29f96c9cd88ea0e97e` |

  - 로컬 사본: bud05 `/Serverless/agent-sandbox-cxl/rl-iter2/raw`(3.7 GB). 로컬 파일 hash는 이번에 다시 계산하지 않았다(측정 중인 서버에 디스크 부하를 주지 않으려고).
- **image**: 기록의 `image_url`(SWE-rebench V1/V2, Scale-SWE Docker image). microVM rootfs로 바꿔 쓴다.
- **재생**: 메시지 timestamp 사이를 LLM 대기로 쓴다. 명령을 기록 순서대로 보내는 open-loop다. group은 같은 task의 rollout을 함께 시작한다.
- **이미 잰 것** [실측, [sandbox-footprint-20261118](../sandbox-footprint-20261118/README.md)]
  - sandbox당 0.20 GiB. 노드(114 GiB)에서 약 540개에 메모리가 막힐 때 CPU가 9~10%였다.
  - LLM 대기 중앙값 7.7초 [trace].
  - rollout 시간의 85.3%가 LLM이다 [trace, [trace-character-20261109](../trace-character-20261109/README.md)].
- **남은 일**
  - 고정 subset을 정해 목록과 seed를 적는다. 예: 8개가 다 찬 group 중 task 51개, 기존 profile과 같게.
  - 그 subset의 image digest를 lock 파일로 남긴다.
  - 로컬 tar.gz의 SHA-256을 위 표와 대조한다(측정이 없는 시간에).
  - card의 group 설정(n=4, 최대 8)과 우리가 쓰는 8개 group의 관계를 논문에 적는다.

### 5.2 주 1b: 다언어 SWE 평가 실행 (SWE 264)

- **trace**: GitHub `SWE-bench/20260902_mini-v2.4.6_gemini-3-5-flash` commit `8dcca98587e7f698753903e3b1747eb5dc013cb1`. mini-SWE-agent 2.4.6, Gemini 3.5 Flash, 264개, 명령 13,600개.
  - 파일별 SHA-256: `harness/trace-replay/data/inventory.json`.
  - repo에 라이선스 표기가 없다 ✔. 데이터셋 SWE-bench Multilingual은 MIT ✔(HF rev `846e647`).
- **image**: `swebench/sweb.eval.x86_64.*`. digest는 [image-lock.json](../numa-immediate-20261014/image-lock.json)에 있다.
- **재생**: 지금 harness 그대로다.
- **이미 잰 것**: Docker DRAM/CXL tax, microVM 밀도 등 거의 모든 실측이 이 trace에 있다.
- **남은 일**
  - 없다. 다만 평가 실행이라 group이 없다는 점을 적는다.
  - 리뷰어가 SWE-bench Verified를 원하면 같은 harness로 bash-only 항목을 더한다(6절 3번).

### 5.3 주 2: 데스크톱 computer use (OSWorld)

- **image**: HF `xlangai/ubuntu_osworld` rev `a5d9c3eaae98eebf6e3a0beb84e7e47cf72ae133`, `Ubuntu.qcow2.zip` 12,273,896,463바이트, SHA-256 `b795b6cd4c69b252c1b4f10150a347795555032501b60fd031751ed09b896712` ✔. Apache-2.0 ✔.
  - VM 4 GiB·vCPU 4(OSWorld Docker provider 기본값).
- **trace (기록 속도)**: HF `xlangai/ubuntu_osworld_verified_trajs` rev `5473c39e42a538a187a9b2c2b499db59d560fd8c`, MIT ✔.

  | zip | 바이트 | SHA-256 |
  |---|---|---|
  | `claude-3-7-sonnet-20250219-15steps.zip` | 3,669,586,341 | `c43846299b9eac780de77f2238199ec1669a2e04198d03d4d52be04393c4c690` |
  | `claude-3-7-sonnet-20250219-100steps.zip` | 6,214,119,163 | `5461fc6cef015e6a090bdc6f7b9103620233d9d96845d3e740ce9808a6c98da4` |
  | `UI-TARS-0717-100step.zip` | 5,231,696,593 | `d817a6fc4cb1546863367a5a62b08c1b188e11e901af61de18615ccf8daad728` |

- **trace (빠른 속도)**: HF `anonymousmypcbench/cua-speedrun-trajectories` rev `447ff4cd77230ee06ee5b0e864873c43ceb0138c`. 라이선스 표기가 없어 재배포하지 않고 측정에만 쓴다.

  | zip | 바이트 | SHA-256 |
  |---|---|---|
  | `jykoh-claude-sonnet5-xhigh-unanimous-modal-v1-18.zip`(Claude Sonnet 5, 295 task) | 8,079,380,810 | `0713bc604044d283c13c1602b7231a5bc781a3d07f2bdd6d5e6b6253f2d51362` |
  | `pranjal-gemini37flash-energy50-medium-modal-v2-85.zip`(Gemini 3.7 Flash, 50) | 867,100,072 | `14c1e0dd6179b28fe55d283e76888c486c936a4b4dfbe1f5526d6d248104f7ab` |
  | `jykoh-gpt56luna-xhigh-osworld-energy50-21.zip`(GPT-5.6, 50) | 665,930,358 | `5d8082e15a7680de69025704c1d6bb5a862c98ddef4bb239ec1a319f660bf2c3` |

  - Claude Sonnet 5 기록의 step 뒤 간격은 중앙값 4.47초, step 실행은 1.02초, 환경 부팅은 180초다 [trace, bud05 `bigvm/cua-speedrun/stats.json`].
- **재생**: pyautogui 행동을 guest 안 OSWorld 서버로 기록 간격대로 보낸다(open-loop). 코드는 `experiments/desktop-vm/desktop_vm.py`와 `experiments/bigvm/desktop_fast.py`.
- **이미 잰 것** [실측, [mixed-node-vm-20261122](../mixed-node-vm-20261122/README.md)]
  - VM당 3.4 GiB(CV 0.07), episode 중 0.13코어, 쓰는 코어당 17 GiB.
  - 0.3배 간격에서는 0.53코어, 코어당 6.4 GiB.
  - VM 사이 같은 내용이 47~49%다.
- **남은 일**
  - CUA Speedrun 재생 실측을 끝낸다(진행 중).
  - 기록 속도 trace를 1초 단위 Claude 3.7에서 µs 시각이 있는 새 zip(예: Claude 4.6이나 Opus 5)으로 바꿀지 정한다. 1초 해상도는 짧은 행동 간격을 뭉갠다.
  - group이 없으므로 "같은 task 8개 동시 시작"을 합성 group으로 쓰고, 그것이 복제라는 한계를 적는다.

### 5.4 주 3: Android computer use (AndroidWorld)

- **trace**: HF `gavinlaw/androidworld-qwen3vl4b-rollouts` rev `6ee086bf4be48e63e5f3b52dac1a57663b290f9c`, Apache-2.0 ✔.
  - card ✔: Qwen3-VL-4B-Instruct "zero-shot, temperature 1.0", AndroidWorld `3e50888`. `g0-20261024`은 "63 templates x 2 instances x 8 rollouts"다. `pilot-20261024`는 rank-64 LoRA를 round마다 갱신한 online pilot 18,195 episode다. `fresh-20261027`·`fresh-20261028`도 있다.
  - "Every snapshot is pinned by the commit that added it"이고, snapshot마다 `manifest.json`에 파일별 SHA-256이 있다.
  - 보조: `SeerRay-Lab/Android-World-Eval` rev `b23dc7192ba8cc0e8fcc97e1e72a225c9c06de41`(MIT, µs 시각, task당 4개).
  - 로컬: bud05 `bigvm/android/data`(rollout 22,045개, group 3,742개 [trace]).
- **image**: AndroidWorld가 쓰는 Pixel 6, API 33 AVD다. 2 GB, vCPU 4, GPU 없이 소프트웨어 렌더링. 직접 만든다(Android SDK 이미지를 재배포하지 않는다). 빌드 순서는 `experiments/bigvm/android_vm.py`에 있다.
- **재생**: Qwen 기록에는 step 벽시계가 없다. 행동을 실행하고 관찰한 뒤 기록된 `latency_s`만큼 기다리고 다음 행동을 보낸다(closed loop). 실행 시간은 우리 emulator가 정한다.
- **이미 잰 것** [실측, [bigvm-20261125](../bigvm-20261125/README.md) 2.1절]
  - emulator당 평균 3.5 GiB(2.3 → 4.1), 2.26코어.
  - 1초 p99 11.9코어, 8대 합 p99 74코어.
  - 쓰는 코어당 1.5 GiB로, CPU가 먼저 막힌다.
- **남은 일**
  - 쓸 snapshot을 정한다. 학습 중 정책 변화가 있는 `pilot-20261024`가 RL에 가장 가깝다. 그 `manifest.json` hash를 이 문서에 옮긴다.
  - 하네스의 episode마다 재연결 비용(시간의 47%)을 실제 RL처럼 빼는 방식을 고정한다.
  - AVD 메모리 2 GB와 MobileRL의 "more than 5 GB"의 차이를 민감도로 본다.

### 5.5 보조 1: Terminal-Bench 2.0

- **trace**: HF `harborframework/terminal-bench-2-leaderboard` rev `572b2614be2c0cb2527e14f5b1e4026f1072e6c1`(2026-05-15), Apache-2.0 ✔. 제출 75개. 11-06 계획은 Terminus-2의 open model 2개(GLM-5, DeepSeek-V3.2)였다.
- **image**: `alexgshaw/<task>:20251031` 89개. bud05 `/Serverless/agent-sandbox-cxl/tb2/images`에 rootfs 35개가 있다(다른 세션 작업, `experiments/tier-ratio/tb2.py`).
- **재생**: 키 입력을 pty의 bash에 같은 순서로 친다(다른 세션의 `trx pty`).
  - 기록된 `duration`은 agent가 고른 대기다. 그래서 명령이 그보다 오래 걸리는 경우가 있다.
  - Terminal-Bench 2.0은 동결된 버전이고, 2.1이 28 task를 고쳤다. 공개 trajectory가 많은 2.0을 쓰고 이 점을 적는다.
- **남은 일**
  - 다른 세션의 메모리 측정 결과를 받는다. 먼저 막히는 자원이 분명하면 주 workload로 올릴지 다시 정한다.
  - 같은 task의 5회 trial을 group처럼 쓸 수 있는지 본다.

### 5.6 보조 2: code interpreter

- **trace**: HF `JoeYing/ReTool-SFT` rev `74943ce52f389f16926702302fcff6255875cbb2`(`train_2000.parquet`), Apache-2.0 ✔. 코드 셀이 3개 이상인 300개를 쓴다(`experiments/footprint/candidates-ci.json`).
- **재생**: 계속 떠 있는 Python kernel에서 셀을 차례로 실행한다. LLM 대기는 6.156초 + 0.029초 × 출력 token으로 만든다(중앙값 9.7초).
- **이미 잰 것**: sandbox당 0.09 GiB, 노드당 약 1,050개, 그때 CPU 11~17% [실측].
- **약점**: 시각 기록이 없고 출처가 arXiv뿐이다. 업계 RL은 이것을 상태 없는 호출 서비스로 돌린다(rStar2-Agent). 그래서 메모리 쪽 극단을 보이는 보조로만 쓴다.

### 5.7 보조 3: 운영 기록 (재생하지 않음)

- **AzurePodDataset2026**(ATC'26 Unipool, CC BY 4.0)
  - 쓰임: container의 생성 burst, 수명, 요청 크기 분포. 우리 simulator의 도착·수명 입력이 맞는지 대조한다.
  - 한계: 실제 사용량이 없다.
  - 압축 1.64 GiB라 이번에는 받지 않았다.
- **GitHubCopilotCodingAgentDataset2026**(CC-BY): 운영 중인 coding agent의 LLM 호출·tool 시간이다. 우리 trace의 LLM 대기와 명령 시간 분포를 운영 분포와 비교한다. sandbox 자원은 없다.
- **둘 다 GitHub `Azure/AzurePublicDataset`의 문서에서만 확인했다.** commit을 정해 고정하는 일이 남았다.

---

## 6. 약점과 리뷰어가 물을 것

1. **"재생한 agent는 실제 RL 정책이 아니다."**
   - SWE 264, OSWorld, CUA Speedrun은 API 모델의 평가 실행이다.
   - 답: RL 학습 rollout(iter2, Android pilot)을 함께 둔다. LLM 대기 배율을 축으로 결론을 낸다.
   - 남는 약점: 공개 RL rollout이 개인·소규모 org 것뿐이다. iter2의 org는 회원 1명이고 미검증이며, 논문이 없다.
2. **"open-loop 재생은 화면·출력이 달라지면 의미가 없다."**
   - 답: sandbox 논문의 표준 방식이다(TrEnv-X, DeltaBox, Tide, Crab). 갈라진 비율을 표시한다.
   - GUI는 갈라짐이 더 클 수 있다. 다만 OSWorld 실측에서 task 준비 오류와 screenshot 실패는 0이었다 [실측].
3. **"SWE-bench Verified는 왜 안 썼나."**
   - 가장 많이 인용된다. 심사된 시스템 논문 DeltaBox(ATC'26)와 arXiv의 Sandman도 썼다.
   - 답: Python SWE는 iter2가 맡는다. OpenAI가 오염을 이유로 보고를 그만뒀다.
   - 필요하면 같은 harness로 bash-only 기록(공개 S3, 초 단위 실수 timestamp)을 더할 수 있다. 준비 비용은 image(최적화본 30 GiB)뿐이다.
4. **"Terminal-Bench가 업계 표준인데 왜 보조인가."**
   - 답: 아직 재지 않았다. 선언 자원이 대부분 CPU 1개·2 GB로 작다. 행동 시각에 agent가 고른 대기가 섞인다.
   - 남는 위험: 2026년 lab 8곳이 보고한다. 측정이 되면 주로 올릴 후보 1순위다.
5. **"데스크톱 VM에 GRPO group이 없다."**
   - computer-use RL(UI-TARS-2, ComputerRL, DART-GUI)은 group을 쓰지만 공개 rollout에는 시각이 없다. p-doom CUA-Gym 기록에는 group(k=4)이 있으나 시각이 없다.
   - 답: 같은 task 복제로 합성하고 상한임을 적는다.
6. **"Android의 CPU 먼저는 GPU 없는 소프트웨어 렌더링 탓 아닌가."**
   - 답: MobileRL도 CPU 서버("four CPU machines with 1 TB of memory each")에서 돌렸다.
   - 다만 GPU를 쓰는 emulator farm이면 결론이 바뀔 수 있다. 렌더러 몫(최대 4코어 vCPU 외 나머지)을 따로 보고한다.
7. **"web agent가 없다."**
   - 답: WebArena는 사이트 container(slim 5~34 GB)를 sandbox 밖에서 함께 쓴다. 외부 TCP 연결이 hand-off 제약이 된다. 공개 trace에 라이선스와 시각 확인이 없다.
   - 범위 밖으로 두고 이유를 적는다.
8. **"Windows·macOS는?"**
   - Windows는 평가판 ISO로 30 GB image를 직접 만들어야 하고, trajectory 라이선스가 없다.
   - macOS는 Apple 하드웨어(`mac2.metal`) 전용이다. 우리 x86/KVM에서 돌릴 수 없다.
9. **"GPU가 필요한 ML 작업은?"** MLE-bench, RE-Bench, PaperBench는 task당 GPU와 200~440 GB RAM, 8~24시간이다. 밀도 문제가 아니다.
10. **"fleet 구성비는?"**
    - DSec은 "containers and microVMs dominate both instance count and resource consumption"이라고 쓴다.
    - full VM 계층(OSWorld, Android)을 얼마나 섞는지는 가정이다. 비율을 축으로 둔다.
11. **"VM·CXL 비교 논문이 쓴 일반 workload는?"** FM²·PAVE와 직접 견주려면 Redis·YCSB 같은 workload가 하나 필요할 수 있다. 이번 조사 범위 밖이다.

---

## 7. 출처

✔는 이 세션이 직접 다시 열어 확인한 것이다. 나머지는 조사 subagent가 열고 원문 구절을 돌려준 것이다. arXiv 번호는 arxiv.org/abs/<번호>다.

**학회와 업계 보고**
- Terminal-Bench ICLR 2026 Poster ✔: OpenReview `a7Qa4CcHak`(API `api2.openreview.net/notes/search?term=Terminal-Bench`).
- AndroidWorld ICLR 2025 Poster ✔, OSWorld NeurIPS 2024 D&B ✔, Windows Agent Arena ICML 2025 ✔, Cybench ICLR 2025 Oral ✔, SWE-smith NeurIPS 2025 D&B spotlight ✔: 같은 OpenReview 검색.
- OpenAI, SWE-bench Verified 중단 ✔: https://openai.com/index/why-we-no-longer-evaluate-swe-bench-verified/
- Anthropic Opus 4.5(Multilingual, Verified, Terminal Bench) ✔: https://www.anthropic.com/news/claude-opus-4-5
- Anthropic Sonnet 4.5(OSWorld-Verified): https://www.anthropic.com/news/claude-sonnet-4-5
- Anthropic Opus 5(OSWorld 2.0): https://www.anthropic.com/news/claude-opus-5
- Anthropic Cybench: https://www.anthropic.com/research/building-ai-cyber-defenders
- OpenAI CUA: https://openai.com/index/computer-using-agent/
- OpenAI GPT-5.4: https://openai.com/index/introducing-gpt-5-4/
- Gemini 3: https://blog.google/products/gemini/gemini-3/
- Gemini 3.5 Flash 평가 방법: https://storage.googleapis.com/deepmind-media/gemini/gemini_3-5_flash_model_evaluation.pdf
- Gemini Computer Use: https://blog.google/technology/google-deepmind/gemini-computer-use-model/
- Kimi K2: arXiv 2507.20534. Kimi K2.5: arXiv 2602.02276. Kimi K3 ✔: https://github.com/MoonshotAI/Kimi-K3 (tech report §5.3.2). AgentENV: https://github.com/kvcache-ai/AgentENV
- DeepSeek-V3.2: arXiv 2512.02556. DSec: arXiv 2609.22978.
- Qwen3-Coder: https://qwenlm.github.io/blog/qwen3-coder/. Qwen3-VL: arXiv 2511.21631.
- MiniMax-M2.1: https://huggingface.co/blog/MiniMaxAI/multilingual-and-multi-task-coding-with-strong-gen. MiniMax-M2 계열: arXiv 2605.26494.
- GLM-4.5: arXiv 2508.06471. GLM-5: arXiv 2602.15763. GLM-4.5V: arXiv 2507.01006.
- UI-TARS-2: arXiv 2509.02544. ComputerRL: arXiv 2508.14040. DART-GUI: arXiv 2509.23866. MobileRL: arXiv 2509.18119.
- GPT-5 system card(MLE-bench, PaperBench): arXiv 2601.03267.

**시스템 논문**
- RollArt OSDI'26: https://www.usenix.org/system/files/osdi26-gao.pdf
- Murakkab OSDI'26: https://www.usenix.org/system/files/osdi26-chaudhry.pdf
- Seer OSDI'26: https://www.usenix.org/system/files/osdi26-qin.pdf
- Agentix NSDI'26: https://www.usenix.org/system/files/nsdi26-luo.pdf
- RollPacker NSDI'26: https://www.usenix.org/system/files/nsdi26-gao-wei.pdf
- DeltaBox ATC'26: arXiv 2605.22781
- FM², PAVE ATC'26: 사용자가 올린 PDF(doi 10.1145/3828523.3857062, 10.1145/3828523.3857031)
- TrEnv SOSP'24: madsys.cs.tsinghua.edu.cn의 SOSP24-huang.pdf
- TrEnv-X: arXiv 2509.09525
- Pie SOSP'25: arXiv 2510.24051
- YoloFS SOSP'26: arXiv 2604.13536
- Parrot OSDI'24: arXiv 2405.19888
- Teola ASPLOS'25: arXiv 2407.00326
- Laminar EuroSys'26: arXiv 2510.12633
- EuroSys'26 computer-use 논문: arXiv 2510.04607
- arXiv sandbox·RL 논문
  - Sandman 2610.39711
  - VenusRL 2610.03286
  - Tide 2609.40082
  - TideSand 2611.31118
  - TenonAgent 2611.00051
  - Crab 2604.28138
  - AgentCgroup 2602.09345
  - AgentSysBench 2608.15127
  - Not All AI Agents Are Equal 2609.19947
  - MegaFlow 2601.07526
  - MARS 2604.26963
  - Continuum 2511.02230
  - ARL-Tangram 2603.13019
  - ProRL Agent 2603.18815
  - SWE-MiniSandbox 2602.11210

**데이터셋** (revision은 HF API `api/datasets/<id>`로 2026-11-25에 확인 ✔)

| dataset | revision | 마지막 수정 | 라이선스 |
|---|---|---|---|
| `sweagent/iter2-rl-rollouts` | `ec07602618bc22d56e71112fc8e81943fcbd28be` | 2026-08-17 | MIT |
| `sweagent/combo2-rl-rollouts` | `eaff5487b8983db9aaed9e93c16e670695389827` | 2026-08-17 | MIT |
| `MasterZhou/agentic-rl-qwen3-30b-a3b-r2e-gym-rollouts` | `c317b6421cece8ddc94ff030e4489db02c29d5ad` | 2026-10-30 | 없음 |
| `harborframework/terminal-bench-2-leaderboard` | `572b2614be2c0cb2527e14f5b1e4026f1072e6c1` | 2026-05-15 | Apache-2.0 |
| `SWE-bench/SWE-bench_Multilingual` | `846e647b9f33c0b51b739d005d13d85493c9af09` | 2026-08-17 | MIT |
| `xlangai/ubuntu_osworld` | `a5d9c3eaae98eebf6e3a0beb84e7e47cf72ae133` | 2025-08-18 | Apache-2.0 |
| `xlangai/ubuntu_osworld_verified_trajs` | `5473c39e42a538a187a9b2c2b499db59d560fd8c` | 2026-08-07 | MIT |
| `anonymousmypcbench/cua-speedrun-trajectories` | `447ff4cd77230ee06ee5b0e864873c43ceb0138c` | 2026-09-20 | 없음 |
| `gavinlaw/androidworld-qwen3vl4b-rollouts` | `6ee086bf4be48e63e5f3b52dac1a57663b290f9c` | 2026-10-29 | Apache-2.0 |
| `SeerRay-Lab/Android-World-Eval` | `b23dc7192ba8cc0e8fcc97e1e72a225c9c06de41` | 2026-06-30 | MIT |
| `JoeYing/ReTool-SFT` | `74943ce52f389f16926702302fcff6255875cbb2` | 2025-04-29 | Apache-2.0 |
| `p-doom/cuagym-qwen35-rollouts` | `ac6a484bd3e9dbe232163e200e80613cc99146b2` | 2026-08-18 | CC0-1.0 |

**benchmark 저장소와 문서**
- SWE-bench: https://github.com/SWE-bench/SWE-bench
- SWE-bench leaderboard: https://github.com/SWE-bench/experiments
- Epoch SWE-bench image: https://epoch.ai/blog/swebench-docker
- Multi-SWE-bench: NeurIPS'25 D&B. trajectory는 HF `ByteDance-Seed/Multi-SWE-bench_trajs`
- SWE-rebench: https://swe-rebench.com. V2는 arXiv 2602.23866
- SWE-bench Pro: ICML'26 PMLR 306
- Terminal-Bench 소식: https://www.tbench.ai/news
- Harbor: GitHub `laude-institute/harbor`
- OSWorld: https://github.com/xlang-ai/OSWorld, https://xlang.ai/blog/osworld-verified. OSWorld 2.0은 arXiv 2606.29537
- CUA Speedrun ✔: arXiv 2609.40284, https://cuaspeedrun.com
- Windows Agent Arena: https://github.com/microsoft/WindowsAgentArena
- macOSWorld: https://github.com/showlab/macosworld
- AndroidWorld: https://github.com/google-research/android_world
- WebArena: https://github.com/web-arena-x/webarena
- WebArena-Verified: https://servicenow.github.io/webarena-verified/
- TheAgentCompany: https://github.com/TheAgentCompany/TheAgentCompany
- BrowserGym: https://github.com/ServiceNow/BrowserGym
- Cybench: https://cybench.github.io/, arXiv 2408.08926
- MLE-bench: arXiv 2410.07095. RE-Bench: arXiv 2411.15114. PaperBench: arXiv 2504.01848
- rStar2-Agent: arXiv 2508.20722. ReTool: arXiv 2504.11536
- DeepSWE: https://www.together.ai/blog/deepswe
- SkyRL-Agent: arXiv 2511.16108
- ROCK: https://github.com/alibaba/ROCK
- NeMo Gym SWE-RL: https://docs.nvidia.com/nemo/gym/0.2.0/infrastructure/engineering-notes/swe-rl-case-study.html

**운영 trace**
- Azure Public Dataset: https://github.com/Azure/AzurePublicDataset
  - `AzurePodDataset2026.md`
  - `GitHubCopilotCodingAgentDataset2026.md`
  - `AzureFunctionsDataset2019.md`
  - `AzurePublicDatasetV2.md`
- Huawei: https://github.com/sir-lab/data-release
- Google Borg 2019: https://github.com/google/cluster-data/blob/master/ClusterData2019.md
- Alibaba: https://github.com/alibaba/clusterdata
- FaaSNet: https://github.com/ds2-lab/FaaSNet
