# 같은 DRAM에서 세 방식의 가중 slowdown (2026-12-01, bud05 한 대)

**표시**
- [실측]: 이 문서의 장비 실행에서 잰 값이다.
- [계산]: 실측 값을 더하거나 나눈 값이다.
- [추정]: 해석이다. 따로 재서 확인하지 않았다.

## 0. 답

**host DRAM을 VM끼리 나눠 쓰는 두 방식이 VM마다 똑같이 나눈 전통보다 가중 slowdown이 낮고, DRAM도 평균적으로 덜 쥐었다 [실측, 조건마다 1회].**
- 명령 시작 지연까지 넣으면 새 방식(안 쓴 것만 회수)이 가장 낮다.
- 명령 실행 시간만 보면 step(전부 회수)이 가장 낮다.
- step과 새 방식의 실행 시간 차이(2%)는 어제 같은 조건을 두 번 돌렸을 때의 차이(1~3%) 안에 있다.

가중 slowdown (DRAM만 실행 대비, 명령 시작 지연 포함):

| 조건 | 가중 slowdown |
|---|---:|
| 전통 | 1.634 |
| step | 1.568 |
| 새 방식 | 1.532 |

- 명령 실행 시간만 보면 전통 1.634, step 1.480, 새 방식 1.513이다.
- 시작 지연은 경계 처리가 끝나지 않아 다음 명령이 늦게 시작한 시간이다. 합계는 step 86.9초, 새 방식 18.8초, 전통 0초다. 같은 명령들의 DRAM만 실행 시간 합은 992초다.

host DRAM을 쥔 양 (GiB, 시간 평균). 세 조건 모두 상한은 16 GiB이다.

| 조건 | 시간 평균 | 최대 |
|---|---:|---:|
| 전통 | 7.13 | 9.60 |
| step | 4.47 | 13.76 |
| 새 방식 | 4.84 | 13.83 |

## 1. 조건 이름과 구성

- **DRAM만:** VM 메모리가 전부 host DRAM이다. slowdown의 기준이다.
- **전통:** VM마다 node 0(DRAM)을 1 GiB로 고정한다. 나머지는 node 1(CXL)이다. Linux tiering(`numa_balancing=2`, demotion 켬, HMAT 켬)에 맡긴다.
- **step:** host DRAM 예산 16 GiB를 VM 16대가 함께 쓴다.
  - 명령이 끝나면 node 0의 사용자 page를 전부 CXL로 내리고, 비운 자리를 balloon으로 host에 돌려준다.
  - 명령 중에 node 0 빈 자리가 32 MiB 아래로 내려가면 64 MiB씩 더 받는다. 예산이 없으면 거절되고, 새 할당은 node 1로 간다.
- **새 방식:** 같은 예산을 같은 규칙으로 받는다. 회수 시점만 다르다.
  - wait가 2초 이어지면, 지난 구간에 쓰이지 않은 node 0 page만 내리고 돌려준다.
  - wait가 30초 이어지면 나머지도 내린다.
  - 그 전에 다음 명령이 오면 처리를 건너뛴다.
- **guest가 보는 node 0 크기:** step과 새 방식에서는 256 MiB + 그 VM의 WSS다. 예산이 허락하는 만큼 쓸 수 있게 하려는 것이다.
- **가중 slowdown:** 모든 VM 명령 실행 시간의 합을, DRAM만 실행에서 같은 명령들의 실행 시간 합으로 나눈 값이다.
  - VM마다의 slowdown을, 각 VM이 DRAM만 실행에서 쓴 시간으로 가중 평균한 것과 같다.
  - 두 실행 모두에서 끝났고 종료 코드가 같은 명령만 센다. 이번에는 DRAM만 실행 명령 시간의 100%가 짝지어졌다.
  - LLM wait는 넣지 않는다.
- **구성** [실측]
  - bud05 한 대, NUMA 0(core 0–31)만 쓴다. bud04는 쓰지 않았다.
  - VM 16대: coding 4, RL 8, Terminal-Bench 4. 모두 실제 image이고 vCPU 8이다.
  - 끝난 세션 자리를 바로 다음 세션으로 채우며 600초 재생했다. LLM wait는 기록대로 재생했다.
  - CXL pool은 62 GiB다.

