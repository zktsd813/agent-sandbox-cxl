# agent 환경에서 메모리를 아끼는 선행 연구 (2026-11-26)

시나리오·contribution 덱 앞에 붙일 장을 만들려고 고른 논문과 요약이다. 대상은 **agent sandbox를 직접 다룬 연구**다. 일반 기법(TMO, Pond, FaaSMem, Squeezy 같은 압축·tiering·회수 일반론)은 이미 아는 것이라 뺐다. 실험은 하지 않았다.

수치는 논문 초록이나 본문에서 옮겼다. 본문 요약에서 가져와 원문 문장을 직접 확인하지 못한 값은 [요약]으로 표시했다. 대부분 arXiv preprint다. 학회가 확인된 것은 따로 적었다.

## 공통 전제: 모두 LLM 대기를 노린다

agent sandbox는 수명 대부분을 LLM 응답을 기다리며 보낸다.
- Kimi K3는 멈춘 상태가 sandbox 수명의 최대 98%라고 쓴다.
- AgentCgroup은 "동시 실행을 막는 것은 CPU가 아니라 메모리"라고 쓴다.

그래서 아래 연구는 모두 기다리는 동안 메모리를 줄이고, 다음 tool call 전에 되살린다. 차이는 줄이는 방법(압축, 내보내기, snapshot, 내리기, 공유)과 되살리는 비용이다.

## 고른 논문

| # | 논문 | 기법 | sandbox | 핵심 수치 |
|---|---|---|---|---|
| 1 | AgentZip (arXiv 2609.11294) | 압축 | 명시 없음 | sandbox 메모리 최대 8.7배 감소 (Linux zswap 구성 2.1배) |
| 2 | TideSand (arXiv 2611.31118) | 내보내기 (swap) | container | 엄격 예약 대비 처리량 3.8~10배 |
| 3 | Tide (arXiv 2609.40082) | 단계별 회수 | Firecracker | free page reporting 대비 메모리 −34~45%, 시간 +1~5% |
| 4 | Kimi K3 sandbox / AgentENV (arXiv 2607.24653) | 증분 snapshot·멈춤 | Firecracker | overcommit 최대 6.5배, checkpoint 133 ms, 재개 49 ms |
| 5 | TenonAgent (arXiv 2611.00051) | 내리기 (상주 관리) | Docker, Firecracker | 8.6배 oversubscription에서 성공률 100% |
| 6 | CUA-Sandbox (arXiv 2609.32750) | 공유 (초기화된 runtime) | 명시 없음 | 환경당 메모리 최대 9.2배 감소 |
| 7 | BunshinRL (arXiv 2611.10453) | 공유 (fork, copy-on-write) | container | 최대 메모리 −43%, 총 메모리 −51% |
| 8 | DSec (DeepSeek, arXiv 2609.22978) | 운영: page cache 공유 + 회수 + snapshot 멈춤 | Firecracker 등 | 최대 host 메모리 −40.2% |

배경 장(선택): AgentCgroup, AgentSysBench, Aries. "메모리가 먼저 막힌다"를 남의 측정으로 보인다. 맨 아래에 있다.

---

## 1. AgentZip: Memory Compression for High-Fanout Agent Sandboxes (arXiv 2609.11294, 2026-09)

- **기법**: 압축
- **문제**:
  - 한 task에서 sandbox를 많이 띄우는(high-fanout) agent workload는 메모리가 먼저 막힌다.
  - zswap과 KSM은 같은 template에서 나온 sandbox끼리 비슷하다는 점을 쓰지 못한다.
  - zswap은 메모리 압박이 와야 움직인다.
- **방법**:
  - tool이 도는 동안 압축할 page를 미리 찾고, 압축은 LLM 대기 중에 한다.
  - template과의 차이만 남기는 압축과, 비슷한 sandbox 묶음이 같이 쓰는 사전(dictionary) 압축을 쓴다.
  - 되살릴 때는 userfaultfd로 미리 가져온다.
- **수치**:
  - sandbox가 가진 메모리를 최대 8.7배 줄인다. Linux 구성은 2.1배다.
  - 느려짐이 3.1배에서 1.40배로 준다.
  - [요약] rollout에서 메모리 88.55% 절약. 같은 조건에서 zswap은 48.66%, KSM+zswap은 51.24%다.
