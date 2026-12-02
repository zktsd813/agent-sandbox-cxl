# contribution 정리 (2026-11-25)

사용자 요청(11-25, 원문): "우리의 contribution을 5가지 정도로 정리해봐. 일단 요약본 부터 EPT도 하나로 넣자 일단 PAVE와 같이"

이 문서는 새로 재지 않았다. [RESEARCH.md](RESEARCH.md), 논문 초안(`~/agent-sandbox-cxl/paper/sections/intro.tex`, `design.tex`, `related.tex`), [results/](results/)의 README, memory 노트(`~/.claude/projects/-home-ijkim-agent-sandbox-cxl/memory/`)에서 모았다.

**수치 표시**
- [실측]: 우리가 잰 값이다. 서버 한 대 안에 가짜 서버 두 대를 띄운 중첩 가상화 실험은 [실측, nested lab]으로 따로 표시한다. 이 값은 성능 주장에 쓰지 않는다.
- [sim]: simulator 값이다. 입력은 실측 trace다.
- [계산]: 잰 원자료를 모형 없이 다시 센 값이다.
- [추정]: 계산으로 옮긴 값이거나 아직 재지 않은 값이다.
- [문헌]: 남의 논문과 자료에서 온 값이다.

**용어**
- **step**: 명령 하나다. 도착부터 결과까지를 말한다. step 사이에 sandbox는 LLM 응답을 기다린다.
- **hand-off**: VM 메모리를 CXL pool에 둔 채, 실행하는 노드만 바꾸는 이동이다.
- **demotion**: DRAM → CXL 이동이다. **promotion**: CXL → DRAM 이동이다.
- **EPT**(extended page table): guest 물리 주소를 host 물리 주소로 바꾸는 하드웨어 page table이다. 빈 EPT로 재개한 VM은 page를 처음 건드릴 때마다 멈춘다(EPT violation). 그때마다 hypervisor가 칸을 채운다. 4 KiB page면 1 GiB에 약 26만 번이다.
- **dirty log**: hypervisor가 live migration을 위해 이미 기록하는, VM이 쓴 page 목록이다. Intel의 PML(page modification logging)이 이것을 하드웨어로 기록한다.

실서버 두 대(bud04 + bud05) hand-off 수치는 아직 `docs/results/`에 README가 없다. 그래서 memory 노트와 원자료 경로로 출처를 적었다.

---

## 요약 (11-26 고침: load balancing을 축으로, 1·2를 합치고 3을 둘로 나눔)

1. **노드 사이 load balancing.** 메모리가 먼저 막혀서(그때 CPU 9~40% [실측]) CXL로 노드를 꽉 채운다. 그러면 배치 뒤에 자라는 메모리와 step마다 오는 CPU burst 때문에 노드가 쏠린다(나눈 노드 1.35 대 합친 노드 1.25 [실측, Docker]). 메모리 쏠림은 공유 pool이 받고(노드별 여유 22~31% → 6~8% [sim]), CPU 쏠림은 무거운 명령이 올 때 노드를 다시 골라 푼다. 60 ms로 옮기면 잃은 대기의 61~96%를 되찾는다 [실측, Docker, CPU만 옮김]. 처리량 이득은 32코어 +31%, 192코어 +6%다 [sim].
2. **step에 맞춘 VM 메모리 tiering.** 변동 큰 VM만 pool에 두고, guest에 node 0 = DRAM, node 1 = CPU 없는 CXL로 보인다. node 0은 무거운 step의 메모리 크기로 정한다. 그러면 tax가 +0.2~0.8%다 [실측, 169회]. 무거운 step이 끝나면 안 쓴 page를 대기 안에서 demotion한다(bat 재build +35% → +3% [실측]). promotion은 다시 쓸 때, 또는 hand-off 도착 뒤 background로 한다(DSA로 1 GiB 0.30초 [실측]).
3. **VM 크기와 무관한 hand-off.** 옮길 때 node 1은 그대로 두고, node 0만 pool을 거쳐 간다. VM 정지는 node 0 = 0 / 256 MiB / 1 GiB에서 3.5 / 4.4 / 4.7 ms다 [실측]. 100G로 VM을 복사해 옮기면 한 번에 113~173 ms 멈춘다 [sim].
4. **dirty log 기반 비일관 CXL coherence.** dirty log가 가리킨 page만 내려쓰고 비운다. 정지 중 cache 처리가 56~59 ms에서 3.3~3.6 ms로 줄었고, 일부러 넣은 누락 4종을 모두 잡았다 [실측].
5. **EPT 재사용.** 목적지가 표를 새로 만들지 않고, 쓰던 EPT를 그대로 이어받는다. 옮긴 뒤 EPT fault가 17.7K번에서 1~16번으로 줄었다 [실측]. PAVE는 snapshot 메모리용 표를 미리 만들고, 우리는 실행 중인 쓰기 가능한 표를 host 사이로 넘긴다.

**우리 메시지는 1이다: 노드 사이 load balancing.** 2는 VM 하나 안에서 DRAM과 CXL을 나누는 방법이다. 3~5는 VM을 노드 사이로 싸고 안전하게 옮기는 메커니즘이다.
- 사용자의 네 단계와의 대응: 1은 네 단계 전체(메모리가 막는다 → CXL → pool → hand-off)의 결과다. 2는 2단계(CXL로 늘린다)를 tax 없이 하는 방법이다.
- 아래 본문 1~5절은 11-25 순서 그대로다. 새 1은 본문 1절에 3절의 정책을 더한 것이다. 새 2는 본문 2절에 step 끝 demotion·promotion 측정을 더한 것이다. 새 3은 본문 3절의 hand-off 실측이다. 4·5는 같다.
- 그림 덱(11-26, 최신): `~/agent-sandbox-cxl/slides/agent-sandbox-deck-20261126.pptx`, 13장. 기존 방법 2장(내리기·snapshot, 압축), 시나리오 3장, overview 1장(처리량), contribution 5장, 그리고 ③ 뒤에 FM² 비교, ⑤ 뒤에 PAVE 비교가 있다. 슬라이드에서는 hand-off를 cross-node context switch로 쓴다. 기존 방법의 근거는 [memory-saving-survey-20261126.md](memory-saving-survey-20261126.md)에 있다. 장마다 글머리 3줄, 그림, 근거 한 줄이고, 출처는 발표자 노트에 있다. 앞 덱(`scenario-contributions-20261126.pptx`, `contributions-figures-20261126.pptx`)도 남겨 두었다.
- 11-05 실측(1.35 대 1.25, 61~96%)은 Docker로 CPU 몫만 나눈 것이고 VM이 아니다. 출처는 [pool-mover-20261105](results/pool-mover-20261105/README.md)다.

