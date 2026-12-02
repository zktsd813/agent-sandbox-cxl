# guest DRAM node와 CXL node의 비율별 CXL tax (2026-11-24)

질문(11-24, 상위 세션 경유): 변동이 큰 sandbox VM은 guest에게 NUMA node 두 개를 보인다. node 0은 vCPU 전부와 DRAM, node 1은 CPU 없는 CXL이다. node 1을 크게 잡을수록 hand-off 때 EPT(guest 물리 주소 → host 물리 주소 page table)를 그대로 넘겨받는 몫이 커지고, step마다 옮길 양이 줄고, 한 host에 올릴 sandbox 수가 는다. 그러면 node 1을 어디까지 키워도 tax가 견딜 만한가. guest 안 `kernel.numa_balancing=2`(memory tiering 모드)를 켠 상태가 기본 조건이다.

## 요약

10개 workload를 VM으로 돌렸다. 조건은 node 1 비중 0~98%, 조건마다 3회이고, 모두 169회, 명령 13,340개다(실측).

- **무거운 명령의 tax는 node 1 비중보다 node 0의 절대 크기로 정해진다.**
  - 그 명령이 전부 DRAM일 때 node 0에 쓴 메모리(anon + page cache)를 node 0이 담으면 CPU 가중 slowdown이 +0.2~0.8%다. 명령별 p90은 +2% 이하다.
  - 그 사용량이 node 0의 1~1.5배면 +6%, 2~3배면 +18%, 5배를 넘으면 +50%다(계산, 아래 표 2).
- **무거운 명령 tax 5% 이하를 지킬 수 있는 node 1 비중**(실측 격자에서)
  - Java·C++·Go build와 bat(Rust)는 50%다. node 0으로 1~3.75 GiB가 필요하다.
  - npm, tokio(Rust), lombok(ant), 코드 인터프리터는 75%다. node 0은 0.25~2 GiB다.
  - Python RL(zarr)은 94%다. node 0은 128 MiB다.
  - 바로 다음 격자점(node 0 절반 안팎)에서는 +9~15%로 뛴다. lombok·tokio는 +28~33%다. 그래서 X를 10%로 풀어도 코드 인터프리터(128 MiB, 88%)만 달라진다.
- **가벼운 명령은 거의 그대로다.** 명령별 slowdown 중앙값은 node 1 50%에서 0.94~1.13, 90%에서 0.98~1.16이다.
- **tiering(numa_balancing=2)은 중간 크기의 node 0에서만 크게 돕는다.**
  - node 0이 무거운 명령 사용량의 0.2~0.3배일 때 tax를 8~24%p 줄였다. 예: lucene +48% → +24%.
  - node 0이 128 MiB처럼 아주 작거나 충분하면 차이가 없거나 약간 나쁘다.
- **tax는 CXL의 접근 시간에서 온다.** node 1을 host DRAM에 두면, 같은 NUMA 배치와 같은 hint fault·이동에서도 tax가 −0.8~+0.4%다(druid, zarr, lucene).
- **후속(11-25):** 새 할당이 node 0에 가는 조건과 다음 step 메모리 예측은 [next-step-memory.md](next-step-memory.md)에 있다.

## 전체 결과 (11-24, 10 workload, 모두 실측)

표와 그림:
- [curve.csv](curve.csv): workload × 조건 평균과 범위.
- [runs.csv](runs.csv): 실행별 값.
- [commands.csv](commands.csv): 명령별 값.
- [tax-vs-share.png](tax-vs-share.png): workload별 node 1 비중과 tax. 점선은 numa_balancing=0이다.
- [tax-vs-node0.png](tax-vs-node0.png): node 0 크기와 무거운 명령 tax.
- [tax-vs-fit.png](tax-vs-fit.png): 명령별로 "DRAM에서의 node 0 사용 ÷ node 0 크기"와 slowdown.