- **우리와 다른 점**:
  - 노드 하나 안에서 끝난다. 되살릴 때 압축 풀기 비용(1.40배)이 남는다.
  - 우리 VM은 CXL에 둔 채로 바로 돈다. 대신 CXL 지연을 낸다.
  - 압축한 page를 CXL에 둘 수도 있으니 둘은 함께 쓸 수 있다.

## 2. TideSand: Performance-Accurate Sandbox Multiplexing for LLM Agents (arXiv 2611.31118, 2026-11)

- **기법**: 내보내기 (swap)
- **문제**: sandbox는 inference를 기다리는 동안에도 자원을 잡고 있다. 그렇다고 overcommit하면 tool call이 느려져 평가 결과가 틀어진다.
- **방법**: "추측 swap". inference를 기다리는 sandbox의 메모리를 내보내고, 다음 tool call 직전에 되돌린다.
- **수치**:
  - 엄격 예약 대비 처리량 3.8~10배이고, tool call 정확도는 그대로 지킨다. 같은 처리량의 overcommit보다 정확도가 7~44% 높다.
  - AlgoTune 평가 오차를 19배 줄였다.
  - 정확도 기준 [요약]: 1초 이상인 tool call에서, 기준 실행 대비 지연 증가가 10% 미만인 비율.
- **환경**: containerd/runc container, AWS c7g.metal, 64 GB swap 파일(gp3). AlgoTune, Terminal-Bench 4.0, Terminal-Bench Science.
- **우리와 다른 점**:
  - 되돌릴 시점을 맞춰야 한다. 늦으면 tool call이 swap-in을 기다린다.
  - 내보낸 곳(디스크)에서는 돌 수 없다. 우리는 CXL에 둔 채로 돌고, 무거운 step만 DRAM으로 올린다.
  - 노드 사이 쏠림은 다루지 않는다.

## 3. Tide: Reclaiming Phased Memory in Agent MicroVMs (arXiv 2609.40082, 2026-09)

- **기법**: 단계별 회수
- **문제**: tool이 한 번 메모리를 크게 쓰면 host가 그 최고치를 계속 쥔다. swap이나 balloon·virtio-mem은 엉뚱한 page를 고르거나 huge page를 쪼갠다.
- **방법**:
  - agent 실행기(harness)는 각 단계가 메모리를 어떻게 쓸지 안다. 그 의도를 2 MB 정렬의 전용 영역("arena") 단위로 hypervisor에 알린다.
  - 모델을 기다리는 동안은 내보내고, tool이 끝나면 버린다.
  - guest 용량은 줄이지 않는다.
- **수치**:
  - Firecracker, Terminal-Bench 6개 task를 OpenCode·OpenClaude·Codex로 재생했다.
  - host 메모리가 free page reporting 대비 45.3 / 41.0 / 34.2% 적다. HyperAlloc 대비로는 46.8 / 39.3 / 32.9% 적다.
  - 시간은 5.1 / 1.1 / 1.9% 늘었다.
- **우리와 다른 점**:
  - 가장 가까운 선행 연구다. 둘 다 단계 경계를 신호로 쓴다.
  - Tide는 용량을 줄이고(회수), 우리는 tier를 바꾼다(DRAM/CXL).
  - 노드 하나 안에서 끝난다.

## 4. Kimi K3 sandbox / AgentENV (Moonshot, arXiv 2607.24653 5.3.2절, 2026-07)

- **기법**: 증분 snapshot·멈춤
- **문제**: agentic RL에서 sandbox는 inference를 기다리는 동안 멈춰 있을 수 있다. 멈춘 시간이 수명의 최대 98%다.
- **방법**:
  - Firecracker microVM을 쓴다.
  - checkpoint 때 직전 checkpoint 이후 더럽혀진 page만 저장한다.
  - copy-on-write 메모리와 page cache 최적화를 쓴다.
  - 원래 sandbox를 둔 채 같은 상태의 새 sandbox를 만드는 fork를 지원한다. 구현은 AgentENV로 공개됐다.
- **수치**:
  - 실제 workload에서 메모리 overcommit 최대 6.5배. AgentENV README는 9.6배라고 쓴다.
  - checkpoint 133 ms, 재개 49 ms까지 내려간다.
  - 만든 sandbox는 51,219,741개다.
