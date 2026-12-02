# step 끝 demotion과 promotion: 25개 trace 비교 (2026-11-25~26)

**질문.** guest kernel이 step(명령 하나)이 끝날 때마다 node 0을 비우는 경우를 본다. 비운다는 것은 node 0의 page를 CXL node 1로 옮기는 것(demotion)이다. 이때 다음 세 가지를 쟀다.

- DRAM을 얼마나 아끼는가.
- 무거운 명령은 얼마나 느려지는가.
- 옮긴 page를 다시 DRAM으로 되돌리면(promotion) 나아지는가.

복사를 host의 DSA(Intel Data Streaming Accelerator, 메모리 복사 전용 장치)에 맡기면 CPU를 얼마나 아끼는지도 쟀다.

**용어.**
- **node 0:** guest가 보는 DRAM node다. vCPU가 모두 여기에 있다.
- **node 1:** CPU가 없는 CXL node다. host CXL node 2에 놓인다.
- **무거운 명령:** 전부 DRAM일 때 guest CPU를 1초 이상 쓴 명령이다.
- **tax:** 무거운 명령의 wall 시간을 DRAM 기준 run과 비교해 CPU 시간으로 가중한 slowdown이다. 기준 run과 종료 코드가 다른 명령과 timeout 난 명령은 뺐다.

## 요약

> **11-26 추가.** 아래 1~6은 promotion 일부를 끈 상태의 결과다. `read()` page cache promotion과 mmap file promotion(새 patch 0005)을 켜고 A와 C를 다시 쟀다.
>
> - C의 자동 promotion은 1.9 GiB에서 49.6 GiB로 늘었다(실측).
> - 무거운 명령은 여전히 A 대비 +2.9%, tokio-6603을 빼면 +1.0%였다(계산).
> - DRAM은 A보다 36% 덜 썼다(계산).
>
> 자세한 내용은 "11-26 다시 측정" 절에 있다.

25개 trace를 node 0 크기 45가지와 조건 7개로 한 번씩 돌렸다. 모두 315회이고, 따로 DRAM 기준 run 25회를 돌렸다(실측).

1. **DRAM을 크게 아끼는 것은 step 끝 demotion만 하는 두 조건(B, C)이다.**
   - guest가 node 0에서 쓴 메모리의 시간 평균(VM 하나당)은 다음과 같다(계산).

     | 조건 | node 0 시간 평균 |
     |---|---|
     | 모두 DRAM | 0.609 GiB |
     | 자동 tiering만(A) | 0.404 GiB |
     | demotion + DSA 복사(C) | 0.238 GiB |

   - C는 A보다 41%, 모두 DRAM보다 61% 적다.
   - LLM 대기 동안에는 A 0.232 GiB가 C 0.062 GiB로 73% 준다.
2. **무거운 명령은 어느 조건도 A보다 빠르지 않았다.**
   - 같은 설정의 A 대비 CPU 가중 slowdown은 C +2.7%, P-sync +3.1%, P-bg-cpu +3.8%, P-sync-cpu +4.2%, B +4.4%, P-bg +7.8%다(계산).
   - 이 차이는 대부분 tokio-6603 한 trace에서 나왔다. 이 trace는 DRAM에서도 `cargo test` 시간이 35~45초로 흔들렸다(11-24 실측).
   - tokio-6603을 빼면 A 대비 +0.5~+1.9%다. P-bg만 +3.2%다(계산).
   - 설정별 중앙값은 B −0.1%, C −0.3%다.
   - 조건마다 한 번씩만 돌렸으므로, 이전 반복 측정에서 본 ±5% 흔들림 안의 차이다(해석).
