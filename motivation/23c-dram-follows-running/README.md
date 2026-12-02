# 2.3 (c) VM마다 고정 DRAM vs 공유 예산

**목적.** DRAM 총량이 같을 때 두 방식을 비교한다. VM마다 DRAM을 고정해 주는 방식과, 한 서버 예산에서 실행 중인 VM에 DRAM을 주는 방식이다. 실행 중인 VM의 메모리가 CXL에 얼마나 있는지, 대기 중인 VM이 DRAM을 얼마나 잡고 있는지 잰다. 슬라이드: `e-budget.html`.

## 조건

- 서버: bud05 NUMA 0. CXL pool(DCD 64 GiB, 2 GiB lane 32개 중 metadata 1개). DSA를 쓴다.
- VM: `v8h` manifest의 56대(coding 23, RL 24, terminal 9 slot). 끝난 session은 다음 session으로 바뀐다. 600초 재생이다.
- 두 조건은 DRAM 총량이 같다. VM당 576 MiB × 56대 = 31.5 GiB다.
  - 고정(`trad-576`): VM마다 node 0(DRAM)을 부팅 때 576 MiB로 정한다. guest 안 Linux tiering이 자기 DRAM과 CXL 사이에서 page를 옮긴다. guest HMAT를 켠다.
  - 공유(`idle-576`): 서버 예산 31.5 GiB에서 balloon으로 DRAM을 받는다. 대기 중인 VM은 2초 뒤 차가운 page부터, 30초 뒤 나머지를 CXL로 내리고 DRAM을 돌려준다. 실행 중인 VM은 64 MiB씩 받는다.
- 기준: 같은 manifest의 DRAM only 실행(`run-budget.sh dram`, v8h 56대). 느려짐을 계산할 때 쓴다.
- 반복: 조건마다 1회. 시간이 되면 2회.

## 설계 상세

| 항목 | 정한 것 |
|---|---|
| VM 선정 | `v8h` 56대: coding 23(vCPU 8, guest RAM 16 GiB), RL 24(2 GiB), terminal 9. 끝난 session은 같은 종류의 다음 session으로 바뀐다 |
| DRAM 총량 | node 0 몫 576 MiB × 56 = 31.5 GiB. 계획 검사에서 나온 나머지 차이 약 4.4 GiB를 먼저 설명한다(아래 막는 문제) |
| 고정 조건 | `realmix-cxl576.json`, `--boundary kernel`, guest HMAT 켬. guest 안 Linux tiering(NUMA balancing 모드 2)이 node 0과 node 1 사이를 옮긴다 |
| 공유 조건 | `realmix-wss100.json`, `--boundary idle-budget`(2초, 30초), VM당 예산 576 MiB × 56을 서버 예산 하나로 묶음, grant 64 MiB |
| 하드웨어 | bud05 NUMA 0, CXL lane 31개, DSA |
| 반복 | ABBA 순서(고정, 공유, 공유, 고정)로 2회씩, DRAM 기준 2회. 시간이 없으면 1회씩 |
| "실행 중" 정의 | 그 초에 `executing`인 VM. 명령 사이 2초 안의 VM은 대기로 센다 |

## 측정

매초 잰다.

- 실행 중인 VM의 메모리 중 CXL에 있는 비율 = 명령 중인 VM의 `cxl_mib` 합 ÷ (`dram_mib` + `cxl_mib`) 합. `resource` 기록의 VM별 행이다.
- 대기 중인 VM이 잡은 DRAM = 명령 중이 아닌 VM의 `dram_mib` 합.
- 명령 느려짐: `analysis/wslow.py`(DRAM only 기준, 시작 대기 포함).
- 예산을 넘겨 준 DRAM: daemon의 `budget_starved_grants` 수와 넘은 양.

출력: 두 막대 그림(실행 중 VM의 CXL 비율, 대기 VM의 DRAM). 느려짐은 표로 낸다.

## 실행

```bash
bash motivation/23c-dram-follows-running/run.sh          # 계획 검사만
RUN=1 bash motivation/23c-dram-follows-running/run.sh    # 실측(승인 뒤)
```

예상 시간: 약 35분. 조건 2개 × (준비 약 5분 + 600초)다. DRAM 기준을 새로 돌리면 약 15분이 더 든다.

## 구현 상태: 있음(분석만 빠짐)

있는 것

- 두 조건: `scripts/run-tiers.sh trad-576 idle-576`. manifest는 `$E2_INPUTS/manifests/v8h/realmix-cxl576.json`, `realmix-wss100.json`이다.
- 매초 VM별 `dram_mib`, `cxl_mib`, `executing`: `resource` 기록. pool VM에서 `cxl_mib`가 채워지는지 실행 전에 한 기록으로 확인한다.
- 느려짐: `analysis/wslow.py`.

빠진 것

1. 실행 중·대기 중으로 나눈 두 비율의 분석(작음).

## 막는 문제

- 계획 검사(12-02)에서 서버 DRAM 계획이 두 조건에서 다르게 나온다.
  - 고정: 36,938 MiB
  - 공유: 9,138 MiB + 예산 32,256 MiB
  - node 0 몫은 둘 다 32,256 MiB(576 MiB × 56)다. 나머지 차이(약 4.4 GiB)가 무엇인지(guest 부팅 메모리, 여유분 등) 실행 전에 확인한다. 그래야 "DRAM 총량이 같다"고 말할 수 있다.
- 공유 예산은 CXL node가 꽉 찬 VM에 예산을 넘겨 DRAM을 준다(굶는 VM 규칙, 12-02 추가). 그래서 공유 조건의 DRAM이 31.5 GiB를 조금 넘을 수 있다. 넘은 양을 같이 보고한다. 문턱과 상한은 아직 정하지 않았다.
- 슬라이드는 "계획한 혼합"이다. 사람 있는 session이 들어간 혼합으로 바꿀지는 정해야 한다. `v8h`에는 사람 있는 session이 없다. 혼합으로 바꾸면 manifest를 새로 만들어야 하고, 시간이 더 든다.
