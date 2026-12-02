# step tiering이 필요한가: 실측 (2026-11-30)

요청(사용자, 11-30)
- "기존 linux 전통 tiering은 DRAM 중에 사용되지 않는 부분이 되게 많다. 우리와 같이 모든 메모리 자원을 잘 쓰는 상황에서는 이게 되게 큰 cost이다. 따라서 step 기반으로 쓸 만큼만 주고 나머지는 회수해서 다른 VM에게 양도하는게 훨씬 큰 이득이다"
- "실측 값으로 해야지 sim을 왜써?", "준비하고 돌려"

**표시**
- [실측]: 이 문서의 장비 실행에서 잰 값이다.
- [계산]: 실측 값을 더하거나 나눈 값이다.
- [sim]: 모의실험 값이다. 부록 A에만 두고 결론에는 쓰지 않는다.

## 0. 답 (오후 본 실험: node 0 = WSS의 30%, 70%)

사용자와 맞춘 구도: pool VM으로 뽑힌 VM은 DRAM(node 0)이 WSS보다 작아 CXL을 쓸 수밖에 없다. 이때 node 0을 Linux tiering으로 계속 쥘지, step마다 회수할지를 본다. 보일 것은 1(전통에서 놀고 있는 DRAM)과 2(step 회수의 값)이고, 회수 비용은 이번에 보지 않는다.

**조건 이름**
- **DRAM만:** VM 메모리가 전부 host DRAM이다.
- **전통 30% / 70%:** guest node 0(DRAM) = 256 MiB(guest kernel 몫) + 그 VM WSS의 30% / 70%. 나머지는 node 1(CXL)이다.
  - Linux 기본 tiering을 쓴다(HMAT 켬, `numa_balancing=2`, demotion 켬).
  - guest가 비운 node 0 page는 free page reporting으로 host에 돌려준다(2 MiB 덩어리 단위).
  - 쉰 지 2초에 "직전에 센 뒤로 안 쓰인 node 0 page"를 세기만 한다.
- **step 30% / 70%:** node 0 크기는 같다. 명령이 끝날 때마다 node 0의 사용자 page(anon, page cache)를 전부 CXL로 내리고, 비운 자리를 같은 reporting으로 돌려준다.
- **반납 없는 전통 [계산]:** Firecracker 기본값이다. node 0을 한 번 쓰면 VM이 끝날 때까지 host가 쥔다.
  - 따로 돌리지 않았다. 전통 실행에서 VM마다 host DRAM의 최고값을 그 VM 수명 동안 유지했다고 보고 계산했다.
  - 실제보다 작게 잡은 하한이다.
- **무거운 명령:** DRAM만 실행에서 1초 이상 걸리고 종료 코드가 같은 명령이다(81~87개).
- **WSS:** DRAM만 실행에서 VM마다 잰 guest anon + page cache의 최고값이다.

**구성:** host 두 대, VM 16대(host A 6대, host B 10대), vCPU 8, 600초. 기록된 LLM 대기를 그대로 재생했고 실제 image만 썼다. 2회 반복했고 2회차는 순서를 뒤집었다.

**1. 전통은 쉬는 VM에 DRAM을 묶어 두지만, 묶인 양의 대부분은 guest kernel 몫이다 [실측, 2회].**
- 16대가 쥔 host DRAM 중 쉬는 VM의 몫은 63~64%(30%) / 70%(70%)다.
- 쉰 지 2초에 센 node 0 사용자 page 가운데 78~79%(30%) / 80~81%(70%)는 직전에 센 뒤로 쓰이지 않았다.
  - 그 양은 VM당 42~43 MiB(30%) / 84 MiB(70%)로 작다.
- guest 기준 VM 하나의 node 0(MiB, 시간 평균, 1회차):

  | node 0 안 | 전통 30% | 전통 70% |
  |---|---:|---:|
  | guest kernel | 238 | 250 |
  | anon | 87 | 113 |
  | page cache | 50 | 80 |

- reporting조차 없으면(반납 없는 전통) guest가 이미 비운 page까지 쥔다. 16대 기준 0.6~0.7 GiB(30%) / 1.6~1.7 GiB(70%)가 더 묶인다 [계산].

**2. step마다 회수하면 host DRAM이 15~30% 준다. 그중 reporting으로는 얻을 수 없는 몫은 6~17%다. 대신 무거운 명령이 2~10% 느려진다 [실측].**

16대의 host DRAM (GiB, 시간 평균, 1회차 / 2회차):

| 조건 | 30% | 70% |
|---|---:|---:|
| DRAM만 | 15.53 / 15.48 | 15.53 / 15.48 |
| 반납 없는 전통 [계산] | 6.23 / 6.27 | 10.54 / 10.51 |
| 전통 (reporting) | 5.66 / 5.61 | 8.80 / 8.94 |
| step (reporting) | 5.31 / 무효 | 7.33 / 7.40 |