3. **promotion으로 되돌리는 조건(P로 시작)은 이득이 없었다.**
   - 옮긴 양이 B·C의 16배다. 45개 설정 합계로 내린 양이 460~490 GiB, 되돌린 양이 440~480 GiB다. B·C는 29 GiB만 내렸다(실측).
   - 같은 LLM 대기 안에 되돌리는 조건(P-sync)은 대기 중 node 0이 0.193 GiB로, A의 0.232 GiB와 비슷했다. DRAM 절약이 거의 남지 않는다.
   - 되돌린 page가 node 0을 다시 채우므로, 무거운 명령의 새 할당은 A보다 더 많이 CXL로 밀렸다. 합계는 A 58.4 GiB, P-sync 72.1 GiB, P-bg 77.9 GiB다(실측, 4번의 `numa_miss`).
   - 다음 명령과 동시에 되돌리는 조건(P-bg)은 가장 느렸다. A보다 빠른 설정이 43개 중 6개뿐이었다.
   - 명령 시작이 1초 넘게 늦어진 횟수는 P-sync 36번, P-bg 31번이었다. B와 C는 각각 1번이었다(실측, 명령 시작 2,836번 중).
4. **step 끝 demotion은 새 할당이 CXL로 밀리는 양을 줄였지만, 속도 이득으로 이어지지 않았다.**
   - 밀린 양은 node 0에 할당하려다 node 1에서 받은 양(guest `/proc/vmstat`의 `numa_miss`)이다. anon과 page cache가 모두 들어간다. 무거운 명령에서 잰 합계다(실측).

     | node 0 크기 | A | B | C | P-sync |
     |---|---|---|---|---|
     | 무거운 명령 최대 사용량의 0.5배 (20개 설정) | 46.8 GiB | 35.7 GiB | 41.9 GiB | 60.4 GiB |
     | 1.0배 (23개 설정) | 11.6 GiB | 5.6 GiB | 5.1 GiB | 11.7 GiB |

   - 무거운 명령 시작 때 node 0의 빈 공간은 평균 507 MiB(A)에서 724 MiB(C)로 늘었다(실측).
   - 1.0배에서는 C가 밀린 양을 절반 넘게(−56%) 줄였다. 그런데도 A보다 빠르지 않았다. tokio-6603을 빼고 C는 A 대비 +1.9%, 중앙값 +0.7%다(계산).
   - 0.5배에서는 무거운 명령이 node 0보다 많이 쓰므로, 비워 두어도 대부분 밀린다(−11%). tokio-6603을 빼고 C는 A 대비 +1.3%, 중앙값 −1.6%다(계산).
   - 처음 정리 때는 "node 0이 작을 때 C가 A만큼 빠르고 클 때 느리다"고 적었다(0.5배 +0.7%, 1.0배 +4.7%). 그 차이는 대부분 1.0배 쪽 tokio-6603(+28.8%)에서 나왔다. 빼면 두 크기 모두 ±2% 안이다(계산).
   - **해석:** 비운 page 가운데 다음 명령이 다시 쓰는 것이 CXL에 가 있어서, 새 할당이 DRAM에 들어간 이득을 상쇄하는 것으로 보인다. 이 가설은 아직 직접 재지 않았다.
5. **DSA는 CPU를 덜 쓰지만, 이 경로에서는 CPU 복사보다 느렸다.**
   - 1 GiB를 옮기는 데 드는 CPU(계산)
     - DSA: guest kernel 0.18 core-s와 host 복사 daemon 0.10 core-s를 더해 0.28 core-s다.
     - guest CPU 복사: 0.66 core-s다.
   - 1 GiB당 경과 시간(계산)

     | 방향 | DSA | CPU 복사 |
     |---|---|---|
     | demotion | 1.00 s | 0.83 s |
     | promotion | 0.83 s | 0.56 s |

   - 11-24 단독 측정에서 DSA는 1 GiB를 CXL→DRAM 105 ms, DRAM→CXL 271 ms에 옮겼다(실측). 이번 경로는 그보다 4~8배 느리다(계산). page 단위 처리와 요청 왕복 때문으로 보인다(해석). step당 옮긴 양의 중앙값은 68 MiB였다(실측).
   - DSA가 느린 탓에 P-sync의 늦은 시작이 CPU 복사판보다 많다(1초 초과 36번 대 9번). P-bg도 다음 명령과 겹친 시간이 더 길다(126초 대 81초, 실측).
6. **측정은 정상이었다(실측).**
   - 315회 모두 다른 VM이 같이 돌지 않았다.
   - DSA 경로의 fallback과 오류는 0이었다.
   - guest log에 segfault, ext4 오류, OOM이 없었다.