## 2. 왜 나눠 쓰는 쪽이 빠른가 [실측]

- **일하는 VM이 DRAM을 더 받는다.** 일하는 VM 메모리 가운데 CXL에 있는 몫은 전통 0.60, step 0.42, 새 방식 0.42다. node 0을 받지 못하고 CXL로 간 새 할당은 600초에 전통 60.4 GiB, step 28.8 GiB, 새 방식 30.1 GiB다.
- **쉬는 VM의 DRAM이 줄어든다.** 쉰 지 10초 넘은 VM들이 쥔 DRAM은 전통 1.54 GiB, step 0.57 GiB, 새 방식 0.57 GiB다(약 4.7대).
- **VM 종류별 가중 slowdown (실행 시간만)**

  | 조건 | coding | RL | Terminal-Bench |
  |---|---:|---:|---:|
  | 전통 | 1.053 | 2.056 | 1.011 |
  | step | 1.295 | 1.626 | 1.016 |
  | 새 방식 | 1.271 | 1.699 | 1.002 |

  - RL(큰 빌드, WSS 약 3 GiB)은 고정 1 GiB에서 가장 많이 느려졌다. 나눠 쓰면 이 손해가 준다.
  - 대신 coding은 느려졌다. 매 wait마다 DRAM을 돌려주고, 다시 필요할 때 예산이 RL에 가 있으면 거절되기 때문으로 보인다 [추정].
- **예산이 실제로 모자랐다.** 허락된 양의 최대가 16.5 GiB였다(시작할 때 잠깐 넘음). 거절은 600초에 step 12,349번, 새 방식 12,860번이었다. 거절은 VM이 20 ms마다 동기화할 때 세므로, 같은 부족이 여러 번 세어진다.

## 3. 비용 [실측]

- **명령 시작 지연:** step 86.9초, 새 방식 18.8초. step은 명령이 끝나자마자 처리하므로, 다음 명령이 빨리 오면 기다린다. 새 방식은 2초 뒤에 처리하고, 그 전에 명령이 오면 건너뛴다.
- **경계 처리 한 번의 guest 경과 시간:** step 223 ms(1,625번), 새 방식 275 ms(669번) [계산].
  - 대부분은 balloon으로 돌려주는 시간이다. guest balloon은 step 177초·새 방식 101초, host 반납은 step 129초·새 방식 74초였다.
  - 돌려준 양은 600초에 step 77 GiB, 새 방식 54 GiB다. 받았다가 돌려주기를 자주 되풀이한다.
- **host 데몬 CPU (600초):** DRAM만 8.6, 전통 49.9, step 53.8, 새 방식 52.8 core-초. 예산 기능이 더한 몫은 전통 대비 3~4 core-초다.
- **guest CPU (경계 처리):** step 2.4초, 새 방식 1.2초.

## 4. 한계

- 조건마다 1번씩만 돌렸다. step과 새 방식의 실행 시간 차이(2%)는 흔들림 안이다. 시작 지연을 넣은 차이(1.568과 1.532)도 한 번 측정이다.
- DRAM 상한은 VM당 1 GiB 한 단계만 쟀다.
- 반납이 느리다(경계 한 번에 0.2초대). 줄이면 step의 시작 지연과 coding의 손해가 줄 수 있다 [추정].
- file page promotion("쓴 것 올리기")은 넣지 않았다.

## 6. 다양한 trace, VM 32대 (12-01 06:28~07:16, bud05 한 대) [실측, 조건마다 1회]

**구성:** VM 32대, 서로 다른 image 21개, 명령 5,765개.
- coding 14대: 저장소 14개에서 하나씩
- RL 12대: fmtlib, gson, jq 과제에서 4대씩
- Terminal-Bench 6대: 과제 6개

DRAM 상한은 16 GiB이다.
- 전통: VM당 node 0을 512 MiB로 고정한다.
- step과 새 방식: host 공유 예산 16 GiB를 쓴다. guest가 보는 node 0은 256 MiB + DRAM만 실행에서 잰 WSS다.

나머지 설정은 1절과 같다.

**가중 slowdown (DRAM만 대비, 명령 시작 지연 포함)**

| 조건 | 가중 slowdown |
|---|---:|
| 전통 | 1.388 |
| step | 1.219 |
| 새 방식 | 1.231 |

