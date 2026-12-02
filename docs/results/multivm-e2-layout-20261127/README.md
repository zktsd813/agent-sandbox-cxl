# 설계 배치에서 VM 8대의 E2 비용

**이번 빈도인 명령 10.53개당 hand-off 한 번에서는 방법 1이 싸다.** node 0 잔여를 host가 옮긴 방법 1의 관측 host CPU는 1,104.54 core-초, 커널을 CXL에 상주시킨 방법 2는 1,178.20 core-초였다. 방법 2는 기본 E2보다 공통 무거운 명령의 느려짐이 **6.50%p**, guest system CPU가 **55.72 core-초**, 8대의 평균 CXL 상주량이 **0.736 GiB** 늘었다.

방법 1의 hand-off 32건에서 잔여 중앙값은 **163.27 MiB**, 평균 정지는 **281.14 ms**, 잔여 처리 CPU는 평균 **0.404 core-초**였다. 기본 E2 1회차 대비 방법 2의 추가 guest system CPU로 환산한 손익분기는 **명령 2.44개당 한 번**, 정지 시간과 명령 wall 시간 기준으로는 **4.84개당 한 번**이다. 이보다 드물면 방법 1에 유리하다. 4 KiB 실제 backing의 출발 복사만 DSA로 바꾸면 복사 자체는 평균 **45.43 ms·0.00323 core-초**로 추정된다. [32건의 측정값](handoffs.csv) · [손익분기 계산](break-even.csv)

**이동 CPU를 가장 많이 줄인 단일 변경은 LRU scan이었다.** 기본 E2 10.48 → scan 9.02 core-초로 13.9% 줄었고, 묶은 승격 단독은 10.72, 결합 최적화는 9.57·9.18 core-초였다. 이전의 VM당 CXL 768 MiB 배치에서도 scan이 효과가 있었고 방법 2는 평소 CPU와 CXL을 더 썼다. 달라진 점은 방법 1의 실행 가능성이다. 이전에는 Tokio에서 두 조건 모두 용량 부족으로 중단됐고, 이번에는 slab 회수 여부와 관계없이 각각 32건 전부 복귀까지 마쳤다. [이전 배치 보고서](../multivm-e2-20261127/README.md)

## 비교 조건

| 조건 | 한 VM에서 하는 일 |
|---|---|
| DRAM | 같은 총 RAM을 모두 DRAM에 둔다. 명령 시간과 무거운 명령 선별의 기준이다. |
| E2 | 기본 설계다. 명령 종료 때 사용 중인 페이지를 CXL로 내리고 다시 쓰는 페이지는 NUMA balancing으로 승격한다. 빈 CXL backing은 4 KiB 단위로 반납한다. |
| E2-mov | 방법 2다. guest node 0을 Movable zone으로 부팅해 kernel image와 고정 커널 할당을 처음부터 CXL에 둔다. 명령 종료마다 내린다. |
| E2-hm1 | 방법 1이다. 무거운 명령 직전에 guest가 내리고 node 0의 잔여를 bitmap으로 알린다. host가 VM을 멈춰 잔여 backing을 CXL로 옮기고 재개한 뒤 DRAM으로 되돌린다. |
| E2-hm1s | 방법 1에서 bitmap을 만들기 전에 node 0의 dentry·inode slab도 회수한다. |
| E2-scan | 기본 E2의 페이지 탐색을 물리 페이지 번호(PFN) 전수 순회에서 LRU 목록 순회로 바꾼다. |
| E2-bp | 기본 E2에서 NUMA hint fault가 발견한 승격 대상들을 모아 비동기 worker가 복사한다. |
| E2-opt | LRU scan과 묶은 승격을 함께 켠다. 공유 daemon이 준비된 CXL 목적지를 재사용하고 명령 기한을 COPY 순서에 반영한다. VM당 headroom은 32 → 8 MiB다. |

bud05의 KVM VM 8대가 각각 4 vCPU로 총 337개 명령을 재생했다. 8조건 10회 모두 완료됐고, 8대의 replay가 동시에 진행된 시간은 회차별 80.12–81.31초였다. 계층 조건의 guest RAM 31.5 GiB 중 node 0(DRAM)은 합계 14 GiB다. 4대는 2 GiB씩, 총 RAM이 2 GiB인 나머지 4대는 1.5 GiB씩이다. node 1(CXL)의 명목 합계는 17.5 GiB이고 양쪽 memfd 모두 `prealloc=off`다. 이 용량과 아래의 시간 평균 상주량을 구별한다. [실행 계획](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/campaign.json) · [VM별 실제 배치](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/03-E2-r1/manifest.json) · [QEMU 인자](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/03-E2-r1/vm-00/qemu.cmd)

## 지표와 단위

- **core-초**는 코어 하나가 1초간 일한 CPU 양이다. 이동 CPU는 daemon 생존 기간 전체 thread CPU, guest demotion 호출자의 kernel CPU, 승격 fault·worker CPU, 방법 1의 guest slab·bitmap 준비 및 host 출발·복귀 CPU의 합이다. 관측 host CPU는 replay vCPU와 daemon, host 출발·복귀 thread를 더한다. guest kernel 실행은 vCPU 안에 들어간다. guest system CPU는 각 guest의 ready–complete 사이 `/proc/stat` system tick 차분이다.
- **무거운 명령 느려짐(tax, %)**은 같은 VM·명령에서 DRAM guest CPU가 1 core-초 이상일 때 잰다. 명령별 `100 × (조건 wall / DRAM wall − 1)`을 DRAM 명령 CPU로 가중 평균한다. fleet도 모든 명령의 같은 가중치를 쓴다. 종료 코드가 DRAM과 다른 짝은 가중치와 함께 뺀다. 비율의 차이 단위는 %p다.
- **메모리 시간 평균**은 첫 VM ready부터 마지막 VM complete까지 약 1초 간격의 host 표본을 선형 보간한 값이다. host 전체 사용량은 각 노드의 `MemTotal − MemFree`, fleet 상주량은 8개 QEMU memfd의 `numa_maps`상 매핑량이다. host node 0은 DRAM, node 2는 CXL이다. GiB와 MiB는 각각 2³⁰·2²⁰바이트, 한 페이지는 4,096바이트다.
- **DSA 대기와 VM 사이 COPY 대기**는 여러 요청의 wall 시간 합(초)이다. DSA는 제출부터 완료까지이며 여러 VM의 묶음은 바이트 비례로 나눈다. COPY 대기는 공유 daemon에서 서비스 차례를 기다린 시간이며 quantum 사이의 대기도 포함한다.
- **Hand-off 한 건**은 VM 한 대의 무거운 명령 직전 경계다. 잔여는 bitmap의 사용 중 페이지, chunk 수는 그 페이지들이 걸친 서로 다른 2 MiB GPA 구역 수다. 정지는 QMP `stop` 요청부터 `cont` 응답까지다. 출발·복귀 CPU는 각각 host thread CPU다. `pf_fixed`는 해당 VM에서 KVM이 처리한 page fault 수다.
- 같은 작업에서 CPU·시간·tax·상주량이 작으면 각각 해당 자원이나 지연이 줄었다는 뜻이다. 복사량, chunk 및 fault 수는 원인을 읽는 지표다. **반복 폭은 두 실측의 절대차**다. E2와 E2-opt만 2회이고 다른 조건은 1회다. 32건의 hand-off 분포는 한 회차 안의 서로 다른 명령에서 나왔다. p95는 올림 순위다. 표의 ‘—’는 2회차 또는 반복 폭이 없는 칸이다.

## 손익분기 계산

