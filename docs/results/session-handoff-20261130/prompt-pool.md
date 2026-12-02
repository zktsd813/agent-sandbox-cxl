# 새 세션: 어떤 VM(구간)을 CXL pool에 둘지 정하기

bud05의 /home/ijkim/agent-sandbox-cxl에서 시작한다. 다른 세션이 step tiering(pool VM 안에서 언제·얼마나 내리고 올리나)을 맡고 있다.

## 0. 먼저 읽을 것
1. 인계 문서: /home/ijkim/agent-sandbox-cxl-latest/docs/results/session-handoff-20261130/README.md
   - 0절 사용자 규칙이 다른 모든 것보다 앞선다.
   - 2절은 유효한 결과와 무효인 결과를 나눈다. 무효인 숫자는 쓰지 않는다.
   - 7절은 두 세션의 역할을 나눈다.
2. 계획 문서: /home/ijkim/agent-sandbox-cxl-latest/docs/results/paper-plan-20261130/README.md
   - story와 M1~M4·E1~E6. 실행 목록은 아직 화면 VM 기준이라 다시 짜야 한다.
3. 메모리: real-image-traces-only, select-by-characteristics, fc-guest-no-hmat, all-vms-share-cxl-20261130

## 1. 목표
**어떤 VM을, 어떤 구간에 CXL pool에 둘지** 실측으로 정한다.
- 기준은 작업 종류(RL, coding 등)가 아니라 실행 중에 잴 수 있는 특성이다: 지금까지 쉰 시간, 차가운 메모리 양, step의 working set 대 node 0, 최근 CPU burst, VM당 CXL 관리 비용(node 1 memmap + EPT·metadata).
- 결정 단위는 구간(step 끝, 대기, step 시작)이다.
- 결과는 특성별로 보이고, 규칙의 문턱값은 trace 일부로 정한 뒤 떼어 둔 trace로 확인한다.

## 2. 순서
1. **실제 image 재료만으로 묶음을 다시 정한다.** 재료는 긴 coding, RL group, Terminal-Bench 2.0 셋이다.
   - 기존 실측 기록으로 각 묶음의 특성(메모리, CPU, burst, 쉬는 메모리 몫)을 계산한다. 장비는 쓰지 않는다.
   - Android가 빠졌으니 CPU burst의 출처를 실제 image 안에서 찾는다: coding test·build, 컴파일이 무거운 TB task, RL 형제의 test.
2. **pool 결정 규칙 초안을 특성으로 쓴다.** 인계 문서 4절에서 시작한다.
   - 들어가나: 내놓을 차가운 메모리 > VM당 CXL 관리 비용, 그리고 늘 바쁘지 않음.
   - DRAM이 모자랄 때 누가 먼저 내놓나.
   - CPU가 넘칠 때 누구를 옮기나.
   - guest 크기를 실제에 맞추기.
   - "언제·얼마나 내리나"는 step tiering 세션의 결과를 받아 쓴다.
3. **짧게 실측으로 확인한다.** 실제 image VM만, `--guest-hmat on`, `--guest-memlog 5`, 몇 분짜리로 돌린다. 기준은 같은 VM을 DRAM만으로 돌린 것이다.
   - 빌드와 실행 스크립트는 `/Serverless/agent-sandbox-cxl/wt48/64`(브랜치 codex64-guest-tier-check)를 바탕으로 한다.
   - 분석 스크립트는 `wt48/64/physical/pricecard_analyze.py`다. 화면 VM 행은 버린다.
4. 규칙이 서면 계획 문서의 실행 목록을 실제 image 기준으로 다시 짜고, 논문 세션(tmux "OSDI 논문 템플릿 작성" [4f875b])에 보낸다.

## 3. 꼭 지킬 것
- **실장비:** 돌리기 전에 무엇을, 몇 대로, 몇 분 돌리는지 사용자에게 먼저 말하고, 짧게 돌린다. 두 host 모두 NUMA 0, 코어 0–31(`E2_HOST_NODE=0 E2_CPUS=0-31 E2_SCRUB_ENGINE=dsa`). bud04 배포 경로는 `/Serverless/agent-sandbox-cxl/metalNN/bundle`이다. Codex 보고서의 실장비 명령은 NUMA 1로 잘못 적힌 적이 많으니 그대로 쓰지 않는다.
- **다른 세션과 장비 공유:** step tiering 세션과 실장비를 함께 쓴다. lab.lock 때문에 동시에는 하나만 돈다. 오래 잡지 않는다.
- **trace:** 흉내 부하(`bundle-load.c`)가 들어간 trace는 쓰지 않는다. 결과에 합성된 부분이 있으면 반드시 밝힌다.
- **Codex:** `-m gpt-6.2-sol -c model_reasoning_effort="high"`, bud05 NUMA 1, 작업마다 새 worktree(codex64-guest-tier-check에서).
- **코드:** 감사·hash·checksum 코드를 넣지 않는다. push는 허락을 받는다. dcdctl은 사용자에게 묻는다.
- **답:** 한국어로 결론부터 쓴다. 비교표 앞에 조건, 열, 단위를 정의하고, 표 하나에는 지표 하나만 둔다. tail latency는 쓰지 않는다. [실측]/[계산]/[문헌]/[가정]을 구분한다.