- 실행 시간만 보면 전통 1.388, step 1.176, 새 방식 1.203이다. 시작 지연 합은 step 65초, 새 방식 41초다.
- VM 종류별 (실행 시간만):
  - coding: 1.295 / 1.141 / 1.152
  - RL: 1.926 / 1.397 / 1.496
  - Terminal-Bench: 약 1.00

**DRAM을 얼마나 채웠나**
- **허락·예약 기준:**
  - 전통은 VM마다 512 MiB가 묶여 있으므로 늘 16 GiB를 예약한다.
  - step: 허락된 양의 시간 평균이 11.3 GiB(71%)다. 90% 이상 찬 시간은 11%다.
  - 새 방식: 12.3 GiB(77%)이고, 90% 이상 찬 시간은 15%다.
- **host가 실제로 붙인 DRAM의 시간 평균:** 전통 6.91, step 4.94, 새 방식 5.76 GiB. DRAM만 실행은 28.06 GiB다.
  - 전통에서 guest node 0 사용량은 VM당 평균 293 MiB다. 작은 VM(jq, Terminal-Bench)은 512 MiB를 다 쓰지 않는다.
  - 고정 분할에서는 이 남는 몫을 다른 VM이 쓸 수 없다.

**CPU** (32 core, 1초 기록)

| 조건 | 바쁜 core 평균 | 바쁜 core 90번째 백분위 | core를 기다린 vCPU 평균 (core 수) |
|---|---:|---:|---:|
| DRAM만 | 5.8 | 11.7 | 0.66 |
| 전통 | 9.0 | 27.7 | 1.34 |
| step | 7.3 | 15.5 | 0.81 |
| 새 방식 | 7.4 | 17.4 | 0.95 |

- core-초 (VM / host 메모리 데몬 / 경계 처리의 guest CPU):
  - DRAM만 3,094 / 11.7 / 0
  - 전통 4,569 / 109.3 / 0
  - step 3,880 / 68.2 / 4.1
  - 새 방식 4,272 / 70.1 / 3.1
- 전통은 명령이 CXL에서 오래 돌아 VM CPU를 가장 많이 쓴다. host 데몬 CPU도 가장 많은데, Linux demotion 복사가 많기 때문이다 [추정].

**한계:** 공유 예산이 평균 71~77%만 찼다. 그래서 "16 GiB를 다 채운 상태"의 비교는 아직 아니다. 조건마다 1회다.

- 출력: `wslow-diverse32.txt`
- 실행 위치:
  - DRAM만: `physical/20261201T062853Z/dram`
  - 나머지 세 조건: `physical/20261201T064019Z/{trad-512,step-512,idle-512}`
- manifest: `v8e/`

## 7. 다양한 trace, VM 48대, 상한이 찬 상태 (12-01 07:28~08:18, bud05 한 대) [실측, 조건마다 1회]

**구성:** VM 48대, 서로 다른 image 27개, 명령 8,521개.
- coding 21대: 저장소 20개 전부 + 1대
- RL 18대: fmtlib, gson, jq에서 6대씩
- Terminal-Bench 9대

DRAM 상한은 VM당 320 MiB × 48 = 15 GiB다.
- 전통 조건의 node 0을 64 MiB 단위로만 정할 수 있어서 16 GiB 대신 15 GiB로 맞췄다.
- step과 새 방식의 공유 예산도 15 GiB다.

**가중 slowdown (DRAM만 대비, 명령 시작 지연 포함)**

| 조건 | 가중 slowdown |
|---|---:|
| 전통 | 2.509 |
| step | 2.382 |
| 새 방식 | 2.181 |

- 실행 시간만 보면 전통 2.509, step 2.055, 새 방식 2.076이다. 실행 시간에서는 step과 새 방식이 비슷하다.
- 차이는 시작 지연에서 나온다. 합계가 step 671초, 새 방식 217초다.
  - step은 명령이 끝나자마자 전부 내리고 반납하는데, CPU가 붐벼서 이 처리가 늦게 끝난다 [추정].
- VM 종류별 (실행 시간만):
  - coding: 2.35 / 1.96 / 1.97
  - RL: 3.41 / 2.65 / 2.69
  - Terminal-Bench: 1.02~1.06
- 짝지어진 명령의 비율(coverage)은 87~88%다. 느린 실행에서 600초 안에 끝나지 못한 명령이 빠졌다.

