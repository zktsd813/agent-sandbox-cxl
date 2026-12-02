# 밤샘 작업 정리 (2026-11-29 22:00 – 11-30 10:00 KST)

두 host(bud05 = A, bud04 = B), 커널 6.6.0-rc6-roam-20261128, 공유 CXL 64 GiB(DCD region 1, lane 32개).

## 요약
1. **정지 시간 1,222 ms → 5.4–6.6 ms**(중앙값). 감사 제거, RCU 대기 이동, 미리 무효화, 슬롯 표 차분·host 간 직접 전달 순서로 줄였다. 실장비 64 VM에서 통과했다. 첫 hand-off 직후 드문 guest 이상은 아직 남았다. 받는 쪽이 "부팅했던 standby"일 때만 났다(5/5 실행 대 0/2).
2. **snapshot 시작**: VM 준비가 부팅 2–3 s에서 template 복원 47 ms(standby) / 0.9 s(16 GiB owner)로 줄었다. 64대 준비는 70 s에서 28 s가 됐다. 통합 빌드 61에서 실장비 통과.
3. **pool VM 선정**: 32코어(CPU 여유)에서는 어느 규칙이든 CXL 비용이 보이지 않았다. 12코어(코어당 VM 4.8대)에서는 coding을 많이 넣을수록 pool VM이 느렸다(1.035 → 1.216 → 1.312). hand-off는 드물었고 이득이 보이지 않았다. 몰림을 만드는 RL group은 명령 단위 정책으로는 옮겨지지 않는다. 지금은 desktop(싼 VM)으로 용량을 채우고 이동용은 소수만 두는 규칙이 가장 손해가 적다. RSS 75백분위 입장 계획은 실제 CXL 사용의 약 2.5배를 잡는다.
4. **받는 쪽 VM**: VM마다 standby를 둘 필요가 없다. hand-off를 결정할 때 template에서 만들면 준비 70 ms(CPU 15.5 ms)가 사전 복사 뒤에 숨는다(정지 전 대기 0, hand-off·정지 시간 그대로). 실장비 통과.
5. **step tiering**: 명령 속도의 확실한 장점은 못 찾았다(hand-off 없음 세 회차 전통 ÷ step 1.147, 1.008, 1.026, 실행 사이 변동 최대 15%). 확인된 장점은 hand-off 준비가 짧다는 것이다(302 vs 391 ms). 쉬는 VM의 DRAM을 내놓는 용량 쪽 장점은 실측이 남았다. 성능만 보면 전통 tiering으로 충분하다.

**용어**
- **pool VM**: guest node 0(DRAM, 크기 N0) + node 1(CXL). 명령이 끝나면 node 0을 CXL로 내리고(step tiering), hand-off 대상이다.
- **DRAM VM**: DRAM에만 사는 VM. hand-off하지 않는다.
- **정지 시간**: 출발 VM pause부터 도착 resume 요청까지.
- **명령 시간 비율**: 같은 명령의 sandbox 실행 시간 합을 DRAM만 기준 실행과 나눈 값. LLM 대기는 넣지 않는다.

## 1. 버그 수정과 최적화

### VM 정지 시간 (64 VM, host당 8코어, 강제 hand-off 약 260번, ms)
| 빌드 | 중앙값 | 평균 |
|---|---|---|
| 감사·검증 포함 | 1,222 | 1,455 |
| 감사·hash·전역 검사 전부 제거 | 57 | 81 |
| + KVM 반환의 RCU 대기를 다음 import로 이동, retire를 정지 밖으로 | 47 | 61 |
| + 도착 host가 사전 복사 동안 미리 무효화 | 23.6 | 47 |
| + 슬롯 표 차분, PRE에서 claim·daemon 등록, FC 상시 소켓, host 간 직접 TCP (빌드 60) | 5.4–6.6 | 14–16 |

