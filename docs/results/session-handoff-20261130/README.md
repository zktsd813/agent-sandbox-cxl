# 세션 인계 (2026-11-30, "Cross node context switch 구현" 세션)

사용자 요청(11-30): "일단 세션 내용 정리해 새롭게 세션 열꺼야"

새 세션은 이 문서를 먼저 읽는다. 사용자가 정한 규칙(0절)이 다른 모든 것보다 앞선다. 이 세션의 결론 가운데 일부는 나중에 틀린 것으로 밝혀졌다. 유효한 것과 무효인 것을 2절에 나눴다.

## 0. 사용자가 정한 규칙 (11-29~30)

| 규칙 | 원문 또는 요지 |
|---|---|
| 실제 image trace만 쓴다 | "실제 image기반으로 있는 trace만 사용해". 쓰는 재료는 긴 coding(SWE-bench Multilingual), RL group(SWE image), Terminal-Bench 2.0(tb2 image, 실제 PTY 명령). 데스크톱·브라우저·Android는 실제 앱으로 돌 수 있을 때까지 뺀다 |
| 작업 종류로 나누지 않는다 | "task의 종류로 분류하는 건 overfit … 어떤 performance 특성을 가진 VM이나 section을 넣는다". pool·tiering·이동은 실행 중에 잴 수 있는 특성으로, 구간(step 끝, 대기, step 시작) 단위로 정한다 |
| VM은 snapshot으로만 만든다 | "부팅 방식은 다 폐기". 처음 VM과 교체 VM 모두 template 복원 |
| 정한 수가 끝까지 동시에 돈다 | "115개면 모두 동시에 돌게". 끝난 세션 자리는 바로 채운다. VM 수는 실측 메모리로 찰 때까지 넣는다 |
| 막 돌리지 않는다 | "시간이 없어 막 돌리면 안돼". 실장비 실행 전에 무엇을, 얼마나 돌리는지 먼저 말한다. 짧게 돌린다("너무 길게 돌리지말고") |
| step tiering의 가치는 DRAM이다 | "성능보다는 쓰이는 DRAM의 양 … valuable한 DRAM을 더 확보" |
| 모든 VM이 CXL을 조금씩 쓸 수 있다 | 11-30 설계 전환. "어떤 VM을 pool에"는 이 세션이 끝까지 정하지 못했다(4절) |
| Codex | gpt-6.2-sol, effort high, bud05 NUMA 1(`nice -n 19 numactl --cpunodebind=1 --membind=1`, systemd-run MemoryMax) |
| 실장비 | 두 host 모두 NUMA 0, 코어 0–31. bud04 NUMA 1은 다른 사용자 영역이다. lab.lock·quiet.lock은 `.codex-runs/48/root-run.sh`가 잡는다. dcdctl은 사용자에게 묻는다 |
| 기타 | 감사·hash·checksum 코드를 넣지 않는다. tail latency를 쓰지 않는다. push는 허락을 받는다. 답은 한국어로 결론부터, 표 하나에 지표 하나 |
| E1에 zswap | "넣는게 맞는거 같어". 고정 비율 + zswap, 우리 방식 + zswap 두 조건. guest 커널에 CONFIG_ZSWAP이 없어 다시 빌드해야 한다 |

**아직 사용자 확정이 아닌 것.** story의 세 결정(pool 방식, 머리 지표 = 느려짐 한도 안 VM 수, 주 비교 대상 = 고정 비율 pool)은 권장안으로만 논문 세션에 넘겼다.

## 1. 지금 상태 (11-30 07:40 UTC)

- **장비:** 아무것도 돌지 않는다. 예약된 실행도 없다.
- **Codex:** 돌고 있는 것이 없다.
- **논문 세션:** tmux "OSDI 논문 템플릿 작성" [4f875b]에 메시지 세 개를 보냈다.
  1. trace 근거를 Workloads 절에 적어라
  2. 계획한 실험이 끝났다는 가정으로 논문을 다시 써라(그림은 template, 숫자는 `\tbd{}`)
  3. 정정: 실제 image trace만, Android 73% 근거는 쓰지 마라
  - 그 세션이 어디까지 반영했는지는 확인하지 않았다.