**상한을 채웠나**
- **허락·예약 기준:** 이번에는 찼다.
  - step: 허락된 양의 평균이 13.7 GiB(91%)이고, 90% 이상 찬 시간이 84%다.
  - 새 방식: 14.2 GiB(94%)이고, 87%다.
  - 전통: 늘 15 GiB를 예약한다.
  - 거절이 24만~32만 번 있었다. VM마다 20 ms 동기화에서 센다.
- **host가 실제로 붙인 DRAM 평균:** 전통 4.99, step 5.92, 새 방식 6.09 GiB다.
  - 허락된 양의 절반 이하만 실제로 붙어 있다.
  - 예산은 "guest node 0에서 balloon이 쥐지 않은 양"으로 센다. 여기에는 guest kernel이 node 0에 잡아 둔 메모리(VM당 약 240 MiB)가 들어가는데, snapshot에서 복원한 뒤 건드리지 않은 부분은 host가 DRAM을 붙이지 않는다(복원 직후 host DRAM은 VM당 65 MiB였다).
  - VM 48대면 이 몫이 예산의 대부분을 차지한다.
  - 같은 방식으로 세므로 세 조건 사이에는 공정하다. 그러나 "host DRAM 15 GiB를 실제로 채운" 비교는 아니다.

**CPU** (32 core, 1초 기록): 포화 상태였다.

| 조건 | 바쁜 core 평균 | 바쁜 core 90번째 백분위 | core를 기다린 vCPU 평균 (core 수) | core 1개분 넘게 기다린 시간 비율 |
|---|---:|---:|---:|---:|
| DRAM만 | 9.4 | 29.2 | 3.25 | 0.13 |
| 전통 | 20.8 | 32.0 | 10.91 | 0.50 |
| step | 18.4 | 31.8 | 8.25 | 0.44 |
| 새 방식 | 18.7 | 31.9 | 8.57 | 0.47 |

- core-초 (VM / host 메모리 데몬 / 경계 처리의 guest CPU):
  - DRAM만 5,222 / 16.8 / 0
  - 전통 11,007 / 179.9 / 0
  - step 9,101 / 178.3 / 7.4
  - 새 방식 9,648 / 180.2 / 3.8
- slowdown에는 메모리 탓과, 명령이 길어져 CPU 경합이 커진 탓이 섞여 있다.

**CXL 사용 최대:** 32.6~35.0 GiB (pool 60 GiB).

- 출력: `wslow-diverse48.txt`
- 실행 위치:
  - DRAM만: `physical/20261201T072756Z/dram`
  - 나머지 세 조건: `physical/20261201T073913Z/{trad-320,step-320,idle-320}`
- manifest: `v8f/`
- 실행 스크립트: `physical/chain48.sh`

## 8. bud05 전체(32 core, 128 GB) + CXL, VM 56대, 반납 개선 뒤 (12-01 08:59~09:48) [실측, 조건마다 1회]

**바꾼 것**
- **guest patch 0017:**
  - balloon을 2 MiB 단위로 잡는다.
  - 반납 요청 하나에 최대 256 MiB를 묶는다.
  - `return_now`는 기다리지 않는다(비동기).
  - 예산 동기화는 빈 자리가 모자랄 때, 반납할 때, 1초마다 한 번만 보낸다.
- **host 데몬:** 이어진 반납 범위를 한 번에 푼다.
- 데몬은 VM과 같은 core 0–31에서 돈다.

**구성:** VM 56대 (coding 23, RL 24, Terminal-Bench 9), image 27개, 명령 9,361개.
- 56대는 harness 기준으로 bud05가 DRAM만 실행에 받아 줄 수 있는 최대다.
- 세 방식의 DRAM 상한은 VM당 576 MiB × 56 = 31.5 GiB다.
- 처음 시도한 DRAM만 실행은 VM 하나를 새로 띄우는 순간 Firecracker 연결이 거부되어 멈췄다. 같은 구성으로 다시 돌려 성공했다.

**가중 slowdown (DRAM만 대비, 명령 시작 지연 포함)**

| 조건 | 가중 slowdown |
|---|---:|
| 전통 | 1.599 |
| step | 1.359 |
| 새 방식 | 1.280 |