## 조건

모든 조건에서 guest kernel `numa_balancing=2`(memory tiering 모드)를 켜고, page cache promotion은 껐다. kernel(sha256 37d60f5c…)은 모든 조건에서 같다.

| 표기 | step 끝 | 다음 명령 전후 | 복사 |
|---|---|---|---|
| A | 아무것도 안 함 | kernel 자동 tiering | guest CPU |
| B | node 0 전부 demotion | kernel 자동 tiering | guest CPU |
| C | node 0 전부 demotion | kernel 자동 tiering | host DSA |
| P-sync-cpu | demotion 뒤 같은 LLM 대기 안에서 내린 page를 되돌림 | 늦으면 다음 명령이 늦게 시작 | guest CPU |
| P-sync | 같음 | 같음 | host DSA |
| P-bg-cpu | demotion | 다음 명령 시작과 함께 별도 guest process가 되돌림 | guest CPU |
| P-bg | 같음 | 같음 | host DSA |

## 방법

- **장소와 시간:** bud05, 2026-11-25 10:50 ~ 11-26 02:42 UTC.
  - lock을 1시간 잡고 5분 놓는 방식으로 돌았다.
  - 첫 1시간(10:50~11:52)은 재생기(`tier.py`)의 이전 판(sha 7f49f6e1)으로 돌았다. 그 뒤에 바꾼 것은 다른 VM이 겹친 run을 다시 돌리는 queue 규칙 하나뿐이다. 실제로 다시 돈 run은 없었다.
- **VM:** 한 번에 하나만 돌렸고, 조건 순서는 무작위다.
  - vCPU 8개(host CPU 20–27), VMM 28–29, 복사 daemon 30이다. CPU와 DRAM은 모두 host NUMA 0이다.
  - VM 크기는 trace마다 1~8 GiB다.
- **trace 25개**
  - SWE 19개(Java·Go·Rust·C·C++·JS·PHP·Ruby)
  - Python RL 5개(이름 끝에 번호가 붙은 것)
  - 코드 인터프리터 1개(ci-retool40)
- **node 0 크기:** 먼저 DRAM 기준 run에서 무거운 명령이 node 0에 쓴 최대(anon + page cache)를 쟀다. 그 값의 0.5배와 1.0배를 8 MiB 단위로 올림하고, 128 MiB보다 작으면 128 MiB로 했다(`pv40-core.json`).
  - 두 크기가 같아진 5개 trace는 하나만 돌았다. 그래서 설정은 45개다.
  - 무거운 명령이 없는 2개 설정(networkx, laravel)은 tax 계산에서 빠져 43개가 남는다.
- **재생:** 기록된 명령을 순서대로 실행했다(open-loop). LLM 대기는 기록값을 2초로 잘랐다. 명령 timeout은 900초다.
- **메모리:** node별 MemTotal − MemFree(guest kernel 메모리 포함)를 표본으로 재고, 선형 보간해 적분했다. "대기 중"은 명령 종료부터 다음 명령 시작까지이고, demotion과 promotion 시간이 여기에 들어간다.
- **늦은 시작:** 계획한 시작 시각보다 실제 시작이 늦은 정도다(`out/schedule.tsv`). 10 ms 미만은 sleep 깨어남 지연이라 세지 않았다.

## 표 1. 조건별 결과 (45개 설정 합산)

