# 새 세션: step tiering (step 경계에서 DRAM 몫을 바꾸는 tiering)

bud05의 /home/ijkim/agent-sandbox-cxl에서 시작한다. 다른 세션이 "어떤 VM(구간)을 pool에 둘지"를 맡고 있다. 이 세션은 **pool VM 안에서 step 경계에 무엇을 언제 얼마나 내리고 올리나, 그리고 그것이 전통 tiering보다 왜 필요한가**를 맡는다.

## 0. 먼저 읽을 것
1. 인계 문서: /home/ijkim/agent-sandbox-cxl-latest/docs/results/session-handoff-20261130/README.md
   - 0절 사용자 규칙이 다른 모든 것보다 앞선다.
   - 2절은 유효한 결과와 무효인 결과를 나눈다.
   - 7절은 두 세션의 역할을 나눈다.
2. step tiering 관련 결과 (/home/ijkim/agent-sandbox-cxl-latest/docs/results/)
   - step-locality-20261128: hot page는 step 경계에서 더 바뀌지 않는다. 근거는 일과 대기의 교대다.
   - pv-demote-20261125/campaign: QEMU, Linux tiering 대비 DRAM −36~41%, 무거운 명령 +1~3%. HMAT가 있던 QEMU라 유효하다.
   - demote-breakdown-20261126: 2 MiB 복사 요청 1.4 ms 가운데 0.6 ms가 guest와 host 사이 왕복이다.
   - host-vs-guest-tiering-20261127, tier-ratio-20261124: node 0이 그 step의 사용량을 담으면 tax +0.2~0.8%다.
3. 계획 문서 /home/ijkim/agent-sandbox-cxl-latest/docs/results/paper-plan-20261130/README.md의 M2(tiering motivation), M4(메모리를 비우는 방법의 CPU), E2(step tiering 평가)
4. 메모리: fc-guest-no-hmat, real-image-traces-only, select-by-characteristics, pv-demote-design, step-locality-result, vm-tiering-related-work, cpu-is-precious

## 1. 사용자의 관점
- 11-30: "step tiering과 전통 tiering의 차이점은 성능보다는 … 쓰이는 DRAM의 양 … valuable한 DRAM을 더 확보할 수 있다의 관점"
- 11-30: 모든 VM이 CXL을 조금씩 쓸 수 있고, VM별 DRAM 몫은 step 경계에서 바뀐다. 쉬면 차가운 부분을 내놓고, 일하면 다시 받는다.
- 11-30: 결정은 작업 종류가 아니라 실행 중에 잴 수 있는 특성과 구간으로 한다.

## 2. 11-30에 바뀐 사실 (유효)
- **Firecracker guest는 HMAT가 없어 CXL node를 DRAM과 같은 tier로 봤다.** guest 커널은 내리지도 올리지도 않고, node 0이 차면 page cache를 버렸다. NUMA balancing도 page를 올리지 않았다.
  - `--guest-hmat on`(브랜치 codex64-guest-tier-check)으로 고쳤다.
  - **그래서 그 전의 Firecracker step 대 전통 비교(1.147/1.008/1.026)와 115대 고정 비율 결과는 무효다.** step 모드에서도 내린 page가 다시 올라오지 않았다.
- **실장비 확인 (coding VM 8대, 150초, node 0 1.5 GiB, 각 1회)**

| 조건 | 내림 | 다시 읽음 | 올림 | 무거운 명령 배수 (DRAM만 대비) |
|---|---|---|---|---|
| HMAT 끔 | 0 | 0.92 GiB | 0 | 1.182 |
| HMAT 켬, balloon 켬 | 3.24 GiB | 0.04 GiB | 0.55 GiB | 1.158 |
| HMAT 켬, balloon 끔 | 2.46 GiB | 0 | 0.37 GiB | 1.119 |

  - `pgsteal_file`에는 내린 page도 들어간다. 버린 양은 refault로 본다.
  - node 0 1.5 GiB는 무거운 coding step에 작다.
- **step 끝마다 전부 내리기의 비용 (가격표, 240초, 실제 image VM만)**