- step은 전통(reporting)보다 6%(30%) / 17%(70%) 적게 쥔다. 반납 없는 전통보다는 15% / 30% 적다.
- 줄어든 것은 대부분 page cache다. guest 기준 node 0의 page cache가 VM당 50 → 3 MiB(30%), 80 → 3 MiB(70%)로 줄었다.

무거운 명령의 실행 시간 합, DRAM만 대비 배수 (1회차 / 2회차):

| 조건 | 30% | 70% |
|---|---:|---:|
| 전통 | 1.754 / 1.810 | 1.236 / 1.245 |
| step | 1.928 / 무효 | 1.267 / 1.269 |

- step은 전통보다 7~10%(30%) / 2~3%(70%) 느리다. 두 반복 사이의 흔들림(1~3%)보다 큰 차이다.
- 원인 [추정, 분리해 재지 않음]: step은 명령마다 page cache를 CXL로 내린다. 그런데 Linux는 `read()`로 읽은 page cache와 읽기 전용 mmap을 다시 올리지 않는다(7절 점검). 그래서 다음 명령이 다시 읽는 파일(python, compiler, library)이 CXL에 남는다.
- 30%는 원래 무겁다. 일하는 VM 메모리의 58%가 CXL에 있고, 전통도 무거운 명령이 1.75~1.81배 걸린다. 새 할당 가운데 66 GiB가 node 0을 못 받고 CXL로 갔다(70%에서는 16 GiB).

**3. step으로도 돌려주지 못하는 바닥이 있다 [실측].**
- 쉰 지 10초 넘은 VM의 host DRAM은 step에서도 VM당 240 MiB(30%) / 340 MiB(70%)다. guest kernel 몫은 약 240~250 MiB다. 30%에서는 이와 같고, 70%에서는 100 MiB쯤 많다.
- restore 직후에는 VM당 65 MiB만 host DRAM에 붙어 있었다. 나머지는 실행 중에 붙은 것이다.
- 오전 실행(4 KiB 단위 balloon 반납, vCPU 1~4, 240초)에서는 step이 VM당 평균 86 MiB만 쥐었다. 이 차이가 반납 단위(2 MiB reporting과 4 KiB balloon) 때문인지, vCPU 8과 600초 때문인지는 아직 가르지 않았다.

**4. 실패 한 번.** step 30% 2회차에서 host B의 CXL 몫(16.6 GiB)이 411초에 다 찼다. 415초에 VM 4대가 메모리를 받지 못해 멈췄다(KVM `Bad address`). 이 실행은 위 표에서 뺐다.
- host B에는 VM이 10대 있어서, 30% 조건의 CXL 사용이 모든 실행에서 15.5~17.1 GiB로 한도에 붙어 있었다.

## 0-오전. 오전 실행의 답 (node 0 상한 78%, 구도가 다름, 참고)

**1. 전통 tiering(HMAT 켬)은 DRAM의 대부분을 쉬는 VM에 묶어 두고, 그 대부분은 지난 step 뒤로 쓰지 않은 page다 [실측].**
- VM 16대가 쥔 host DRAM 5.39 GiB 가운데 86%(4.65 GiB)를 쉬는 VM이 쥐었다.
- 쉰 지 2초 된 VM의 node 0 page 가운데 83%가 직전 경계 뒤로 한 번도 쓰이지 않았다. 경계 251번에서 센 값이다.

**2. 이 DRAM은 두 겹이다. 전통 tiering에 빈 page 반납을 붙이면 첫째 겹만 사라진다 [실측].**

| 조건 | 16대의 host DRAM (GiB, 시간 평균) | 전통 대비 |
|---|---:|---:|
| DRAM만 | 7.71 | 1.43 |
| 전통 | 5.39 | 1.00 |
| 전통 + 빈 page 반납 | 3.37 | 0.62 |
| 안 쓴 것만(2초) + 반납 | 1.83 | 0.34 |
| step 전부 + 반납 | 1.38 | 0.26 |

- **첫째 겹(2.0 GiB): guest가 이미 비웠는데 host가 쥔 page.** 빈 page 반납(free page reporting 꼴)이면 없어진다. 가상화 쪽 문제라 우리 기여가 아니다.
- **둘째 겹(1.5 GiB): guest가 쓰고 있지만 지난 step 뒤로 건드리지 않은 page.** 전통 tiering은 node 0이 차지 않으면 이 page를 내리지 않는다. step 경계에서 이 page를 CXL로 내리고 비운 자리를 돌려주면, 빈 page 반납만 한 것보다 DRAM이 46% 더 준다(3.37 → 1.83 GiB). 이것이 step tiering의 몫이다.

