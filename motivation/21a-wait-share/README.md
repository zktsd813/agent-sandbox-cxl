# 2.1 (a) VM 수명 중 명령, 모델 대기, 사용자 대기 비율

**목적.** workload마다 VM 수명 중 명령 실행, 모델 대기, 사용자 대기가 차지하는 비율을 잰다. 슬라이드: `e-time.html`.

## 조건

- 서버: bud05 NUMA 0(CPU 0-31). DRAM only(`--memory dram`).
- workload마다 따로 재생한다. 다른 workload와 섞지 않는다.
  - 사람이 있는 coding(`human`): Azure Copilot session의 turn 골격에 SWE-bench Multilingual 실제 명령을 채운다. 30분에서 자른다.
  - 자동 coding(`auto`): 한 repo의 trajectory 1~6개를 이어 붙인다.
  - RL rollout(`rl`): 한 repo의 서로 다른 trajectory 8개를 함께 시작한다.
  - Terminal-Bench(`terminal`): Terminal-Bench 2.0 Terminus-2 trajectory. network 설치가 있는 것은 뺀다.
- 혼합 막대는 따로 재생하지 않는다. 네 결과를 계획한 혼합 비율(살아 있는 VM 기준 human 0.5, auto 0.3, rl 0.15, terminal 0.05)로 가중한다.
- 부하: 명령끼리 서로 늦추지 않을 만큼 낮게 둔다.
  - 목표는 평균 바쁜 코어가 32개의 절반 아래이고, 시작 대기가 0인 것이다.
  - `--plan`으로 load를 정한다(초안 0.35).
  - 실행 뒤 매초 기록의 vCPU 대기가 0에 가까운지 확인한다.
- 규모: workload마다 session 30개 이상. RL은 8개짜리 묶음 4개 이상.
- 대기 길이는 trace에 기록된 값을 그대로 재생한다. 모델 대기는 trajectory 기록 간격이고, 사용자 대기는 Azure session의 turn 사이 간격이다.
- 반복: 1회. 비율은 VM 수십 개의 평균이라 반복보다 session 수를 늘린다.

## 설계 상세

공통 설정(하드웨어, kernel, trace 출처, 반복 규칙)은 [DESIGN.md](../DESIGN.md)를 따른다.

| 항목 | 정한 것 |
|---|---|
| VM 선정 | `mix_trace.py`가 seed 11로 뽑는다. human은 Azure session 골격(도구 호출이 1개 이상인 session)에서 무작위로 고르고, repo는 core catalog에서 무작위로 고른다. auto는 한 repo의 trajectory 1~6개를 잇는다. rl은 2 GiB VM 8개 묶음이다. terminal은 Terminal-Bench 과제 × 모델 목록이다(`wide_mix.HEAVY_TB + LIGHT_TB`). |
| VM 모양 | vCPU 8 또는 2(폭 규칙), guest RAM은 coding 6 GiB, RL 2 GiB, terminal 과제 선언값 |
| 규모 | workload마다 session 30개 이상, RL 묶음 4개 이상. `--plan`에서 평균 바쁜 코어가 16 미만이고 시작 대기가 0이 되는 load를 고른다 |
| trace | 명령과 모델 대기는 기록 그대로, 사용자 대기는 Azure 기록. human은 30분에서 자름 |
| 하드웨어 | bud05 NUMA 0. 시간을 줄이려면 bud04에서 두 종류를 동시에 돈다(두 실행은 서로 영향 없음). swap 끔, KSM 끔 |
| kernel | 새 host kernel(DESIGN.md 2장). guest는 DRAM-only라 node 하나 |
| 반복 | 1회. 표본은 VM 수와 명령 수다 |
| 늦춤 확인 | 매초 `vcpu_wait_ns` 증가분이 0.1 vCPU를 넘은 초에 실행된 명령은 표시하고, 비율을 빼고 다시 낸 값도 함께 보고한다 |
| 결과 판단 | 그대로 보고한다. 슬라이드 예상과 달리 명령 비율이 큰 workload가 있으면(예: Terminal-Bench 36%, 11-28 실측) 그 workload를 2.2·2.3의 짧은 대기 논거에서 따로 다룬다 |

## 측정

VM 하나의 수명은 `session_start`부터 `session_end`까지다. 이를 다음으로 나눈다.

| 상태 | 정의 | 출처 |
|---|---|---|
| 명령 | 명령마다 `started_s` ~ `finished_s` | `command` 기록 [실측] |
| 사용자 대기 | human session에서 turn ≥ 1인 turn의 첫 명령 앞 간격 | manifest의 `turn`, `gap_s` + 실측 시각 |
| 모델 대기 | 나머지 명령 사이 간격 | 같음 |
| 기타 | 시작(restore)과 정리 | `boot`, `vm_destroyed` 기록 |

출력: workload별 VM 평균 비율 막대 4개와 혼합 막대 1개.

## 실행

공유 실행 1(혼자 재생)을 쓴다. 같은 실행에서 2.1 (b)를 얻고, page 기록 도구가 준비되면 2.3 (a)도 얻는다.

```bash
PLAN=1 bash motivation/21a-wait-share/make-traces.sh   # 규모 확인(파일을 쓰지 않음)
bash motivation/21a-wait-share/make-traces.sh          # workload별 manifest
# payload를 모아 pack: traces/README.md의 "For packing" 절차, scripts/build.sh pack MANIFEST...
bash motivation/21a-wait-share/run-alone.sh            # 계획 검사만
RUN=1 bash motivation/21a-wait-share/run-alone.sh      # 실측(사용자 승인 뒤)
```

예상 시간: workload마다 약 50분이다(도착 20분 + 가장 긴 human session 30분 + 준비). 네 개를 bud05에서 차례로 돌리면 약 3.5시간이다. 두 개를 bud04에서 동시에 돌리면 약 2시간이다. 두 서버의 실행은 서로 영향이 없다.

## 구현 상태: 일부

있는 것

- 한 서버 DRAM-only queue 재생: `harness/experiment.py fc-e2`, `harness/fc_steady.py`. 12-01 `wi-20261201`이 같은 옵션으로 돌았다.
- 명령 시각과 session 시작·끝 기록: `events.jsonl`의 `command`, `session_start`, `session_end`.
- 매초 서버 기록: `resource`(바쁜 코어 누적, vCPU 대기 누적, DRAM, VM별 메모리).
- workload별 session 생성기: `traces/mix_trace.py`. 명령 행에 `turn`과 `session_kind`가 들어간다.

빠진 것

1. `traces/mix_trace.py`가 한 종류만 만들지 못한다. `--shares`에서 `rl`을 0으로 해도 RL 묶음이 step마다 최소 1개 생긴다. `--only KIND` 같은 선택지가 필요하다(작음).
2. 분석 스크립트: VM마다 수명을 위 네 상태로 나누고 workload별로 평균한다. manifest의 `turn`을 `command` 기록과 session id·index로 잇는다(작음).

## 막는 문제

- 없음. CXL, hand-off, DSA를 쓰지 않는다.
- template 채우기 중 daemon 연결이 끊기는 문제(원인 미상)는 CPU 복사로 넘어가게 고쳐 두었다.

## 지금 있는 실측으로 먼저 볼 수 있는 것

`reference-runs/wi-20261201`(12-01, 서버마다 DRAM-only, human/auto/rl/terminal 혼합)으로 대략적인 비율을 미리 볼 수 있다. 다만 한도까지 채운 실행이라 명령이 서로 늦췄고 시작 대기가 섞여 있다. 슬라이드 조건(혼자, 늦춤 없음)을 대신하지는 못한다.