- 실행 시간만 보면 1.599 / 1.272 / 1.250이다. 시작 지연은 step 252초, 새 방식 88초다.
- VM 종류별 (실행 시간만):
  - coding: 1.62 / 1.24 / 1.19
  - RL: 1.76 / 1.38 / 1.41
  - Terminal-Bench: 1.00~1.05
- 전통은 짝지은 명령이 76%뿐이다. RL fmtlib 7대의 빌드가 600초 안에 끝나지 못해 빠졌으므로, 전통의 실제 slowdown은 이보다 크다.

**경계 처리**
- 한 번의 guest 경과 시간:

  | 조건 | 중앙값 | 90번째 백분위 |
  |---|---:|---:|
  | step | 13 ms | 424 ms |
  | 새 방식 | 15 ms | 252 ms |

  VM 48대 개선 전에는 중앙값 366~372 ms, 90번째 백분위 1.8~2.1초였다.
- 예산 동기화는 600초에 step 8만 개, 새 방식 22만 개다. 개선 전(VM 48대)은 88만 개였다.
- 여전히 남은 대기열:
  - 반납 요청이 데몬 대기열에서 기다린 시간의 합: 1,266~1,272초
  - 복사 요청: 292~547초
  - DSA 완료 대기: 7~9초

**상한을 채웠나**
- 허락된 양의 평균은 step 20.1 GiB(64%), 새 방식 21.9 GiB(70%)다. 90% 이상 찬 시간은 18~20%다.
- host가 실제로 붙인 DRAM 평균은 전통 13.7, step 11.0, 새 방식 12.2 GiB다.
- DRAM만 실행이 쓴 양은 평균 48.5 GiB였다. 앞서 추정한 66 GiB보다 작다. 그래서 31.5 GiB 상한은 "몰릴 때만 차는" 상태였다.

**CPU** (32 core)

| 조건 | 바쁜 core 평균 | 바쁜 core 90번째 백분위 | core를 기다린 vCPU 평균 |
|---|---:|---:|---:|
| DRAM만 | 11.3 | 31.8 | 6.6 |
| 전통 | 20.6 | 32.1 | 15.7 |
| step | 13.3 | 31.5 | 6.4 |
| 새 방식 | 13.3 | 31.3 | 6.6 |

- core-초 (VM / host 데몬 / 경계 처리의 guest CPU):
  - DRAM만 6,583 / 17.6 / 0
  - 전통 10,489 / 151.8 / 0
  - step 6,370 / 78.8 / 9.1
  - 새 방식 7,408 / 86.5 / 6.4

- 출력: `wslow-full56.txt`
- 실행 위치:
  - DRAM만: `physical/20261201T085912Z/dram`
  - 나머지 세 조건: `physical/20261201T091032Z/{trad-576,step-576,idle-576}`
- manifest: `v8g/`
- 실행 스크립트: `physical/chain56.sh`
- 코드: `steptier-c` ce93ef6 (patch 0017), `steptier-b` ddaf61e

## 9. Substrate식 snapshot, VM 56대 (12-01 13:24~14:58, bud05 한 대) [실측, 조건마다 1회]

**무엇을 비교했나.** Google Agent Substrate가 microVM에서 하는 방식을 따랐다. 명령이 끝나 대기가 시작될 때마다 VM을 멈추고 채워진 page와 장치 상태를 NVMe 파일로 쓴 뒤 Firecracker 프로세스를 끝낸다. 다음 명령이 오면 새 프로세스를 띄우고 파일 전체를 읽은 뒤 resume한다. 세션의 마지막 명령 뒤에는 내리지 않는다.
- **page cache 씀:** Substrate의 실제 동작이다. 쓰기는 기다리지 않고 뒤에서 디스크로 보낸다. 디스크에 안 쓰인 page는 상한에 잡아 두고, 복원 뒤에는 그 이미지의 page cache를 비운다. 자리가 모자라면 디스크에 다 쓰인 이미지만 비운다(`snapshotcache.go`의 `EvictFiles`와 같음).
- **page cache 안 씀:** 쓰기와 읽기를 모두 O_DIRECT로 한다.
- 두 버전 모두 31.5 GiB 상한 안에서 실행 중인 VM의 DRAM(과 page cache)을 센다. 자리가 없으면 다음 명령이 기다리고, 그 시간을 시작 지연으로 센다. Substrate처럼 50 ms~1초 간격으로 다시 시도한다.
- CRIU는 쓸 수 없다. KVM 파일을 쥔 Firecracker 프로세스를 checkpoint하지 못한다.