**3. 대가는 무거운 명령 +2~4%, 가벼운 명령 +2~6%다 [실측, 각 1회].**
- 무거운 명령 = DRAM만에서 1초 이상, 38개.
- DRAM만 대비 실행 시간 배수:
  - 전통 1.002
  - 전통 + 빈 page 반납 1.020
  - 안 쓴 것만(2초) + 반납 1.038
  - step 전부 + 반납 1.046
- 반납만 해도 2%가 붙는다. 돌려준 page를 다시 쓸 때 host가 0으로 채운 새 page를 받으면서 EPT fault가 나기 때문으로 보인다(분리해 재지 않음).

**4. 질문의 구도와 답 (11-30 오후, 사용자와 다시 맞춤)**
- 구도(사용자): "모든 데이터가 CXL에 있는 상황에서 출발하자는 거지. DRAM을 할당하고 그거를 전통적인 방법으로 계속 DRAM에 유지할 건지, 아니면 step마다 회수할 건지".
- **이번 실행은 이 구도가 아니다.** VM은 snapshot에서 DRAM도 CXL도 거의 빈 채 시작했다(restore 직후 VM당 host DRAM 53~76 MiB, CXL 33~246 MiB이고 CXL 쪽은 대부분 kernel 구조) [실측]. 작업 데이터는 디스크(rootfs)에 있다가 명령이 읽을 때 DRAM에 새로 들어왔다. 고정 비율 78%는 VM이 가져갈 수 있는 DRAM(node 0)의 상한이다.
- 그 결과 CXL 사용은 조건마다 달랐다.
  - 전통: node 0이 차지 않아 데이터가 CXL로 가지 않았다(guest 기준 node 1 file 1~2 MiB).
  - step 조건: step 끝마다 남은 데이터(page cache)를 CXL로 내렸다(VM당 평균 7~157 MiB, ripgrep 1 GiB). 그래서 둘째 step부터는 데이터가 CXL에 있는 상태에서 시작했다.
- 따라서 이번 결과가 답하는 질문은 "DRAM이 빈 채 시작해, 새로 들어온 데이터를 DRAM에 계속 둘까 step마다 CXL로 보낼까"다 [실측, 각 1회].
  - 유지(전통 + 빈 page 반납): 3.37 GiB, 무거운 명령 1.020
  - 쉰 지 2초에 안 쓴 것 회수: 1.83 GiB, 1.038
  - step 끝에 전부 회수: 1.38 GiB, 1.046
- 사용자 구도(시작 때 데이터가 CXL에 있음)는 아직 재지 않았다. 그 구도에서는 전통도 CXL의 데이터를 DRAM으로 올려야 하는데, NUMA balancing이 거의 올리지 않으므로(5절) 전통의 DRAM과 속도가 둘 다 이번과 달라질 수 있다.
- 별개의 질문으로 남은 것: 전통에 처음부터 더 작은 상한을 주면 회수 없이도 DRAM이 줄 수 있다. 대신 무거운 명령이 CXL로 넘친다. 리뷰어가 물을 수 있는 비교라 따로 잰다(아직 안 함).
- 속도 차이는 한 번씩만 돌린 값이라 흔들림 안일 수 있다.

**5. 고칠 것 두 가지가 드러났다 [실측].**
- **(가) NUMA balancing이 거의 올리지 않는다.** guest는 `numa_balancing=2`(memory tiering 모드), `demotion_enabled=1`, HMAT 켬(node 0 tier 4, node 1 tier 289)이다. 그래도 4분 동안 16대 전체의 hint fault가 3.8~9.2천 번, 올린 양이 12~26 MiB였다.
  - 원인(해석): tiering 모드는 CXL에 있는 page만 스캔한다. 스캔은 process가 CPU를 1초 쓴 뒤에 시작하는데, agent 명령은 대부분 그 전에 끝나는 새 process다. `read()`로 읽은 page cache는 page table에 없어서 hint fault가 나지 않는다.
  - 그런데 일하는 동안 CXL에 있는 것은 실행 중인 명령의 메모리가 아니다. guest 기준으로 무거운 명령 중 node 1의 anon은 0 MiB이고, file page가 1~96 MiB다(2절 표). 명령의 anon은 새로 할당되어 node 0에 들어간다. 그래서 올리기가 0이어도 느려짐이 작다.
  - 아래 2절의 "일하는 VM 메모리의 47~55%가 CXL"은 host가 CXL page를 붙여 둔 양이고, step 조건에서만의 값이다. guest가 쓰는 데이터 기준이 아니다.