**표 1. 무거운 명령 tax (CPU 가중, 3회 평균, `numa_balancing=2`)**
- 무거운 명령은 전부 DRAM일 때 CPU 1초 이상인 명령이다.
- 괄호 안은 node 0 크기다.
- DRAM 기준 시간이 회차마다 20% 넘게 흔들리는 명령은 뺐다. bat `cargo test`(2.1~2.9초), tokio `cargo test`(35~45초, test 타이머가 시간을 정함), zarr `pip install hypothesis`(1.1~2.3초)다. 빼지 않은 값은 CSV의 `heavy_tax`에 있다.

| workload (VM 크기) | DRAM에서 무거운 명령의 node 0 사용 최대: anon / anon+file (MiB) | node 1 50% | 75% | 90% | 최소 node 0 |
|---|---|---|---|---|---|
| 코드 인터프리터 (1 GiB) | 38 / 136 | −1.6% (512M) | +0.6% (256M) | – | +8.8% (128M, 88%) |
| zarr RL Python (2 GiB) | 118 / 407 | +0.0% (1G) | +0.5% (512M) | +6.3% [+1.2, +9.0] (204M) | +4.0% (128M, 94%) |
| lombok `ant` (2 GiB) | 308 / 415 | +0.3% (1G) | +0.4% (512M) | **+28%** (204M) | +38% (128M) |
| bat `cargo` (2 GiB) | 521 / 1,051 | +4.5% (1G) | **+13%** (512M) | +31% (204M) | +39% (128M) |
| tokio `cargo` (8 GiB) | 1,334 / 7,407 | +0.6% (4G) | +1.9% (2G) | **+33%** (819M) | +94% (128M) |
| preact `npm` (8 GiB) | 1,994 / 2,553 | +0.1% (4G) | +3.6% (2G) | **+11.5%** (819M) | +48% (128M) |
| fmt C++ `make` (3 GiB) | 1,911 / 2,063 | +3.0% (1.5G) | **+11%** (768M) | +37% (307M) | +43% (128M) |
| hugo `go test` (4.5 GiB) | 983 / 2,766 | +3.8% (2.25G) | **+15%** (1.1G) | +27% (461M) | +68% (128M) |
| druid `mvn` (5.5 GiB) | 2,074 / 2,606 | +0.1% (2.75G) | **+11.5%** (1.4G) | +32% (563M) | +56% (128M) |
| lucene `gradle` (7.5 GiB) | 1,548 / 2,867 | +0.6% (3.75G) | **+12%** [+6, +19] (1.9G) | +24% (768M) | +75% (128M) |

- 굵은 값은 처음으로 5%를 넘은 점이다.
- 무거운 명령의 명령별 slowdown p99는 node 1 50%에서 0.98~1.09다. 예외는 bat의 1.42(재build)다.
- 전부 DRAM인 기준끼리의 흔들림은 무거운 명령 ±1% 안이다. 코드 인터프리터는 무거운 명령이 하나뿐이라 −2.7%까지 흔들린다.

**표 2. 명령별 규칙: DRAM에서의 node 0 사용 ÷ node 0 크기와 slowdown (계산, 실측 명령 262개)**
- 실측 위에서 계산한 것이다.
- 무거운 명령마다 slowdown은 3회 중앙값이다.
- "node 0 사용"은 전부 DRAM일 때 그 명령 동안 guest의 anon + page cache 최대치(0.5초 표본)다.

| 사용 ÷ node 0 | 명령 수 | CPU 가중 slowdown | 명령별 중앙값 / p90 |
|---|---|---|---|
| 0.5 미만 | 66 | +0.8% | +0% / +1% |
| 0.5~1 | 36 | +0.2% | +0% / +2% |
| 1~1.5 | 46 | +6.4% | +2% / +8% |
| 1.5~2 | 32 | +14% | +3% / +15% |
| 2~3 | 21 | +18% | +16% / +32% |
| 3~5 | 17 | +27% | +29% / +70% |
| 5 이상 | 44 | +50% | +53% / +110% |