- **우리와 다른 점**:
  - snapshot·멈춤 갈래의 가장 강한 운영 사례다. 우리 1.25초 full snapshot보다 10배쯤 빠르다(11-24 조사).
  - 멈춘 sandbox는 돌 수 없다. 우리 VM은 CXL에서 계속 돈다.
  - 6.5배는 요청량 대비 비율이라 우리 용량 이득(×1.5~2.1)과 척도가 다르다.

## 5. TenonAgent: Virtualizing Execution Residency for Memory-Oversubscribed LLM Agents (arXiv 2611.00051, 2026-10)

- **기법**: 내리기 (상주 관리)
- **문제**: sandbox마다 평생 최고치로 메모리를 잡으면 낭비다. 과하게 넣으면 OOM이 나고 작업을 다시 해야 한다.
- **방법**:
  - agent의 논리적 수명과 sandbox의 물리적 상주를 떼어 놓는다.
  - action 경계에서 전역 메모리 압박을 보고 쉬는 sandbox를 내리거나 다시 올린다.
  - 새 실행 단계는 수요를 예측해 들인다.
  - tool 실행 중에는 sched_ext gate(사용자가 짠 CPU scheduler를 kernel에 넣는 기능)로 동시에 커지는 것을 늦춘다.
- **수치**:
  - 8.6배 메모리 oversubscription의 burst에서도 task 성공률 100%.
  - 관리하지 않을 때보다 최대 5.5배 빠르다. agent 단위·cgroup 기반 scheduler보다 5~37배 낫다.
  - Docker와 Firecracker에서 동작한다.
- **우리와 다른 점**:
  - 수요 예측으로 들인다. 우리는 지금 값으로만 배치한다.
  - 내린 sandbox를 다시 올릴 때 시간이 든다.
  - 노드 하나 안의 상주 관리다.

## 6. CUA-Sandbox: Efficient Environments for Computer-Use Agent Reinforcement Learning (arXiv 2609.32750, 2026-09)

- **기법**: 공유 (초기화된 runtime)
- **문제**: computer-use agent RL은 rollout마다 초기화된 앱 runtime(브라우저, 데스크톱 앱)을 통째로 복제한다.
- **방법**:
  - 초기화된 runtime 하나를 여러 환경이 같이 쓴다.
  - 환경마다 바뀐 상태만 "capsule"로 따로 둔다.
  - capsule 상태에 reset, clone, fork를 하고, fork는 copy-on-write다.
- **수치**:
  - rollout 처리량 최대 6.2배, 환경당 메모리 최대 9.2배 감소, 추가 저장공간 504배 감소.
  - 8개 동시 실행 기준 환경당 메모리(Docker → CUA-Sandbox): WebArena 2,102.8 → 463.9 MiB, OSWorld 2,653.8 → 837.3 MiB.
  - fork 0.05초. copy-on-write가 없으면 4.77초다.
- **우리와 다른 점**:
  - 같은 앱을 띄운 환경끼리 읽기 상태를 한 벌로 줄인다.
  - 우리 11-22 데스크톱 VM 측정에서도 내용의 절반쯤이 공유 가능했다. 그러니 함께 쓸 수 있다.
  - 우리 대상은 실행 중 자라는 쓰기 메모리와 노드 사이 쏠림이다.

## 7. BunshinRL: Whole-Workspace Forking for Agentic Reinforcement Learning Rollouts (arXiv 2611.10453, 2026-11)

- **기법**: 공유 (fork, copy-on-write)
- **문제**: GRPO처럼 같은 상태에서 여러 rollout을 낼 때, 동시 환경마다 메모리가 중복된다.
- **방법**:
  - 살아 있는 container를 통째로 fork한다. kernel module과 CRIU를 고쳐 익명 메모리를 copy-on-write로 공유한다.
  - tool 결과의 앞부분 cache와 tool 추측 실행을 더한다.
- **수치**:
  - 최대 메모리 −43%, 총 메모리 −51%, rollout 지연 −23%.
  - OSWorld에서 최대 메모리가 CRIU보다 30%, AgentENV보다 26% 적다.
  - [요약] fork당 CRIU 약 1.0 GB, BunshinRL 약 0.5 GB.