명령 간격을 바꿀 때도 이번과 같은 명령 구성과 평균 잔여 비용이 유지된다고 두었다. 방법 1의 잔여 처리 비용을 한 번에 H, 방법 2가 기본 E2 위에 더 쓰는 비용을 명령당 d라고 하면 **N = H / d**가 손익분기인 명령 수다. 기본 E2 1회차와 정수 명령 간격을 기준으로 5개 이상에 한 번이면 두 지표 모두 방법 1, 2개 이하에 한 번이면 방법 2가 유리하다. 3–4개에서는 CPU는 방법 1, 지연은 방법 2가 유리하다. CXL 용량은 GiB로 별도 비교했다.

- **CPU.** 방법 2가 더 쓴 guest system CPU는 `(182.24 − 126.52) / 337 = 0.16534 core-초/명령`이다. 방법 1의 평균은 host 출발 0.23533 + 복귀 0.16748 + guest bitmap 준비 0.00103 = **0.40384 core-초/건**이다. 따라서 `0.40384 / 0.16534 = 2.44`개다. 분모에는 종료 코드가 달랐던 명령도 들어가는 전체 replay의 system CPU를 썼다. 이 계산은 절약한 guest kernel CPU로 잔여 처리 CPU를 상쇄하는 빈도를 뜻한다. [전체 guest CPU](fleet.csv) · [이벤트별 CPU](handoffs.csv)
- **명령 지연.** DRAM·E2·방법 2의 실제 종료 코드가 일치한 335개에서 `Σ(방법 2 wall − E2 wall) = 19.4702초`였다. 명령당 **58.12 ms**이며, 이 가운데 공통 무거운 명령 30개가 19.3070초, 나머지 305개가 0.1633초를 설명한다. `281.14 / 58.12 = 4.84`개다. 무거운 명령만 세면 1개당 643.57 ms이므로 0.44개당 한 번에 해당한다. wall 합은 VM별 명령이 겪은 시간으로, 동시에 실행된 fleet의 시계 시간과는 범위가 다르다. [짝지은 명령과 합산 코드](analyze.py) · [분모와 결과](break-even.csv)
- **정지에 포함되는 작업.** 위 계산은 두 방법에 공통인 guest demotion 위에 얹는 node 0 잔여 비용을 비교한다. 방법 1은 32번 무거운 명령 직전에, 기본 E2와 방법 2는 337번 명령 직후에 demote했다. 방법 1의 선행 guest demotion 자체는 평균 182.72 ms·호출자 0.03350 core-초였다. 이 시간을 hand-off에 전부 새로 지불하는 경우 bitmap 작성 1.03 ms까지 더한 지연 손익분기는 **8.00개**다. 복귀 worker의 평균 경과 시간 157.05 ms는 이 측정에서 풀어 준 명령과 겹쳤다. [demotion별 원장](demotion-steps.csv) · [복귀 중첩](handoffs.csv)
- **DSA를 출발에 쓰는 가정.** 4 KiB backing의 출발 이동·위치 질의 구간 평균 220.78 ms·0.21837 core-초를 기존 DSA 복사 계수로 환산한 45.43 ms·0.00323 core-초로 대체했다. 나머지 QEMU 제어와 CPU 복귀를 실측대로 두면 정지 **105.80 ms**, 잔여 처리 **0.18870 core-초**다. 이 가정에서 손익분기는 시간 **1.82개**, CPU **1.14개**다. 실제 두 host의 정지 시간에는 dirty 재복사, 매핑·일관성 처리, 동시 DSA 대기가 추가될 수 있다. [DSA 계수 원자료](../request-size-20261127/sweep.csv) · [계산식과 두 기준 회차](break-even.csv)

### CPU 손익분기 추정 (명령/hand-off)

| 방법 1 조건과 이동 방식 | E2 1회차 기준 | E2 2회차 기준 |
|---|---:|---:|
| E2-hm1 · move_pages 실측 비용 | 2.44 | 2.45 |
| E2-hm1 · DSA 출발 가정 | 1.14 | 1.15 |
| E2-hm1s · move_pages 실측 비용 | 2.43 | 2.44 |
| E2-hm1s · DSA 출발 가정 | 1.17 | 1.17 |

### 정지 시간과 명령 wall 시간의 손익분기 추정 (명령/hand-off)

| 방법 1 조건과 이동 방식 | E2 1회차 기준 | E2 2회차 기준 |
|---|---:|---:|
| E2-hm1 · move_pages 실측 비용 | 4.84 | 4.17 |
| E2-hm1 · DSA 출발 가정 | 1.82 | 1.57 |
| E2-hm1s · move_pages 실측 비용 | 4.77 | 4.11 |
| E2-hm1s · DSA 출발 가정 | 1.86 | 1.60 |

실제 빈도는 `337 / 32 = 10.53`개였다. 이때 기본 방법 1과 방법 2의 fleet CXL 상주량은 각각 **1.989·2.720 GiB**, guest system CPU는 **127.26·182.24 core-초**였다. 반면 이동에 직접 쓴 CPU만 집계하면 방법 1이 **22.269**, 방법 2가 **15.272 core-초**였다. 방법 1에는 host 출발·복귀 12.890 core-초가 들었고, 방법 2는 평소 명령이 실행하는 커널·사용자 작업까지 포함한 관측 host CPU가 더 컸다. 명령 시작 전에 VM을 멈춘 시간은 명령 자체의 tax 바깥에 있다. [fleet 실측](fleet.csv)

## 방법 1의 hand-off 1회당 비용

두 조건 모두 같은 32개 경계에서 출발·복귀 이동 실패가 0쪽이었다. 이동 비용에는 예정대로 실행한 32건 전부가 들어가며, 뒤따르는 명령의 종료 코드 차이는 tax 계산에만 적용했다. 방법 1의 평균 bitmap은 160.68 MiB, 이 중 실제 backing은 159.78 MiB, 이를 덮는 2 MiB chunk 전체 크기는 233.75 MiB였다. 최대 잔여는 두 조건 모두 Tokio 명령 24 직전으로 각각 319.37·313.53 MiB였다. slab 회수로 평균 잔여는 4.39 MiB, 평균 정지는 3.86 ms 줄었다. guest 회수·bitmap CPU까지 합한 건당 비용은 0.40384 → 0.40223 core-초였고, 두 조건의 정지 중앙값은 모두 약 286 ms였다. [전체 64건](handoffs.csv) · [계획한 경계와 완료 여부](handoff-attempts.csv)

### Bitmap 잔여 (MiB)

| 조건 | 평균 | 중앙값 | p95 | 최소 | 최대 |
|---|---:|---:|---:|---:|---:|
| E2-hm1 | 160.68 | 163.27 | 241.53 | 74.89 | 319.37 |
| E2-hm1s | 156.29 | 161.51 | 226.80 | 74.09 | 313.53 |

### 잔여가 걸친 2 MiB chunk 수 (개)

| 조건 | 평균 | 중앙값 | p95 | 최소 | 최대 |
|---|---:|---:|---:|---:|---:|
| E2-hm1 | 116.9 | 106.5 | 171.0 | 54.0 | 234.0 |
| E2-hm1s | 116.9 | 116.5 | 178.0 | 52.0 | 224.0 |

### VM 정지 시간 (ms)

| 조건 | 평균 | 중앙값 | p95 | 최소 | 최대 |
|---|---:|---:|---:|---:|---:|
| E2-hm1 | 281.14 | 285.87 | 515.95 | 131.25 | 550.68 |
| E2-hm1s | 277.28 | 285.82 | 467.05 | 132.66 | 585.56 |

### 출발 host CPU (core-초)

