# 2.3 (a) 명령 하나가 건드리는 page 비율과, 최근 명령이 이미 건드린 비율

**목적.** 명령 하나가 VM 메모리의 얼마를 건드리는지 잰다. 또 그 page 중 최근 명령이 이미 건드린 비율을 잰다. 슬라이드: `e-pages.html`.

## 조건

- workload: coding(사람 있음, 자동), RL, Terminal-Bench. 공유 실행 1(혼자 재생, DRAM only, 2.1 (a))에서 workload마다 VM을 표본으로 고른다(초안 8대씩).
- page 단위 4 KiB. host `shmem_enabled=never`라 guest RAM(memfd)은 이미 4 KiB page다. THP가 켜져 있으면 접근 bit 하나가 512 page를 덮는다(11-28에 아무도 안 건드린 메모리가 19~25% 접근으로 읽혔다).
- 명령마다 접근(accessed)과 쓰기(dirty) 표시를 읽고 지운다. 시점은 명령 시작 직전과 끝 직후다.
  - 접근: host의 page_idle로 guest RAM의 EPT 접근 bit를 읽는다. guest 안에서 idle 추적으로 재면 `read()`로 읽은 page cache를 놓칠 수 있다(MGLRU, 11-18에 겪은 함정). EPT 접근 bit는 guest kernel의 접근까지 모두 본다.
  - 쓰기: KVM dirty log(Firecracker의 dirty page 추적)를 명령 경계에서 가져오고 지운다.

## 설계 상세

| 항목 | 정한 것 |
|---|---|
| VM 선정 | 공유 실행 1에서 workload마다 먼저 시작한 VM 8대 |
| 접근 | host page_idle bitmap으로 guest RAM(memfd mapping)의 4 KiB page를 본다. 명령 시작 직전에 모두 idle로 표시하고, 끝난 직후에 읽는다. 대기 동안 건드린 page는 다음 명령 시작 때 지워지므로 세지 않는다(GUI VM처럼 대기 중에 메모리를 쓰는 workload는 이 실험에 없다) |
| 쓰기 | Firecracker dirty page 추적을 켜고, 명령 시작에 비우고 끝에 가져온다. 이 추적은 쓰기 보호 fault를 만든다. 그래서 쓰기 기록을 켠 VM과 끈 VM의 명령 시간을 비교해 영향을 보고한다 |
| THP | host `shmem_enabled=never`라 guest RAM은 이미 4 KiB page다. 바꿀 것이 없다 |
| 최근 명령 | k = 1, 3, 5. "건드린 page 중 직전 k개 명령의 합집합에 있는 비율" |
| 영향 확인 | 먼저 10분 시험 실행에서 page 기록이 명령 시간을 얼마나 늘리는지 잰다. 5%를 넘으면 2.1 (a)와 실행을 나눈다 |

## 측정

명령마다 잰다.

- 위: 건드린 page ÷ VM 메모리(guest RAM 전체). 비교 막대는 VM 전체(1.0)다.
- 아래: 건드린 page 중 직전 k개 명령(k = 1, 3, 5)이 이미 건드린 page의 비율. 비교 막대는 건드린 page 전체(1.0)다.
- 쓴 page ÷ VM 메모리. 서버 사이 이동 때 다시 써야 할 양을 정한다.

출력: workload별 평균 막대(위, 아래 두 그림)와 명령별 분포.

## 실행

```bash
# 공유 실행 1에 page 기록을 켜서 함께 돈다(도구가 생긴 뒤).
E2_EXTRA='<page 기록 옵션>' RUN=1 bash motivation/21a-wait-share/run-alone.sh
```

- page 기록이 명령 시간을 늘리면 2.1 (a)의 명령 시간이 오염된다. 그러면 page 기록 실행을 따로 한 번 더 돈다(workload마다 약 50분, 표본 VM만).
- 결정은 짧은 시험 실행(10분)의 결과를 보고 한다.

예상 시간: 공유 실행 1에 얹으면 추가 시간이 없다. 따로 돌면 약 3.5시간(bud04와 나누면 약 2시간)이다.

## 구현 상태: 없음

있는 것

- 예전 host page_idle scanner `experiments/footprint/memscan.py`. 예전 repo의 git 기록(commit 9e57f32에서 추가, 409d14e에서 삭제)에 있다. 그 뒤 바뀐 부분은 `/Serverless/agent-sandbox-cxl/archive-20261202/latest-uncommitted.diff`에 있다. 4 KiB 단위로 여러 CPU에서 나눠 읽는다.
- 11-28 step-locality 실측 원자료: `/Serverless/agent-sandbox-cxl/step-locality/campaign-1128-062305-o8xc9khw`. 1초마다 읽은 접근 bit이고, 6종류 VM 96대다.

빠진 것

1. scanner를 지금 repo로 되살리기. 1초 주기 대신 harness의 명령 시작·끝에 맞춰 읽게 바꾼다.
2. 명령 경계의 dirty log 수집. Firecracker dirty page 추적을 켜고, 경계마다 가져오고 지운다.
3. 분석: 명령별 비율과 최근 k개 명령과의 겹침.
4. 11-28 campaign 실행기(`campaign.py`)와 분석 코드(`final.py` 등)는 정리 때 지운 checkout에만 있어 남아 있지 않다.

## 막는 문제

- 구현이 없다. 실행을 막는 다른 문제는 없다(DRAM only, 서버 사이 이동 없음).
- page 기록이 명령 시간에 주는 영향은 해 봐야 안다.

## 지금 있는 실측으로 먼저 볼 수 있는 것

11-28 원자료를 명령 구간으로 다시 자르면 대략적인 답을 미리 볼 수 있다. 다만 두 가지가 다르다. 빌드가 예전 것이고, 1초 창이라 명령 경계와 정확히 맞지 않는다. 11-28의 결론은 "step 하나의 page 중 46~95%를 이전 step이 이미 썼다"였다.