- **(나) 반납이 CPU를 많이 쓴다.** 경계마다 node 0의 빈 page 전체에서 headroom 32 MiB만 남기고 balloon으로 잡아 host에 DISCARD한다. 빈 page 대부분은 host가 DRAM을 붙인 적이 없는 page다.
  - 근거: 경계 한 번에 0.62~0.70 GiB를 잡았다. 전통에서 VM 하나가 쥔 host DRAM 전체가 평균 0.34 GiB이므로, 잡은 page의 절반 이상은 돌려줄 DRAM이 없었다.
  - 4분 동안 guest balloon 시간이 12.5~26.1초, host DISCARD가 4.7~8.3초였다. 경계 처리가 끝나지 않아 다음 명령이 늦게 시작한 시간은 합해 0.6~3.3초(명령 약 680개)였다.
  - host가 DRAM을 붙인 page만 반납하면 줄일 수 있다. 어떻게 알려 줄지는 아직 정하지 않았다.

## 1. 실험 구성 [실측]

- **장소·시간:** bud05(A) + bud04(B), 두 host 모두 NUMA 0, 코어 0–31. 2026-11-30 09:21~09:47 UTC. 조건마다 1회.
- **VM 16대**(실제 image에서 실제 명령, 사용자 규칙)

  | 재료 | 대수 | node 0 (DRAM) | node 1 (CXL) | 평균 대기 |
  |---|---:|---:|---:|---:|
  | 긴 coding (micropython 1, gson 2, ripgrep 1) | 4 | 1,536 MiB | 14,848 MiB | 3.5~4.4초 |
  | RL group (fmt-3272 형제 8, 대기 ×4) | 8 | 896 MiB | 6,272 MiB | 13.9초 |
  | Terminal-Bench 2 (task 4개) | 4 | 640 MiB | 1,408 MiB | 0.1~6.2초 |

  - node 0은 재료별 무거운 1초 RSS 중앙값의 78%다(11-30 고정 비율 manifest와 같다).
  - DRAM만 조건은 node 0이 guest 전체이고 CXL node는 128 MiB다.
- **실행:** snapshot 복원, 이어지는 세션(끝난 자리를 바로 채움), 240초. 앞 10초는 버렸다. guest HMAT 켬, guest 메모리 기록 2초, hand-off 없음.
- **조건**

  | 이름 | 경계에서 하는 일 | 코드 |
  |---|---|---|
  | DRAM만 | 없음 | `--boundary kernel` + DRAM manifest |
  | 전통 | 없음. 쉰 지 2초에 node 0 page 가운데 지난 경계 뒤로 안 쓴 page를 **세기만** 한다 | `kernel-count` |
  | 전통 + 빈 page 반납 | 쉰 지 2초에 node 0의 빈 page를 host에 돌려준다 | `kernel-return` |
  | step 전부 + 반납 | 명령이 끝나면 node 0을 전부 CXL로 내리고 빈 page를 돌려준다 | `step-return` |
  | 안 쓴 것만(2초) + 반납 | 쉰 지 2초에 지난 경계 뒤로 안 쓴 node 0 page만 내리고 돌려준다. 30초면 전부 내린다 | `idle-return` |

  - 반납하는 조건은 모두 다음 명령을 보낼 때 balloon을 풀어 node 0을 돌려받는다.
- **host DRAM:** VM마다 host가 node 0에 실제로 할당한 page 수다(mapper ioctl, 1초).
- **느려짐:** 같은 명령(VM, 세션, 원본 순번)을 DRAM만 실행과 짝지어 실행 시간 합의 비로 셌다. 종료 코드가 다른 명령은 뺐다.

## 2. DRAM을 누가 쥐나 [실측]

**VM 종류별 host DRAM** (VM당 GiB, 시간 평균)

| 조건 | 긴 coding | RL group | Terminal-Bench |
|---|---:|---:|---:|
| DRAM만 | 1.172 | 0.331 | 0.095 |
| 전통 | 0.849 | 0.213 | 0.074 |
| 전통 + 빈 page 반납 | 0.515 | 0.128 | 0.072 |
| 안 쓴 것만(2초) + 반납 | 0.239 | 0.078 | 0.062 |
| step 전부 + 반납 | 0.156 | 0.071 | 0.048 |

**일하는 VM과 쉬는 VM이 쥔 host DRAM** (GiB, 시간 평균; 괄호는 평균 VM 수)

| 조건 | 명령 실행 중 | 쉰 지 2초 미만 | 2~10초 | 10초 이상 |
|---|---|---|---|---|
| DRAM만 | 0.99 (2.1) | 2.28 (2.9) | 2.39 (4.7) | 2.05 (6.3) |
| 전통 | 0.74 (2.1) | 1.63 (2.8) | 1.65 (4.7) | 1.37 (6.3) |
| 전통 + 빈 page 반납 | 0.57 (2.2) | 0.96 (2.8) | 0.95 (4.6) | 0.89 (6.3) |
| 안 쓴 것만(2초) + 반납 | 0.49 (2.3) | 0.48 (2.8) | 0.42 (4.5) | 0.44 (6.3) |
| step 전부 + 반납 | 0.37 (2.2) | 0.26 (2.8) | 0.34 (4.6) | 0.41 (6.3) |