- anon만으로 나누면 경계가 흐려진다. 0.5 미만에서도 +2.4%, 0.5~1에서 +7.8%다.
- 다시 읽는 page cache(build 산출물, jar, Go build cache)도 node 0에 있어야 하기 때문이다.
- 반대로 page cache가 대부분이고 다시 읽지 않는 경우(tokio의 7.4 GiB)는 그만큼 필요 없다. tokio는 사용량의 0.28배인 2 GiB로도 +1.9%였다.

**판단 (실측의 해석).**
- node 1을 어디까지 키울 수 있는지는 VM 크기가 아니라 무거운 명령이 한 번에 쓰는 메모리로 정해진다.
- 이번 10개에서 무거운 명령 tax 5% 이하를 지키는 node 0은 이렇다.
  - Python RL: 128 MiB.
  - 코드 인터프리터: 256 MiB.
  - lombok: 512 MiB.
  - bat: 1 GiB.
  - fmt: 1.5 GiB.
  - preact·tokio: 2 GiB.
  - hugo: 2.25 GiB.
  - druid: 2.75 GiB.
  - lucene: 3.75 GiB.
- node 1 비중으로는 50~94%다. 비중은 VM을 얼마나 크게 잡았는지에 따라 달라지므로 절대 크기가 기준이다.
- 다음 격자점 사이 어딘가가 실제 경계다. 표 2로는 대략 "DRAM에서 쓰던 anon + page cache의 0.75~1배"다.

**가벼운 명령 (실측).**
- 명령별 slowdown 중앙값(기준 0.05초 이상인 명령)은 node 1 비중별로 이렇다.
  - 50%: 0.94~1.13.
  - 75%: 0.99~1.22.
  - 90%: 0.98~1.16.
  - 최소: 1.01~1.23.
- 기준 wall로 가중한 합은 50%에서 −0.7~+10%다. 큰 쪽은 fmt(+10%)·hugo(+8%)·druid(+6%)다. CPU 1초 미만의 작은 compile·test가 그 몫이다.
- bat은 기준 자체가 +17%다. 명령 19가 0.1초와 0.55초로 갈린다.

**promotion·demotion 양 (실행당 평균, 실측).**
- node 1 50%
  - promotion은 0~180 MiB, demotion은 0~3.0 GiB다.
  - demotion이 가장 큰 것은 tokio다. 앞 build 산출물의 page cache다.
  - 처음부터 node 1에 바로 간 할당(numa_miss)은 0~10.6 GiB다.
- node 1 75%: promotion 0~1.9 GiB, demotion 0~7.5 GiB다. 둘 다 fmt가 가장 크다.
- node 1 90%: promotion 15 MiB~1.6 GiB, demotion 0.1~3.5 GiB다. NUMA hint fault는 실행당 최대 260만 번이다.
- host node 2(CXL) 사용량은 guest node 1 크기와 같다(guest RAM을 미리 잡음). 가장 큰 조건은 tokio·preact 98%의 7.9 GiB로 16 GB 안이다.

**비교 조건 (실측, 조건마다 2회).**

| workload, node 0 | numa_balancing=2 (기본) | numa_balancing=0 (tiering 끔) | node 1을 host DRAM에 |
|---|---|---|---|
| bat 1 GiB | +4.5% | +4.2% | |
| bat 204 MiB | +31% | +39% | |
| druid 563 MiB | +32% | +40% | |
| druid 128 MiB | +56% | +55% | +0.4% |
| lucene 768 MiB | +24% | +48% | |
| lucene 128 MiB | +75% | +66% | −0.8% (1회, 아래) |
| zarr 204 MiB | +6.3% | +2.0% | |
| zarr 128 MiB | +4.0% | +9.0% | +0.4% |

- tiering은 node 0이 무거운 명령 사용량의 0.2~0.3배일 때 8~24%p를 되찾는다. 예: lucene 768 MiB, druid 563 MiB, bat 204 MiB.
- 128 MiB에서는 promotion할 자리가 없어 도움이 없다. hint fault만 160만~210만 번 생긴다.
- node 1을 DRAM에 두면 hint fault가 140만 번 생겨도 tax가 거의 0이다. NUMA 배치, hint fault, page 이동 자체의 비용은 작다. tax는 CXL 지연(661 ns)과 대역폭(10 GB/s)에서 온다.

