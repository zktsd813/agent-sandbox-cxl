# 2.4 (a) 도착 때 배치하면 한 서버가 넘친다

**목적.** 도착 시점에 보이는 정보만으로 session을 배치한다. 두 서버가 다 찬 상태에서, 한 서버는 수요가 용량을 넘고 다른 서버는 여유가 있는 시간이 얼마나 자주, 얼마나 오래인지 잰다. 슬라이드: `e-memimb.html`.

## 조건

- 서버: bud05(A) + bud04(B). 둘 다 NUMA 0(32코어). DRAM only. 서버 사이 이동은 없다.
- session 목록: pair trace의 fair 쪽 session 목록. 도착 흐름 하나에서 나온 human, auto, rl, terminal session이다.
  - 쏠림은 일부러 넣지 않는다. 두 서버가 같은 종류의 session을 받는다.
  - 12-02에 만든 `wp`는 서버마다 고정한 두 부분이다. 이번에는 서버를 정하지 않은 한 목록으로 다시 쓴다.
- 부하: 두 서버가 다 찰 때까지 올린다. pair trace는 부하 1.1에서 대기 0으로 예측됐다. 그래서 1.3~1.6 중에서 `--plan`의 시작 대기를 보고 고른다.
- 배치: session이 trace의 도착 순서대로 들어오면 그때 서버를 정한다. 규칙 3개를 따로 돌려 가장 좋은 것을 보고한다.
  1. 살아 있는 VM이 적은 서버
  2. 남은 메모리가 많은 서버
  3. 무작위(seed 고정)
  - 어느 규칙도 sandbox가 얼마나 커질지, 무거운 명령이 언제 올지 쓰지 않는다(현재 상태만 본다).
- 정한 서버에 자리가 없으면 session은 그 서버에서 기다린다(슬라이드 정의). 지금 harness는 다르다. 두 서버 중 먼저 자리가 나는 곳으로 보낸다. 아래 "빠진 것" 2번이다.
- 반복: 규칙마다 1회.

## 설계 상세

| 항목 | 정한 것 |
|---|---|
| session 목록 | `pair_trace.py`의 fair 목록. 도착 흐름 하나에서 human 0.55, 나머지 auto, rl, terminal. 150분 동안 도착 |
| 부하 | 두 서버 DRAM-only 한도의 1.3~1.6배. `--plan` 예측에서 두 서버 모두 시작 대기가 생기는 가장 작은 값을 고른다 [계산으로 고르고, 결과는 실측] |
| VM 모양 | 2.1 (a)와 같은 규칙(vCPU 8/2, coding 6 GiB, RL 2 GiB) |
| 배치 규칙 | count = 살아 있는 VM이 적은 서버, free = 남은 DRAM이 많은 서버, random = seed 1. 동률이면 A |
| 기다림 | 정한 서버에서 FIFO로 기다린다. 다른 서버에 자리가 나도 옮기지 않는다 |
| 수요 | 메모리: VM이 잡은 host DRAM + 그 서버에서 기다리는 session 요청값, ÷ 서버의 VM용 DRAM(node 0에서 host 몫과 여유 16 GiB를 뺀 값). CPU: 바쁜 코어 + 기다리는 vCPU, ÷ 32 |
| 하드웨어 | bud05 + bud04 NUMA 0, DRAM only, swap 끔(필수), KSM 두 서버 같게 |
| kernel | 두 서버 같은 새 host kernel |
| 반복 | 규칙마다 1회. 가장 좋은 규칙은 seed를 바꿔 한 번 더 돈다(시간이 되면) |

## 측정

매초, 서버마다 잰다.

- 메모리 수요 = (VM이 잡은 메모리 + 그 서버에서 시작을 기다리는 session의 메모리) ÷ 서버 메모리.
  - VM이 잡은 메모리는 `resource`의 VM별 `dram_mib`다.
  - 기다리는 session의 메모리는 수용 때 쓰는 요청값(종류별 중앙값 × 1.1)이다.
  - 서버 메모리는 VM에 쓸 수 있는 DRAM이다.
- CPU 수요 = (바쁜 코어 + 코어를 기다리는 vCPU) ÷ 32. 바쁜 코어는 `busy_s`의 초당 차이, 기다리는 vCPU는 `vcpu_wait_ns`의 초당 차이 ÷ 1e9다.
- 한쪽만 넘는 구간 = 한 서버의 수요 > 1이고 다른 서버 < 1인 연속 구간. 메모리와 CPU 따로 센다.
  - 전체 시간 중 비율.
  - 구간 수.
  - 구간 길이 분포(평균, 중앙값).

출력: 두 서버의 메모리 수요와 CPU 수요 시계열(서버 용량 1.0 선). 규칙별 한쪽만 넘는 시간 비율 표.

## 실행

```bash
bash motivation/24a-placement-unknown/run.sh          # 준비 상태와 계획 검사
RULES='count free random' RUN=1 bash motivation/24a-placement-unknown/run.sh   # 실측(승인 뒤)
```

예상 시간: 규칙마다 약 2.5시간이다(도착 90분 + 남은 session 정리 + 준비). 규칙 3개면 약 7.5시간이라 밤 실행으로 돈다. 두 서버를 모두 쓴다.

## 구현 상태: 일부

있는 것

- 두 서버 queue 재생과 도착 때 배치: `harness/fc_steady.py`의 `Admission.claim`.
  - session이 들어오면 두 서버의 남은 DRAM을 보고, 들어가는 서버 중 남은 DRAM이 가장 많은 곳에 둔다.
  - `long-dram.json`과 `scripts/run-long.sh`가 쓰는 경로다.
- 매초 서버별 `resource`(바쁜 코어, vCPU 대기, DRAM, 살아 있는 VM)와 `capacity_wait` 기록.
- session 목록 생성기: `traces/pair_trace.py`.
  - 12-02에 main에 합쳤다.
  - 생성물은 `/Serverless/agent-sandbox-cxl/pair-20261202/wp`에 있다.
- 비슷한 분석: `analysis/imbalance_compare.py`, `analysis/wi_report.py`(두 서버 수요 짝 비교).

빠진 것

1. 배치 규칙 선택지. 지금은 "남은 DRAM 최대" 하나뿐이다. "살아 있는 VM 수 최소"와 "무작위(seed)"를 더한다(작음).
2. 도착 때 서버를 정하고 그 서버에서 기다리는 방식(작음). 지금은 들어갈 서버가 없으면 두 서버 전체를 놓고 기다린다. 그러면 한쪽만 넘는 상황이 기다리는 session에서는 생기지 않는다.
3. `pair_trace.py`가 fair session 목록을 서버를 정하지 않은 한 manifest로 쓰는 선택지(작음). slot 수도 메모리가 먼저 묶이도록 넉넉히 잡는다.
4. 분석: 서버별 매초 수요 비율과 한쪽만 넘는 구간의 빈도·길이(작음).

## 막는 문제

- 서버 사이 이동이 없으므로 첫 hand-off 뒤 드문 guest 메모리 오류와 상관없다. DRAM only라 CXL도 필요 없다.
- bud04에 같은 bundle과 template가 있어야 한다. `~/agent-sandbox-cxl-builds/merge67`에 복사돼 있다.
- 두 서버를 몇 시간 동안 모두 잡는다. 다른 세션의 실행과 겹치지 않게 시간을 정해야 한다.