| 조건 | tax (DRAM 기준 대비) | A 대비 | A 대비 중앙값 | A보다 빠른 설정 | node 0 평균: 전체 / 대기 / 명령 (GiB) | node 1 평균 (GiB) | 내림 / 되돌림 (GiB) | 복사 CPU: guest / host (core-s) | 1초 넘게 늦은 시작 |
|---|---|---|---|---|---|---|---|---|---|
| 모두 DRAM | 0 | | | | 0.609 / 0.377 / 1.392 | 0 | 0 / 0 | 0 / 0 | 0 |
| A | +6.6% | 0 | | | 0.404 / 0.232 / 0.954 | 0.211 | 0 / 0 | 0 / 0 | 0 |
| B | +10.7% | +4.4% | −0.1% | 22/43 | 0.247 / 0.062 / 0.819 | 0.377 | 29.0 / 0 | 30.2 / 0 | 1 |
| C | +9.2% | +2.7% | −0.3% | 23/43 | 0.238 / 0.062 / 0.789 | 0.369 | 29.5 / 0 | 9.9 / 4.0 | 1 |
| P-sync-cpu | +10.5% | +4.2% | +0.2% | 19/43 | 0.387 / 0.190 / 1.002 | 0.272 | 464.0 / 457.7 | 609.8 / 0 | 9 |
| P-sync | +9.6% | +3.1% | +0.8% | 13/43 | 0.386 / 0.193 / 0.994 | 0.278 | 488.2 / 481.4 | 176.1 / 98.6 | 36 |
| P-bg-cpu | +10.5% | +3.8% | +2.0% | 11/43 | 0.302 / 0.093 / 0.940 | 0.339 | 457.8 / 435.9 | 600.6 / 0 | 7 |
| P-bg | +14.2% | +7.8% | +3.9% | 6/43 | 0.333 / 0.109 / 0.994 | 0.347 | 486.3 / 463.3 | 182.5 / 96.8 | 31 |

- tax 열과 A 대비 열은 무거운 명령 약 315개를 모두 모아 CPU로 가중한 값이다. 중앙값은 설정별 값의 중앙값이다. 모두 계산이다.
- 메모리는 45개 설정의 시간 가중 평균이다(계산). DRAM 기준 run은 설정 수만큼 세었다.
- 내림·되돌림 양, 복사 CPU, 늦은 시작은 실측 합계다.
- 그 밖의 실측 합계
  - kernel 자동 promotion: A 3.9 GiB, B 3.0 GiB, C 1.9 GiB.
  - kswapd demotion: A 19.4 GiB, B 13.7 GiB, C 10.2 GiB. step 끝 demotion이 kswapd 일 일부를 대신했다(해석).
  - P 조건에서 되돌리기 전에 이미 해제된 page: 6.3~8.9 GiB.
  - 되돌릴 자리가 없어 멈춘 횟수: 29~74번.
- **step당 demotion(실측)**
  - B·C: 옮긴 양의 중앙값 0.1 MiB, p90 5 MiB, 최대 6.2 GiB. 시간의 중앙값 1.2~1.7 ms, p99 155~174 ms, 최대 4.3~6.1 s.
  - P 조건: 중앙값 68~73 MiB, p90 354~411 MiB. 시간의 중앙값 62~76 ms, p99 1.1~1.5 s.
  - P 조건은 매 step 되돌린 것을 다시 내리기 때문에 B·C보다 양이 많다.

## 표 2. node 0 크기별 (A 대비, CPU 가중 / 설정별 중앙값 / A보다 빠른 설정)

| 조건 | 0.5배 (20개 설정) | 1.0배 (23개 설정) |
|---|---|---|
| A의 tax | +11.1% | +2.2% |
| B | +3.2% / −1.1% / 12 | +5.5% / +0.7% / 10 |
| C | +0.7% / −1.9% / 13 | +4.7% / +0.9% / 10 |
| P-sync-cpu | +3.0% / +0.2% / 9 | +5.4% / +0.2% / 10 |
| P-sync | +2.5% / +2.0% / 3 | +3.8% / +0.1% / 10 |
| P-bg-cpu | +3.9% / +2.0% / 7 | +3.7% / +2.0% / 4 |
| P-bg | +7.5% / +6.0% / 2 | +8.1% / +3.0% / 4 |
| node 0 시간 평균 A → C | 0.319 → 0.210 GiB | 0.482 → 0.264 GiB |

모두 계산이다. 128 MiB 하나만 돈 5개 trace는 1.0배 쪽에 넣었다. tokio-6603을 빼면 C는 0.5배 +1.3%, 1.0배 +1.9%다. B는 0.5배 −0.6%, 1.0배 +2.5%다(`report-without-tokio-6603.txt`).

## 표 3. trace별 A 대비 (CPU 가중, 계산)