### 고친 버그
- desktop·android 부하 재생 도우미가 CPU 기록의 음수 값(기록 38개 중 22개, 최저 −1.24 코어)에서 죽던 것. 음수인 1초를 CPU 0으로 재생한다.
- 원래 기록에서 agent가 60초 제한으로 끊은 명령(65개)을 30분 기다리다 VM을 실패 처리하던 것. guest 안에서 60초 뒤 프로세스 그룹째 끊는다.
- snapshot 복원 VM이 상태를 이어 받지 못하고 다시 부팅하던 것(Codex 56: template 연결 누락).
- 첫 hand-off 직후 드문 guest 이상: **아직 못 고쳤다.** 아래는 실장비 64 VM 강제 hand-off(실행당 약 260번, 그중 첫 hand-off 약 60번)의 기록이다.

| 실행 | 도착 쪽 standby | 무효화 | 이상 VM |
|---|---|---|---|
| 53 + 55 (CPU 상태 접근 순서 수정) | 부팅 | 미리 무효화 | 1 (vsock 수신 큐) |
| 빌드 60 | 부팅 | 미리 무효화 | 0 |
| 통합 61 | 부팅 없음 (template) | 미리 무효화 | 0 |
| 빌드 59 + 전체 무효화 | 부팅 | import 때 전체 | 3 (커널 NULL 참조 2, vsock 1) |
| 빌드 59, step tiering | 부팅 | 미리 무효화 | 0 |
| 빌드 59, 전통(커널) tiering | 부팅 | 미리 무효화 | 1 (7번째 hand-off 뒤 GPF) |
| 빌드 62, lazy 받기 | 없음 (hand-off 때 template에서 생성) | 미리 무효화 | 0 |

  - 받는 쪽이 **부팅했던 standby**인 실행 5번에서 이상 5건(그중 첫 hand-off 4건), **부팅 없는 standby나 standby 없음** 실행 2번에서 0건이었다. 표본이 작아 확정은 아니지만, 첫 hand-off 이상이 "guest를 실제로 부팅했던 standby 프로세스"에서 온다는 가설과 맞는다. 받는 쪽을 template에서 만들면(56·62) 이 경로가 없어진다.

  - 이상 6건 중 5건이 **첫 hand-off(epoch 2) 직후**였고, 1건은 7번째 hand-off 뒤였다.
  - 도착 host는 그 VM을 가져 본 적이 없다. 그러니 "이전 소유 때의 dirty 줄을 무효화가 되쓴다"는 설명은 맞지 않는다. standby 준비 때의 KVM EPT 초기화는 CXL에 쓰지 않는다(코드 확인).
  - 커널 NULL 참조는 0으로 채워진 page를 본 모양이다. 다음 판별 실험: (1) 도착 쪽이 "빈" node 0 청크를 새 DRAM page로 만드는 단계를 끄고 모두 CXL home으로 두기, (2) 첫 hand-off만 출발 쪽 node 0 전체를 home으로 복사하기. 둘 다 비교·hash 없이 동작을 바꾸는 선택 인자로 만든다.

## 2. snapshot 시작 (Codex 56, 통합 빌드 61)

통합 빌드 61(53 + 54 + 55 + 56 + 57 + 60)로 64 VM 강제 hand-off를 `--start restore --boot-jobs 4`로 돌렸다. 64/64 통과, hand-off 262번, 정지 중앙값 5.6–6.2 ms.

VM 하나 준비 시간 (중앙값)
| 방식 | 512 MiB smoke | 16 GiB coding VM (64 VM 실행) |
|---|---|---|
| 처음부터 부팅 | 2–3 s | 약 3 s (부팅 standby 포함) |
| template 복원, standby (메모리 채우기 없음) | 32 ms | 47 ms |
| template 복원, owner | 168 ms (채우기 124 ms) | 911 ms (채우기 838 ms) |

64대 전체 준비: 처음부터 부팅(직렬)은 약 70 s, template 복원(동시 4대)은 27.7 s. owner 시간의 대부분은 template 메모리 이미지(0이 아닌 page)를 DSA로 채우는 시간이다.

## 3. 어떤 VM을 pool에 둘까

같은 VM 115대(명령 20,496개)에서 pool에 둘 VM만 규칙대로 바꿨다(Codex 57). 나머지는 DRAM VM이다. 기준은 DRAM만 112대(같은 앞 112대). pool 순위는 재료의 과거 통계만 쓴다.