## 2. 사실: 유효한 것과 무효인 것

### 2.1 유효 (실측)

**Firecracker guest에는 HMAT가 없었다.**
- HMAT는 메모리 지연과 대역폭을 OS에 알려 주는 ACPI 표다. 이것이 없어 guest가 CXL node를 DRAM과 같은 tier로 봤다.
- 그래서 내리기(demotion)도 올리기(promotion)도 일어나지 않았다. node 0이 차면 page cache를 버리고 다시 읽었다.
- TCG와 실장비 둘 다에서 확인했다. `--guest-hmat on`(64 브랜치)으로 고쳤다.
- 실장비 확인: coding VM 8대, 150초, node 0 1.5 GiB, 각 1회. 결과는 `/Serverless/agent-sandbox-cxl/wt48/64/physical/20261130T065629Z`, `…/20261130T071317Z`.

| 조건 | 내림 | 다시 읽음(refault) | 올림 | VM 메모리 합 | 무거운 명령 배수 (DRAM만 대비) |
|---|---|---|---|---|---|
| DRAM만 (fixed100) | 0 | 0 | 0 | 12.5 GiB | 1.000 |
| HMAT 끔 | 0 | 0.92 GiB | 0 | 10.0 GiB | 1.182 |
| HMAT 켬, balloon 켬 | 3.24 GiB | 0.04 GiB | 0.55 GiB | 10.8 GiB | 1.158 |
| HMAT 켬, balloon 끔 | 2.46 GiB | 0 | 0.37 GiB | 11.7 GiB | 1.119 |

- `pgsteal_file`에는 내린 page도 들어간다. 버린 양은 refault로 본다.
- node 0 1.5 GiB는 무거운 coding step에는 작다.

**hand-off 메커니즘 (11-24~30, 그대로 유효)**
- 64 VM에서 VM 정지 중앙값 5.4~6.6 ms, 결정→재개 302 ms, 받는 쪽 준비 CPU 15.5 ms
- snapshot standby 47 ms
- EPT fault 17.7K → 1~16

**가격표 (26대, 240초, 1회)**
- 실제 image VM만 유효하다.
- 순이득 = 내놓은 DRAM − VM당 CXL 관리 비용(node 1 memmap = node 1 크기의 1/64, EPT·metadata 32~80 MiB)
- 아주 작은 VM(Terminal-Bench 0.1 GiB)은 0.03 GiB를 내놓는데 관리 비용이 54 MiB라 손해다.
- 16 GiB로 크게 잡은 coding guest는 관리 비용이 VM당 312 MiB다.
- RL(0.34 GiB, 평균 대기 17.6초)은 44%를 내놓는다.
- coding의 무거운 명령은 1.01~1.06배다.
- 결과: `/Serverless/agent-sandbox-cxl/wt48/64/physical/20261130T071838Z`, 분석: `/Serverless/agent-sandbox-cxl/wt48/64/physical/pricecard_analyze.py`

### 2.2 무효 또는 조심

| 결과 | 이유 |
|---|---|
| HMAT 고치기 전의 Firecracker tiering 결과 전부: 11-29~30 step 대 전통 비교(1.147/1.008/1.026), 115대 고정 비율 78% 대 DRAM(무거운 명령 1.058, DRAM −35%), 11-29 pool 선정 규칙 비교(reserve:2 1.035 등) | guest가 내리기·올리기를 하지 않았다 |
| 데스크톱·브라우저·Android가 들어간 모든 E2E 결과와 숫자: "CPU 쏠림의 73%를 Android가", 가격표의 화면 VM 행 | 실제 앱이 아니라 `bundle-load.c`가 1초별 CPU·RSS를 30초 묶음으로 흉내 냈다. 마감 시각까지만 돌아 느려짐이 안 보이고, 묶음 사이 대기가 없어 step 경계가 실제와 다르다 |
| 115대 실행의 "31코어를 넘은 1초 0번" | 위 흉내 부하가 섞인 fleet이다. 한 번 돌고 끝나는 재생(동시 VM 평균 46대)이기도 하다 |
| 부팅 방식으로 시작한 실행 | 사용자가 폐기했다 |
| 묶음 문서(workload-bundle-20261127)의 계산값 | 재료 기록은 실측이지만, 데스크톱·브라우저·Android 재료와 비율은 위 규칙으로 다시 정해야 한다 |