발표용 덱(11-26, 17장): `~/agent-sandbox-cxl/slides/contributions-scenario-20261126.pptx`(같은 이름의 PDF도 있다). 아래 "시나리오" 절과 1~5절을 옮겼다.

---

## 시나리오 (11-26 정리)

사용자가 정한 것을 모았다. 네 단계는 11-22, step 단위 배치와 두 부류는 11-24에 정했다.

**설정.** 학습 rollout과 서비스 session을 모두 다룬다. sandbox는 격리나 full OS가 필요한 VM(microVM, 데스크톱, Android)이다. sandbox는 명령 하나를 돌리고 LLM 응답을 기다리기를 되풀이한다. 기다리는 동안 CPU는 거의 쓰지 않지만 메모리는 잡고 있다.

**네 단계.**
1. **VM 수는 메모리가 막는다.** 노드를 microVM으로 채우면 메모리가 먼저 바닥난다. 그때 CPU는 9~40%다 [실측].
2. **CXL로 메모리를 늘린다.** 무거운 명령이 새로 쓰는 메모리는 DRAM에서 받는다. 그러면 tax는 +0.2~0.8%이고 [실측], DRAM 2 GiB/코어에서 처리량이 ×1.94~2.38이다 [sim].
3. **pool이 노드 사이 메모리 쏠림을 푼다.** VM은 배치된 뒤에 자란다. 노드마다 따로 남길 여유 22~31%를 공유 pool이 클러스터 DRAM의 6~8%로 받는다 [sim].
4. **hand-off가 CPU 쏠림을 푼다.** 용량이 풀리면 CPU가 차고, 노드마다 burst가 따로 온다. 무거운 명령이 올 때 빈 코어가 있는 노드로 넘긴다. 그러면 쏠림 손실의 68~77%를 되찾는다 [sim].

**step 단위 배치.** 노드와 메모리 위치는 step 경계에서만 바뀐다. 명령이 도는 동안에는 옮기지 않는다.

| 때 | 하는 일 |
|---|---|
| 명령 실행(노드 A) | 새 메모리는 guest node 0(DRAM)에 간다 |
| step 끝 → LLM 대기 | node 0을 pool의 빈 chunk로 demotion한다. dirty page를 미리 내려쓴다. 목적지는 아직 모른다 |
| 다음 명령 도착 | 명령 문자열과 지금 노드 부하로 정한다. 무겁고 코어가 모자라면 hand-off한다 |
| 명령 실행(노드 B) | EPT를 이어받아 바로 실행한다. node 0은 B의 DRAM으로 background promotion한다 |

목적지를 명령 도착 때 정하는 이유가 있다. 대기 시작 때는 다음 명령을 모른다. 다음 명령을 안다고 해도 52~56%만 되찾는다(명령 도착 때는 68~77%). 이력으로 예측하면 이동의 74%가 헛이동이다 [sim 11-13].

**두 부류.**
- **고른 VM**: 노드 DRAM에만 두고 옮기지 않는다(데스크톱 VM, Python RL).
- **변동 큰 VM**: pool에 home을 둔다. guest에는 node 0(vCPU + DRAM)과 node 1(CPU 없는 CXL)로 보인다. EPT도 pool의 고정 위치에 둔다.
- 부류는 VM을 만들 때 정한다. guest NUMA 표가 부팅 때 고정되기 때문이다.

**이겨야 할 대안.**
- 용량 쪽: snapshot·pause, zswap·KSM, 노드별 CXL expander다.
- 쏠림 쪽: 100G 복사 + 쉬는 VM 재배치다.
- 이동 쪽: FM², live migration, snapshot 복원이다.

**서는 곳과 약한 곳.**
- 서는 곳: 노드 96코어 이하, 코어당 DRAM 2~4 GiB, 넓은 burst(Android group), 꼬리 지연이 SLO인 서비스 session이다.
- 약한 곳: 192코어 노드에 퍼뜨려 배치하면 쏠려 넘친 CPU가 0.1% 이하다 [sim].

### load balancing이 깨지는 이유와 조건 (11-26)

**한 줄로.** sandbox는 만들 때 한 번, 그때 보이는 값으로 노드를 고른다. 그런데 메모리는 배치 뒤에 자라고, CPU는 step마다 몰린다. 그래서 노드 사이 균형이 깨진다. 노드가 작거나 꽉 찼을 때, VM 크기가 제각각일 때, burst가 함께 올 때 크게 깨진다.

**왜 깨지나**
1. **메모리는 배치 뒤에 자란다.** VM은 한 번 쓴 최고점을 계속 쥐는데, 자리를 줄 때는 작아 보인다.
   - 데스크톱 VM은 부팅 직후 2.5 GiB에서 3.4 GiB로 자랐다 [실측 11-22].
   - SWE sandbox의 최고 메모리는 중앙값 0.63, p99 11.7, 최대 18 GiB로 제각각이다 [계산].
   - 지금 보이는 값으로 배치하면 노드마다 DRAM 22~31%를 여유로 남겨야 한다 [sim].
2. **CPU는 step마다 몰린다.** CPU는 test·build 같은 무거운 명령에 몰리고, 그 명령은 만들 때 보이지 않는다.
   - 넓게 쓰는 sandbox의 40%는 수명의 1/4이 지난 뒤에야 처음 넓게 쓰고, 한 sandbox가 따로 떨어진 burst를 4번쯤 낸다 [실측 11-05].
3. **지금 보이는 값이 속인다.** 새 sandbox는 LLM 대기부터 시작해서 CPU를 쓰지 않는다.
   - 그래서 "지금 가장 덜 바쁜 노드" 규칙은 방금 받은 노드로 계속 몬다. 처리량이 2개 뽑기 규칙의 0.61~0.95배다 [sim 11-25].
4. **두 자원이 반대로 당긴다.**
   - CPU로 고르면 메모리가 쏠린다(SWE, 평균 메모리 95%에서 노드가 DRAM을 넘는 시간 25~36%).
   - 메모리로 고르면 CPU가 쏠린다(넘친 CPU 6.8%) [sim 11-19·20].
5. **형제가 함께 온다.**
   - 같은 task의 GRPO 형제 8개가 한 노드에 있으면, 노드 평균 사용률 38%에서도 그 group의 tool 시간이 2.87배였다 [실측 11-05, 같은 trace 복제라 상한].
   - image를 아끼려고 형제를 일부러 모으면 더 심해진다.

**언제 크게 깨지나**