무거운 명령 CPU 비중이 큰 순서다. 전체는 `tax-runs.csv`의 `vs_A` 열에 있다.

| trace (node 0 MiB) | CPU 비중 | A의 tax | B | C | P-sync-cpu | P-sync | P-bg-cpu | P-bg |
|---|---|---|---|---|---|---|---|---|
| druid (2568) | 8.4% | +1.4% | −0.6 | +0.5 | −2.9 | −1.4 | −2.4 | +0.5 |
| druid (1288) | 8.4% | +12.4% | −4.4 | −3.5 | −1.7 | +0.4 | −1.0 | +1.2 |
| javaparser (864) | 7.2% | +15.5% | +2.1 | +1.0 | +1.4 | −1.1 | +4.9 | −0.3 |
| javaparser (432) | 7.2% | +26.0% | −2.1 | +7.8 | +1.3 | +2.9 | +2.3 | −1.9 |
| fmt (2080) | 7.1% | +1.7% | −0.2 | −0.5 | −0.6 | +0.1 | +0.1 | +0.4 |
| fmt (1040) | 7.1% | +6.9% | +0.7 | +3.1 | +0.3 | +0.9 | −0.2 | +0.9 |
| tokio-6603 (7336) | 5.4% | −11.6% | +31.3 | +28.8 | +52.8 | +36.6 | +14.6 | +56.4 |
| tokio-6603 (3672) | 5.4% | +2.3% | +34.2 | −4.7 | +17.1 | +0.2 | +25.1 | +35.9 |
| lucene (2432) | 5.0% | +0.1% | +12.4 | +6.8 | +0.1 | +2.4 | +10.6 | +3.9 |
| lucene (1216) | 5.0% | +8.2% | +5.9 | +3.2 | +10.7 | +8.1 | +1.9 | +16.5 |
| hugo (1536) | 3.9% | +10.2% | +2.4 | +2.5 | +0.4 | +6.0 | +2.9 | +10.3 |

- tokio-6603 7336 MiB에서는 A가 DRAM 기준보다 11.6% 빨랐다. P 조건 넷은 명령 중 node 1 사용이 0.27~0.37 GiB로 A(0.24 GiB)와 비슷했는데도 A보다 15~56% 느렸다(실측 사용량, 계산 slowdown). 그래서 이 trace의 차이는 CXL보다 회차 사이 흔들림으로 보인다(해석).
- tokio-6603을 뺀 41개 설정에서 A 대비 값(계산, `report-without-tokio-6603.txt`)
  - B +0.9%, C +1.6%
  - P-sync-cpu +0.5%, P-sync +1.3%
  - P-bg-cpu +1.9%, P-bg +3.2%

## 11-26 다시 측정: 자연 promotion을 모두 켠 C

**왜 다시 쟀나.** 위 캠페인의 C는 제안 설계를 반만 시험했다. step 끝에 비운 것은 대부분 page cache였다. 그런데 guest kernel은 그것을 다시 올릴 수 없었다.

- `read()`로 읽는 page cache의 promotion(patch 0003)은 꺼 두었다.
- 프로그램과 library처럼 mmap으로 매핑한 file page는 NUMA balancing이 처음부터 다루지 않는다. 막는 곳은 세 군데다.
  - 읽기 전용 file mapping은 검사하지 않는다(`task_numa_work`).
  - 여러 process가 공유하는 page에는 표시를 하지 않는다(`change_pte_range`).
  - 공유된 실행 page는 옮기지 않는다(`migrate_misplaced_folio_check`).

**고친 것.** guest kernel patch 0005(`mapfile/0005-mm-promote-mapped-file.patch`)를 새로 만들었다. 스위치 `/sys/kernel/mm/numa/mapfile_promotion` 하나로 켜고 끄며, 끄면 이전 kernel과 동작이 같다.