| 규칙 | 뜻 |
|---|---|
| 예비분 2 + 싼 VM | host마다 CPU가 튀는 VM 2대를 이동용으로 넣고, 나머지 CXL은 GiB당 CPU가 낮은 VM으로 채움 |
| 싼 VM 먼저 | GiB당 평균 CPU가 낮은 VM부터 (desktop이 가장 쌈: 0.04 코어/GiB) |
| 튀는 VM 먼저 | CPU를 무거운 명령에 몰아 쓰는 VM부터 (coding: CPU의 96%가 무거운 명령) |

### host당 32코어 (코어당 VM 1.8대, hand-off 0번: host가 넘치지 않음)
pool VM 명령 비율 (pool VM의 명령 시간 ÷ 기준에서 같은 명령의 시간)
| 규칙 | pool 구성 | 비율 |
|---|---|---|
| 예비분 2 + 싼 VM | coding 4, RL 1, desktop 11 | 0.946 |
| 싼 VM 먼저 | RL 2, desktop 13 | 1.001 |
| 튀는 VM 먼저 | coding 23 | 0.989 |

CXL 최대 사용 (GiB, A/B): 예비분 11.6/12.5, 싼 VM 12.6/13.7, 튀는 VM 9.6/6.3. 계획은 62 GiB를 쓴다고 봤다.

- 어느 규칙이든 CXL 비용이 보이지 않는다. 무거운 명령의 뜨거운 page는 node 0(2 GiB)과 guest NUMA balancing이 DRAM으로 올린다.
- RSS 75백분위 기반 입장 계획은 실제보다 약 2.5배 크게 잡는다. DRAM도 116 GiB 예산 중 약 90 GB만 썼다. 측정 기반 입장으로 VM을 더 넣을 수 있다.

### host당 12코어 (코어당 VM 4.8대, adaptive: 출발 host 대기 ≥ 1코어이고 받는 host가 한가할 때만 이동)
기준 = DRAM만 12코어(112대). DRAM만 12코어는 32코어보다 전체 1.048배, coding 1.026배, **RL 3.3배** 느렸다. RL group 24대가 한 host에서 무거운 명령을 동시에 시작해 그 host만 넘친 결과다.

| 실행 | hand-off | 전체 비율 | coding | RL | pool VM |
|---|---|---|---|---|---|
| 예비분 2 + 싼 VM, adaptive | 1 | 1.002 | 1.07 | 0.373 | 1.035 |
| 튀는 VM 먼저, adaptive | 14 (coding) | 1.037 | 1.146 | 0.375 | **1.312** |
| 비율만 (pool에 RL 8대), adaptive | 9 (coding) | 1.020 | 1.104 | 0.388 | 1.216 |

비율만 실행에서 pool의 android VM 1대가 hand-off 없이 guest 메모리 부족으로 죽었다. android 기록의 RSS(3.8 GiB)가 guest 크기(2 GiB)보다 커서, 두 node로 나뉜 pool guest에서 넘친 것이다. 재생 묶음의 크기 문제다.

