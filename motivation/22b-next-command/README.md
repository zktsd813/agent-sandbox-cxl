# 2.2 (b) 다음 명령 시간(시작 대기 포함), DRAM only 대비

**목적.** 대기 중 메모리를 비운 방식에 따라 다음 명령이 얼마나 늦어지는지 잰다. 시작이 늦어진 시간도 포함하고, 같은 명령의 DRAM only 시간으로 나눈다. 슬라이드: `e-next.html`.

## 조건

공유 실행 3(크기 사다리, 2.2 (a))과 같은 VM, 같은 명령이다. 실행 하나마다 모든 대기 VM을 한 방식으로 비운다.

| 조건 | 내용 | 공유 실행 3의 조건 |
|---|---|---|
| DRAM only | 기준. 비우지 않음 | `dram` |
| lazy restore | snapshot을 mapping해 두고, 명령이 도는 동안 page를 disk에서 fault로 읽음 | `lazy`(없음) |
| 전부 복원 후 시작 | 이미지를 다 읽은 뒤 명령 시작. 비용이 늦은 시작으로 보임 | `snapshot` |
| host가 VM 전체를 되돌림 | 명령 전에 host가 VM의 page를 전부 DRAM으로 복사 | `host`(없음) |
| CXL에서 바로 실행 | page를 CXL node에 둔 채 명령이 거기서 읽음. 가벼운 명령과 무거운 명령을 나눠 봄 | `cxl` |

- 가벼운 명령과 무거운 명령은 manifest 명령 행의 `heavy` 표시로 나눈다. git, grep, 편집은 가볍고, test와 build는 무겁다.
- lazy restore는 page cache를 비운 상태에서 잰다. cache에 남은 이미지를 읽으면 disk 복원이 아니다. 방법은 정해야 한다(direct I/O 또는 복원 전 cache 비우기).

## 설계 상세

| 항목 | 정한 것 |
|---|---|
| VM과 trace | 2.2 (a)와 같은 5대, 같은 15분 |
| 잡음 바닥 | DRAM 기준을 두 번 돌아 "DRAM ÷ DRAM" 비율을 함께 낸다 |
| lazy restore | 메모리 파일을 Firecracker 원래 방식(MAP_PRIVATE 파일 mapping)으로 붙여 page fault가 disk에서 읽게 한다. 복원 전 그 파일의 page cache를 비운다(`posix_fadvise DONTNEED`) |
| 전부 복원 후 시작 | 2.2 (a) 방식 1 |
| host 전체 되돌림 | 2.2 (a) 방식 3 |
| CXL에서 바로 실행 | `--boundary idle-budget --boundary-t 0 --boundary-t2 0 --noscan`: 대기 시작에 전부 CXL로 내리고 명령 중 승격을 끈다. `--noscan`이 승격을 끄는지 실행 전에 guest 통계(`pgpromote_success` = 0)로 확인한다 |
| 가벼운·무거운 명령 | manifest 명령 행의 `heavy` 표시. 무거운 것 = test, build, install |
| 지표 | 명령마다 (실행 시간 + 늦은 시작) ÷ 같은 명령의 DRAM 실행 시간을 실행 시간으로 가중 평균하고, 중앙값도 낸다 |

## 측정

명령마다 (실행 시간 + 시작 전 늦어진 시간) ÷ 같은 명령의 DRAM only 실행 시간이다. 같은 명령끼리 짝을 짓는 방식은 `analysis/wslow.py`(실행 시간 가중 느려짐, 시작 대기 포함)와 같다.

출력: 조건별 막대. CXL 조건은 가벼운 명령과 무거운 명령의 막대를 따로 그린다. 막대는 DRAM only(1.0)에서 시작한다.

## 실행

공유 실행 3을 쓴다(`motivation/22a-free-and-return/run-ladder.sh`). 분석은 아래로 한다.

```bash
python3 analysis/wslow.py <ladder-dram 실행> snapshot=<실행> cxl=<실행> ...
```

예상 시간: 2.2 (a)에 포함된다.

## 구현 상태: 일부

있는 것

- DRAM 기준: `--memory dram`.
- 전부 복원 후 시작: `--boundary snapshot-direct --snapshot-after-s 0`.
- CXL에서 바로 실행: pool VM(`--memory e2`)을 대기마다 전부 CXL로 내리는 `idle-budget`(`--boundary-t 0 --boundary-t2 0`).
  - 명령 중 guest 승격을 끄는 데 `--noscan`(guest `e2_noscan=1`)이 맞는지 실행 전에 확인한다.
- 짝지은 느려짐: `analysis/wslow.py`.

빠진 것

1. lazy restore. 지금 DRAM snapshot 복원은 이미지를 먼저 다 읽는다(`snapshot_read` 단계). Firecracker 원래의 파일 mapping 복원(MAP_PRIVATE, page fault로 읽기)이나 userfaultfd 복원을 켜는 선택지가 필요하다.
2. host가 VM 전체를 되돌리는 조건. 2.2 (a)의 방식 3과 같은 구현이다.
3. `wslow.py`에 가벼운 명령과 무거운 명령을 나눠 내는 선택지(작음).

## 막는 문제

2.2 (a)와 같다. disk 복원 뒤 드물게 guest가 답하지 않는 문제가 있고, 두 조건이 구현되지 않았다.