1. **매핑할 때 올린다.** 명령마다 새 shell이 뜨므로, step이 끝나면 프로그램 page는 매핑이 풀린 page cache로 남는다. 다음 명령이 이를 다시 매핑할 때 read fault가 난다. kernel은 이때 주변 64 KiB를 한꺼번에 매핑한다(fault-around).
   - 그 범위에서 다음 page를 매핑 직전에 node 0으로 옮긴다.
     - node 1에 있다.
     - 아무도 매핑하지 않았다.
     - 깨끗하다(dirty가 아니다).
   - 복사는 guest CPU가 fault 경로에서 동기로 한다.
   - node 0 여유 기준은 기존 promotion과 같다.
2. **오래 사는 process가 이미 매핑한 page**는 위 세 제한을 풀어 NUMA balancing이 다루게 했다.

kernel 41 = kernel 40(patch 0001~0004) + 0005다. bzImage sha256은 06589fb6…다.

**조건.** A와 C 두 조건을 25개 trace, 45개 설정으로 한 번씩 돌렸다. 모두 90회다.

- 두 조건 모두 `read()` page cache promotion과 mmap file promotion을 켰다. 나머지 설정은 위와 같다.
- DRAM 기준 run은 위 캠페인 것을 썼다.
- 이 표에서는 위 캠페인을 "끔", 이번 측정을 "켬"으로 적는다.

### 결과 (45개 설정 합산)

| | 끔 A | 끔 C | 켬 A | 켬 C |
|---|---|---|---|---|
| tax (DRAM 기준 대비) | +6.6% | +9.2% | +6.5% | +9.6% |
| C의 A 대비 (CPU 가중 / 설정별 중앙값 / A보다 빠른 설정) | | +2.7% / −0.3% / 23 | | +2.9% / +0.2% / 21 |
| 같은 값, tokio-6603 제외 (41개 설정) | | +1.6% / −0.3% / 22 | | +1.0% / −0.1% / 21 |
| node 0 시간 평균: 전체 / 대기 / 명령 (GiB) | 0.404 / 0.232 / 0.954 | 0.238 / 0.062 / 0.789 | 0.412 / 0.232 / 0.988 | 0.262 / 0.062 / 0.881 |
| node 1 시간 평균: 전체 / 명령 (GiB) | 0.211 / 0.439 | 0.369 / 0.615 | 0.208 / 0.421 | 0.363 / 0.564 |
| step 끝 demotion (GiB) | 0 | 29.5 | 0 | 72.0 |
| 자동 promotion (GiB) | 3.9 | 1.9 | 11.4 | 49.6 |
| ㄴ mmap file, 매핑할 때 | | | 7.3 | 38.7 |
| ㄴ `read()` page cache | | | 1.7 | 9.2 |
| kswapd demotion (GiB) | 19.4 | 10.2 | 34.4 | 17.5 |
| step 끝 demotion CPU: guest / host DSA daemon (core-s) | | 9.9 / 4.0 | | 17.4 / 10.0 |
| step당 demotion 시간: 중앙값 / p99 | | 1.7 / 174 ms | | 6.2 / 333 ms |
| 1초 넘게 늦은 시작 (2,836번 중) | 0 | 1 | 0 | 2 |

- tax와 A 대비 값, 메모리 평균은 계산이다. 양, CPU, 늦은 시작은 실측 합계다.
- 늦은 시작 2번은 모두 tokio-6603에서 나왔다. 6 GiB를 비우는 데 5.9초가 걸렸다(실측).
- node 0 크기별 C의 A 대비 값(CPU 가중, 계산)
  - 끔: 0.5배 +0.7%, 1.0배 +4.7%. tokio-6603을 빼면 +1.3%, +1.9%다.
  - 켬: 0.5배 +2.0%, 1.0배 +3.8%. tokio-6603을 빼면 +1.0%, +0.9%다.
- 측정 상태(실측)
  - 90회 모두 다른 VM 없이 돌았다.
  - DSA fallback과 오류는 0이었다.
  - DRAM 기준과 종료 코드가 달라 빠진 명령은 5,762개 중 2개다. 끔에서는 1개였다.
  - guest log에 새 BUG, WARNING, segfault, ext4 오류, OOM이 없었다.
  - kernel 40부터 있던 경고는 20회에서 나왔다. kswapd가 DSA 복사 작업(`pv_copy_workfn`)을 기다리는 workqueue 경고다.