**무엇이 tax를 정하나 (명령별 표, 실측).**
- **node 0이 무거운 명령의 새 메모리를 담으면 tax는 0이다.**
  - druid의 무거운 명령은 실행 중 anon이 1.2~2.1 GiB까지 오른다.
  - node 0이 2.75 GiB면 다 들어가고 slowdown이 0.98~1.01이다.
  - node 0이 563 MiB면 heap 대부분(최대 2.3 GiB)이 node 1에 남고 명령마다 +21~40%다.
- **promotion은 node 0이 작으면 소용이 적다.** druid 90%에서 NUMA balancing은 명령 하나에 최대 0.9 GiB를 promotion하고 hint fault를 50만 번 냈다. 그래도 node 0이 563 MiB라 heap이 들어갈 자리가 없다.
- **앞 명령이 남긴 page cache가 node 0을 막는다.**
  - bat 재build: node 0이 1 GiB일 때 `cargo build` 자체는 +3%다. 다음 `cargo build`(재build)는 +33~42%다.
    - 앞 build 산출물(target/)이 page cache로 남았다가 node 1로 demotion됐고, 재build가 그것을 `read()`로 읽는다.
    - 이런 page는 NUMA balancing이 보지 않는다(hint fault 0, promotion 0).
  - tokio `cargo test`: node 0이 4 GiB일 때 할당 11 GiB가 node 1로 바로 갔다. node 0이 앞 build 산출물의 page cache로 차 있었기 때문이다.
    - wall time은 test 타이머가 정해서 그대로였다.
    - CPU 시간은 1.18~1.22배로 늘었다.
  - 이 경우는 아래 turn 끝 demotion이 고친다.
- **Python RL과 코드 인터프리터는 작다.** pytest 한 번과 Python cell 하나가 새로 잡는 anon이 수십~백 MiB라서, node 0이 128~256 MiB여도 +4~9%다. 넘친 것은 대부분 식은 page cache다.

## turn 끝 demotion: 그 turn에 접근되지 않은 node 0 page를 CXL로 (11-24, bat·druid, 모두 실측)

질문(사용자, 상위 세션 경유): turn이 끝나고 access bit 0인 page를 CXL로 내리면, 명령이 새로 잡는 메모리가 node 0에 자리를 얻어 CXL로 바로 가지 않게 되는가.

**구현.** guest kernel(6.12.119)에 `/sys/kernel/mm/page_idle/turn`을 더했다(`mm/page_idle.c`, 약 100줄, upstream 아님).
- 매 명령이 끝나면 LLM 대기 안에서 `trx turn`이 이 파일에 쓴다.
- kernel은 node 0의 LRU page를 모두 훑는다. 지난 turn 끝 이후 idle 표시가 지워진 page(PTE 접근, `read()`로 읽은 page cache, 새 할당)를 "접근됨"으로 센다. K turn 연속 접근되지 않은 page는 node 1로 옮긴다. 옮기는 경로는 kswapd demotion과 같다(`migrate_pages`, MR_DEMOTION, 비동기). 남은 page는 다시 idle로 표시한다.
- 이것은 DAMON 같은 표본 추정이나 LRU 근사가 아니다. 접근 bit와 idle 비트로 turn 단위 "이번 turn에 접근함"을 page마다 정확히 판정한다.
- node 1은 접근 page 수를 세기만 한다. 옮긴 시간만큼 다음 대기를 줄인다.
- 변형은 셋이다.
  - K=1: 이번 turn에 접근되지 않은 page.
  - K=2: 2 turn 연속 접근되지 않은 page.
  - "무거운 명령 뒤에만": 무거운 명령이 끝날 때만 하므로, 직전 무거운 명령 이후로 접근되지 않은 page가 대상이다. 무거운 명령은 DRAM 기준에서 CPU 1초 이상인 명령이다. 명령 문자열로 미리 안다는 11-09 결과에 기대는 근사다.