- adaptive가 거의 움직이지 않았다(무거운 명령 77번 중 51번은 출발 host가 넘치지 않음, 25번은 받는 host도 바쁨, 이동 1번).
- RL의 비율(0.37~3.3)은 hand-off와 무관하게 실행마다 크게 흔들린다. group 동시 burst가 다른 VM의 부하와 겹치는 시점에 달려 있다. 규칙 비교에는 반복 실행이 필요하다.
- CPU가 부족하면 CXL 비용이 드러난다. 무거운 coding VM 23대를 pool에 둔 규칙은 32코어에서 pool VM 비율 0.989였지만 12코어에서 1.312였다. 이동 14번으로 메우지 못했다. desktop 위주 pool은 12코어에서도 1.035.
- pool 선정에 대한 시사점: 몰림을 만드는 것은 개별로 튀는 VM보다 **같이 튀는 group**(RL)이다. 그런데 pool에 RL을 8대 넣어도(비율만) adaptive는 RL을 한 번도 옮기지 않았다. RL 명령은 하나하나가 짧아 "예측 CPU ≥ 5 코어·초" 문턱을 넘지 않기 때문이다. group 몰림을 풀려면 명령 하나가 아니라 **group 단위 예측 부하**로 옮길 VM을 골라야 한다.
- 규칙별 비용: pool VM 명령 비율은 desktop 위주(예비분)가 가장 낮고(1.035), coding을 많이 넣을수록 높다(비율만 1.216, 튀는 VM 1.312). 이동으로 얻은 것보다 CXL 비용이 컸다.
- 정리: 지금 정책·부하에서는 **용량용(싼 VM: desktop)으로 pool을 채우고, 이동용은 소수만 두는** 예비분 규칙이 가장 손해가 적다. hand-off의 이득은 이 묶음에서 보이지 않았다(넘침이 드묾, RL 몰림은 명령 단위 정책으로 못 잡음).

## 4. 받는 쪽에 VM을 새로 띄우지 않는 방법

**지금 방식(standby)의 실제 비용** (실장비 측정)
| 항목 | 값 |
|---|---|
| standby 하나의 상주 메모리 | RSS 1.6 MiB, 스레드 6개 (부팅 때 쓴 page는 반납) |
| standby 준비, 처음부터 부팅 | guest 부팅 1회, CPU 1.5–3 s |
| standby 준비, template 복원 | 47 ms (16 GiB coding), 메모리 채우기 없음 |
| hand-off 결정 → 정지 직전 (VM이 계속 도는 구간) | 중앙값 약 300 ms |

메모리 부담은 없다. 비용은 (1) VM 수만큼 프로세스·KVM 객체를 상대 host에 두는 것, (2) 부팅 standby면 준비 CPU, (3) 첫 hand-off의 도착 쪽만 "부팅했던 standby"라는 비대칭이다.

**대안** (Codex 62 구현, TCG 측정 3대 섞인 fleet, 이동 4회 중앙값)
| 방식 | 설명 | 결정 뒤 준비 CPU | 정지 전 추가 대기 |
|---|---|---|---|
| standby | VM마다 상대 host에 미리 둠 (지금) | 0 (미리 만듦) | 0 |
| lazy | hand-off 결정 때 template에서 받는 worker를 만들고, 넘긴 쪽 worker는 종료 | 85 ms | 22 ms |
| pool:K | host·모양별로 identity 없는 shell K개를 미리 두고 꺼내 씀, 뒤에서 보충 | 2.3 ms (보충 86 ms는 뒤에서) | 0 |

**실장비 lazy** (빌드 62, 64 VM, host당 8코어, 강제 hand-off 262번, 64/64 통과)
| 항목 | 중앙값 |
|---|---|
| 받는 worker 준비 (wall) | 70 ms |
| 받는 worker 준비 CPU | 15.5 ms |
| 준비 때문에 정지 전에 기다린 시간 | 0.005 ms |
| hand-off 전체 (결정 → 도착 resume) | 302 ms (standby 방식과 같음) |
| VM 정지 시간 | 5.3–6.1 ms (standby 방식과 같음) |

판단: 받는 worker는 hand-off를 결정한 뒤 만들어도 사전 복사 구간 뒤에 숨는다. VM마다 standby를 둘 필요가 없고, 넘긴 쪽 worker는 바로 없앨 수 있다. 상주 객체가 0이 되고, 첫 hand-off 이상의 의심 경로(부팅했던 standby)도 사라진다. pool:K는 가끔 생기는 긴 준비 대기(평균 기준 몇 ms)까지 없애는 선택지로 남긴다.

## 5. step tiering 대 전통 tiering

| 이름 | 동작 |
|---|---|
| step | pool guest가 명령이 끝날 때마다 node 0(DRAM, N0)을 전부 CXL로 내린다. 명령 중에는 guest NUMA balancing이 뜨거운 page를 올린다. |
| 전통(커널) | 명령 끝에 내리지 않는다. node 0이 차면 guest 커널(kswapd)이 차가운 page를 내리고, NUMA balancing이 뜨거운 page를 올린다. hand-off할 때만 그 VM을 전부 내린다. |