**같은 trace, 다른 VM 종류.** snapshot VM은 일반 DRAM VM(guest 노드 1개)이다. 그래서 같은 VM 종류로 DRAM만 기준을 따로 돌렸다. 이 기준은 CXL pool 경로 기준과 가중 slowdown 0.986으로 같은 속도였다.
- 처음 두 번은 template으로 만든 일반 DRAM VM의 일부 vCPU가 깨어나지 않아 실패했다(sleep이 끝나지 않음). EPT 재사용 경로용 CPUID 마스크(TSC-deadline, PV 기능 끔)가 이 VM에도 걸렸기 때문이다. 고친 뒤 다시 쟀다.
- page cache 씀 버전은 측정 코드의 병목(lock 안의 mmap 훑기, lock 안의 fadvise, 순서 줄 예약)을 세 번 고쳐 다시 쟀다. 명령 수는 매번 1,137~1,210개로 거의 같았다.

**600초 동안 끝낸 명령 수**

| 조건 | 명령 수 |
|---|---:|
| DRAM만 (일반 DRAM VM) | 6,121 |
| DRAM만 (CXL pool 경로) | 6,106 |
| 전통 (8절) | 5,538 |
| step (8절) | 5,820 |
| 새 방식 (8절) | 5,921 |
| snapshot, page cache 씀 | 1,210 |
| snapshot, page cache 안 씀 | 1,256 |

**가중 slowdown (시작 지연 포함, 같은 VM 종류의 DRAM만 대비):** page cache 씀 41.1, 안 씀 41.6. 실행 시간만 보면 1.04와 1.88이다. 짝지은 명령은 19~20%뿐이다.

**왜 이렇게 느린가.** NVMe가 포화된다.
- 600초에 page cache 씀은 360 GiB를 읽고 426 GiB를 썼다. 안 씀은 352 GiB를 읽고 360 GiB를 썼다. NVMe는 99~100% 바빴고, 합쳐 1.2~1.4 GiB/s밖에 나오지 않았다(990 PRO 1 TB, 89% 참).
- 안 씀: 쓰기 한 번이 중앙값 8.9초, 읽기가 7.0초였다.
- 씀: 쓰기는 page cache로 0.19초에 끝나지만, 복원할 때 이미지가 page cache에 남아 있던 비율은 15%뿐이었다. 읽기 4.8초, 자리 대기 8.9초(중앙값)였다.
- 평균 53대가 내려가 있고 3~5대만 돌았다.

**CPU (실행 처음과 끝 값으로 계산한 바쁜 core 평균).** DRAM만 10.5, 씀 3.8, 안 씀 2.0. 디스크가 병목이라 CPU는 놀았다. 내리기·올리기에 든 CPU는 씀 754 core-초, 안 씀 285 core-초였다. 1초 샘플 평균(wslow의 busy)은 샘플이 늦게 도착해 부풀려지므로 쓰지 않는다.

**Substrate의 실제 사용과의 차이.** 이 설정은 Substrate의 coding-session 벤치마크처럼 모든 LLM 대기에서 내린다. Substrate 자체는 언제 내릴지 정하지 않는다. 실제 agent 데모(`claude-code-multiplex`)는 작업이 끝날 때만 내린다. 그래서 이 결과는 "모든 대기마다 내리면"의 가장 나쁜 경우다.

원값: [wslow-snapshot56.txt](wslow-snapshot56.txt), [snapreport-snapshot56.txt](snapreport-snapshot56.txt). 코드: branch `steptier-snap` (`~/agent-sandbox-cxl-wt/snap`), 실행 묶음 `/Serverless/agent-sandbox-cxl/wt48/step/snap-build`.

## 10. 수정판: 데몬 대기열 분리, CXL 반납 묶기, 실제 DRAM 기준 예산, RSS 비례 전통 (12-01 15:00~15:51) [실측, 조건마다 1회]