- 끈 조건도 같은 kernel로 다시 쟀다. node 0 크기는 DRAM 기준에서 무거운 명령 중 node 0 사용(file+anon) 최대치의 1배와 0.5배다(bat 1024·512 MiB, druid 2600·1300 MiB). 파일럿의 10% 점(204·563 MiB)도 넣었다. 조건마다 3회다.

표와 그림: [turnend/curve.csv](turnend/curve.csv), [turnend/commands.csv](turnend/commands.csv)(명령별 numa_miss, 시작 때 node 0 빈 공간·page cache, turn 끝 이동량·시간, node별 접근 page와 직전 turn 겹침), [turnend/turnend-tax.png](turnend/turnend-tax.png).

**무거운 명령 tax(CPU 가중, 3회 평균) — 바뀐 폭이 작다.**

| workload | node 0 | 끔 | K=1 | K=2 | 무거운 명령 뒤에만 |
|---|---|---|---|---|---|
| bat | 1024 MiB (1.0배) | +3.6% | +2.9% | +3.0% | +2.1% |
| | 512 MiB (0.5배) | +12.2% | +11.0% | +11.5% | +10.8% |
| | 204 MiB | +34.8% | +30.0% | +30.4% | – |
| druid | 2600 MiB (1.0배) | +0.4% | +2.0% | +0.9% | +0.3% |
| | 1300 MiB (0.5배) | +13.0% | +11.8% | +10.9% | +12.0% |
| | 563 MiB | +29.8% | +35.3% | +34.1% | – |

**명령별로 보면 고쳐지는 경우와 아닌 경우가 갈린다(slowdown은 3회 중앙값).**

| 명령 | node 0 | 끔 | K=1 | 무거운 명령 뒤에만 | 끔일 때 시작 시 node 0 빈 공간 / page cache | CXL로 바로 간 할당(numa_miss): 끔 → K=1 |
|---|---|---|---|---|---|---|
| bat 재build(26) | 1024 | 1.35 | 1.13 | **1.03** | 294 / 596 MiB | 206 → 0 MiB |
| bat 재build(26) | 512 | 1.63 | **1.17** | 1.32 | 218 / 214 MiB | 267 → 35 MiB |
| bat 첫 build(11) | 1024 | 1.04 | 1.04 | 1.04 | 917 / 12 MiB | 394 → 390 MiB |
| druid 첫 compile(25) | 1300 | 1.08 | **1.02** | 1.07 | 900 / 271 MiB | 630 → 288 MiB |
| druid test(30) | 1300 | 1.17 | 1.18 | 1.15 | 1143 / 7 MiB | 654 → 742 MiB |
| druid test(29) | 2600 | 1.00 | 1.05 | 1.03 | 1781 / 471 MiB | 0 → 0 MiB |

- **고쳐지는 경우: 앞 turn이 남긴 page cache가 node 0을 채우고 있을 때.**
  - bat 재build는 시작 때 node 0에 page cache가 596 MiB 있어서 할당 206 MiB가 CXL로 바로 갔다.
  - turn 끝 demotion을 켜면 중간의 가벼운 turn 동안 이것이 내려간다. 시작 때 빈 공간은 889 MiB, numa_miss는 0이 됐다.
  - 그래도 K=1은 +13%가 남는다. 재build가 다시 읽는 앞 build 산출물(target/)도 그 사이 가벼운 turn 동안 접근되지 않아 같이 내려갔기 때문이다. 재build가 node 1에서 접근한 page가 288 MiB였고, 직전 turn과 겹친 것은 0.6 MiB였다.
  - "무거운 명령 뒤에만"은 산출물을 남겨 +3%까지 줄였다. node 0이 0.5배일 때는 K=1이 더 낫다(+17% 대 +32%). 자리가 모자라 남긴 산출물이 새 할당을 밀어냈다.