| 조건 | 깨지는 크기 | 표시 |
|---|---|---|
| 노드를 꽉 채울 때 (CXL로 메모리를 풀면 CPU가 67~91%까지 찬다) | 다른 노드가 노는데 넘친 CPU 수요가 1.3~6.8%다. 90% 노드는 시간의 49% 동안 꽉 차고, 70% 노드는 11%다 | [sim] |
| 사용률이 올라갈 때 | slowdown이 50% 1.54, 70% 2.03, 90% 3.50으로 가파르게 는다. 그래서 50:90은 70:70보다 나쁘다 | [계산, 실측 곡선] |
| 노드가 작을 때 | 옮겨서 얻는 처리량이 32/48/96/192코어에서 +31/+22/+11/+6%다. 메모리 64/96/192/384 GiB 노드의 DRAM 초과 시간은 21/14/6.5/1.8%다 | [sim] |
| VM 크기가 제각각일 때 | sandbox 수 2개 뽑기는 크기가 비슷하면 쏠림을 1/3로 줄인다. SWE 크기 분포에서는 그 이점이 사라진다 | [sim] |
| 넓은 burst나 형제가 함께 올 때 | GPU 없는 Android group을 한 노드에 모으면 192코어에서도 넘친 CPU가 1.6~6.6%다 | [sim, 실측 입력] |
| agent가 빠를 때 | 데스크톱 VM당 CPU가 0.18 → 0.53코어로 3배가 된다(응답 간격 ×0.3) | [실측] |

**언제 거의 안 깨지나 (우리 주장이 약한 곳)**
- 192코어 노드에 좁은 VM을 퍼뜨릴 때: 넘친 CPU가 0.1% 이하다 [sim].
- 메모리가 먼저 막히는 가벼운 VM(Python RL, 느린 데스크톱 agent): CPU가 넘치지 않는다 [실측·sim].
- 크기가 고른 VM을 개수로 배치할 때: 평균 메모리 85%에서는 거의 넘치지 않는다 [sim].
- 모든 노드가 함께 바쁠 때: 옮길 곳이 없다. 넘친 수요 중 그 순간 다른 노드에 빈 코어가 있던 몫은 32코어 82%, 192코어 19%다 [sim].
- 예측으로 배치하면 쏠림이 줄지만 기준선에 넣지 않는다(사용자 판단). 참고로 미래를 다 아는 배치도 pool에서 +3~5%다 [sim].

출처: [placement-imbalance-20261119](results/placement-imbalance-20261119/README.md), [placement-policy-20261125](results/placement-policy-20261125/README.md), [node-balance-20261125](results/node-balance-20261125/README.md), [expander-vs-pool-20261125](results/expander-vs-pool-20261125/README.md), [bigvm-20261125](results/bigvm-20261125/README.md), [pool-mover-20261105](results/pool-mover-20261105/README.md), [mixed-node-vm-20261122](results/mixed-node-vm-20261122/README.md), RESEARCH 1.1.

---

## 1. 특성 분석: 메모리가 먼저 막히고, 변동은 소수 VM의 무거운 step에 몰린다

### 주장

agent sandbox VM은 대부분의 시간을 LLM 응답을 기다리며 보낸다. 그동안 CPU는 쓰지 않지만 메모리는 잡고 있다. 그래서 노드에 넣을 VM 수를 CPU보다 메모리가 먼저 막는다.

CPU와 메모리의 변동은 step 단위로 생긴다. 변동은 test·build 같은 무거운 step과, 변동이 큰 소수의 VM에 몰린다. 무거운 step은 명령이 도착할 때 명령 문자열로 대부분 알 수 있다.

### 근거

| 내용 | 수치 | 표시 | 출처 |
|---|---|---|---|
| microVM(vCPU 1)으로 bud05 노드(60·38코어, 114 GiB)를 채웠다. RL, 다언어 SWE, code interpreter 모두 메모리가 먼저 막혔다 | 천장 RL 약 540, SWE 약 220, code interpreter 약 1,050개. 그때 CPU 9~40% | [실측 11-19] | [sandbox-footprint-20261118](results/sandbox-footprint-20261118/README.md) |
| CPU가 먼저 막히려면 필요한 코어당 DRAM | SWE 5~6, code interpreter 10~11, RL 14~24 GiB | [실측 11-19] | 같은 곳 |
| 실제 sandbox 운영자 host의 물리 코어당 메모리 | 4~8 GB. Cloudflare Gen 12·13은 4 GB, DSec 시험 노드·Sandman·AWS RL 글은 약 8 GB | [문헌] | [memory-first-servers-20261125](results/memory-first-servers-20261125/README.md) |
| 데스크톱 VM(OSWorld, 4 GiB·vCPU 4) | VM당 3.4 GiB(CV 0.07), 쓰는 코어당 17 GiB | [실측 11-22] | [mixed-node-vm-20261122](results/mixed-node-vm-20261122/README.md) |
| LLM 대기 중 sandbox | CPU 0.001코어 미만. 남은 메모리의 78~98%가 10초 넘게 안 쓰임 | [실측 11-12, Docker 3 trace] | [agent-workload-20261112](results/agent-workload-20261112/README.md) |
| SWE 264 trace에서 CPU 상위 20% sandbox의 몫 | CPU 시간의 64%, 최고 메모리 합의 58%. sandbox별 최고 메모리는 1 GiB 미만~18 GiB | [계산 11-24, 10-14 Docker 재생] | memory 노트 `paper-framing-step-placement`. 원자료 [numa-immediate-20261014](results/numa-immediate-20261014/README.md)의 `paired-traces.csv` |
| CXL tax가 몰린 곳 | test·build 명령이 CPU의 94%, CXL에서 +23%. 가벼운 명령은 +1~5% | [실측 10-14, 1회] | 같은 곳, memory 노트 `cxl-tax-is-per-command` |
| 명령 문자열로 무거운 명령 알기 | 무거운 명령 CPU의 98.5%(SWE) | [계산 11-13, 기록 분석] | [boundary-vs-handoff-20261113](results/boundary-vs-handoff-20261113/README.md) |
| 같은 규칙으로 큰 메모리 명령 알기 | SWE 99.5%, RL 86%, Terminal-Bench 2.0 70%(apt 하나 더하면 83%) | [계산 11-25] | [tb2-memory-20261125](results/tb2-memory-20261125/README.md) |

### 가장 가까운 선행 연구와의 차이

- **DSec**(DeepSeek, arXiv 2609.22978)
  - 운영 규모에서 "resident costs directly limit cluster capacity"라고 쓴다. sandbox 약 90%가 평균 CPU 5% 이하라고 보고한다 [문헌].
  - 우리는 microVM의 상주 메모리를 직접 재서, 코어당 DRAM이 얼마일 때 어느 천장이 먼저 오는지 교차점으로 낸다. 또 변동이 step 단위이고 소수 VM에 몰린다는 것을 보인다.
- **Amazon Sandman, VenusRL**
  - "메모리가 먼저 막힌다"는 요청량 예약 기준이다. Sandman의 실제 메모리 사용은 요청의 1.9%다 [문헌].
  - 우리는 실제 사용량으로 받는(overcommit) 조건에서도 막힌다는 것을 보인다.