## 3. 코드와 데이터 (모두 local branch, push 안 함)

| branch | 위치 | 내용 |
|---|---|---|
| codex61-integrate 9f15427 | ~/agent-sandbox-cxl-wt/61 | 53+54+55+56+57+60 통합, 밤샘 보고서 |
| codex62-lazy-receiver a1a2986 | ~/agent-sandbox-cxl-wt/62 | hand-off 때 template에서 받는 쪽을 만든다. 고정 비율 `fc_pool_charge` 변경(미커밋 작업 트리) |
| codex63-steady-snapshot 597f243 | ~/agent-sandbox-cxl-wt/63 | `--sessions steady --duration`, 모든 VM snapshot 복원, `--pool-select fixed:R`, 1초 VM별 DRAM·CXL·vCPU 대기 기록 |
| codex64-guest-tier-check 727674b | ~/agent-sandbox-cxl-wt/64 | `--guest-hmat on/off`, `--guest-memlog SEC`, 기록기 이중 close 수정(2412c07), `--guest-balloon on/off`(727674b) |

**빌드와 배포**
- 64 빌드: `/Serverless/agent-sandbox-cxl/wt48/64/bundle` (template-release 20261130T071735Z), bud04: `/Serverless/agent-sandbox-cxl/metal64/bundle`
- bud04의 `wt48` 아래는 쓰기 권한이 없다. 그래서 `metalNN`을 쓴다.
- 배포는 `.codex-runs/64/deploy.sh`(prior = metal62)를 쓴다. 이미지가 없으면 `.codex-runs/51/deploy.sh`가 보내 준다.

**manifest**
- `wt48/64/coding-fixed{78,100}.json`: coding 8대
- `wt48/64/pricecard-{pool,dram}.json`: 26대, 화면 VM 포함이라 다시 만들어야 함
- `wt48/63/{dram,fixed78,cold}.json`, `wt48/62/fixed{78,100}.json`: 화면 VM 포함, 쓰지 말 것

**실행 스크립트:** `wt48/64/physical/{hmat-check.sh, balloon-check.sh, pricecard.sh}`. NUMA 0, 코어 0–31, `E2_SCRUB_ENGINE=dsa`로 고쳐 둔 형태다.

**Codex 보고서의 실장비 명령은 그대로 쓰지 말 것.**
- 여러 번 NUMA 1(코어 32–63)으로 잘못 적었다. 실장비는 `E2_HOST_NODE=0 E2_CPUS=0-31`이다.
- manifest의 `boot_jobs`와 실행의 `--boot-jobs`가 같아야 한다.

**알려진 미해결 버그:** 첫 hop 뒤 guest 손상. 부팅 standby에서 약 1/260 hop이었고, template·lazy 받는 쪽에서는 두 실행에서 0이었다.

## 4. 이 세션이 끝내지 못한 결정: 어떤 VM(구간)을 pool에

**원래 결정(11-24): "무겁거나 예측 불가능한 VM을 pool에"의 근거**
- pool의 두 이득(커지는 메모리를 공유 CXL이 받음, CPU가 넘칠 때 옮김)은 배치 뒤에 변하는 VM에만 쓸모가 있다.
- 옮겨서 CPU를 비우려면 CPU를 많이 쓰는 VM을 옮겨야 한다.
- tax는 node 0을 무거운 step 크기로 잡아 피했다(+0.2~0.8%, 11-24 169회).

**한계**
- 무거운 VM은 tax 위험도 크다.
- node 0을 맞추려면 크기를 미리 알아야 해서, "예측 불가능"과 모순된다.
- DRAM을 내놓는 VM(오래 쉬는 VM)과 옮길 가치가 있는 VM(CPU가 큰 VM)이 다르다.