### 무거운 명령의 node 1 page (tokio-6603 제외, 명령 CPU로 가중한 명령당 평균, 실측)

| | 끔 A | 끔 C | 켬 A | 켬 C |
|---|---|---|---|---|
| node 1 page cache: 시작 → 끝 (MiB) | 138 → 291 | 362 → 448 | 139 → 308 | 365 → 369 |
| node 1 anon: 시작 → 끝 (MiB) | 0 → 20 | 8 → 28 | 0 → 25 | 8 → 25 |
| 명령 중 promotion (MiB) | 116 | 64 | 140 | 208 |
| node 0에 못 들어가고 node 1로 간 새 할당 `numa_miss` (MiB) | 762 | 697 | 511 | 576 |

출처는 `mapfile/heavy-pages.txt`이고, tokio-6603을 넣은 값도 함께 있다.

### 해석

- **promotion은 이제 실제로 돈다.**
  - C에서 자동 promotion이 1.9 GiB에서 49.6 GiB로 늘었다. 그중 38.7 GiB가 매핑할 때 올린 file page다(실측).
  - 무거운 명령 동안 node 1 page cache가 더 늘지 않는다(365 → 369 MiB).
  - 다만 명령 시작 때는 여전히 A보다 page cache가 226 MiB 더 CXL에 있다(실측 평균의 차). 처음 닿을 때 올리기 때문이다.
- **그래도 속도는 바뀌지 않았다.**
  - C의 A 대비 값은 +2.7%에서 +2.9%로, tokio-6603을 빼면 +1.6%에서 +1.0%로 바뀌었다(계산).
  - 한 번씩 돌린 측정에서 같은 A 조건의 설정별 tax가 두 캠페인 사이에 중앙값 3.0%p, p90 11%p 흔들렸다(계산). 이 차이는 그 흔들림 안에 있다.
  - 처음 닿을 때 CXL에서 읽어 복사하는 비용을 이미 내므로, 이득은 같은 page를 여러 번 쓸 때만 생긴다. 이것이 이유로 보인다(해석, 직접 재지 않았다).
- **DRAM 절약은 조금 줄었다.**
  - C의 node 0 시간 평균은 0.238 GiB에서 0.262 GiB가 되었다(계산). A보다 36%, 모두 DRAM보다 57% 적다.
  - 대기 중 값(0.062 GiB)은 그대로다. 올린 page가 명령 동안 DRAM을 쓰기 때문에 명령 중 값만 0.789 GiB에서 0.881 GiB로 늘었다.
- **비용은 늘었다.** 올린 page를 다음 step 끝에 다시 비우므로 다음이 함께 늘었다(실측).
  - step 끝 demotion 양: 2.4배
  - host DSA daemon CPU: 4.0 → 10.0 core-s
  - guest demotion CPU: 9.9 → 17.4 core-s
  - promotion 복사는 guest CPU가 하며 따로 재지 않았다. 11-24 단독 측정값인 CPU 1 thread의 CXL→DRAM 0.258 s/GiB를 쓰면 약 13 core-s다(계산). C의 명령 시간 1,679초와 비교하면 1% 미만이다.
- **정리(해석).**
  - 제안 설계는 promotion을 다 켠 상태에서도 무거운 명령을 A보다 ±2% 안에서 돌린다. DRAM은 A보다 36% 덜 쓴다.
  - 자연 promotion은 속도를 더 끌어올리지 못했다. step 끝 demotion의 속도 비용이 처음부터 작았기 때문이다.
  - A 자체의 tax(+6.5%)는 node 0 크기가 정한다. 0.5배에서 +8.7%, 1.0배에서 +4.3%다(계산).
- **read()만 켠 중간 단계**(`.local/runs/pv40pc`)는 90회 중 28회에서 멈췄다. A와 C가 둘 다 있는 설정은 5개뿐이다. 그 5개에서 C의 A 대비 값은 끔 −0.7%, read()만 −0.0%, 켬 −0.5%였다(계산).

## 한계