| VM | step 끝 내리기 횟수 | 옮긴 양 | host CPU |
|---|---|---|---|
| coding 4대 | 235 | 1.7 GiB | 1.8초 |
| RL 8대 | 112 | 0.5 GiB | 0.7초 |
| Terminal-Bench 4대 | 313 | 1.3 GiB | 1.0초 |

  - 대기가 짧은 VM은 내렸다가 곧 다시 올린다.
  - 아주 작은 VM은 내놓는 양이 VM당 CXL 관리 비용(node 1 memmap + EPT·metadata)보다 작다.
- **guest의 node별 balloon은 쓰지 않는 page를 host에 돌려준다.** 켜면 메모리 합이 줄고(10.8 대 11.7 GiB), 끄면 내릴 자리가 늘었다. `--guest-balloon on/off`가 있다.

## 3. 답할 질문 (우선순위)
1. **DRAM 관점의 차이.** 같은 VM 수에서 step tiering과 전통 tiering(HMAT 켬)이 쉬는 VM과 일하는 VM에게 DRAM을 어떻게 나누나. 시간별·VM별로 본다(`--guest-memlog`). 일하는 VM의 page가 CXL에 있는 몫도 본다.
2. **언제, 얼마나 내리나.** "step 끝에 전부"와 "쉰 시간이 문턱을 넘을 때 차가운 부분만"(정해진 양만 내리기, 미구현)을 비교한다. 문턱과 양은 실행 중에 잴 수 있는 특성(지금까지 쉰 시간, 차가운 메모리, step 사이 재사용)으로 정한다.
3. **올리기.** HMAT를 켠 뒤 NUMA balancing이 무거운 step의 page를 제때 올리나. 깨어난 직후 CPU와 느려짐을 본다. node 0 크기를 지난 step들의 working set에 맞추면 어떻게 되나.
4. **비용.** 내리기·올리기의 host CPU와 guest CPU(core-초), DSA 왕복, balloon과의 상호작용.
5. **경쟁 방법.** 전통 tiering(HMAT 켬), host 쪽 tiering(move_pages, DAMON), Demeter식 balloon tiering, zswap, snapshot. 비용은 core-초로 보고, 그 CPU를 쓰는 때(step 시작과 burst가 겹치나)도 본다.
6. **결론:** "DRAM이든 성능이든, 전통 tiering(HMAT 켬)으로 충분한가"에 답한다. 답이 "충분하다"여도 그대로 쓴다.

## 4. 꼭 지킬 것
- **trace:** 실제 image에서 실제 명령을 돌리는 trace만 쓴다(긴 coding, RL group, Terminal-Bench). 흉내 부하(`bundle-load.c`)가 들어간 trace는 쓰지 않는다.
- **실장비:** 돌리기 전에 무엇을, 몇 대로, 몇 분 돌리는지 사용자에게 먼저 말하고, 짧게 돌린다. 두 host 모두 NUMA 0, 코어 0–31(`E2_HOST_NODE=0 E2_CPUS=0-31 E2_SCRUB_ENGINE=dsa`). bud04 배포 경로는 `/Serverless/agent-sandbox-cxl/metalNN/bundle`이다.
- **다른 세션과 장비 공유:** 실장비는 pool 세션과 함께 쓴다. `root-run.sh`가 lab.lock을 잡으므로 동시에는 하나만 돈다. 오래 잡지 않는다.
- **코드:** 자기 worktree를 codex64-guest-tier-check에서 새로 만든다. 다른 세션의 worktree(59~64)는 읽기만 한다.
- **Codex:** `-m gpt-6.2-sol -c model_reasoning_effort="high"`, bud05 NUMA 1. Codex 보고서의 실장비 명령은 NUMA 1로 잘못 적힌 적이 많으니 그대로 쓰지 않는다.
- **기타:** 감사·hash·checksum 코드를 넣지 않는다. push는 허락을 받는다. tail latency는 쓰지 않는다.
- **답:** 한국어로 결론부터 쓴다. 표 하나에는 지표 하나만 둔다. [실측]/[계산]/[sim]/[문헌]/[가정]을 구분한다.

## 5. 산출물
- 문서: /home/ijkim/agent-sandbox-cxl-latest/docs/results/step-tiering-20261130/README.md
  - 맨 위: "step tiering이 필요한가"에 대한 답과 근거
  - 그다음: 질문별 답, 내리기 규칙(언제, 얼마나), 남은 측정
- 결정된 규칙은 pool 세션과 논문 세션(tmux "OSDI 논문 템플릿 작성" [4f875b])에 보낸다.