- **우리와 다른 점**:
  - 형제 rollout끼리 같은 page를 나눈다. 그런데 형제가 공유하려면 같은 노드에 있어야 한다.
  - 우리 시나리오에서 형제를 한 노드에 모으면 CPU burst도 함께 몰린다(형제 8개 tool 시간 2.87배).
  - 공유와 쏠림이 부딪치는 지점이다. pool + hand-off가 그 쏠림을 풀 수 있다.

## 8. DSec: A Sandbox Infrastructure for Effective Agentic Training at Scale (DeepSeek, arXiv 2609.22978, 2026-09)

- **기법**: 운영 시스템. page cache 공유, 회수, snapshot 멈춤을 함께 쓴다.
- **문제**:
  - agent RL 학습은 하루 약 300만 개 sandbox를 쓴다(약 160노드).
  - 약 90%의 sandbox는 요청 CPU의 5% 미만을 쓴다.
  - microVM은 메모리 overcommit이 어렵다.
- **방법**:
  - image를 virtio-pmem DAX로 매핑해 host와 guest에 page cache가 두 벌 생기지 않게 한다.
  - DAMON(접근 감시)으로 식은 guest 파일 page를 찾고, balloon free page reporting으로 돌려받는다.
  - 학습 job이 선점되면 그 job의 sandbox를 멈춘다. microVM은 메모리와 실행 상태를 snapshot으로 쓰고 Firecracker 프로세스를 끝낸다. 재개 때 새 프로세스로 복원한다.
- **수치**:
  - virtio-pmem DAX: Firecracker 실험에서 최대 host 메모리 −40.2%. 대신 순간 CPU가 26.5% → 41.4%로 올랐다.
  - DAMON + reporting: 시간 적분 메모리 −21.2%. 최대치는 거의 그대로다.
- **우리와 다른 점**:
  - 최대치를 줄인 것은 공유뿐이고, 회수는 평균만 줄였다.
  - 멈춤은 job 선점 때만 쓰고, LLM 대기마다 쓰지는 않는다.
  - 배치는 생성 때 power-of-k로 하고, 노드 사이 재배치는 없다.

---

## 배경 장 후보: "agent sandbox는 메모리가 먼저 막힌다"