| 조건 | 평균 | 중앙값 | p95 | 최소 | 최대 |
|---|---:|---:|---:|---:|---:|
| E2-hm1 | 0.2353 | 0.2377 | 0.4194 | 0.0950 | 0.4745 |
| E2-hm1s | 0.2290 | 0.2406 | 0.3611 | 0.0956 | 0.4645 |

### 도착 뒤 복귀 host CPU (core-초)

| 조건 | 평균 | 중앙값 | p95 | 최소 | 최대 |
|---|---:|---:|---:|---:|---:|
| E2-hm1 | 0.1675 | 0.1751 | 0.2897 | 0.0740 | 0.3546 |
| E2-hm1s | 0.1640 | 0.1654 | 0.2554 | 0.0728 | 0.3346 |

<details>
<summary>세 관측 구간의 KVM page fault</summary>

각 표는 같은 VM의 `pf_fixed` 차분이다. 복귀·재개 후·명령 구간은 겹치며, 명령 중 원래 발생하는 fault도 들어간다.

### 복귀 worker 구간의 pf_fixed (건)

| 조건 | 평균 | 중앙값 | p95 | 최소 | 최대 |
|---|---:|---:|---:|---:|---:|
| E2-hm1 | 8,299.7 | 5,774.5 | 19,902.0 | 2,516.0 | 22,293.0 |
| E2-hm1s | 8,059.8 | 5,566.0 | 19,484.0 | 2,741.0 | 22,343.0 |

### 재개부터 복귀 완료까지의 pf_fixed (건)

| 조건 | 평균 | 중앙값 | p95 | 최소 | 최대 |
|---|---:|---:|---:|---:|---:|
| E2-hm1 | 8,682.7 | 6,073.0 | 20,184.0 | 2,871.0 | 22,773.0 |
| E2-hm1s | 8,488.1 | 6,060.5 | 19,776.0 | 3,071.0 | 22,693.0 |

### 대응 명령 구간의 pf_fixed (건)

| 조건 | 평균 | 중앙값 | p95 | 최소 | 최대 |
|---|---:|---:|---:|---:|---:|
| E2-hm1 | 122,852.4 | 29,147.0 | 611,144.0 | 6,131.0 | 1,138,934.0 |
| E2-hm1s | 122,262.3 | 33,214.5 | 585,336.0 | 5,885.0 | 1,099,641.0 |

</details>

### DSA 출발 복사 시간 추정 (ms)

| 조건 | 4 KiB 평균 | 4 KiB 중앙값 | 2 MiB 평균 | 2 MiB 중앙값 |
|---|---:|---:|---:|---:|
| E2-hm1 | 45.43 | 46.20 | 66.46 | 60.56 |
| E2-hm1s | 44.18 | 45.70 | 66.48 | 66.25 |

### DSA 출발 복사 host CPU 추정 (core-초)

| 조건 | 4 KiB 평균 | 4 KiB 중앙값 | 2 MiB 평균 | 2 MiB 중앙값 |
|---|---:|---:|---:|---:|
| E2-hm1 | 0.00323 | 0.00328 | 0.00472 | 0.00431 |
| E2-hm1s | 0.00314 | 0.00325 | 0.00473 | 0.00471 |

기존 bud05 `anon-512m-r8192-batch`의 warm 실측은 512.1875 MiB를 17개 요청으로 옮기는 데 host wall 145.631766 ms, CPU 0.010351993 core-초였다. 각 이벤트에서 이 값에 `복사 MiB / 512.1875`를 곱했다. 4 KiB 열은 실제 backing, 2 MiB 열은 잔여가 걸친 chunk 전체를 보내는 경우다. 복귀에도 같은 처리율을 가정하면 방법 1의 양방향 4 KiB 순복사 합은 평균 90.86 ms·0.00646 core-초다. 복귀는 재개 후에 진행하며 반대 방향의 처리율은 이 계수에서 미측정이다. 표는 단일 WQ의 기존 처리율을 적용한 출발 복사 추정이며, 이번 campaign의 host 잔여 이동 실측은 같은 host의 `move_pages` 경로다. [기존 DSA 실측 행](../request-size-20261127/sweep.csv) · [이벤트별 추정 열](handoffs.csv)

## 163 MiB 중 무엇이 남았나

**예약량은 VM 크기에 따라 정확히 두 값이었다.** 각 방법의 32건 중 24건은 node 0이 2 GiB인 Hugo·Tokio·fmt·Preact에서 나왔고 매번 **32,367쪽 = 126.43 MiB**였다. 나머지 8건은 node 0이 1.5 GiB인 Fluentd·PhpSpreadsheet·FPM에서 나왔고 매번 **13,935쪽 = 54.43 MiB**였다. 같은 소형 배치의 Laravel은 무거운 명령이 없어 hand-off가 0건이지만 부팅 후 zone의 `present − managed`는 13,935쪽이었다. 양쪽 조건 모두 실제 이벤트에서 이 zone 합과 guest의 `PageReserved` 계수가 일치한다. [VM별 부팅 기록과 bitmap 검산](boot-reservations.csv) · [페이지 분류 코드](/home/ijkim/agent-sandbox-cxl-wt/47m/experiments/pv-demote/kernel/0010-node0-handoff-bitmap.patch)

방법 1의 32건을 크기순으로 놓으면 가운데 두 건은 Hugo 명령 4(160.38 MiB)와 Preact 명령 18(166.16 MiB)이다. 이 두 건에서 같은 항목끼리 평균하면 163.27 MiB는 예약 **126.43**, slab **19.34**, page table **0.14**, kernel stack **1.53**, 기타 사용 중 페이지 **15.83 MiB**로 나뉜다. 예약이 약 77.4%다. 가장 큰 Tokio 명령 24에서는 slab만 174.96 MiB였다. [건별 원장](handoffs.csv)