- **안 고쳐지는 경우: 명령 자신이 node 0보다 큰 메모리를 잡을 때.** CPU 가중 tax는 이 경우가 정한다.
  - bat 첫 build는 시작 때 node 0이 비어 있었는데도 390 MiB가 CXL로 갔다.
  - druid test의 heap(1.3~2.3 GiB)도 node 0 1.3 GiB보다 커서, turn 끝에 비워 둬도 numa_miss가 그대로다.
- **node 0이 충분하면 turn 단위 demotion은 약간 해롭다.** druid 2600 MiB에서 K=1은 +0.4%를 +2.0%로 올렸다.
  - 다음 mvn이 다시 읽는 Maven jar의 page cache를 매 turn 내렸기 때문이다. 그 명령 동안 node 1 사용량(대부분 page cache)이 18 MiB에서 480 MiB로 늘었다.
  - 가벼운 turn을 건너뛰는 변형(K=2 +0.9%, 무거운 명령 뒤에만 +0.3%)은 거의 해가 없었다.
  - node 0이 아주 작으면(563 MiB) +30%가 +34~35%로 오히려 나빠졌다.
- **비용은 대기 안에 들어간다.** turn당 node 0 훑기와 이동에 중앙값 11~41 ms, 최대 372 ms(370 MiB 이동)가 걸렸다. 2초 대기를 넘긴 turn은 없다(실행당 이동량 75~678 MiB).

**판단 (실측의 해석).**
- turn 끝 demotion은 "앞 turn의 남은 page가 node 0을 막는" 부분만 없앤다. 효과는 bat 재build처럼 그 경우가 있는 명령에서만 크다(+35% → +3~13%).
- tax의 대부분은 "명령 하나의 최대 사용량이 node 0보다 큰" 경우다. 이것은 turn 경계에서 고칠 수 없다. 그러니 node 0 크기의 기준은 여전히 무거운 명령의 최대 사용량이다.
- 방식으로는 무거운 명령이 끝날 때만 하는 쪽이 낫다. 다음 무거운 명령이 다시 읽을 산출물을 지키고, node 0이 넉넉할 때 해가 없다.

## 진행 중 생긴 일
- 다른 세션이 hand-off 시험 때 KVM 모듈을 패치본으로 바꿨다가 되돌린다.
  - 그래서 실행마다 잠금을 잡은 뒤, KVM srcversion이 설치본과 같고 다른 VMM이 없을 때만 시작했다.
  - 241회(본 측정 169회, turn 끝 72회) 모두 `kvm.stock`이 true다.
  - 실행 중 다른 VMM을 1초마다 기록한 205회에서는 다른 VMM이 한 번도 없었다. 처음 36회(파일럿)는 이 기록이 없다. KVM 확인은 했다.
- 처음 13회는 host page cache를 미리 채우지 않아 첫 가벼운 명령이 흔들렸다. 그 13회는 `.local/runs/pilot-noprecache`에 두고 표에서 뺐다. 위 표는 모두 다시 잰 것이다.
- lucene에서 node 1을 DRAM에 둔 조건의 2회째 실행은 결과가 갈렸다.
  - 명령 42(test)가 기준과 달리 실패했다(종료 코드 1).
  - 이어진 test 명령이 build를 다시 해 4.4배가 걸렸다.
  - 갈린 명령 뒤의 연쇄라서 위 비교에는 1회째(−0.8%)만 썼다.
- 파일럿 README에서 bat `cargo test`가 +27%라고 쓴 것은 기준 흔들림 때문이었다. 이 명령의 DRAM 시간은 2.1~2.9초다. 표 1의 tax는 이런 명령을 뺀 값이다. 확장 측정에서 바로잡았다.

## 하지 못한 것
- desktop VM(OSWorld)은 guest kernel이 6.5라서 CPU 없는 node를 낮은 tier로 두지 못한다. 그래서 이번 비교에서 뺐다.
- Terminal-Bench는 이 서버에 재생할 trace가 없다.

## 방법

