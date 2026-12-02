# 2.1 (b) workload별 대기 길이와 snapshot 저장+복원 시간

**목적.** workload마다 대기 길이의 누적 분포를 그린다. 그 위에 snapshot을 저장하고 복원하는 시간을 겹쳐, 복원보다 짧은 대기가 얼마나 되는지 본다. 슬라이드: `e-waits.html`.

## 조건

- 실행은 2.1 (a)의 공유 실행 1(혼자 재생, DRAM only)을 그대로 쓴다. 새 실행은 없다.
- 세로 점선(snapshot 저장+복원 시간)은 2.2 (a)의 snapshot 조건에서 가져온다. 대표 VM 크기 하나를 쓴다. 크기는 2.1 (a)에서 잰 workload별 평균 VM 메모리로 정한다.

## 설계 상세

| 항목 | 정한 것 |
|---|---|
| 표본 | 공유 실행 1의 모든 대기. session의 첫 명령 앞(시작)은 대기가 아니므로 뺀다 |
| 종류 분류 | human session에서 `turn`이 바뀌는 첫 명령 앞 간격 = 사용자 대기. 나머지 = 모델 대기. RL 묶음 사이 간격(다음 step까지)은 VM이 끝났으므로 대기가 아니다 |
| snapshot 선 | 2.2 (a)의 snapshot 조건에서, 각 workload의 평균 VM 크기에 가장 가까운 크기의 왕복 시간(저장 + 다 읽은 뒤 재개)의 중앙값. workload마다 선이 다르면 곡선마다 자기 선을 쓴다 |
| 출력 값 | 곡선마다 snapshot 선보다 짧은 대기의 비율과, 그 대기가 VM 수명에서 차지하는 시간 비율 |

## 측정

- 대기 = 한 명령이 끝난 때부터 같은 VM의 다음 명령이 시작한 때까지. `command` 기록의 `finished_s` → 다음 `started_s`이다.
- 부하가 낮으면 이 값은 trace에 기록된 간격과 거의 같다. 시작 대기가 섞이면 따로 표시한다.
- 대기마다 종류를 붙인다. 모델 대기인지 사용자 대기인지는 manifest의 `turn`으로 정한다(2.1 (a)와 같은 규칙).
- 출력
  - workload별 누적 비율 곡선(가로 log 시간). RL, 자동 coding, 사람 있는 coding을 그린다. Terminal-Bench도 같이 낸다.
  - 곡선마다 snapshot 시간보다 짧은 대기의 비율을 적는다.

대기 길이 자체는 trace에 기록된 값이다(우리 서버에서 잰 값이 아니다). 그림에는 [trace 기록]과 [실측]을 구분해 적는다.

## 실행

```bash
# 공유 실행 1이 끝난 뒤 분석만 한다(분석 스크립트는 아직 없음).
```

예상 시간: 실행 없음. 분석은 몇 분이다.

## 구현 상태: 일부

있는 것

- 공유 실행 1의 기록(2.1 (a)).
- snapshot 저장·복원 시간 기록: `snapshot-direct`·`snapshot-cache` 경계의 `boundary` 기록. 여기에 pause, 상태 저장, 메모리 쓰기, sync, 복원 읽기, 상태 적재, resume 시간이 있다(`runner/e2_host.py`의 `suspend_snapshot`, `restore_snapshot`).
- `analysis/snapreport.py`가 snapshot 활동을 요약한다.

빠진 것

1. 분석 스크립트: 대기 추출과 종류 분류, workload별 누적 분포, snapshot 선과의 교차 비율(작음). 2.1 (a)의 분석과 한 파일로 묶는 것이 좋다.
2. snapshot 선의 값은 2.2 (a)를 돌린 뒤에 정해진다. 그 전에는 12-02 밤 keep-alive 실행(`docs/results/tiers-overnight-20261202`, `snapreport-keepalive.txt`)의 실측 저장·복원 시간을 임시로 쓸 수 있다.

## 막는 문제

없음. 2.1 (a)와 같다.
