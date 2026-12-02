# 2.4 (b) tiering을 하면 서버 사이 DRAM 차이가 커지는가

**목적.** 같은 session과 같은 배치 규칙으로 DRAM only와 tiering을 비교한다. 서버별 DRAM 수요 ÷ 서버 DRAM이 1을 넘는 빈도와 시간을 잰다. 슬라이드: `e-tierimb.html`.

## 조건

- 서버: bud05(A) + bud04(B). NUMA 0. 서버 사이 이동은 없다.
- session 목록과 배치 규칙: 2.4 (a)와 같다. 규칙은 2.4 (a)에서 가장 좋았던 것 하나다.
- 두 번 돈다.
  - DRAM only: 2.4 (a)의 그 규칙 실행을 그대로 쓴다.
  - tiering: 아래 설정으로 새로 돈다.
- tiering 설정
  - VM마다 DRAM node(node 0)와 CXL node(node 1)가 있다. pool VM이다.
  - 대기 중에 CXL로 내린다. 2초 뒤 차가운 page부터, 30초 뒤 나머지다(`--boundary idle-budget --boundary-t 2 --boundary-t2 30`).
  - 서버마다 DRAM 예산 하나가 있다. host가 실행 중인 VM에 64 MiB씩 준다(daemon 기본 grant 단위).
  - 서버마다 CXL을 따로 가진다. data lane 31개(62 GiB)를 두 서버에 나눈다. 12-02 두 서버 smoke는 30,720 MiB씩 나눴다. 서버끼리 CXL을 빌려주지 않는다.
- 두 서버 모두 각자의 한도까지 채운다. tiering에서는 서버마다 VM이 더 많이 들어가므로 도착 부하를 더 올린다.

## 설계 상세

| 항목 | 정한 것 |
|---|---|
| session과 규칙 | 2.4 (a)와 같은 목록, 2.4 (a)에서 가장 좋았던 규칙 |
| 부하 [제안] | tiering에서 서버마다 더 들어가는 만큼 도착 부하를 올린다. 2.4 (a)와 같은 비율(한도의 1.3~1.6배)이 되게 한다 |
| CXL 몫 | data lane 31개 중 서버마다 15개(30 GiB). 남는 lane 1개는 쓰지 않는다. 서버끼리 빌려주지 않는다 |
| tiering | pool VM(node 0 DRAM + node 1 CXL, HMAT 켬), `idle-budget` 2초/30초, 서버 예산 = node 0에서 host 몫과 여유를 뺀 값(`--dram-budget-mib auto`), grant 64 MiB |
| 원하는 DRAM | 서버마다 매초, 실행 중인 VM의 node 0 + 아직 내리지 않은 대기 VM의 node 0 + 그 초에 거절된 grant 요청. daemon 예산 기록에서 계산한다 |
| 하드웨어 | bud05 + bud04 NUMA 0, CXL, DSA, swap 끔 |
| kernel | 두 서버 같은 새 host kernel. 서버 사이 이동이 없으므로 EPT 재사용 patch는 쓰이지 않는다 |
| 시험 | 본 실행 전에 30분 시험(서버마다 VM 20대)으로 CXL 몫 분할과 두 서버 예산이 도는지 본다 |

## 측정

매초, 서버마다 DRAM 수요 ÷ 서버 DRAM을 잰다.

- DRAM only: VM 메모리 전부(`resource`의 VM별 `dram_mib` 합 + 그 서버에서 기다리는 session).
- tiering: VM들이 원하는 DRAM이다. 세 가지의 합이다.
  - 실행 중인 VM의 node 0 page
  - 아직 내리지 않은 대기 VM의 최근 page
  - 예산이 거절한 요청
  - VM별 `dram_mib`와 daemon 예산 기록(허가, 거절, 굶는 VM 허가)에서 계산한다.
- 한쪽만 넘는 구간: 한 서버 > 1, 다른 서버 < 1. 빈도, 구간 수, 구간 길이 분포(평균, 중앙값).
- 넘은 서버에서 실행 중인 VM이 CXL로 넘친 양과 명령 느려짐.

출력: 두 조건의 서버별 DRAM 수요 시계열과 한쪽만 넘는 시간 비율 표.

## 실행

```bash
bash motivation/24b-tiering-gap/run.sh          # 준비 상태와 계획 검사
RUN=1 bash motivation/24b-tiering-gap/run.sh    # 실측(승인 뒤)
```

예상 시간: 약 2.5시간(tiering 1회). DRAM only는 2.4 (a)의 실행을 쓴다.

## 구현 상태: 일부

있는 것

- 두 서버 pool 재생(정적 배치, `--policy static`).
- 대기 타이머(`--boundary-t`, `--boundary-t2`).
- 서버별 DRAM 예산(`--dram-budget-mib auto` 또는 VM당 값). daemon 기본 grant 단위는 64 MiB다.
- manifest의 서버별 CXL 몫(`initial_pool_mib`). 12-02 두 서버 smoke에서 30,720/30,720으로 돌았다.
- 매초 `resource`와 daemon 예산 기록.

빠진 것

1. 2.4 (a)의 빠진 것 1~3(배치 규칙, 도착 서버에서 기다리기, 서버 미정 manifest). tiering용 pool manifest도 같은 session 목록으로 만든다.
2. "원하는 DRAM"의 매초 계산. 지금 daemon 기록에는 VM별 SYNC 보고와 허가·거절 행이 있다. 이를 서버별 매초 합으로 묶는 분석이 필요하다(작음~중간). 거절된 요청의 양이 기록에 다 남는지 확인해야 한다.
3. 같은 session 목록으로 "각 서버를 한도까지 채우는" tiering 부하를 정하는 것. 이를 위해 `pair_trace.py`의 예측에 pool 몫을 서버별로 나눈 경우를 쓴다.

## 정할 것

"같은 배치"를 어떻게 읽을지 정해야 한다.

- tiering에서는 VM이 더 많이 들어간다. 그래서 2.4 (a)의 서버 배정을 그대로 고정하면 tiering 서버가 덜 찬다.
- 이 초안은 "같은 session 목록 + 같은 배치 규칙 + 각자 한도까지"로 읽었다. 그 대신 "2.4 (a)의 배정을 그대로 재생"할 수도 있다.

## 막는 문제

- 공유 예산의 굶는 VM 규칙은 예산을 넘겨 DRAM을 준다. 그래서 측정한 DRAM이 예산을 넘을 수 있다. 문턱과 상한은 아직 정하지 않았다. 이 실험에서는 넘겨 준 양을 "넘친 수요"로 따로 센다.
- 두 서버 CXL 몫을 나눈 상태의 긴 pool 실행은 아직 해 본 적이 없다. 12-02 smoke는 VM 2대였다. 먼저 30분 시험이 필요하다.
- 두 서버 예산이 이동한 VM을 따라가는 문제와 첫 hand-off 뒤 드문 메모리 오류는 이동이 있을 때만 생긴다. 이 실험에는 해당하지 않는다.
- CXL DCD extent가 두 서버에서 올라와 있어야 한다(12-02 현재 `/dev/dax*`가 보임). `dcdctl add/release`가 필요하면 먼저 묻는다.