| 항목 | 값 |
|---|---|
| host | bud05, CPU와 DRAM은 NUMA 0만 쓴다. vCPU 8개를 host 코어 20-27에 하나씩 고정하고, QEMU의 나머지 thread는 28-29에 둔다(SMT 형제 84-93은 비워 둔다). 측정 process도 NUMA 0에 묶었다. host node 1(다른 사용자)은 쓰지 않는다 |
| CXL | host node 2 = 공유 DCD, 11-12에 받은 16 GB(tag …0206) 그대로. 지연 661 ns, 읽기 10.3 GB/s(11-12 실측). DCD 추가·해제는 하지 않았다 |
| VMM | QEMU 8.2 q35/KVM. guest RAM은 memfd(shmem)라 host가 4 KiB page로 잡는다(Firecracker 기본과 같음. QEMU의 익명 RAM은 host THP를 쓴다). 실행 전에 bind한 host node에 모두 미리 잡는다(prealloc) |
| guest 구성 | node 0 = vCPU 8개 + host node 0에 묶은 메모리, node 1 = CPU 없음 + host node 2(CXL)에 묶은 메모리. SLIT 거리 14. HMAT(ACPI의 메모리 성능 표)에 실측 지연·대역폭(node 0: 119 ns, 116 GB/s, node 1: 661 ns, 10 GB/s)을 넣었다. 기준 조건은 node 하나, 전부 DRAM, 같은 총 크기다. 비교 조건 "node 1을 host DRAM에"는 node 1만 host node 0에 묶는다 |
| guest kernel | Linux 6.12.119(직접 빌드, x86_64 defconfig + kvm_guest + NUMA_BALANCING, ACPI_HMAT, MIGRATION). 6.6에서는 CPU 없는 부팅 node가 DRAM tier에 들어가 tiering이 일어나지 않는다. 6.12에서는 HMAT를 보고 node 1을 낮은 tier에 넣는다. 부팅마다 `/sys/devices/virtual/memory_tiering/`을 기록해 확인했다(node 0 = memory_tier4, node 1 = memory_tier289). MGLRU는 끄고 기본 LRU를 쓴다(upstream defconfig 기본). turn 끝 demotion 실험만 패치한 kernel을 쓴다 |
| tiering 설정 | `kernel.numa_balancing=2`, `/sys/kernel/mm/numa/demotion_enabled=1`, 나머지는 기본값(승격 속도 한도 65536 MB/s, hot 기준 1초). 비교 조건 `numa_balancing=0`은 demotion도 끈다(먼저 node 0, 넘치면 node 1인 단순 zNUMA) |
| 재생 | 기록된 명령을 순서대로 실행(open-loop). LLM 대기는 기록값을 2초로 자른다(코드 인터프리터는 0.5초). 명령 timeout은 900초다. 원래 60초 timeout에 걸렸던 build도 끝까지 돌게 해서 tax를 잰다 |
| 디스크 | sandbox 기존 형식: 읽기 전용 base image + 빈 writable overlay + job disk(모두 virtio-blk, journal 없음). 매 실행 전에 base image의 데이터 부분을 host page cache(node 0)에 미리 읽는다 |
| 의존성 캐시 | Maven·Gradle·cargo·Go·npm 의존성을 network에서 받는 trace는 같은 trace를 한 번 돌려 받은 캐시만 image에 넣었다(`tier.py warm`). build 산출물과 build cache는 넣지 않았다. 그래서 첫 build도 network를 거의 타지 않는다 |
| 반복 | 조건마다 3회(비교 조건은 2회). 각 반복 라운드 안에서 조건 순서를 섞는다(seed 1124). 실행마다 `.codex-runs/lab.lock`과 `quiet.lock`을 독점하고, KVM 모듈이 설치본과 같고 다른 VMM이 없을 때만 시작한다 |

**workload**