- **Pond**(ASPLOS'23)
  - VM이 건드리지 않을 메모리를 예측해 pool 몫을 정한다 [문헌].
  - 그 단위는 VM 수명이고, 우리 단위는 step이다.

### 약점과 아직 재지 않은 것

- **압축(zswap)과 중복 제거(KSM)를 켠 실측이 없다.**
  - 계산 상한으로는 교차점이 SWE 1.5~1.9, code interpreter 2.3~2.4, RL 3~5 GiB/코어까지 내려간다 [계산 11-19, 상한].
  - 그러면 8 GB/코어 host에서 메모리 전제가 약해진다.
- **snapshot·pause가 강한 경쟁자다.**
  - Kimi의 AgentENV는 pause 100 ms 미만, 재개 50 ms 미만이고, balloon으로 9.6배 overcommit한다 [문헌].
  - RL은 10초 넘는 대기만 내려도 메모리의 84%가 빈다 [계산 11-19].
- **CPU가 먼저 막히는 workload도 있다.**
  - GPU 없는 Android emulator는 쓰는 코어당 1.5 GiB로, CPU가 먼저 막는다 [실측 11-25].
  - AWS RL 글은 vCPU당 4 GiB에서 모두 vCPU-bound였다 [문헌].
- **소수 VM 집중(64%)과 98.5%는 SWE 한 데이터셋에서 왔다.** Docker 재생 1회다. 데스크톱 agent에서는 "준비 뒤 첫 step" 규칙이 무거운 step의 61%만 잡는다 [계산 11-22].

---

## 2. 두 부류 VM과 guest 두 node 배치: 변동 큰 VM만 pool에, guest에는 DRAM node와 CXL node

### 주장

변동이 작은 VM은 지금처럼 노드 DRAM에만 두고 옮기지 않는다. 변동이 큰 VM만 공유 CXL pool에 둔다.

변동이 큰 VM의 guest는 NUMA node 두 개를 본다.
- **node 0**: vCPU 전부와 DRAM이 있다.
- **node 1**: CPU가 없는 CXL이다. home이 pool에 있다.

무거운 step이 새로 쓰는 메모리는 node 0에 간다. 그래서 CXL은 tax 없이 용량을 더한다. tax를 정하는 것은 node 1의 비중이 아니라 node 0의 절대 크기다.

### 근거

| 내용 | 수치 | 표시 | 출처 |
|---|---|---|---|
| 명령 사이 상태만 CXL에 두고 새 메모리는 DRAM에서 받을 때의 무거운 명령 tax | +2.0%. 전부 CXL이면 +56% | [실측 11-13, bud05 DCD, 무거운 명령 15개, Docker] | [motivation-scenarios-20261113](results/motivation-scenarios-20261113/README.md) 3.12 |
| guest node 0 + node 1(DCD) QEMU VM. 10 workload × node 0 크기 × 3회, 169회, 명령 13,340개 | 무거운 명령이 DRAM에서 쓴 메모리 ÷ node 0이 1 이하면 +0.2~0.8%, 1~1.5면 +6%, 2~3이면 +18%, 5 초과면 +50% | [실측 11-24] | [tier-ratio-20261124](results/tier-ratio-20261124/README.md) |
| tax 5% 이하를 지키는 node 1 비중 | Python RL 94%(node 0 128 MiB). npm·tokio·lombok·code interpreter 75%. Java·C++·Go·Rust build 50%(node 0 1~3.75 GiB) | [실측 11-24] | 같은 곳 |
| tax의 원인 | node 1을 host DRAM에 두면 −0.8~+0.4%. 원인은 page 이동이 아니라 CXL 지연이다 | [실측 11-24] | 같은 곳 |
| CXL 용량 효과(같은 SLO의 처리량) | DRAM 2 GiB/코어에 같은 양 CXL을 더하면 ×1.94~2.38 | [sim 11-25] | [expander-vs-pool-20261125](results/expander-vs-pool-20261125/README.md) 4.1 |
| Firecracker에 guest 두 node를 구현했다(ACPI SRAT/SLIT 추가, node 0의 pool home은 demotion 때만 받음). bud04 + bud05에서 node 0 1 GiB로 검증 | 100 hop씩 두 영역 page hash 일치, chunk 보존 매 hop 확인 | [실측 11-24] | memory 노트 `guest-znuma-design`. 원자료 `~/agent-sandbox-cxl-wt/30e/implementation/virtual_machine/.local/metal/20261124-numa/` |
| 같은 구현에서 Gin SWE의 무거운 명령 3개 | node 0 256 MiB면 ~300 MiB가 node 1로 넘쳐 4.09/2.43/2.53초. node 0 1 GiB면 2.45/1.66/1.48초 | [실측 11-24, 1회씩] | 같은 곳 |

### 가장 가까운 선행 연구와의 차이

- **Pond**(ASPLOS'23)
  - guest에 CPU 없는 NUMA node로 pool 메모리를 준다. 크기는 VM을 할당할 때 고정되고, VM은 host를 떠나지 않는다 [문헌].
  - 우리 node 1은 home이 pool에 있고, EPT와 함께 다른 노드로 이어진다. node 0의 크기는 무거운 step의 메모리로 정한다.
- **TPP, Memtis**
  - page 접근 빈도를 관찰한 뒤 옮긴다 [문헌].
  - agent의 대기는 관찰하기에 짧다(SWE 중앙값 1.7초 [계산]). 우리는 step 경계라는 신호와 guest의 local-first 할당을 쓴다.
- **FM²**(ATC 2026)
  - DRAM에서 도는 VM의 사본을 pool에 유지한다. 메모리가 2배가 되므로 후보 VM만 준비한다 [문헌].
  - 우리 pool은 node 1의 home이다. 사본이 없고, pool이 용량을 더한다.
- **Tide**(arXiv 2609.40082)
  - harness가 phase 메모리를 arena로 표시하고, hypervisor가 그것을 회수한다. 메모리가 −34~45%다 [문헌].
  - 메모리를 줄이는 쪽의 대안이다. 양쪽에 함께 켤 수 있는 직교 기법으로 본다.

### 약점과 아직 재지 않은 것

- **용량 효과 ×2는 공유 pool이 아니라 노드마다 붙인 CXL expander로도 같다.**
  - 옮기지 않으면 pool과 expander의 차이는 0~3%다 [sim 11-25].
  - 이 contribution의 용량 몫은 "CXL"의 몫이지 "pool"의 몫이 아니다.
- **효과가 코어당 DRAM에 달렸다.** DRAM 4 GiB/코어에서는 ×1.00~1.03이다 [sim 11-25].
- **node 0을 무거운 step의 최고 메모리에 맞춰야 한다.**
  - build workload는 node 1 50%까지만 된다. node 0이 1~3.75 GiB 필요하다.
  - 한 단계 더 줄이면 +9~33%로 뛴다 [실측 11-24].
- **부류는 VM을 만들 때 정해야 한다.** guest NUMA 표(SRAT)가 부팅 때 고정되기 때문이다.
  - 만들 때 아는 정보(같은 repo 이력 CPU 상위 30%)로 고르면, DRAM 2 GiB/코어에서 옮기기 이득이 +6~14%로 준다 [sim 11-25, 시나리오 B].
- **tax 실측은 QEMU VM에서 했다.** hand-off하는 Firecracker VM에서 잰 것은 Gin 1회뿐이다.
- **여러 노드가 pool 장치 하나를 쓸 때의 대역폭 경합은 재지 않았다.** DCD 읽기는 약 10 GB/s다 [실측 11-12].
- **guest RAM이 devdax 위에 있다.** 그래서 host의 KSM, zswap, balloon 반납이 그대로 듣지 않는다. pool 안의 빈 chunk 반납과 중복 공유를 따로 만들어야 한다.
- **데스크톱 VM은 두 node로 재지 못했다.** guest kernel 6.5가 CPU 없는 node로 tiering을 못 한다.

---

## 3. step 경계 배치와 hand-off: 메모리 쏠림은 pool이, CPU 쏠림은 hand-off가 푼다

### 주장

노드와 메모리 위치는 step 경계에서만 바꾼다. 명령이 도는 도중에는 옮기지 않는다.
- **step이 끝나면**(LLM 대기 중): node 0을 pool의 빈 chunk로 demotion해 둔다.
- **다음 명령이 도착하면**: 그 명령과 지금 노드 부하를 보고 정한다. 그 자리에서 돌리거나, 빈 코어와 DRAM이 있는 노드로 hand-off한다.
- **도착한 노드에서**: node 0을 그 노드의 DRAM으로 background promotion한다.

배치 뒤에 자라는 메모리는 노드마다 따로 남긴 여유 대신 공유 pool이 받는다.

### 근거

| 내용 | 수치 | 표시 | 출처 |
|---|---|---|---|
| 노드를 다시 고르는 때별로 되찾는 몫(생성 때 배치와 이상적 공유 사이) | 생성 때 0%. LLM 대기 시작 39~45%. 다음 명령을 아는 oracle도 52~56%이고, 이력으로 예측하면 이동의 74%가 헛이동이다. 무거운 명령 시작 68~77% | [sim 11-13] | [motivation-scenarios-20261113](results/motivation-scenarios-20261113/README.md) 3.5·3.11 |
| 노드 2개에서 CPU만 옮긴 실측 | 60 ms 이동이 공유 pool과의 대기 차이의 61~96%를 되찾았다. 명령 시간 −6% | [실측 11-05, Docker] | [pool-mover-20261105](results/pool-mover-20261105/README.md) |
| 노드 사이 메모리 쏠림 | 노드마다 DRAM 22~31%를 여유로 남겨야 하던 것을 공유 pool은 클러스터 DRAM의 6~8%로 받는다 | [sim 11-19, SWE 264 크기 분포] | [placement-imbalance-20261119](results/placement-imbalance-20261119/README.md) |
| 두 노드 50:90 쏠림 | pool만 있어도 메모리 넘침 29% → 0%. CPU 가중 slowdown은 pool만 1.16, hand-off를 더하면 1.01 | [sim 11-25] | [node-balance-20261125](results/node-balance-20261125/README.md) |
| 같은 SLO의 처리량(expander 무이동 대비, DRAM 2 GiB/코어) | 32/48/96/192코어에서 +31/+22/+11/+6% | [sim 11-25] | [expander-vs-pool-20261125](results/expander-vs-pool-20261125/README.md) 4.1 |
| 100G 복사 이동과 비교 | 무거운 명령 p99 1.16~1.20 대 1.40~1.54. 한 번 옮길 때 멈춤 10 ms 대 113~173 ms. 노드당 network 0 대 6~39 Gbit/s | [sim 11-25] | 같은 곳 |
| 첫 배치 규칙 25개 | hand-off가 있으면 모든 규칙이 서로 3% 안이다 | [sim 11-25] | [placement-policy-20261125](results/placement-policy-20261125/README.md) |
| 두 실서버(bud04 + bud05, 같은 DCD 공유) hand-off의 VM 정지. 2 vCPU, hop마다 256 MiB dirty, 대기 중 미리 내려쓰기 + 받는 쪽 미리 비우기 | 중앙값 3.6 / 3.3 ms(A→B / B→A) | [실측 11-24] | memory 노트 `bare-metal-handoff-check`. 원자료 `~/agent-sandbox-cxl-wt/29/implementation/virtual_machine/.local/metal/20261124-merged2/gov-01` |
| node 0 1 GiB일 때 | VM 정지 4.5~5.3 ms. 대기 중 demotion 0.59~0.66초. 도착 뒤 background promotion은 CPU로 1.17초, DSA로 0.30초 | [실측 11-24] | memory 노트 `guest-znuma-design`. 원자료 `~/agent-sandbox-cxl-wt/33/.../20261124-bg3`, `~/agent-sandbox-cxl-wt/36/.../20261124-bg5` |
| 실제 SWE 작업을 실서버 사이에서 옮기며 실행 | Gin 27 명령/3 hop, PHP-CS-Fixer 35/5, MicroPython 43/6. 반환값, test 요약, 제출물이 원본과 같다 | [실측 11-23] | memory 노트 `bare-metal-handoff-check`. 원자료 `implementation/virtual_machine/.local/metal/20261123T1600Z/suite.log` |
| hop당 CPU(node 0 1 GiB, 출발 + 목적지) | CPU 5 thread demotion 2.53 core-s. DSA 복사(잠들어 기다림) + CPU cache 처리로 약 0.9 core-s | [실측 11-25 + 계산] | memory 노트 `dsa-cxl-measurement`. 원자료 `~/agent-sandbox-cxl-wt/38/.local/38` |

### 가장 가까운 선행 연구와의 차이

- **FM²**(ATC 2026)
  - 실제 두 host의 multi-headed CXL 장치에서 20~60 GiB VM 하나를 넘긴다. downtime 약 0.12초, 이동 0.26~0.84초다 [문헌].
  - 사본 때문에 pool 비용이 host 수 × VM 수 × VM 크기다. 그래서 후보 VM만 준비하고, 드물고 계획된 이동에 쓴다. 목적지에서는 VM 전체를 DRAM으로 promotion한다.
  - "VM 메모리가 pool에 남으니 실행을 재배치할 수 있다"는 기회로 한 문장만 쓰고 만들지 않았다 [문헌].
  - 우리는 사본이 없고, step마다 일상적으로 옮긴다. node 0만 옮기고 node 1은 그대로 둔다. 목적지는 명령이 도착할 때 정한다.
- **live migration**: 메모리를 network로 복사한다. 정비와 통합을 위한 드문 이동이다.
- **DSec**: power-of-k로 한 번 배치하고, 노드 사이 재배치는 없다 [문헌].
- **snapshot 복원으로 옮기기**
  - 예: E2B 복원 424.7 ms [문헌, DeltaBox 논문이 잰 값].
  - 복원 뒤 working set을 다시 읽고 EPT를 다시 채워야 한다.
- **무거운 명령 시작 때 100G로 복사해 옮기기**(우리가 세운 대안): 처리량은 같다. 꼬리, 멈춤, network에서 진다 [sim 11-25].

### 약점과 아직 재지 않은 것

- **큰 노드에서는 할 일이 거의 없다.** 192코어 노드에서 sandbox를 퍼뜨려 배치하면, 잰 workload 어느 것도 CPU 75%에서 쏠려 넘친 수요가 0.1% 이하다 [sim 11-25, [bigvm-20261125](results/bigvm-20261125/README.md)].
- **처리량으로는 pool이 서지 않는다.**
  - pool + hand-off의 이득 +5~6%(192코어)는 두 가지를 함께 하면 같아진다(중앙값 비 0.99~1.00) [sim 11-25].
    - 쉬는 VM을 network로 재배치한다.
    - 무거운 명령 시작 때 100G로 복사해 옮긴다.
  - 남는 차이는 셋이다. 무거운 명령 p99(1.16~1.20 대 1.40~1.54), 한 번 옮길 때 멈춤(10 ms 대 113~173 ms), network 사용이다.
- **처리량 근거는 두 경우에만 선다.**
  - 96코어 이하 노드다(+11~31%).
  - 넓은 burst workload다. GPU 없는 Android에서 같은 group을 한 노드에 모으면, 192코어에서도 넘친 CPU가 1.6~6.6%다. 그 거의 다가 다른 노드에 빈 CPU가 있던 때다 [sim 11-25]. 단 이 Android 측정은 CPU 고정이 풀려 다시 재야 한다.
- **network 쪽 비용을 모형에서 공짜로 뒀다.** NIC 공유, 복사 CPU, 재배치 중 멈춤이다. 실측으로 넣어야 pool의 근거가 선다.
- **simulator에 같은 GRPO group의 동시 burst가 없다.** 모든 노드가 함께 바쁘면 옮길 곳이 없다.
- **demotion 동안 VM이 0.59~0.66초 멈춘다** [실측 11-24].
  - LLM 대기 안에서만 숨는다. 무거운 명령 앞 대기의 p10은 1.25초다 [계산 11-13].
  - guest kernel이 page를 옮기고 host DSA가 복사만 하는 방식을 시험 중이다. 1.13 GiB에 guest 953 ms다 [실측 11-25, 1회 smoke].
- **DSA promotion 경로의 정확성이 확정되지 않았다.**
  - 한 번 guest ext4 checksum 오류가 났다. 원인은 확정하지 못했고, 다시 재현되지 않았다 [실측 11-25].
  - background promotion 중 serial 명령이 guest에 닿지 않는 간헐 멈춤 버그가 남아 있다.
- **실서버 시험의 범위가 좁다.**
  - network·vsock 장치를 거절하는 구성(읽기 전용 block만)이라, 장치 연속성은 시험하지 않았다.
  - 부하가 이동을 정하지 않았다. 미리 정한 명령 앞에서 옮겼다.
  - 여러 VM이 함께 도는 노드의 실측은 없다.

---

## 4. dirty log 기반 비일관 CXL coherence

### 주장

지금의 multi-host CXL 장치는 host 사이의 cache를 맞춰 주지 않는다. 그래서 모든 노드가 pool을 늘 매핑한 채로 다음을 지킨다.
- 이전 소유자는 dirty log가 가리킨 page만 내려쓴다(write-back).
- 다음 소유자는 그 page만 비운다(invalidate).

dirty log는 hypervisor의 PML과 장치 model의 쓰기 기록이다. 대부분의 처리는 LLM 대기 중에 미리 한다. 정지 구간에는 그 뒤에 쓴 것만 남는다.

### 근거

| 내용 | 수치 | 표시 | 출처 |
|---|---|---|---|
| 플랫폼 확인(bud04 + bud05) | A가 내려쓰지 않으면 B가 읽은 line의 약 43%가 낡은 값이다(B가 비운 뒤에도). A 내려쓰기 + B 비우기면 오류 0 | [실측 11-23] | memory 노트 `bare-metal-handoff-check` |
| 고장 주입(RAM·EPT × 내려쓰기·비우기 하나씩 빼기) | 4종 모두 page hash 불일치로 잡고 guest를 멈췄다. 내려쓰기 누락은 첫 hop, 비우기 누락은 두 번째 hop에서 잡았다 | [실측 11-23] | 같은 곳, `implementation/virtual_machine/.local/metal/20261123T1600Z` |
| 11-24 합친 build | 고장 5종 다시 검출. node 0 home 표 변조도 재개 전 거절 | [실측 11-24] | memory 노트 `bare-metal-handoff-check`, `guest-znuma-design` |
| 쓰기·경합 시험 | 각 400 hop, page hash 일치, guest 오류 0. frame mapper가 있는 build와 없는 build 둘 다 | [실측 11-23] | `.local/metal/20261123T1600Z`, `.local/metal/20261123-mapper-free` |
| VM 정지(256 MiB dirty/hop, 2 vCPU, A→B / B→A 중앙값) | 정지 중에 다 하면 56.5 / 59.2 ms. 대기 중 미리 내려쓰기 + 받는 쪽 미리 비우기면 3.6 / 3.3 ms | [실측 11-24] | `~/agent-sandbox-cxl-wt/29/implementation/virtual_machine/.local/metal/20261124-merged2/gov-01` |
| 정지 구간 안의 내역 | 내보내기 1.2 + 전송 약 0.4 + 가져오기 1.1 + 재개→guest 0.22 ms | [실측 11-24] | 같은 곳 |
| cache 전체 비우기(wbinvd) 기각 | 더러운 것이 없어도 약 26 ms. 이웃 VM의 cache까지 비운다. 범위 clwb는 64/256/1024 MiB에 16/33/110 ms | [실측 11-24] | memory 노트 `bare-metal-handoff-check` |
| DSA cache flush | 낡은 CPU cache line을 비우지 못한다. 받는 쪽 비우기는 CPU clflushopt로 남긴다 | [실측 11-25] | memory 노트 `dsa-cxl-measurement` |
| hop당 고정 CPU | 보내는 쪽 0.21, 받는 쪽 0.11 core-s | [실측 11-25] | 같은 곳 |
| nested lab | SWE 3개 + RAM·block·UDP·vsock 혼합, 157 hop, 누락 page 0 | [실측 11-17, nested lab] | [noncoherent-handoff-20261117](results/noncoherent-handoff-20261117/README.md) |

### 가장 가까운 선행 연구와의 차이

- **FM²**: 한 번에 한 host만 region을 매핑한다(시분할). 넘길 때 그 VM region 전체에 대해 출발 host의 cache를 flush한다 [문헌]. 우리는 모든 노드가 늘 매핑하고, dirty log가 가리킨 page만 다룬다.
- **TrEnv, CXLfork, Aquifer**: 한 번 쓰고 읽기만 하는 데이터를 공유한다 [문헌]. 우리는 실행 중 쓰이는 guest 메모리와 EPT의 소유권을 넘긴다.
- **단일 작성자 자료구조**(HydraRPC, Tigon, cxlalloc 류, 논문 초안 `related.tex` 기준): 공유 영역의 모든 쓰기를 직접 통제한다. hypervisor는 guest가 어디에 쓸지 통제하지 못한다. 그래서 우리는 쓴 page 집합을 dirty log에서 얻는다.

### 약점과 아직 재지 않은 것

- **미리 하는 일은 없어지지 않고 대기 쪽으로 옮겨갈 뿐이다.** 그 CPU는 출발 노드, 곧 바쁜 노드가 낸다.
- **첫 hop이 비싸다.** 받는 쪽이 2 GiB 전체를 비우는 데 212 ms가 든다. populate 전에는 1.67초였다 [실측 11-23].
- **정확성 근거는 page hash 비교와 고장 주입이다.** 모든 쓰기 경로(장치 DMA, vCPU 경합)를 형식적으로 보인 것은 아니다.
- **실측 범위가 좁다.** host 2대, VM 1개, 정해진 dirty 양이다. 여러 VM이 동시에 넘어갈 때의 cache 처리 경합은 재지 않았다.
- **dirty log를 늘 켜는 비용을 재지 않았다.** FM²는 평소 4 KiB 추적이 Redis를 22% 느리게 한다고 보고한다 [문헌].

---

## 5. EPT 재사용: 실행 중인 EPT를 다시 만들지 않고 다음 노드가 이어받는다

### 주장

guest RAM과 EPT 표 page를 pool 안의 고정 위치에 둔다. 모든 서버에서 같은 물리 주소다.
- **release(출발 노드)**: 표를 한 바이트도 바꾸지 않고 놓는다.
- **재사용(목적지)**: 상위 단계만 검사해 자기 장부를 만들고, root를 설치해 이어받는다.

넘기는 것은 vCPU·장치 상태 약 14 KB뿐이다. node 1의 EPT는 처음부터 끝까지 바뀌지 않는다. node 0은 대기 중 demotion할 때 그 칸을 pool의 표에 채워 둔다. 그래서 옮긴 직후 pool 메모리에 대한 fault가 없다. 출발 노드에서 VMCS(vCPU의 하드웨어 상태 구조), KVM 객체, 장부는 공유하지 않는다. 공유하는 것은 guest RAM과 표 page뿐이다(11-19 사용자 결정).

### 근거

| 내용 | 수치 | 표시 | 출처 |
|---|---|---|---|
| 재사용 단계 자체(VM 2 GiB, 256 MiB dirty) | 55~92 µs | [실측 11-23, bud04 + bud05] | memory 노트 `bare-metal-handoff-check` |
| 옮긴 뒤 EPT fault(VM 2 GiB, hop마다 64 MiB dirty, node 0 = 0 / 256 MiB / 1 GiB) | 재사용 1~16번, 빈 EPT 17.7K번 | [실측 11-24] | memory 노트 `guest-znuma-design`. 원자료 `~/agent-sandbox-cxl-wt/30e/implementation/virtual_machine/.local/metal/20261124-numa/` |
| 같은 조건의 멈춤 → guest 확인 | 재사용 72~84 ms, 빈 EPT 115~124 ms. hop당 약 40 ms 차이 | [실측 11-24] | 같은 곳 |
| guest가 256 MiB를 다시 건드릴 때 멈춤 → 확인 | 재사용 273 ms, 빈 EPT 450 ms | [실측 11-24] | `~/agent-sandbox-cxl-wt/29/.../20261124-merged2/gov-01` |
| VM 정지 자체 | 재사용 3.3~3.6 ms, 빈 EPT 4.2~4.4 ms. 거의 같다. 차이는 재개 뒤에 난다 | [실측 11-24] | 같은 곳 |
| 실서버 fault 한 번의 값 | 약 2.3~2.7 µs. 4 KiB로 1 GiB를 다 건드리면 약 0.6~0.7초다 | [계산, 위 두 줄에서 외삽] | – |
| 표가 바뀌지 않음 | 실서버에서 재사용 전후 EPT hash 일치. nested lab 903 hop에서 903/903 일치 | [실측 11-23], [실측 11-19, nested lab] | `bare-metal-handoff-check`, [ept-adopt-20261119](results/ept-adopt-20261119/README.md) |
| 잘못된 root·범위 | 재개 전에 EINVAL로 거절 | [실측 11-19, nested lab] | [ept-adopt-20261119](results/ept-adopt-20261119/README.md) |
| nested lab에서 옮긴 직후 | 256 MiB를 다시 쓴 뒤 EPT violation 0 대 65,536. 옮긴 뒤 첫 무거운 명령 중앙값은 재사용 대 빈 EPT로 Gin 2.93 대 3.53초, PHP-CS-Fixer 0.49 대 0.54초, MicroPython 0.60 대 0.73초 | [실측 11-19, nested lab. nested fault가 비싸 부풀려진 값] | 같은 곳 "이동 뒤 첫 무거운 명령" |

### PAVE와 나란히

PAVE: "Prebuilding Address Translations for Fast Nested MicroVM Restore", ATC 2026.

| | PAVE | 우리(EPT 재사용) |
|---|---|---|
| 푸는 문제 | snapshot에서 복원한 microVM이 처음 접근할 때의 EPT fault | 다른 노드로 넘어간 실행 중 VM이 처음 접근할 때의 EPT fault |
| 표를 어떻게 준비하나 | FaaSnap working set 기록으로 background에서 EPT(nested의 EPT02)를 미리 만든다 | 만들지 않는다. VM이 쓰던 표를 그대로 넘긴다 |
| 표가 설명하는 메모리 | snapshot이 남긴, 바뀌지 않는 메모리 | 앞 명령들이 쓴 지금의 메모리 |
| 쓰기 가능 entry | 공유 entry는 쓰기 권한을 빼고 accessed bit를 미리 켠다. 하드웨어가 공유 entry를 바꾸지 못한다. 쓰기는 VM별 copy-on-write overlay로 간다 | 쓰기 가능 entry를 그대로 쓴다. 하드웨어가 accessed·dirty bit를 계속 갱신한다 |
| 공유 범위 | 한 host(L1) 안. 같은 snapshot의 여러 VM이 동시에 읽기로 공유한다 | 여러 물리 host 사이. 한 번에 한 소유자다 |
| 가상화 | nested 전용(fault 8.47 µs) | bare metal. 실서버 2대에서 동작했다 |
| 비용이 비례하는 것 | 미리 만들 working set의 크기 | 상위 단계 표 page의 수(재사용 55~92 µs) |
| 필요한 것 | snapshot과 working set 기록 | 모든 서버에서 pool의 물리 주소가 같을 것. 같은 CPU, microcode, kernel, KVM |

공통점: 둘 다 "VM이 새 자리에서 시작할 때 EPT를 빈 표부터 다시 채우는 비용"을 없앤다. 사용자 판단(11-23)은 PAVE가 EPT 재사용을 약하게 하지 않는다는 것이다. 우리는 표를 만들지 않고 이어 쓰기 때문이다.

다른 표 준비 기법도 같은 쪽이다.
- **AFaaS**(OSDI'25): seed의 EPT를 fork에 복사한다. PAVE의 관련 연구를 통해서만 안다 [문헌].
- **CXLfork**(ASPLOS'25): CXL에 둔 process page table을 읽기 전용 clone이 붙여 쓴다 [문헌].
- 둘 다 바뀌지 않는 메모리를 위한 것이다.

### FM²와의 차이(EPT 쪽)

- FM²는 EPT를 언급하지 않는다 [문헌].
- 목적지는 pool region을 매핑하고 CXL에서 돌다가, 모든 page를 DRAM으로 promotion한다 [문헌]. 그래서 목적지의 EPT는 결국 VM 전체에 대해 다시 채워진다(우리 해석).
- 우리는 node 1의 EPT를 그대로 쓰고, node 0만 옮긴다.

### 약점과 아직 재지 않은 것

- **실서버에서 잰 이득이 아직 작다.**
  - hop당 약 40 ms다(64 MiB를 다시 건드릴 때). VM 정지 차이는 1 ms 안팎이다.
  - 큰 working set을 바로 다시 건드리면 이득이 크다(GiB당 약 0.6초)는 것은 계산이다.
- **가장 강한 대안 두 개를 아직 재지 않았다.**
  - **재개 전에 표를 미리 채우기**(`KVM_PRE_FAULT_MEMORY`): 비용이 매핑 크기에 비례하고, vCPU별로 나눠 할 수 있다.
  - **계산으로 다시 채우기**: pool 배치가 선형이라, 2 MiB chunk마다 첫 page와 끝 page만 찾고 512칸을 계산으로 쓸 수 있다.
    - stock KVM 6.6도 huge page를 쪼갤 때 같은 계산을 한다. 우리 demotion 경로에도 이 채우기가 있다.
    - chunk당 수 µs, 2 GiB에 수 ms로 추정한다 [추정, 미측정]. 첫 구현의 eager 채우기는 chunk당 약 0.95 ms였다 [실측 11-24].
    - 4 KiB에서도 된다. huge page로 묶는 것이 아니라 4 KiB 칸 512개를 그대로 쓴다(우리 KVM 패치의 `KVM_EPT_TIER` flag 4, 11-24 구현). 찾는 일은 chunk당 한 번이고, 쓰는 일은 칸마다 한 번이다. 그래서 "chunk 수에 비례"가 아니라 "page 수에 비례하되 칸당 fault가 아닌 계산 한 번"이 맞다.
    - 이 채우기만 따로 잰 값은 없다. 이것을 포함한 demotion CPU가 1 GiB에 0.18 core-s 이하다(다른 일 포함) [실측 11-25]. "2 GiB에 수 ms"는 아직 확인되지 않았다.
    - 안 되는 경우는 2 MiB chunk 안이 물리적으로 이어지지 않을 때다. 예: 일반 DRAM에 있는 node 0, 앞으로 pool 안 중복 공유나 copy-on-write를 넣을 때, chunk 안의 MMIO 구멍.
  - 계산 채우기가 수 ms로 확인되면, EPT 재사용은 headline이 아니라 설계 선택(ablation)이 된다.
- **huge page를 쓰면 다시 채우기가 거의 공짜다.** 2 MiB·1 GiB page를 말한다. 우리가 4 KiB를 쓰는 이유는 coherence의 dirty log와 tier 전환이다. 늘 4 KiB로 두는 비용은 재지 않았다(FM² 22% [문헌]).
- **조건이 무겁다.** 모든 서버에서 CXL window의 물리 주소가 같아야 한다.
  - bud04는 고장 난 DIMM과 다른 CXL 카드 2장 때문에 0x3C_0000_0000만큼 어긋나 있었다. 하드웨어를 고쳐서 맞췄다 [실측 11-23].
  - microcode도 맞춰야 했다.
- **nested lab 숫자는 동기로 쓸 수 없다.** 빈 EPT fault 110,388번에 795 ms였고, fault당 약 7.2 µs다. 실서버 값으로 바꿔야 한다.
- **EPT 표 영역이 고정 16 MiB다.** 4 KiB 매핑 기준 약 8 GiB까지만 담는다. 큰 VM(데스크톱 4~8 GiB, 큰 것은 40 GiB)에는 크기를 늘려야 한다.

---

## 6. 어느 순서로 내세울지 (제안)

아래는 내 판단이다. 사용자가 정한 것이 아니다.

1. **1(특성)과 2(두 node 배치)를 앞에 둔다.** 문제와 용량은 실측이 가장 두텁다(microVM 노드 채우기, 169회 tax 측정). 다만 ×2 용량은 "pool"이 아니라 "CXL"의 몫이라고 먼저 인정한다.
2. **시스템 contribution의 중심은 5(EPT 재사용)와 4(coherence)다.**
   - 실제 비일관 CXL 두 host에서 동작했다.
   - FM²(사본, 한 host씩 매핑, EPT 없음), PAVE(snapshot용, nested, 읽기 전용 공유)와 차이가 분명하다.
   - EPT는 미리 채우기·계산 채우기를 재기 전까지 "pool 메모리에 대한 fault 0, 정지 3.3~3.6 ms"로 coherence와 묶어 말하는 편이 안전하다.
3. **3(step 경계 배치와 hand-off)은 처리량이 아니라 셋으로 내세운다.** 무거운 명령 꼬리(p99 1.2 대 1.5), 한 번의 멈춤(ms 대 100 ms 이상), network 사용 0이다. 처리량 +11~31%는 96코어 이하 노드와 넓은 burst(Android, group을 모으는 배치)에서만 말한다.
4. **순서를 굳히기 전에 메울 실측이 셋 있다.** network 쪽 비용(NIC 공유, 복사 CPU), EPT 미리 채우기·계산 채우기 대비, zswap·KSM을 켠 메모리 천장이다.