- 쉬는 VM이 쥔 몫은 전통 86%, "안 쓴 것만" 73%, "step 전부" 73%다 [계산].
- 반납하는 조건에서도 쉬는 VM이 VM당 0.07~0.17 GiB씩 쥔다. guest 커널 메모리와 headroom(32 MiB)이다.
- 이 실행에서는 host DRAM이 차지 않았다. 그래서 돌려준 DRAM을 다른 VM이 실제로 받아 쓰는 장면은 아직 없다(6절).

**일하는 VM 메모리 가운데 CXL에 있는 몫** (host 기준)

| 조건 | 몫 |
|---|---:|
| DRAM만 | 2.6% |
| 전통 | 26% |
| 전통 + 빈 page 반납 | 32% |
| 안 쓴 것만(2초) + 반납 | 47% |
| step 전부 + 반납 | 55% |

- host 기준이라 guest가 쓰는 데이터와 다르다. guest가 본 node 1의 내용은 아래 표다.

**무거운 명령이 도는 동안 guest node 1(CXL)에 있는 page** (guest 기준, VM당 평균 MiB, 2초 간격 표본)

| 조건 | anon | file |
|---|---:|---:|
| 전통 | 0 | 1 |
| 전통 + 빈 page 반납 | 0 | 2 |
| 안 쓴 것만(2초) + 반납 | 0 | 69 |
| step 전부 + 반납 | 0 | 96 |

- host 기준 CXL(VM당 130~190 MiB)과의 차이가 무엇인지는 아직 나누지 않았다.

**왜 CXL에 적게 있나: VM이 실제로 쓰는 데이터가 node 0보다 훨씬 작다** [실측]

guest가 본 anon + file page의 최고값(전통 조건, VM마다)과 node 0 크기다.

| VM 종류 | node 0 | 쓰는 데이터 최고값 |
|---|---:|---:|
| RL(fmtlib, 8대) | 896 MiB | 63~131 MiB |
| Terminal-Bench(4대) | 640 MiB | 15~58 MiB |
| coding micropython | 1,536 MiB | 186 MiB |
| coding gson(2대) | 1,536 MiB | 745~938 MiB |
| coding ripgrep | 1,536 MiB | 1,315 MiB |

- node 0이 차는 VM은 ripgrep 하나뿐이다. 그래서 전통 tiering에서는 kswapd가 내릴 일이 거의 없다(4분 동안 16대 합계 0.07~0.11 GiB).
- step 조건에서도 경계 한 번에 내리는 양이 5~8 MiB다. 명령의 anon은 process가 끝날 때 풀리고, step 사이에 남는 것은 page cache와 kernel 메모리뿐이기 때문이다.
- 그래서 CXL에 올라가는 것은 이전 step의 page cache(VM당 7~157 MiB, ripgrep만 1 GiB)다.
- 전통 조건의 host 기준 CXL(VM당 33~437 MiB)은 guest의 node 1 anon·file이 거의 0인데도 있다. 크기가 guest 메모리 크기에 비례한다(RL 7 GiB에서 110 MiB, coding 16 GiB에서 250 MiB). node 1의 struct page 배열(page 4 KiB마다 64 B)로 보인다 [해석].
- node 0 크기는 다른 세션이 만든 manifest(fixed78)에서 왔다. VM 종류별 RSS p75(coding 2.3, RL 1.3, TB 1.0 GiB)의 약 2/3이다. 이 RSS를 어떻게 쟀는지는 아직 확인하지 않았지만, guest가 실제로 쓰는 데이터보다 몇 배 크다.
- 한 Terminal-Bench 자리(cancel-async-tasks)는 명령 5개짜리 session이 6초마다 새 VM으로 40번 다시 시작했다. 다른 15자리는 240초 내내 한 VM이었다.

## 3. 느려짐 [실측]

**무거운 명령** (DRAM만에서 1초 이상; DRAM만 대비 실행 시간 합의 비)

| 조건 | 38개 (아래 1개 뺌) | 39개 전부 |
|---|---:|---:|
| 전통 | 1.002 | 1.002 |
| 전통 + 빈 page 반납 | 1.020 | 1.017 |
| 안 쓴 것만(2초) + 반납 | 1.038 | 1.150 |
| step 전부 + 반납 | 1.046 | 1.035 |