| 이름 | 출처 | 명령 수 | 무거운 명령 (DRAM 기준 CPU 합) | VM 크기 |
|---|---|---|---|---|
| lombok | 264개 SWE trace(mini-SWE-agent 2.4.6, Gemini), `projectlombok__lombok-3602` | 43 | `ant test` 3개 (26 CPU초) | 2 GiB |
| bat | 같은 데이터셋, `sharkdp__bat-562` | 41 | `cargo build`·`cargo test` 3개 (51초) | 2 GiB |
| druid | 같은 데이터셋, `apache__druid-15402` | 38 | `mvn` compile·test 5개 (350초) | 5.5 GiB |
| lucene | 같은 데이터셋, `apache__lucene-12022` | 82 | `gradlew` compile·test 8개 (210초) | 7.5 GiB |
| fmt | 같은 데이터셋, `fmtlib__fmt-3901` | 46 | `make -j4`, `make format-test && ctest` 5개 (301초) | 3 GiB |
| hugo | 같은 데이터셋, `gohugoio__hugo-12579` | 43 | `go test` 7개 (167초) | 4.5 GiB |
| tokio | 같은 데이터셋, `tokio-rs__tokio-6603` | 32 | `cargo run`·`cargo test` 4개 (229초) | 8 GiB (목록 값 13.5 GiB에서 줄임) |
| preact | 같은 데이터셋, `preactjs__preact-4182` | 48 | `npm test`, `npm run build && test:unit`, karma 8개 (229초) | 8 GiB |
| zarr | RL rollout 기록(iter2 GRPO, Qwen3.5-35B), `zarr-python-2755_13564` | 153 | `pytest`, `pip install` 25개 (81초) | 2 GiB |
| 코드 인터프리터 | ReTool trace 40개를 이어 붙임(Python cell 264개) | 304 | 1개 (전체 CPU 7초) | 1 GiB |

**지표**
- 명령마다 guest 안에서 잰다(`trx`, 정적 C 도구).
  - wall time은 CLOCK_MONOTONIC이다.
  - CPU 시간은 guest 전체 `/proc/stat` busy 증가분이다(vCPU 8개 합, 10 ms 단위).
- 무거운 명령 = 기준(전부 DRAM)에서 CPU 1초 이상이다. 나머지는 가벼운 명령이다.
- 비교 대상 = 기준과 종료 코드가 같고 timeout이 아닌 명령이다.
- 무거운 명령 tax = Σ 기준CPU × (wall / 기준wall) / Σ 기준CPU − 1이다(CPU 가중 slowdown).
  - 가벼운 명령은 CPU가 10 ms 단위 밑이라 기준 wall로 가중한다.
  - 기준 wall·CPU는 기준 반복의 중앙값이다.
  - 표 1과 그림은 `heavy_tax_stable`이다. 기준 반복끼리 wall이 20% 넘게 다른 명령(최대 ÷ 최소 > 1.2)을 뺀 값이다. turn 끝 demotion 절의 표는 빼지 않은 `heavy_tax`다.
- tier 이동: guest `/proc/vmstat`의 `pgpromote_success`, `pgdemote_kswapd`+`pgdemote_direct`, `numa_hint_faults`, `numa_pages_migrated`, `numa_miss`를 명령마다 차분으로 잰다. 0.5초마다 node별 meminfo(MemFree, FilePages, AnonPages)를 남긴다.
- host node 2 사용량은 실행 전후와 실행 중 1초마다 기록했다(guest RAM을 미리 잡으므로 node 1 크기와 같다).

## 재현

```bash
cd ~/agent-sandbox-cxl-latest/experiments/tier-ratio
python tier.py build NAME                     # Docker image -> rootfs (264-trace SWE)
./warmup.sh NAME VM_MIB CACHE_PATH...         # 의존성 캐시 넣은 NAME-warm image
python tier.py mix ci-retool40 --n 40          # 코드 인터프리터 trace (ReTool 40개)
python tier.py queue plans/pilot.json         # 이어서 plans/ext-main.json, plans/ext-ctrl.json
python tier.py queue plans/turnend.json       # turn 끝 demotion(패치 kernel), 이어서 plans/turnend-h.json
python report.py .local/runs/pilot --out ../../docs/results/tier-ratio-20261124
python report.py .local/runs/turnend --out ../../docs/results/tier-ratio-20261124/turnend
python plot.py ../../docs/results/tier-ratio-20261124
python plot.py ../../docs/results/tier-ratio-20261124/turnend turnend
```