| 논문 | 측정 | 수치 |
|---|---|---|
| AgentCgroup (arXiv 2602.09345) | SWE-rebench 144 task, container | "memory, not CPU, is the concurrency bottleneck". tool call 수준의 최대/평균 비 최대 15.4배. OS 수준 실행이 end-to-end 지연의 55~60% |
| AgentSysBench (arXiv 2608.15127) | 10개 agent 앱, Docker | sandbox working set이 세션당 최대 28 GB, [요약] 중앙값 약 0.8 GB. LLM 계획 중 상태를 내보내면 메모리 4.6배 감소 |
| Aries (arXiv 2607.29069, SoCC'26) | 공개 harness 통제 실험, Docker | CPU는 80% 넘게, 메모리는 50% 넘게 유휴. tool call마다 sandbox를 내리면 sandbox 비용 −65%. 그러나 반복 snapshot 저장·복원 때문에 총 고객 비용은 4.9배 |

Aries의 마지막 수치는 snapshot 갈래의 약점을 보여 준다. 내리면 메모리는 줄지만 저장·복원이 잦으면 전체 비용이 오른다.

## 후보로 남긴 것

| 논문 | 기법 | 한 줄 | 뺀 이유 |
|---|---|---|---|
| TrEnv-X (TOCS'26, arXiv 2509.09525) | 공유 | VM agent에서 메모리 template과 page cache 우회, 브라우저 공유. E2B 대비 메모리 −61% | serverless에서 출발한 일반 연구라 CUA-Sandbox·BunshinRL을 먼저 골랐다. 바꿔 넣을 수 있다 |
| DeltaBox (ATC'26, arXiv 2605.22781) | snapshot (rollback) | Firecracker. checkpoint 10.83 ms를 inference 뒤에 숨기고 rollback 1.86 ms. E2B는 GiB당 약 4초 멈춘다고 인용 | 목적이 메모리 절약이 아니라 tree search용 rollback이다 |
| Crab (arXiv 2604.28138) | snapshot | turn마다 OS에 남긴 효과를 eBPF로 보고 checkpoint 크기를 정한다. checkpoint traffic −87%, 시간 +1.9% 이내 | 목적이 장애 복구다 |
| TClone (arXiv 2605.17320) | fork | GUI container fork. KVM·CRIU 대비 task 지연 1.9·1.5배 감소 | BunshinRL과 같은 갈래다 |
| VenusRL (arXiv 2610.03286) | 공유 + 배치 | 선언 메모리로 채우면 물리 메모리 약 90%가 남는다. 400 GB 노드에 100 → 905개 [요약] | 수치를 원문 문장에서 확인하지 못했다. 배경 장에 넣을 만하다 |
| ParaCell (arXiv 2605.20906) | 회수 | agent container 메모리를 의도 기반으로 관리. HyperAlloc 대비 최대 35.6% 절약 | Tide와 같은 갈래다 |

## 정리: 우리 이야기와 이어지는 곳

1. **모두 LLM 대기 동안 노드 하나의 메모리를 줄인다.** 압축(8.7배), 내보내기(처리량 3.8~10배), snapshot(6.5배), 내리기(8.6배), 공유(9.2배).
2. **줄인 메모리는 다음 tool call 전에 되살려야 한다.** 값은 압축 풀기 1.40배, swap-in 시점 맞추기, 재개 49 ms, 잦은 저장·복원의 비용 4.9배(Aries)다. 우리 VM은 CXL에 둔 채로 돌고, 무거운 step만 DRAM에서 돈다.
3. **노드 사이 쏠림은 아무도 다루지 않는다.** 줄인 뒤에도 VM은 자라고 CPU는 step마다 몰린다. 특히 공유(BunshinRL)는 형제를 한 노드에 모으게 해 쏠림을 키운다. 덱에서는 여기서 시나리오 장으로 넘어간다.
4. **정직하게 둘 것.** 이 기법들의 배율(6.5~10배)이 우리 용량 이득(×1.5~2.1)보다 커 보인다. 다만 대부분 요청량 대비 비율이거나 다른 기준선(엄격 예약)에 대한 처리량이라 척도가 다르다. 같은 workload, 같은 척도로 비교한 측정은 아직 없다. 또 압축·공유는 우리와 함께 쓸 수 있다. 같은 메모리를 놓고 경쟁하는 것은 snapshot·내리기·swap이다.

## 출처

- AgentZip: [arXiv 2609.11294](https://arxiv.org/abs/2609.11294)
- TideSand: [arXiv 2611.31118](https://arxiv.org/abs/2611.31118)
- Tide: [arXiv 2609.40082](https://arxiv.org/abs/2609.40082)
- Kimi K3: [arXiv 2607.24653](https://arxiv.org/abs/2607.24653), AgentENV: github.com/kvcache-ai/AgentENV
- TenonAgent: [arXiv 2611.00051](https://arxiv.org/abs/2611.00051)
- CUA-Sandbox: [arXiv 2609.32750](https://arxiv.org/abs/2609.32750)
- BunshinRL: [arXiv 2611.10453](https://arxiv.org/abs/2611.10453)
- DSec: [arXiv 2609.22978](https://arxiv.org/abs/2609.22978)
- 배경: AgentCgroup [arXiv 2602.09345](https://arxiv.org/abs/2602.09345), AgentSysBench [arXiv 2608.15127](https://arxiv.org/abs/2608.15127), Aries [arXiv 2607.29069](https://arxiv.org/abs/2607.29069)
- 후보: TrEnv-X [arXiv 2509.09525](https://arxiv.org/abs/2509.09525), DeltaBox [arXiv 2605.22781](https://arxiv.org/abs/2605.22781), Crab [arXiv 2604.28138](https://arxiv.org/abs/2604.28138), TClone [arXiv 2605.17320](https://arxiv.org/abs/2605.17320), VenusRL [arXiv 2610.03286](https://arxiv.org/abs/2610.03286), ParaCell [arXiv 2605.20906](https://arxiv.org/abs/2605.20906)
- 앞선 조사: [microvm-memory-sizing-20261124](results/microvm-memory-sizing-20261124/README.md)