- 뺀 1개는 coding VM 0의 41번 명령(`git stash && make -C ports/unix && python3 tests/run-tests.py ...`)이다. 같은 node 배치에서도 명령 CPU가 DRAM만 64초, 전통 93초, 안 쓴 것만 123초로 흔들렸다. test가 시간에 따라 다르게 도는 것으로 보인다(해석). 39개 전부 열의 1.150은 이 명령 하나가 만들었다.
- RL group의 무거운 명령(apt-get) 8개는 모든 조건에서 1.00~1.01이다. 느려짐은 coding의 Maven test에서 나왔다. 이 test들은 반납 조건에서 0.97~1.16배였다(전통은 0.95~1.05배).

**가벼운 명령** (DRAM만에서 0.05~1초, 118개)

| 조건 | 배수 |
|---|---:|
| 전통 | 0.985 |
| 전통 + 빈 page 반납 | 1.020 |
| 안 쓴 것만(2초) + 반납 | 1.044 |
| step 전부 + 반납 | 1.083 |

**경계 직후 첫 명령** (위 1개 뺌)

| 조건 | 배수 | 명령 수 |
|---|---:|---:|
| 전통 | 1.006 | 239 |
| 전통 + 빈 page 반납 | 1.047 | 239 |
| 안 쓴 것만(2초) + 반납 | 1.064 | 232 |
| step 전부 + 반납 | 1.045 | 659 |

## 4. 비용 [실측]

**경계 처리** (16대, 240초 합)

| 조건 | 경계 처리 수 | 내린 양 (GiB) | guest 커널 CPU (초) | guest balloon 부풀리기 (초) | host DISCARD (초) | 늦게 시작한 명령의 지연 합 (초) |
|---|---:|---:|---:|---:|---:|---:|
| 전통 (세기만) | 251 | 0 | 0.81 | 0.12 | 0.02 | 0.02 |
| 전통 + 빈 page 반납 | 251 | 0 | 0.00 | 12.46 | 4.77 | 0.62 |
| 안 쓴 것만(2초) + 반납 | 271 | 2.13 | 0.68 | 13.82 | 4.74 | 3.34 |
| step 전부 + 반납 | 676 | 3.54 | 0.96 | 26.11 | 8.33 | 1.99 |

- 지표가 여럿인 표다. 각 열은 단위가 같은 합계다.
- **세기만 하는 비용:** 경계 251번에 guest 커널 0.81초였다. 표시·검사 시간(mark)은 0.78초였다.
- **balloon 부풀리기와 DISCARD가 가장 크다.** 경계마다 node 0의 빈 page 전체를 잡는다. "돌려준 양"을 다 합하면 156~428 GiB인데, 대부분 host가 할당한 적 없는 page다. host가 실제로 쥔 page만 돌려주면 줄일 수 있다(5절).

**VM 쪽 CPU** (core-초, 240초 합)

| 조건 | guest가 잰 명령 CPU (위 1개 뺌) | 할당 코어가 바빴던 시간 |
|---|---:|---:|
| DRAM만 | 474 | 581 |
| 전통 | 476 | 663 |
| 전통 + 빈 page 반납 | 494 | 634 |
| 안 쓴 것만(2초) + 반납 | 505 | 715 |
| step 전부 + 반납 | 512 | 707 |

- 명령 CPU는 반납 조건에서 +4~8%다. 느려짐(3절)과 같은 크기다.
- 할당 코어 시간은 1회 실행이라 흔들린다. 전통이 DRAM만보다 14% 높다. Firecracker CPU 칸(`fc_cpu_s`)은 bud04 쪽이 빠져 있어 쓰지 않았다.

**올리기** (guest `pgpromote_success`, 16대 합): 모든 조건에서 0.00~0.03 GiB였다. 확인한 coding VM 하나는 `numa_hint_faults`가 0이었다.

## 5. 언제, 얼마나 내리나: 지금까지의 규칙

- **이번에 잰 두 규칙**
  - "명령 끝에 전부"는 DRAM을 가장 적게 쓰고(전통의 0.26배) 가벼운 명령이 가장 느리다(1.083).
  - "쉰 지 2초에 안 쓴 것만"은 DRAM을 조금 더 쓰고(0.34배) 가벼운 명령이 덜 느리다(1.044).
  - 무거운 명령은 둘 다 +4% 안팎이다.
- **규칙 제안** (아직 한 번씩만 잼)
  - 쉰 시간이 문턱(2초)을 넘으면 지난 경계 뒤로 쓰지 않은 page만 내리고 돌려준다.
  - 30초를 넘으면 전부 내린다.
  - 판단에는 실행 중에 잴 수 있는 것만 쓴다: 쉰 시간, 경계마다 센 "안 쓴 page".
