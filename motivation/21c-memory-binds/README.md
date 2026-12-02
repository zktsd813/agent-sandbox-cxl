# 2.1 (c) VM을 늘릴 때 DRAM 사용 비율과 코어 사용 비율

**목적.** 한 서버에 VM을 계속 늘릴 때 메모리와 CPU 중 어느 것이 먼저 차는지 본다. 슬라이드: `e-fill.html`.

## 조건

- 서버: bud05 NUMA 0. DRAM only(`--memory dram`).
- 계획한 혼합(human 0.5, auto 0.3, rl 0.15, terminal 0.05)의 session이 빠르게 도착한다. 끝난 session 자리는 다음 session이 채운다.
  - 수용(admission)이 DRAM 부족으로 새 VM을 거절할 때까지 VM 수가 오른다.
  - 그 뒤 약 20분 동안 한도에 머문다.
- 수용 규칙은 지금 harness의 것을 쓴다. session마다 종류별 메모리 중앙값의 1.1배가 들어갈 DRAM이 있고, 16 GiB의 여유가 남아야 받는다.
- 두 번째 실행(선택): VM이 요청한 vCPU 합으로 받는다(예: vCPU 합 ≤ 코어 수 × k). 어느 한도가 먼저 걸리는지 비교한다.
- 반복: 1회씩.

## 설계 상세

| 항목 | 정한 것 |
|---|---|
| VM 선정 | 계획한 혼합(살아 있는 VM 기준 human 0.5, auto 0.3, rl 0.15, terminal 0.05), seed 11. 생성기와 VM 모양은 2.1 (a)와 같다 |
| 도착 | 40분 동안 도착하고 load 1.3. DRAM-only 한도의 1.3배 수요가 쌓이므로 20분 안에 수용이 멈출 것으로 본다 [가정, `--plan`으로 확인] |
| 수용 규칙 | session 요청 = 종류별 측정 중앙값 × 1.1. 여유 16 GiB를 남긴다(`dram_reserve_mib`). "수용이 멈춤" = 첫 `capacity_wait` 기록 |
| 두 번째 실행 | CPU 요청으로 받는다. 요청 = vCPU 수, 코어 32개에 대해 overcommit 1배와 4배 [가정: 운영자가 vCPU를 overcommit하는 범위]. 어느 쪽에서 몇 대에 멈추는지와, 멈춘 뒤 DRAM 비율과 코어 비율을 본다 |
| 하드웨어 | bud05 NUMA 0, DRAM only, swap 끔(필수: 한도까지 채우는 실험이다), KSM 끔 |
| kernel | 새 host kernel, guest node 하나 |
| 반복 | 실행마다 1회. 한도에 머무는 20분 동안의 초들이 표본이다 |
| 결과 판단 | 수용이 멈춘 시점의 평균 코어 비율과 vCPU 대기를 낸다. 코어가 먼저 차면(이전 실측의 위험) 그대로 보고하고, 어느 workload 비율에서 바뀌는지 human 비율 0.5/0.3 두 점으로 확인한다 |

## 측정

매초, 서버 기준으로 다음을 잰다.

- DRAM 사용 비율 = VM이 잡은 host DRAM ÷ VM에 쓸 수 있는 DRAM. `resource` 기록의 VM별 `dram_mib` 합, 또는 `host_dram_used_mib`.
- 코어 사용 비율 = 바쁜 코어 ÷ 32. `resource`의 `busy_s` 누적의 초당 차이.
- 코어를 기다리는 vCPU 수. `vcpu_wait_ns` 누적의 초당 차이 ÷ 1e9.
- 살아 있는 VM 수(`live_vms`)와 수용 대기(`capacity_wait`) 시각.

출력: 가로 = 살아 있는 VM 수, 세로 = DRAM 비율과 코어 비율(같은 VM 수의 초들을 평균). 수용이 멈춘 지점을 세로선으로 표시한다.

## 실행

```bash
bash motivation/21c-memory-binds/run-fill.sh          # 계획 검사만
RUN=1 bash motivation/21c-memory-binds/run-fill.sh    # 실측(승인 뒤)
```

trace는 `traces/mix_trace.py --hosts 1 --load 1.3 --arrive-minutes 40`으로 만든다. 도착이 빨라 40분 안에 한도에 닿는다.

예상 시간: 약 70분(준비 10분 + 60분). vCPU 기준 수용을 더하면 약 70분이 더 든다.

## 구현 상태: 일부

있는 것

- 도착 순서대로 받고 메모리가 허락할 때 시작하는 queue 재생: `harness/fc_steady.py`의 `Admission`.
- 매초 `resource` 기록과 `capacity_wait` 기록.
- 계획한 혼합 생성기: `traces/mix_trace.py`.
- 비슷한 분석: `analysis/long_analyze.py`(queue와 자원 수요).

빠진 것

1. 분석 스크립트: VM 수별 DRAM 비율과 코어 비율(작음).
2. vCPU 요청 합으로 받는 수용 규칙(두 번째 실행용, 작음). harness의 `Admission.claim`에 규칙 하나를 더한다.

## 막는 문제

- 실행을 막는 문제는 없다.
- 예상 모양이 안 나올 위험은 있다. 이전 실측에서 CPU도 일찍 찼다.
  - 12-02 밤 실행: coding/RL/terminal 혼합(사람 없음)에서 VM 84대에 CPU가 먼저 찼다.
  - 11-30: vCPU 8 wide-burst 혼합에서 pool VM 192대일 때 32코어를 넘은 초가 49%였다.
  - 계획한 혼합은 사람 있는 session이 절반이라 메모리가 먼저 찰 가능성이 크다. 그래도 결과는 잰 대로 보고한다.

## 지금 있는 실측으로 먼저 볼 수 있는 것

`reference-runs/wi-20261201`(12-01, DRAM-only, 서버마다 한도까지 채움)에는 매초 `resource` 기록이 있다. 분석 스크립트만 있으면 VM 수별 DRAM·코어 비율을 바로 그릴 수 있다. 다만 이 실행은 서버 사이에 일부러 쏠림을 넣은 trace였으므로 혼합 비율이 계획과 다르다.