- **부팅 시점의 전체 예약량.** Hugo의 serial에는 `Memory: 4519208K/4718036K available`과 `177548K reserved`가 함께 찍혔다. 8 GiB Tokio·Preact의 reserved는 234,896 KiB, 3 GiB fmt는 152,972 KiB, 2 GiB VM은 70,276 KiB였다. 이 줄은 부팅 시 guest 전체 노드에서 물리 페이지와 managed 페이지의 차이를 센다. image·SWIOTLB·memmap은 이 전체 예약량과 겹친다. 이후 initrd 2,080 KiB와 kernel init 2,496 KiB, rodata/data 사이 708 KiB의 반환 로그가 있다. hand-off 때에는 node 0에 남은 페이지만 센다. [Hugo 부팅 원문](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/06-E2-hm1-r1/vm-00/serial.log) · [소형 VM 부팅 원문](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/06-E2-hm1-r1/vm-05/serial.log) · [Linux 부팅 계수](/Serverless/agent-sandbox-cxl/wt47/47m/linux-6.12.119/mm/mm_init.c:2644)
- **SWIOTLB 실측.** 큰 node 0을 가진 4대 모두 `software IO TLB: mapped`가 가리키는 guest 물리 범위는 `0x79a00000`부터 `0x7da00000` 직전까지인 **64 MiB**였다. 부팅 시 node 0의 RAM 범위 안에 있고 hand-off가 있었던 모든 bitmap에 해당 비트가 남았다. node 0이 1.5 GiB인 4대의 부팅 로그에는 이 pool 매핑이 없다. 이들의 RAM은 모두 4 GiB 아래에 있고 나머지 4대는 4 GiB 이상에도 RAM을 배치했다. x86의 기본 초기화 조건과 맞는다. [큰 VM의 guest 물리 배치](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/06-E2-hm1-r1/vm-00/serial.log) · [x86의 SWIOTLB 선택](/Serverless/agent-sandbox-cxl/wt47/47m/linux-6.12.119/arch/x86/kernel/pci-dma.c:44)
- **kernel image 실측.** 양쪽 모두 code 14,336 + rwdata 2,584 + rodata 5,436 + bss 2,752 = **25,108 KiB(24.52 MiB)**다. boot iomem의 네 구역과 크기가 일치하며, 저장된 64개 bitmap에서 네 구역의 페이지가 모두 포함됐다. 위에서 반환된 init은 이 합에서 제외했다. [guest iomem](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/06-E2-hm1-r1/vm-00/out/iomem-boot.txt) · [bitmap 대조 코드](analyze.py)
- **memmap 추정.** 4 KiB PFN마다 64바이트의 `struct page`를 node 0에 둔다고 계산하면 2 GiB는 약 **32 MiB**, 1.5 GiB는 약 **24 MiB**다. boot의 2 MiB HugeTLB당 vmemmap 회수 가능량 28 KiB도 이 크기와 맞는다. 두 그룹 예약량의 차이 **72 MiB**는 SWIOTLB 64 MiB와 이 추정치 차이 8 MiB로 설명된다. 큰 그룹은 `126.43 − 64 − 24.52 − 32 ≈ 5.91 MiB`, 작은 그룹도 `54.43 − 24.52 − 24 ≈ 5.91 MiB`가 기타 초기 예약으로 남는다. 이번 로그에는 vmemmap backing의 PFN별 주소가 없어 memmap과 이 차감 잔액은 추정으로 둔다. [Linux의 vmemmap 산식](https://docs.kernel.org/6.12/mm/vmemmap_dedup.html) · [guest HugeTLB 로그](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/06-E2-hm1-r1/vm-00/serial.log)

**잔여를 줄이는 설계안과 예상 효과.** DMA가 실제로 필요로 하는 동시 bounce 용량이 16 MiB 이내라면, 큰 VM에서 2 KiB slot 8,192개(`swiotlb=8192`)로 줄여 **약 48 MiB/건**을 아낄 수 있다. 다른 할당이 같다는 가정으로 원래 32건에 적용하면 방법 1의 잔여 중앙값은 **163.27 → 115.27 MiB**다. 64 MiB pool을 그대로 node 1에 두려면 해당 장치의 DMA 주소 범위 안에 연속 CXL GPA가 있어야 한다. 현재 큰 VM의 node 1은 4 GiB부터 시작하므로 32비트 DMA 장치용으로는 낮은 CXL 창을 마련하는 배치 변경이 필요하다. pool 크기는 동시 DMA 수요에 따라 결정한다. [Linux SWIOTLB의 pool·slot·DMA 조건](https://docs.kernel.org/6.12/core-api/swiotlb.html)

node 0 PFN용 vmemmap만 부팅 초기에 node 1에 할당하는 방안은 큰 VM에서 **최대 약 32 MiB/건**, 작은 VM에서 **약 24 MiB/건**의 node 0 잔여를 더 줄이는 모델이다. 위 pool 축소와 함께 적용한 중앙값은 **83.27 MiB**로 추정된다. CXL에서 `struct page`를 읽는 평소 CPU·지연은 이 추정 밖이다. 47a의 별도 부팅에서는 node 0 PFN용 vmemmap이 CXL에 2 MiB 단위로 할당된 실제 주소를 기록했다. 이번 실측에서 바로 적용한 slab 회수의 평균 절감은 4.39 MiB/건이었다. [47a의 memblock 배치 확인](/home/ijkim/agent-sandbox-cxl-wt/47m/.codex-runs/47a.report.md) · [이번 부팅 자료](boot-reservations.csv)

## 복사량을 원자료에서 다시 센 결과

**E2 1회차의 COPY는 9,424,519,168바이트(9.425 GB, 8.777 GiB)**다. 제시된 94,245,191과 비교하면 약 100배다. 공유 `pvcopyd.jsonl`의 성공한 `request` 39,514건의 바이트 합, 8개 CID별 `total.bytes` 합, guest PV 누적값, 원본 CSV의 `copy_bytes`가 모두 같다. 별도로 센 `populate` 39,514건도 같은 바이트 합이고 `reuse_bytes`는 0이었다. 94,245,191은 실제 정수의 끝 두 자리 `68`을 뺀 값과 같다. 원본 열 연결과 바이트 단위는 맞으며, 예시가 만들어진 표시 단계는 미상이다. [공유 daemon 원장](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/03-E2-r1/pvcopyd.jsonl) · [campaign 원본 CSV](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/analysis/fleet.csv) · [VM별 합계](vms.csv)

재사용을 끈 memfd 조건에서는 모든 COPY 목적지 범위에 populate를 요청하므로 두 **서로 다른 카운터**가 같아진다. `populate_bytes`는 목적지에 성공적으로 advice한 누적 바이트로, 여러 차례 접근한 범위도 포함한다. 재사용을 켠 E2-opt 1회차가 두 열을 구분해 준다. COPY **9,737,158,656** = 목적지 populate **8,547,905,536** + 재사용 **1,189,253,120바이트**다. 분석기는 이제 VM별 `populate` 행의 바이트와 재사용 바이트도 각각 종료 통계와 대조한다. [E2-opt 원장](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/02-E2-opt-r1/pvcopyd.jsonl) · [daemon의 바이트 계수](/home/ijkim/agent-sandbox-cxl-wt/47m/experiments/pv-demote/pvcopyd-fleet.cpp:656)

### daemon COPY 합계 (GiB)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.000 | — | — |
| E2 | 8.777 | 8.587 | 0.190 |
| E2-mov | 8.861 | — | — |
| E2-hm1 | 8.456 | — | — |
| E2-hm1s | 8.485 | — | — |
| E2-scan | 8.599 | — | — |
| E2-bp | 8.940 | — | — |
| E2-opt | 9.068 | 8.875 | 0.193 |

### 목적지에 populate를 요청한 양 (GiB)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 해당 없음 | — | — |
| E2 | 8.777 | 8.587 | 0.190 |
| E2-mov | 8.861 | — | — |
| E2-hm1 | 8.456 | — | — |
| E2-hm1s | 8.485 | — | — |
| E2-scan | 8.599 | — | — |
| E2-bp | 8.940 | — | — |
| E2-opt | 7.961 | 7.630 | 0.331 |

**guest의 117만 쪽은 명령 직후 명시적 demotion의 성공량**이다. E2 1회차의 337회 `demote_all`에서 성공한 **1,173,895쪽 × 4,096 = 4,808,273,920바이트(4.478 GiB)**와 daemon이 전체 기간 동안 수행한 COPY에는 다음 차이가 있다.

1. 호출 전후에 찍은 guest PV 누적 계수의 차분 합은 **4,690,960,384바이트(4.369 GiB)**다. 이동 성공 수가 이 PV 복사 페이지 수보다 28,641쪽 많다. guest는 PV 선복사 대상의 바이트와 최종 migration 성공 페이지를 별도로 센다. 통상 migration을 거친 페이지와 선복사 후 이동에 실패한 페이지의 개별 원장은 없다. 여기서 clean drop과 보고된 PV fallback은 모두 0이었다. [step별 원자료](demotion-steps.csv) · [guest PV 스냅샷](/Serverless/agent-sandbox-cxl/wt47/47m/linux-6.12.119/mm/page_idle.c:903) · [migration 코드](/Serverless/agent-sandbox-cxl/wt47/47m/linux-6.12.119/mm/migrate.c:1764)
2. 호출 구간 밖의 PV 복사는 `9,424,519,168 − 4,690,960,384 = 4,733,558,784바이트`, 즉 **1,155,654쪽(4.408 GiB)**이다. guest의 백그라운드 `pgdemote_kswapd`는 **1,157,756쪽** 늘었고 Tokio가 960,417쪽을 차지했다. 기본 E2는 PV 이유 마스크가 `0x100`(demotion)이며 묶은 승격 worker가 꺼져 있다. 따라서 차이의 대부분이 명령 사이·도중의 메모리 압박 demotion으로 설명된다. 두 계수가 2,102쪽 어긋나므로 PFN 단위로 전부 귀속할 수는 없다. 호출 중 PV는 VM 전역 계수의 구간 차분이다. 묶은 승격을 켠 조건에는 worker의 승격 COPY도 포함된다. [VM별 reclaim 계수](vms.csv) · [PV 이유 설정](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/03-E2-r1/vm-02/out/pv-copy-reasons.txt) · [PV 경로 선택](/Serverless/agent-sandbox-cxl/wt47/47m/linux-6.12.119/mm/pv_copy.c:106)
3. 같은 회차의 `discard_bytes` 19,709,550,592바이트(18.356 GiB)는 빈 backing을 반납하라고 요청한 누적 길이다. COPY 합에는 들어가지 않는다. 이전 배치에서는 COPY 11.712 GiB 중 명시적 demotion 성공량이 11.658 GiB였고 `kswapd` 증가는 47,988쪽이었다. 이번에는 명시적 경계 밖의 이동 비중이 크게 늘었다. [이전 fleet CSV](../multivm-e2-20261127/fleet.csv) · [이번 fleet CSV](fleet.csv)

## daemon CPU 중 populate와 devdax pool의 비용

**E2 1회차 daemon CPU 8.083 core-초 중 5.358(66.3%)이 populate였다.** punch에 0.649, 나머지 daemon 작업에 2.076 core-초가 쓰였다. `request.populate_cpu_ns`를 합해도 5,358,050,496 ns다. 목적지 `MADV_POPULATE_WRITE`의 누적 wall은 4.747초, 출발지 `MADV_POPULATE_READ`는 0.547초였다. CPU 계수는 양쪽 범위 정렬·병합과 syscall 실행을 함께 잰다. 빈 memfd offset을 처음 쓰거나 punch 뒤 다시 쓰면 host shmem이 folio를 할당하고 0으로 초기화한 뒤 writable PTE를 설치한다. 이미 상주한 backing의 PTE를 준비하는 경우도 있다. zero-fill만의 CPU 시간은 미계측이다. [요청별 시간](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/03-E2-r1/pvcopyd.jsonl) · [범위 처리와 CPU 계수](/home/ijkim/agent-sandbox-cxl-wt/47m/experiments/pv-demote/pvcopyd-fleet.cpp:579) · [Linux shmem의 초기화 경로](/Serverless/agent-sandbox-cxl/wt47/47m/linux-6.12.119/mm/shmem.c:2492)

### populate CPU (core-초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 해당 없음 | — | — |
| E2 | 5.358 | 5.435 | 0.077 |
| E2-mov | 5.837 | — | — |
| E2-hm1 | 5.422 | — | — |
| E2-hm1s | 5.289 | — | — |
| E2-scan | 5.594 | — | — |
| E2-bp | 5.511 | — | — |
| E2-opt | 5.751 | 5.581 | 0.170 |

**Firecracker의 비용은 pool 구현에 따라 달라진다.** 고정된 raw devdax extent는 기존 PFN을 매핑하며, 47c daemon은 등록 때 DSA 주소 변환을 준비하고 COPY마다 shmem 목적지를 할당하는 절차를 건너뛴다. 실제 47d e2pool은 sparse RAM fd에 punch를 전달하려고 daemon에 `backing="memfd"`로 등록한다. 따라서 daemon의 prefault 호출이 남을 수 있고, 그 아래의 mapper가 첫 fault에서 CXL slot을 골라 PFN/PTE를 연결한다. 47d의 `allocate()`는 초기 pool에 이전 데이터가 있을 수 있어 새로 배정한 slot에 CPU `clear_page()`를 실행한다. [47c의 raw DAX 처리](/home/ijkim/agent-sandbox-cxl-wt/47m/experiments/pv-demote/pvcopyd-fleet.cpp:149) · [47d 등록 계약](/home/ijkim/agent-sandbox-cxl-wt/47d/implementation/virtual_machine/E2_FC_PLAN.md:25) · [47d의 slot 할당](/home/ijkim/agent-sandbox-cxl-wt/47d/implementation/virtual_machine/e2pool/e2pool.c:63)

반납 때 47d의 `give_back()`은 **CPU로 4 KiB를 0으로 채우고 cache line을 flush한 뒤** free 목록에 돌려놓는다. `scrub_ns`는 이 두 작업 구간의 경과 시간이다. 47c의 raw DAX DISCARD가 사용할 수 있는 DSA MEMFILL과도 경로가 다르다. QEMU에서 잰 5.358은 lazy shmem과 daemon 매핑 준비의 비용이다. devdax에서는 slot 할당·매핑·보안 소거·flush에 CPU와 대역폭을 쓰므로 Firecracker의 순절감량은 이번 자료로 산출할 수 없다. [47d 반환 코드](/home/ijkim/agent-sandbox-cxl-wt/47d/implementation/virtual_machine/e2pool/e2pool.c:89) · [raw devdax DISCARD 계약](/home/ijkim/agent-sandbox-cxl-wt/47m/experiments/pv-demote/DAEMON_API.md:14)

## 방법 2에서 평소 비용이 늘어난 지점

1회차에 기본 E2 → 방법 2로 바꾸면 이동 CPU는 **10.476 → 15.272 core-초(1.46배)**, fleet CXL은 **1.985 → 2.720 GiB(1.37배)**였다. guest system CPU는 **126.52 → 182.24**였다. 이동 CPU 증가 4.796 중 4.496은 guest의 명시적 demotion 호출자, 0.298은 daemon, 0.003은 승격에서 나왔다. 전체 system CPU 증가 55.72에는 일반 명령의 커널 실행과 백그라운드 작업도 포함된다. [방법 2의 fleet·VM별 차이](movable.csv)

### replay 전체 guest system CPU (core-초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 100.87 | — | — |
| E2 | 126.52 | 126.77 | 0.25 |
| E2-mov | 182.24 | — | — |
| E2-hm1 | 127.26 | — | — |
| E2-hm1s | 128.34 | — | — |
| E2-scan | 124.33 | — | — |
| E2-bp | 126.21 | — | — |
| E2-opt | 124.95 | 123.38 | 1.57 |

### 명령 직후 명시적 demotion 성공량 (MiB/명령)

| 조건 | 평균 | 중앙값 | p95 | 최대 |
|---|---:|---:|---:|---:|
| E2 1회 | 13.607 | 0.113 | 29.152 | 1,114.320 |
| E2 2회 | 14.427 | 0.113 | 29.156 | 1,305.613 |
| E2-mov 1회 | 15.166 | 0.113 | 26.129 | 1,467.367 |

- **명령별 이동량.** 337번 합계는 4.478 → 4.991 GiB, 이동 실패 누계는 2,581 → 11쪽이었다. 중앙값은 두 조건 모두 0.113 MiB다. 같은 Tokio 명령 23에서는 1,051.75 → 1,467.37 MiB, demotion 호출자 CPU는 0.223 → 0.774 core-초였다. 평균과 중앙값의 차이는 소수의 큰 명령을 반영한다. [337개 명령의 대응 행](demotion-steps.csv)
- **커널의 위치.** 방법 2는 8대 모두에서 명령 직후 337개 표본의 node 0 slab·page table·kernel stack 합이 매번 0 KiB였다. 각 VM의 complete 표본을 더하면 CXL에 놓인 세 항목은 기본 E2 **54.79 MiB**에서 방법 2 **506.75 MiB**로 늘었다. 방법 2의 내역은 slab 492.80, page table 1.34, kernel stack 12.61 MiB다. 부팅 직후 CXL의 `present − managed` 합은 291.32 → 1,273.79 MiB, CXL의 kernel image는 0 → 196.16 MiB였다. image는 예약 영역과 겹친다. [VM·node별 guest 위치](placement.csv)
- **페이지 캐시.** 명령을 같은 비중으로 평균하면 demotion 직전 DRAM의 `FilePages`는 13.53 → 15.06 MiB, 직후 CXL의 `FilePages`는 457.92 → 457.63 MiB였다. 각 VM의 complete 표본에서 CXL 파일 페이지 합도 8,503.82 → 8,402.86 MiB였다. CXL에서 증가한 쪽은 커널·예약 메모리다. 이 guest 시점 표본과 8개 QEMU의 host 시간 평균은 집계 시각과 계측 대상이 달라 직접 더할 수 없다. [매 명령 전후 파일 페이지](demotion-steps.csv) · [마지막 표본](placement.csv)
- **Scan 비용.** 두 조건의 PFN probe 수는 154,657,694·154,664,960으로 비슷했다. 양쪽 모두 1 MiB 이하를 내린 동일한 269개 명령만 골라도 호출자 CPU 합이 **1.140 → 3.868 core-초**가 됐다. 원자료는 호출 전체를 계측했다. CXL에 있는 커널 자료구조의 접근, 탐색, migration을 각각 몇 core-초로 나눌지는 미측정이다. [명령별 CPU와 PFN 수](demotion-steps.csv)

## E2 최적화와 두 배치의 비교

### fleet 이동 CPU 합계 (core-초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.000 | — | — |
| E2 | 10.476 | 10.554 | 0.078 |
| E2-mov | 15.272 | — | — |
| E2-hm1 | 22.269 | — | — |
| E2-hm1s | 21.942 | — | — |
| E2-scan | 9.023 | — | — |
| E2-bp | 10.723 | — | — |
| E2-opt | 9.567 | 9.181 | 0.387 |

- **E2-scan.** PFN probe가 154,657,694 → 1,203,955개, demotion 호출자 CPU가 2.301 → 0.959 core-초로 58.3% 줄었다. 전체 이동 CPU 절감은 13.9%다. 공통 무거운 명령의 tax는 10.73 → 11.12%로 0.39%p 차이였으며, 기본 E2의 두 회차 차이는 1.19%p였다. [탐색 횟수](demotion-steps.csv) · [같은 명령의 tax](common-heavy.csv)
- **E2-bp.** hint fault 처리 CPU는 0.0917 → 0.0384 core-초로 줄었다. 비동기 worker는 1,527개 PV 요청으로 34,380쪽을 올리며 0.0756 core-초를 썼다. 기본 E2의 동기 승격은 22,149쪽이었다. 승격 CPU 합은 0.0917 → 0.1139, 전체 이동 CPU는 10.476 → 10.723으로 2.4% 늘었다. 공통 명령의 tax는 10.73 → 10.32%였다. 이 부하에서 이득이 나타난 곳은 fault 처리 경로다. [fault·worker·승격 카운터](fleet.csv)
- **E2-opt.** 전체 이동 CPU는 9.567·9.181 core-초로 두 회차 폭이 0.387이었다. 기본 E2의 같은 회차보다 각각 8.7%·13.0% 절감했다. 목적지 재사용은 1.108·1.245 GiB였고 fleet CXL 시간 평균은 1.817·1.806 GiB였다. 다만 1회차의 populate CPU는 기본 5.358 → 결합 5.751, daemon 전체도 8.083 → 8.477 core-초였다. LRU 단독의 9.023은 결합의 두 회차보다 작았다. 재사용·headroom·스케줄링 각각의 독립 효과를 분리하는 조건은 이번 설계에 없었다. [재사용·CPU](fleet.csv) · [두 회차 폭](repeat-spread.csv)

**이전 배치와 같은 결론.** VM당 CXL 768 MiB일 때에도 기본 → LRU 단독 이동 CPU는 10.611 → 6.709 core-초(−36.8%)였고, 묶은 승격 단독은 10.740으로 절감이 없었다. 방법 2는 기존 배치에서 이동 CPU **1.80배**, CXL **1.66배**, guest system CPU **+64.26 core-초**였다. 이번에도 세 지표 모두 증가했지만 배수는 작아졌다. 두 campaign의 모든 완료 조건에서 종료 코드가 맞는 동일한 무거운 명령 28개만 뽑고 각 배치의 DRAM CPU로 가중해도, 기본 → 방법 2 tax는 이전 **6.73 → 13.30%**, 이번 **11.29 → 18.09%**였다. [이전 명령별 원장](../multivm-e2-20261127/heavy-commands.csv) · [이번 명령별 원장](heavy-commands.csv)

**배치에 따라 달라진 결론.** 이전 결합 최적화는 목적지 9.20 GiB를 재사용해 daemon CPU도 4.459 → 4.126 core-초로 줄었다. 이번에는 1회차 재사용이 1.11 GiB였고 daemon CPU가 늘었다. 이전 방법 1·slab 회수 조건은 Tokio 명령 24에서 각각 1,635.12·2,764.39 MiB가 필요했고 예약 여유는 795.42·791.79 MiB였다. 완전한 이벤트가 조건당 5건뿐이라 이전 hand-off 비용을 32건 전부에 외삽하면 안 된다. 이번 같은 경계는 319.37·313.53 MiB였고 두 회차의 hand-off 예약 한도도 각각 약 16 GiB였다. 두 배치 모두 E2는 lazy memfd다. 이번에는 node 0을 줄이고 node 1 명목 합계를 6 → 17.5 GiB로 늘렸으며 회수 가능한 host 파일 캐시까지 예약 여유에 넣었다. 두 campaign은 같은 guest kernel과 daemon을 쓰고 host tier 수집기 버전은 달라, 배치 하나의 인과 효과로 수치를 분리할 수 없다. [이전 배치 결과](../multivm-e2-20261127/README.md) · [이번 방법 1 manifest](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/06-E2-hm1-r1/manifest.json) · [실측 입력 해시](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/inputs.sha256)

<details>
<summary>이동 CPU의 구성별 실측</summary>

### host 공유 daemon 전체 CPU (core-초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.000 | — | — |
| E2 | 8.083 | 7.960 | 0.123 |
| E2-mov | 8.380 | — | — |
| E2-hm1 | 8.187 | — | — |
| E2-hm1s | 7.959 | — | — |
| E2-scan | 7.951 | — | — |
| E2-bp | 8.287 | — | — |
| E2-opt | 8.477 | 8.179 | 0.298 |

### guest demotion 호출자 kernel CPU (core-초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.000 | — | — |
| E2 | 2.301 | 2.466 | 0.164 |
| E2-mov | 6.797 | — | — |
| E2-hm1 | 1.072 | — | — |
| E2-hm1s | 1.018 | — | — |
| E2-scan | 0.959 | — | — |
| E2-bp | 2.322 | — | — |
| E2-opt | 0.991 | 0.890 | 0.100 |

### guest 승격 CPU (core-초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.0000 | — | — |
| E2 | 0.0917 | 0.1284 | 0.0367 |
| E2-mov | 0.0943 | — | — |
| E2-hm1 | 0.0871 | — | — |
| E2-hm1s | 0.0935 | — | — |
| E2-scan | 0.1129 | — | — |
| E2-bp | 0.1139 | — | — |
| E2-opt | 0.0997 | 0.1117 | 0.0120 |

### guest slab·bitmap 준비 CPU (core-초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.0000 | — | — |
| E2 | 0.0000 | 0.0000 | 0.0000 |
| E2-mov | 0.0000 | — | — |
| E2-hm1 | 0.0329 | — | — |
| E2-hm1s | 0.2951 | — | — |
| E2-scan | 0.0000 | — | — |
| E2-bp | 0.0000 | — | — |
| E2-opt | 0.0000 | 0.0000 | 0.0000 |

### 방법 1의 host 출발·복귀 thread CPU (core-초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.000 | — | — |
| E2 | 0.000 | 0.000 | 0.000 |
| E2-mov | 0.000 | — | — |
| E2-hm1 | 12.890 | — | — |
| E2-hm1s | 12.576 | — | — |
| E2-scan | 0.000 | — | — |
| E2-bp | 0.000 | — | — |
| E2-opt | 0.000 | 0.000 | 0.000 |

</details>

## 무거운 명령 느려짐

8대의 DRAM 무거운 명령은 VM 순서대로 7·0·4·3·5·4·8·1개다. 32개의 DRAM CPU 가중치 합은 945.07 core-초다. Preact 명령 34(22.35 core-초)와 40(42.45 core-초)은 기준 종료 코드 0, 일부 조건의 종료 코드 1이었다. 각 조건이 쓸 수 있는 짝을 쓴 표에서 E2는 30개, 방법 2는 31개로 **10.73 → 16.78%(+6.06%p)**다. 분모를 공통 30개(880.27 core-초)로 맞추면 **10.73 → 17.23%(+6.50%p)**다. [명령별 종료 코드·시간·가중치](heavy-commands.csv) · [공통 30개](common-heavy.csv)

### 조건별 유효 명령의 DRAM 대비 tax (%, 반복 폭은 %p)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.00 | — | — |
| E2 | 10.73 | 9.54 | 1.19 |
| E2-mov | 16.78 | — | — |
| E2-hm1 | 8.78 | — | — |
| E2-hm1s | 9.79 | — | — |
| E2-scan | 11.12 | — | — |
| E2-bp | 9.94 | — | — |
| E2-opt | 9.83 | 10.14 | 0.32 |

### 모든 회차에 공통인 무거운 명령의 DRAM 대비 tax (%, 반복 폭은 %p)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.00 | — | — |
| E2 | 10.73 | 9.54 | 1.19 |
| E2-mov | 17.23 | — | — |
| E2-hm1 | 9.03 | — | — |
| E2-hm1s | 10.01 | — | — |
| E2-scan | 11.12 | — | — |
| E2-bp | 10.32 | — | — |
| E2-opt | 10.07 | 10.14 | 0.08 |

<details>
<summary>제외 수와 VM별 느려짐</summary>

### DRAM과 종료 코드가 달라 제외한 무거운 명령 (개)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0 | — | — |
| E2 | 2 | 2 | 0 |
| E2-mov | 1 | — | — |
| E2-hm1 | 1 | — | — |
| E2-hm1s | 1 | — | — |
| E2-scan | 2 | — | — |
| E2-bp | 1 | — | — |
| E2-opt | 1 | 2 | 1 |

### VM별 유효 무거운 명령의 DRAM 대비 tax (%)

| 조건 | Hugo | Laravel | Tokio | Fluentd | fmt | PhpSpreadsheet | Preact | FPM |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| DRAM 1회 | 0.00 | 해당 없음 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| E2 1회 | 13.73 | 해당 없음 | 23.67 | 0.16 | 1.68 | 2.63 | 7.12 | 1.58 |
| E2 2회 | 13.13 | 해당 없음 | 19.06 | 0.41 | 2.14 | 2.74 | 6.98 | -1.53 |
| E2-mov 1회 | 20.15 | 해당 없음 | 36.72 | 1.02 | 5.08 | 4.95 | 9.75 | 17.29 |
| E2-hm1 1회 | 13.94 | 해당 없음 | 21.47 | 0.71 | -1.55 | 3.41 | 6.28 | -1.82 |
| E2-hm1s 1회 | 13.92 | 해당 없음 | 22.02 | 0.64 | 1.27 | 4.89 | 5.80 | 1.57 |
| E2-scan 1회 | 13.85 | 해당 없음 | 24.18 | 0.20 | 2.34 | 1.41 | 7.16 | 1.78 |
| E2-bp 1회 | 13.55 | 해당 없음 | 22.02 | 0.48 | 1.90 | 1.47 | 5.99 | -0.42 |
| E2-opt 1회 | 13.81 | 해당 없음 | 20.33 | 0.35 | 2.71 | 1.70 | 5.94 | -2.34 |
| E2-opt 2회 | 13.09 | 해당 없음 | 22.14 | -0.01 | 1.65 | 3.71 | 6.87 | -2.92 |

### VM별 두 회차 tax 반복 폭 (%p)

| 조건 | Hugo | Laravel | Tokio | Fluentd | fmt | PhpSpreadsheet | Preact | FPM |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| E2 | 0.60 | 해당 없음 | 4.61 | 0.25 | 0.46 | 0.11 | 0.14 | 3.11 |
| E2-opt | 0.73 | 해당 없음 | 1.81 | 0.36 | 1.06 | 2.01 | 0.93 | 0.58 |

Laravel은 DRAM에서 무거운 명령이 0개였다. VM별 가중치와 제외 수는 CSV에 있다. [VM별 원장](vms.csv)

</details>

## host 메모리와 공유 daemon 대기

기본 → 방법 2에서 fleet 평균 DRAM은 **4.957 → 4.679 GiB**, fleet CXL은 **1.985 → 2.720 GiB**였다. host 전체 CXL은 10.377 → 10.583 GiB로 차이가 0.206 GiB다. host 전체에는 이 VM들 외의 메모리와 파일 캐시도 들어간다. 기본 E2의 host 전체 CXL 반복 폭만 1.082 GiB여서 fleet 점유에는 memfd별 표가 직접적인 근거다. [시간 평균](fleet.csv)

### 8개 VM의 host DRAM 평균 상주량 (GiB)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 18.965 | — | — |
| E2 | 4.957 | 4.950 | 0.006 |
| E2-mov | 4.679 | — | — |
| E2-hm1 | 5.015 | — | — |
| E2-hm1s | 4.996 | — | — |
| E2-scan | 4.965 | — | — |
| E2-bp | 4.958 | — | — |
| E2-opt | 4.954 | 4.949 | 0.005 |

### 8개 VM의 host CXL 평균 상주량 (GiB)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.000 | — | — |
| E2 | 1.985 | 2.044 | 0.060 |
| E2-mov | 2.720 | — | — |
| E2-hm1 | 1.989 | — | — |
| E2-hm1s | 1.978 | — | — |
| E2-scan | 1.843 | — | — |
| E2-bp | 2.006 | — | — |
| E2-opt | 1.817 | 1.806 | 0.010 |

<details>
<summary>host 전체의 DRAM·CXL 사용량</summary>

### host 전체 DRAM 평균 사용량 (GiB)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 111.363 | — | — |
| E2 | 97.865 | 98.514 | 0.649 |
| E2-mov | 97.780 | — | — |
| E2-hm1 | 98.272 | — | — |
| E2-hm1s | 98.410 | — | — |
| E2-scan | 98.682 | — | — |
| E2-bp | 98.461 | — | — |
| E2-opt | 97.765 | 98.070 | 0.305 |

### host 전체 CXL 평균 사용량 (GiB)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 9.223 | — | — |
| E2 | 10.377 | 9.294 | 1.082 |
| E2-mov | 10.583 | — | — |
| E2-hm1 | 9.170 | — | — |
| E2-hm1s | 9.162 | — | — |
| E2-scan | 9.319 | — | — |
| E2-bp | 9.299 | — | — |
| E2-opt | 10.973 | 9.250 | 1.723 |

</details>

### DSA 제출부터 완료까지 누적 대기 (초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.000 | — | — |
| E2 | 4.515 | 4.313 | 0.202 |
| E2-mov | 4.425 | — | — |
| E2-hm1 | 4.485 | — | — |
| E2-hm1s | 4.405 | — | — |
| E2-scan | 4.451 | — | — |
| E2-bp | 4.836 | — | — |
| E2-opt | 4.701 | 4.574 | 0.127 |

### VM 사이 COPY 서비스 순서 누적 대기 (초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 해당 없음 | — | — |
| E2 | 0.0577 | 0.0593 | 0.0016 |
| E2-mov | 0.0476 | — | — |
| E2-hm1 | 0.0488 | — | — |
| E2-hm1s | 0.0327 | — | — |
| E2-scan | 0.0640 | — | — |
| E2-bp | 0.0810 | — | — |
| E2-opt | 0.0680 | 0.0883 | 0.0203 |

공유 daemon에서 동시에 대기한 VM은 회차별 최대 3–4대였다. E2-opt의 COPY 대기는 0.0680·0.0883초, 기본 E2는 0.0577·0.0593초였다. 결합 조건에서 기한 우선권을 적용한 quantum은 79개(1회차)였다. 이 두 실측에서 COPY 대기가 줄어든 효과는 관측되지 않았다. [VM별 COPY 대기·p95·최대](vms.csv) · [fleet 대기와 혼합 batch](fleet.csv)

## vCPU 경계 누락과 검증 처리

**DRAM의 두 빈칸은 Preact VM 한 대의 같은 마지막 경계에서 나왔다.** replay vCPU는 각 VM에서 4개 thread의 ready → 마지막 명령 end 누적 실행시간 차분이다. 대체 경계는 같은 명령의 post-demote다. DRAM vm-06의 마지막 명령 47에서는 QEMU 종료로 end·post-demote·complete의 thread 집합이 모두 비었다. 다른 7대의 정확한 합은 757.50642 core-초다. 이 VM에서는 end marker보다 **0.060428 ms 앞선 100 Hz** thread 표본 4개로만 **218.99 core-초**를 추정할 수 있다. fleet replay vCPU 추정은 **976.49642 core-초**이며 DRAM의 daemon·host 이동 CPU가 0이어서 관측 host CPU 추정도 같다. 실측 두 열은 결측으로 보존하고 각각의 `_est` 열에만 추정값을 두었다. [Preact 마지막 경계와 tick](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/01-DRAM-r1/vm-06/result.json) · [VM별 추정과 시차](vms.csv)

**명시적 demotion의 vCPU 누락은 4구간이다.** E2-opt 1회차는 Hugo 명령 42·fmt 명령 45의 마지막 post-demote에서 thread를 읽지 못해 **335/337**, 실측 부분합 **1.53336 core-초**다. E2-bp와 E2-scan은 각각 Hugo 명령 42의 마지막 post-demote가 비어 **336/337**, 부분합 **2.13825·1.45506 core-초**다. 이 네 경우 모두 command end는 남았다. 원장의 페이지 수와 guest demotion CPU는 해당 호출에서도 기록됐다. [Hugo의 결합 조건 경계](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/02-E2-opt-r1/vm-00/result.json) · [fmt의 결합 조건 경계](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/02-E2-opt-r1/vm-04/result.json) · [VM별 커버리지](vms.csv)

`vcpu_step_core_s`는 읽은 구간의 부분합이고 `vcpu_step_sampled_intervals`가 그 개수다. `vcpu_step_all_core_s`는 양 끝이 있는 모든 구간의 합을 구할 수 있을 때만 채웠다. 회차 간 같은 범위인 ready → 마지막 명령 end 안에서는 명령 후 demotion 조건마다 **329/329**구간(337개 중 VM별 마지막 8개 제외)이 온전히 남았다. 방법 1의 명령 전 demotion은 pre-handoff → handoff-demoted **32/32**구간이 모두 들어간다. 아래 표는 이 범위의 실측이고, DRAM은 demotion 0회다. [부분합·전체합·구간 수](fleet.csv)

### 마지막 명령 end까지의 demotion 구간 vCPU (core-초)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 0.000 | — | — |
| E2 | 2.126 | 2.385 | 0.259 |
| E2-mov | 6.099 | — | — |
| E2-hm1 | 1.159 | — | — |
| E2-hm1s | 1.254 | — | — |
| E2-scan | 1.442 | — | — |
| E2-bp | 2.098 | — | — |
| E2-opt | 1.513 | 1.356 | 0.157 |

### replay vCPU (core-초, 실측)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 미측정 | — | — |
| E2 | 1,087.721 | 1,081.835 | 5.886 |
| E2-mov | 1,169.820 | — | — |
| E2-hm1 | 1,083.468 | — | — |
| E2-hm1s | 1,082.299 | — | — |
| E2-scan | 1,084.365 | — | — |
| E2-bp | 1,083.603 | — | — |
| E2-opt | 1,082.652 | 1,081.012 | 1.639 |

### 관측 host CPU (core-초, 실측)

| 조건 | 1회차 | 2회차 | 반복 폭 |
|---|---:|---:|---:|
| DRAM | 미측정 | — | — |
| E2 | 1,095.803 | 1,089.795 | 6.008 |
| E2-mov | 1,178.200 | — | — |
| E2-hm1 | 1,104.545 | — | — |
| E2-hm1s | 1,102.834 | — | — |
| E2-scan | 1,092.316 | — | — |
| E2-bp | 1,091.891 | — | — |
| E2-opt | 1,091.128 | 1,089.191 | 1.937 |

## 재현

47n의 `analyze.py`를 재사용했다. 이 사본은 설계 배치를 기본 입력으로 삼고, 완료된 방법 1의 **명령 전** demotion 64개를 원장에 담는다. 일반 조건의 `file_before/after`는 명령 종료 전후의 demotion을 감싼다. 방법 1에는 이 시각이 맞지 않아 해당 칸을 비웠다. 부팅 주소·bitmap 대조와 손익분기 분자·분모도 CSV로 재생성한다. 공유 분석기의 로컬 커밋은 `9bff59a`다. COPY 합과 별개로 populate·재사용 합을 검증했다. 이번 캠페인의 원본 CSV 6개와 이전 배치의 fleet·VM CSV는 재생성 후 바이트 단위로 일치했다. [분석 스크립트](analyze.py) · [공유 분석기](/home/ijkim/agent-sandbox-cxl-wt/47m/experiments/pv-demote/fleetreport.py) · [boot 예약량](boot-reservations.csv) · [손익분기](break-even.csv)

```bash
cd /home/ijkim/agent-sandbox-cxl-latest/docs/results/multivm-e2-layout-20261127
nice -n 19 taskset -c 0-8,64-72 numactl --membind=0 python3 analyze.py
```

기본 실행은 보존된 자료로 CSV를 쓰고 **10/10 fleet 완료**와 네 회차의 계측 누락을 알린다. 같은 명령에 `--strict`를 붙이면 CSV를 쓴 뒤 누락 때문에 종료 코드 1을 반환한다. 이 처리로 표본이 사라진 구간과 재생 자체의 완료를 각각 확인할 수 있다. [실행 당시 검증 출력](/Serverless/agent-sandbox-cxl/wt47/47m/root-run-layout-0934.log) · [원본 fleet별 분석](/Serverless/agent-sandbox-cxl/wt47/47m/runs/run-20261127T093412Z-DBI0/analysis/fleet.csv)