**바꾼 것** (branch `steptier-fix`, 실행 묶음 `fix-build`, manifest `v8h`)
- host 데몬: 예산 동기화는 받자마자 처리하고, page 풀기(반납)는 우선순위를 낮춘 별도 thread가 한다.
- guest 패치 0018: CXL 쪽 balloon도 2 MiB로 잡고 반납을 최대 256 MiB까지 묶는다.
- 예산은 host가 실제로 붙인 DRAM + guest가 보고한 빈 page로 센다(`PVCP_BUDGET_ACCOUNT=backed`). guest kernel의 붙지 않은 몫(VM당 약 164 MiB)을 더 이상 세지 않는다.
- 전통-고정은 node 0 = 736 MiB(= 576 + 164)로 실제 DRAM을 31.5 GiB에 맞췄다.
- 전통-RSS 비례: node 0 = 256 MiB + 0.46 × DRAM만 실행의 VM별 작업 크기. 합계는 전통-고정과 같은 41,216 MiB다. VM 크기를 미리 안다고 가정한 경우다.

**가중 slowdown (시작 지연 포함, CXL pool 경로 DRAM만 대비)**

| 조건 | 수정판 | 8절(수정 전) |
|---|---:|---:|
| 전통-고정 | 1.522 (736 MiB) | 1.599 (576 MiB) |
| 전통-RSS 비례 | 1.251 | - |
| step | 1.146 | 1.359 |
| 새 방식 | 1.095 | 1.280 |

**600초 동안 끝낸 명령 수** (DRAM만 6,106): 전통-고정 5,545, 전통-RSS 비례 5,825, step 5,961, 새 방식 6,022.

**host DRAM 시간 평균 (GiB)**: 전통-고정 17.3, 전통-RSS 비례 22.1, step 10.7, 새 방식 12.0. 최대는 step·새 방식 29.3, 전통-RSS 비례 28.5.

**데몬 대기열 (600초 합)**
- 반납 요청 수: 약 20만 개 → 1.2만~1.6만 개.
- 예산 동기화 대기: 870~923초 → 0초.
- 반납 요청 대기: step 1,266 → 478초, 새 방식 1,272 → 231초. 전통-고정은 11,257초로 늘었다(전통은 경계 처리가 없어 명령 시작은 늦지 않는다).
- 시작 지연: step 252 → 157초, 새 방식 88 → 46초.

**CPU (실행 처음과 끝 값으로 계산한 바쁜 core 평균)**: DRAM만 11.3, 전통-고정 16.5, 전통-RSS 비례 13.3, step 11.7, 새 방식 11.7.

**읽는 법**
- 같은 DRAM 상한에서 새 방식이 가장 덜 느리고(1.095) 명령도 DRAM만의 99%를 끝냈다.
- 전통을 RSS에 비례해 나누면 고정보다 크게 낫다(1.522 → 1.251). 그래도 공유 예산(step, 새 방식)보다 느리고, VM 크기를 미리 알아야 한다.

원값: [wslow-fix4.txt](wslow-fix4.txt).

## 5. 코드와 파일

- **guest kernel:** branch `steptier-c` c3820b7, patch `0016-mm-pv-balloon-budget.patch`
  - sysfs `budget`, `return_now`
  - 20 ms 동기화
  - 카운터 5개
- **host 데몬:** branch `steptier-b`, `pvcopyd-fleet --dram-budget-mib`. 시작 반납, 64 MiB 허락, 거절, 반납 규칙이 들어 있다.
- **harness:** branch `steptier-b` (43da171 merge)
  - `--boundary step-budget / idle-budget`
  - `--dram-budget-per-vm-mib`
  - `--one-host`
- **분석:** branch `steptier-a`, `experiments/step-tiering/wslow.py`(가중 slowdown)와 `measured.py`
- **manifest:** `/Serverless/agent-sandbox-cxl/wt48/step/v8c/realmix-{dram,cxl1024,wss100}.json`
- **실행:** `/Serverless/agent-sandbox-cxl/wt48/step/physical/20261201T044811Z/{dram,trad-1024,step-1024,idle-1024}`, 스크립트 `physical/run-budget.sh`
- **분석 출력:** `wslow.txt`, `measured.txt` (이 폴더)
- **재현**

  ```
  python3 experiments/step-tiering/wslow.py RUN/dram trad=RUN/trad-1024 step=RUN/step-1024 idle=RUN/idle-1024
  ```