- **같이 고칠 것** (실측에서 드러남)
  - **반납은 host가 쥔 page만:** mapper가 어느 node 0 page를 실제로 할당했는지 안다. 할당한 적 없는 page까지 balloon으로 잡는 지금 방식이 경계 처리 시간의 대부분이다.
  - **올리기:** NUMA balancing이 거의 올리지 않는다. 그래서 일하는 VM 메모리의 절반이 CXL에 남는다.
    - 방법 1: `read()` page cache와 mmap file 올리기 스위치(patch 0003, 0005)를 Firecracker guest에서 켠다.
    - 방법 2: step 시작 때 지난 step page를 미리 올린다.
    - 둘 중 무엇이 맞는지는 아직 재지 않았다.
  - **늦은 시작:** 경계 처리가 끝나기 전에 다음 명령이 오면 기다린다(합 2~3초). 반납 시간을 줄이면 같이 준다.

## 6. 한계

- 조건마다 1회, 240초다. 몇 % 차이(전통 + 반납 1.020 대 안 쓴 것만 1.038)는 흔들림 안일 수 있다. 앞서 11-26 반복 측정에서 같은 설정 사이 흔들림이 중앙값 3%p였다.
- host DRAM이 차지 않았다(16대, host당 116 GiB). 돌려준 DRAM으로 VM을 더 넣는 효과는 찰 때까지 넣는 실행에서 따로 재야 한다.
- 전통 조건에 세기가 얹혀 있다(경계 251번, guest 커널 0.81초). 세기 없는 전통과 따로 비교하지 않았다.
- node 0 크기는 고정 비율(78%)이다. 반납이 있으면 node 0은 상한일 뿐이라 더 크게 줘도 된다. 그 조건(`realmix-pool100.json`)은 돌리지 않았다.
- coding VM의 대기는 기록대로 짧다(평균 3.5~4.4초). 2초 문턱이 자주 걸린다. RL group의 대기는 기록의 4배다.

## 7. 다음 실측 (허락 뒤)

**11-30 오후에 다시 짠 계획(사용자와 합의 중).** pool VM은 step마다 CXL로 옮겨지므로 CXL을 쓸 수밖에 없다. 전통도 DRAM이 WSS보다 작아 CXL을 쓰는 조건에서 비교한다.
- **조건:** DRAM만, 그리고 node 0 = kernel 기본분 + WSS의 30% 또는 70%에서 전통 / step(명령 끝에 전부 CXL로)을 비교한다. 빈 page 반납(reporting)은 모두 켠다. 실행마다 600초, 2회 반복한다. 회수 비용은 재지 않는다.
- **먼저:** 전통 tiering이 제대로 내리고 올리는 설정인지 점검한다.
- **WSS 측정 (14:07 끝남)** [실측, 1회]. vCPU 8(가정), DRAM만, 600초 조건이다. 결과 파일은 `wt48/step/v8/wss-dram-v8.json`이다.

  | VM | WSS (MiB) |
  |---|---:|
  | RL fmtlib (8대) | 2,776~3,021 |
  | coding ripgrep | 1,321 |
  | coding gson (2대) | 757~912 |
  | coding micropython | 188 |
  | Terminal-Bench (4대) | 15~58 |

  - RL의 최고값은 21번째 명령 `make -j$(nproc)`(C++ 빌드, 60초, CPU 196초)에서 나온 anon이다. 오전 240초 실행은 14번째 명령까지만 돌아 이 빌드에 닿지 않았다. 또 vCPU가 8이라 빌드 job도 8개다.
  - 16대 WSS 합은 약 26 GiB이고 87%가 RL이다. 30%면 약 7.8 GiB, 70%면 약 18.2 GiB다(kernel 기본분 별도).
  - restore 직후 guest kernel 몫(guest 기준 사용량 − anon − file)은 VM당 430~470 MiB다.

**전통 tiering 점검 (14:55~15:00)** [실측]
- 방법: host마다 pool VM 1대(micropython 이미지, node 0 1 GiB, vCPU 8)에서 `tierprobe.py`를 돌렸다. 설정 두 가지를 한 번씩 돌려 VM마다 2회, 모두 4회다.
- 줄인 NUMA balancing 설정은 적용되지 않았다. guest kernel에 `CONFIG_SCHED_DEBUG`가 꺼져 있어 debugfs 조절 항목이 없다. 그래서 4회 모두 Linux 기본값이고, 본 실험의 전통도 기본값으로 둔다.

| 점검 | 결과 (4회) |
|---|---|
| CXL에 둔 익명 256 MiB를 계속 접근 | 0.8~5.7초 만에 98.5~100%가 DRAM으로 올라옴 |
| node 0을 넘치게 쓰고 64 MiB만 계속 접근 | kswapd가 157~190 MiB를 내림. 넘친 새 할당 160~185 MiB가 바로 CXL로 감. 20초 뒤에도 뜨거운 64 MiB 중 48~81%만 DRAM에 있음 |
| `read()`로 읽는 page cache | 올라오지 않음 (Linux 설계) |
| 읽기 전용 mmap | 올라오지 않음 (Linux 설계) |
| 쓰기 가능 private mmap | host B 2회는 20초 안에 100%, host A 2회는 0% |
| 짧게 사는 process | 점검 script 버그로 재지 못함 (고쳤음) |