**특성 기반 규칙 초안 (검증 안 됨)**
- 들어가나: 내놓을 차가운 메모리 > VM당 CXL 관리 비용, 그리고 늘 바쁘지 않음.
- 언제 내리나: step 끝에 바로가 아니라, 쉰 시간이 문턱(예: 5~10초)을 넘을 때 차가운 부분만.
- node 0 크기: 지난 step들의 working set.
- CPU가 넘칠 때 옮길 VM: 최근 CPU burst가 큰 VM.
- guest 크기를 실제에 맞추면 관리 비용이 준다.

## 5. 문서

| 문서 | 상태 |
|---|---|
| `docs/results/paper-plan-20261130/README.md` | story, M1~M4·E1~E6, 시나리오 실행과 microbench 목록, baseline, 실제 image·특성 규칙. **실행 목록에 화면 VM 묶음(hand-off 묶음 등)이 남아 있어 실제 image 기준으로 다시 짜야 한다** |
| `docs/results/e2e-scenario-20261130/README.md` | 묶음별 실장비 계획. 화면 VM 부분은 무효 |
| `docs/results/workload-bundle-20261127/README.md` | 재료와 묶음의 원본. 화면 VM 재료는 E2E에서 흉내 부하였다 |
| `~/agent-sandbox-cxl-wt/61/docs/results/overnight-20261130/README.md` | 밤샘 보고서. tiering 부분은 HMAT 때문에 무효, 정지 시간·snapshot·lazy 받는 쪽은 유효 |
| 메모리 (`~/.claude/projects/-home-ijkim-agent-sandbox-cxl/memory/`) | 새로 쓴 것: real-image-traces-only, select-by-characteristics, fc-guest-no-hmat, all-vms-share-cxl-20261130 |

## 6. 다음 할 일 (제안 순서)

1. **실제 image 재료 셋으로 묶음을 다시 정한다.** 각 묶음의 특성(메모리, CPU, burst, 쉬는 메모리 몫)을 기존 기록으로 계산한다(장비 불필요). Android가 빠졌으니 CPU burst의 출처를 실제 image 안에서 찾는다: coding test·build, 컴파일이 무거운 TB task, RL 형제의 test.
2. **pool 결정(4절)을 특성 기준으로 짧게 검증한다.** HMAT 켬, 실제 image VM만, 몇 분짜리.
3. **Codex 작업 후보.**
   - 찰 때까지 넣기
   - CPU가 넘칠 때 옮기는 규칙
   - 쉰 시간 문턱을 쓰는 정해진 양만 내리기
   - guest zswap
   - guest 크기 맞추기(관리 비용)
   - snapshot 이동, 미리 채운 EPT
   - 첫 hop 손상 수정
4. **논문 세션과 맞춘다.** 실제 image 기준의 묶음과 실험 목록이 정해지면 다시 보낸다.

## 7. 새 세션 두 개의 역할 (11-30 사용자)

| 세션 | 맡는 것 | 겹치지 않게 |
|---|---|---|
| pool 선정 | 어떤 VM(구간)을 CXL pool에 두나. 실제 image 재료로 묶음 다시 정하기, CPU burst 출처, 특성 기반 pool 규칙, 실행 목록 다시 짜기 | "언제·얼마나 내리나"는 step tiering 세션의 결과를 받아 쓴다 |
| step tiering | pool VM 안에서 step 경계에 언제·얼마나 내리고 올리나, node 0 크기, 비용, 전통 tiering(HMAT 켬)·host tiering·Demeter·zswap·snapshot과 비교, "전통 tiering으로 충분한가" | 누가 pool에 드는지는 pool 세션의 결과를 받아 쓴다 |

- 두 세션 모두 실장비를 쓴다. lab.lock 때문에 한 번에 하나만 돌고, 오래 잡지 않는다.
- 각자 codex64-guest-tier-check에서 새 worktree를 만든다.
- 두 세션의 시작 프롬프트는 이 세션 대화의 마지막 답에 있다(사용자에게 전달함).