- **제안 설계(C)의 "guest가 자연스럽게 promotion"은 반만 켜져 있었다.** (11-26에 다 켜고 다시 쟀다. 바로 위 절 참고.)
  - 제안 설계: step 끝에 host DSA가 node 0을 비운다. promotion은 guest의 NUMA balancing에 맡긴다.
  - 그런데 이 캠페인은 모든 조건에서 `read()` page cache promotion(guest kernel patch 0003)을 껐다.
  - C에서 명령이 시작할 때 node 1에 남은 것은 평균 page cache 306 MiB, anon 18 MiB였다(무거운 명령, 실측).
  - 기본 NUMA balancing은 `read()` page cache와 읽기 전용 file mapping(실행 파일, 공유 library)을 promotion하지 않는다(kernel `task_numa_work`).
  - 그래서 C에서 비운 page는 대부분 다시 DRAM으로 올라올 수 없었다. 자동 promotion은 1.9 GiB로, demotion한 29.5 GiB와 비교하면 작다(실측).
  - 11-26에 `read()` page cache promotion과 mmap file promotion(새 patch 0005)을 켜고 A와 C를 다시 돌았다. 속도는 그대로였다("11-26 다시 측정" 절).
- **반복이 없다.** 조건마다 한 번씩이고 DRAM 기준도 한 번이다. 이전 반복 측정의 회차 사이 흔들림(±5%)보다 작은 차이는 가릴 수 없다. tokio-6603, lucene, druid, javaparser(CPU 비중 상위)를 A·C·P-sync로 3회씩 더 돌리면 순위를 확정할 수 있다.
- **LLM 대기를 2초로 잘랐다.** 실제 대기가 길면 다음 두 가지가 달라진다(해석).
  - P-sync의 늦은 시작은 줄어든다.
  - B·C가 대기 중에 비워 두는 DRAM은 더 오래 비어 있으므로 가치가 커진다.
- **VM을 하나씩 돌렸다.** 메모리 절약은 VM 하나의 평균이다. 비운 DRAM을 다른 VM이 실제로 가져다 쓰는 효과는 재지 않았다.
- **메모리는 MemTotal − MemFree다.** guest kernel 메모리가 들어가므로 anon + page cache보다 조금 크다.

## 파일

- `tax-runs.csv`, `tax-commands.csv`: 실행별·명령별 tax와 A 대비 값.
  - 만든 명령: `experiments/tier-ratio/pv_report.py .local/runs/pv40 --out …`
- `memory-summary.csv`: trace × 조건별 메모리 적분, 단계별 평균, 이동량, CPU, 늦은 시작.
  - 만든 명령: `/home/ijkim/agent-sandbox-cxl-wt/40/experiments/pv-demote/pvreport.py .local/runs/pv40 --out …`
  - 같은 명령이 만드는 `boundaries.csv`(8.6 MB, step별 경계값)는 넣지 않았다.
- `report.txt`, `report-without-tokio-6603.txt`: 위 표의 합산이다.
  - 만든 명령: `experiments/tier-ratio/pv_agg.py RUNS PLAN TAX_DIR SUMMARY_DIR [--exclude …]`
- `pv40-core.json`, `pv40-extra.json`, `pv40-dram.json`: queue 계획이다. 앞의 것은 A·C·P-sync·P-bg, 뒤의 것은 B·P-sync-cpu·P-bg-cpu, 마지막은 DRAM 기준이다.
- 원시 결과: bud05 `experiments/tier-ratio/.local/runs/pv40/`(Git 제외).
- `mapfile/`: 11-26 다시 측정(promotion 켬)의 같은 표, `0005-mm-promote-mapped-file.patch`, queue 계획 `pv41mf-main.json`, `heavy-pages.txt`.
  - 무거운 명령의 node 1 page 분석: `experiments/tier-ratio/pv_pages.py RUNS TAX_DIR [제외 trace]`
  - 측정: `experiments/tier-ratio/pv41-chain.sh`. kernel build → gson 파일럿과 자동 확인 → 90회. bud05에서 11-26 05:53~10:09 UTC에 돌았다.
  - 원시 결과: `.local/runs/pv41mf/`, kernel tree: `.local/kernel41/`(Git 제외).