- 정리하면, 오래 사는 process의 익명 메모리는 잘 올라온다. 그러나 DRAM이 차 있으면 새 데이터는 CXL로 가고, 뜨거운 page도 20초 안에 다 돌아오지 않는다. 파일 page는 대부분 올라오지 않는다.

**본 실험 (15:00~16:42).** 전통 30%, step 30%, 전통 70%, step 70%를 돌리고, 같은 네 조건을 역순으로 한 번 더 돌린 뒤 DRAM만을 돌렸다. 각 600초다. DRAM만 1회차는 13:56 실행을 쓴다. 결과는 0절에 있다. step 30% 2회차는 host B의 CXL 몫이 차서 VM 4대가 멈췄고, 결과에서 뺐다(0절 4).

**이전 목록:**

1. **흔들림 확인:** "전통 + 반납", "안 쓴 것만(2초)", "step 전부"를 한 번씩 더 돌린다(약 16분).
2. **반납을 host가 쥔 page로만 제한한 뒤 다시 잰다:** 경계 처리 시간, 늦은 시작, 느려짐이 어떻게 바뀌나.
3. **올리기를 켠 뒤:** page cache와 mapped file 스위치를 켜고 일하는 VM의 CXL 몫과 느려짐을 다시 잰다.
4. **문턱 바꾸기:** 0초, 10초.
5. **같은 DRAM 한도에서 VM 수:** 찰 때까지 넣는 실행(논문 머리 그림 계획)에 "안 쓴 것만 + 반납"을 넣는다.

## 8. 코드와 파일

- **코드**
  - 반납 경로와 경계 정책: branch `steptier-b`
    - e2pool node 0 punch
    - guest balloon 반납·회수
    - `--boundary kernel / kernel-count / kernel-return / step / step-return / idle-return`
    - 오후: free page reporting 정책 `kernel-count-report / kernel-report / step-report / idle-report`
    - 실제 image 16대 manifest
  - 안 쓴 page만 내리기: branch `steptier-c` (guest 커널 patch 0014, `/sys/kernel/mm/page_idle/demote_idle`; 세 번째 인자 0이면 세기만)
  - 분석: branch `steptier-a` `experiments/step-tiering/measured.py`
- **build root:** `/Serverless/agent-sandbox-cxl/wt48/step` (bud04 `/Serverless/agent-sandbox-cxl/metal-step`)
  - 오전: template-release 20261130T092132Z
  - 오후: template-release 20261130T145434Z (guest patch 0015 free page reporting, branch `steptier-c`)
- **실행:** 스크립트 `physical/run.sh`, 실행 목록 `measured/queue.log`
  - 오전: `physical/20261130T092146Z/{dram,kernel-count,kernel-return,step-return,idle-return}`
  - 오후 DRAM만 1회차: `physical/20261130T135625Z/dram-v8`
  - 오후 본 실험: `physical/20261130T150041Z/{trad30,step30,trad70,step70,dram-v8}` (조건마다 실행 2개, 시각으로 구분)
  - 오후 manifest: `v8/realmix-{dram,wss30,wss70}.json`, WSS `v8/wss-dram-v8.json`
- **분석 출력:** `measured/measured-20261130T092146Z.txt`(오전), `measured/measured-20261130T150041Z-rep{1,2}.txt`(오후)
- **재현**

  ```
  # 오전
  python3 experiments/step-tiering/measured.py RUN/dram trad=RUN/kernel-count trad-return=RUN/kernel-return step-return=RUN/step-return idle2-return=RUN/idle-return
  # 오후 (회차마다, 실행 경로는 measured/queue.log)
  python3 experiments/step-tiering/measured.py DRAM_RUN trad30=RUN step30=RUN trad70=RUN step70=RUN
  ```

## 부록 A. 모의실험 (참고용, 결론에 쓰지 않음)

사용자 지적("실측 값으로 해야지 sim을 왜써?") 전에, 11-28 page 접근 기록 위에서 같은 정책을 모의실험했다. 파일은 `sim/`에 있고, 코드는 `experiments/step-tiering/{sim,fleet,compare,summarize}.py`다.

실측과 다른 점이 하나 있다. 모의실험에서는 빈 page 반납만으로 DRAM이 1% 줄었는데, 실측에서는 38% 줄었다. 모의실험은 기록에서 접근된 page만 다뤄서, guest가 쓰고 비운 page(host는 계속 쥠)를 셀 수 없었다. 이 차이 때문에도 결론은 실측으로만 낸다.