64 VM(SWE coding·RL), host당 8코어, 빌드 59, 같은 명령끼리 짝지어 비교.

**hand-off 없음 (static)**: 전통 ÷ step 명령 시간
| 명령 | 1회차 | 2회차 (순서 바꿈) |
|---|---|---|
| 명령 | 1회차 | 2회차 (순서 바꿈) | 3회차 |
|---|---|---|---|
| 무거운 명령 262개 | 1.147 | 1.008 | 1.026 |
| 전체 3,163개 | 1.050 | 0.978 | 1.019 |

세 회차 모두 1 이상이거나 1에 가깝다. 중앙값은 무거운 명령 1.026, 전체 1.019다. 1회차의 전통 실행만 유난히 느렸다(무거운 명령 합 3,335 s, 다른 회차 2,894·3,029 s; step은 2,871–2,951 s). 실행 사이 변동이 최대 15%라, step이 무거운 명령에서 몇 % 빠른 경향은 있지만 확정할 크기는 아니다.

**무거운 명령마다 강제 hand-off**: 전통 ÷ step
| 항목 | 값 |
|---|---|
| 무거운 명령 시간 | 1.001 |
| hand-off 전체 시간 (결정 → 도착 resume) 중앙값 | 391 ms ÷ 302 ms = 1.29 |
| VM 정지 시간 중앙값 | 거의 같음 (24–39 ms ÷ 24–35 ms, 빌드 59) |

step의 비용: 명령 끝 내리기 3,163번에 host CPU 15.3 s(DSA 복사 요청), guest 시간 192 s. guest 시간은 명령이 끝난 뒤(LLM 대기 중)에 쓰여 명령 시간에는 들어가지 않는다.

**답 (현재까지)**
1. **명령 속도**: 확실한 장점은 아직 못 찾았다. hand-off가 없을 때 세 회차가 1.147, 1.008, 1.026(중앙값 1.026)으로, 경향은 step 쪽이지만 실행 사이 변동 안이다. hand-off가 잦으면 1.001이다. 이론상 이유는 있다. guest 커널은 다음 명령이 언제 시작될지 모르므로, 전통 tiering은 지난 명령의 page를 node 0에 남겨 새 무거운 명령의 뜨거운 page가 CXL에서 시작할 수 있다. 하지만 이 묶음(N0 2 GiB, coding RSS 약 2.2 GiB)에서는 그 효과가 실행 사이 변동보다 크지 않다.
2. **hand-off 준비 비용**: step이 짧다(hand-off 전체 시간 302 vs 391 ms, 1회 측정). 경계에서 node 0이 이미 비어 있어 hand-off 직전 내리기·사전 복사가 적기 때문이다. 정지 시간은 같다.
3. **DRAM 점유**: step은 쉬는 VM의 DRAM을 비우고, 전통은 VM마다 node 0(N0)을 계속 잡는다. VM guest는 host의 DRAM 압박을 볼 수 없으므로, 전통 tiering에서는 쉬는 VM이 DRAM을 내놓지 않는다. 이것이 용량(받을 수 있는 VM 수) 쪽의 구조적 장점 후보다. 다만 이번 64 VM 실행에는 시간별 DRAM 점유 기록이 없어 실측 숫자는 아직 없다.

11-28 측정(step-locality)에서 뜨거운 page 집합은 step 경계에서 바뀌지 않았다. 그러니 step 경계가 "뜨거운 집합이 바뀌는 순간"이어서 유리한 것은 아니다. 남는 장점은 hand-off 준비 비용과 쉬는 VM의 DRAM 반납이다. 성능만 보면 지금 근거로는 **전통 tiering으로도 충분하다**고 답한다. step의 가치는 용량과 이동성 쪽에서 실측해야 한다(다음 실험: 같은 DRAM 예산에서 전통 tiering으로 받을 수 있는 VM 수와 step으로 받을 수 있는 VM 수 비교).
