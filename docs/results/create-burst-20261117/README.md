# sandbox용 host kernel 객체의 동시 생성·제거 (2026-11-17)

sandbox 하나를 띄우려면 host kernel에 객체를 만들어야 한다. microVM은 가상 network 장치(TAP), cgroup, KVM의 VM 객체가 필요하고, container는 network namespace와 cgroup이 필요하다. 공개 자료는 이 객체들을 한꺼번에 만들 때 kernel lock 때문에 시작이 느려진다고 보고한다(Modal, RunD, secure container network 논문). 우리 이전 측정에서는 이 느려짐이 보이지 않았다. 그래서 guest는 띄우지 않고 객체만 만들고 지우면서 어디서 직렬화되는지 쟀다.

도구는 `experiments/contention/create_burst.py`다. 원값은 [scale.json](scale.json)(worker 수), [size.json](size.json)(burst 크기), [mixed.json](mixed.json)(제거 중 생성), [trace.json](trace.json)(lock 위치)에 있다.

1~5절은 객체만 잰 것이라 microVM 하나를 만드는 비용이 아니다. 그래서 같은 날 실제 Firecracker microVM을 guest가 준비될 때까지 만들고 지우는 측정을 더했다(6절). 도구는 `experiments/contention/create_vm.py`, 원값은 [vm-scale.json](vm-scale.json)과 [vm-mixed.json](vm-mixed.json)이다.

## 결론

1. **생성은 직렬이지만 싸다.** microVM용 묶음(TAP + bridge 연결 + cgroup + VM 객체)은 worker를 1개에서 32개로 늘려도 초당 약 760 → 1,220개다. 그래도 384개가 0.32초, 960개가 0.83초에 끝난다. 우리 이전 측정에서 느려짐이 안 보인 이유다.
2. **container용 묶음은 생성도 느리다. 원인은 namespace가 아니라 udev다.** container용 묶음(namespace + 장치 쌍 + cgroup)은 하나에 26 ms이고, 32개 worker로도 초당 174개다. 384개에 2.2초, 960개에 5.9초가 걸린다. namespace만 만들면 1.1 ms다. host 쪽에 장치 쌍(veth)이 보이면 udev가 장치마다 약 20 ms의 CPU를 쓰고, 그동안 다음 생성이 같은 lock을 기다린다(5절).
3. **제거가 생성보다 10~30배 느리고 직렬이다.** microVM용 묶음은 하나씩 지우면 36 ms, 32개 worker로도 초당 94개다. 384개에 4.1초, 960개에 10.3초가 걸린다. namespace도 지우는 호출은 바로 돌아오지만 장치가 실제로 사라지는 속도는 초당 약 105개다.
4. **제거가 진행 중이면 생성이 그 뒤에 묶인다.** 384개를 지우는 동안 다른 384개를 만들면 생성이 0.32초에서 4.5초로 늘어난다(14배). 생성 하나의 지연은 p90 20 ms → 545 ms, p99 33 ms → 737 ms다. 생성은 제거가 끝날 때 같이 끝난다.
5. **원인은 lock 두 개다.** network 설정 lock(`rtnl`)과, RCU 정리를 기다리는 `rcu_barrier`다. `rcu_barrier`는 TAP 제거와 VM 객체 제거가 모두 거친다. namespace 생성은 여기에 sysfs 조회 lock(`kernfs`)이 더해진다.
6. **실제 microVM 하나를 만드는 데는 0.30초가 들고, host kernel 객체는 그중 1% 미만이다(6절).** boot가 0.24초(CPU 0.23초), 디스크 준비가 0.05~0.09초, TAP이 0.4 ms다. 생성은 CPU가 정해서 코어 수를 따라 빨라진다(32코어에서 초당 68개). TAP을 미리 만들어 두어도 생성 시간은 그대로다. 제거는 실제 microVM에서도 network 장치가 있으면 초당 77개에서 멈추고, 그동안 겹친 생성의 p99가 0.43초에서 0.92초로 늘어난다.

## 조건

| 항목 | 값 |
|---|---|
| host | bud05, Xeon Gold 6548Y+, NUMA 0의 물리 코어 0-31. kernel 6.6.0-rc6. 측정 중 다른 부하 없음(load 0.02) |
| 방식 | 객체 N개를 worker P개가 나눠 만든다. worker는 코어 하나씩에 고정하고 barrier에서 함께 시작한다. 다 만든 뒤 두 번째 barrier에서 함께 지운다 |
| 반복 | 조건마다 3회, 아래 표는 중앙값. lock 추적은 1회 |
| 재는 값 | N개 전체에 걸린 시간, 객체 하나의 지연, worker CPU 시간, 장치가 실제로 사라질 때까지의 시간 |
| guest | 띄우지 않는다. Firecracker도 실행하지 않는다 |

객체 종류는 다음과 같다.

| 이름 | 만드는 것 |
|---|---|
| TAP | 가상 network 장치 하나 (ioctl) |
| TAP + bridge | TAP을 만들고 bridge에 붙이고 켠다 (ioctl). 우리 harness가 microVM마다 하는 일이다 |
| TAP + bridge (`ip` 명령) | 같은 일을 `ip` 명령으로 한다. `sandbox.py`와 같은 경로다 |
| network namespace | namespace 하나, 장치 쌍(veth) 하나를 만들어 한쪽을 namespace에 넣고 다른 쪽을 bridge에 붙인다 (`ip` 명령) |
| cgroup | cgroup v2 디렉터리(cpu, memory, io, pids 켬)를 만들고 프로세스 하나를 넣는다 |
| VM 객체 | KVM에 VM 하나와 vCPU 하나를 만든다. 메모리는 붙이지 않는다 |
| microVM용 묶음 | TAP + bridge, cgroup, VM 객체 |
| container용 묶음 | network namespace, cgroup |

## 1. worker 수를 늘려도 빨라지지 않는다

객체 384개를 만들고 지웠다.

**생성**

| 종류 | 1 worker | 4 | 16 | 32 | 하나의 지연 p50 (1 → 32 worker) |
|---|---|---|---|---|---|
| TAP | 0.13초 | 0.14초 | 0.15초 | 0.15초 | 0.3 → 4.9 ms |
| TAP + bridge | 0.19초 | 0.20초 | 0.25초 | 0.26초 | 0.5 → 24 ms |
| TAP + bridge (`ip` 명령) | 0.77초 | 0.26초 | 0.25초 | 0.25초 | 2.0 → 20 ms |
| cgroup | 0.15초 | 0.15초 | 0.18초 | 0.22초 | 0.4 → 16 ms |
| VM 객체 | 0.12초 | 0.045초 | 0.021초 | 0.021초 | 0.3 → 0.6 ms |
| microVM용 묶음 | 0.50초 | 0.37초 | 0.31초 | 0.32초 | 1.2 → 24 ms |
| network namespace | 9.9초 | 5.2초 | 2.7초 | 2.1초 | 26 → 164 ms |
| container용 묶음 | 9.7초 | 6.6초 | 2.9초 | 2.2초 | 26 → 170 ms |

- **TAP, bridge 연결, cgroup은 완전히 직렬이다.** worker를 32배 늘려도 전체 시간이 같거나 조금 늘고, 객체 하나의 지연이 worker 수만큼 늘어난다.
- **VM 객체 생성만 코어 수를 따라 빨라진다.** 초당 3,200 → 18,000개다.
- **`ip` 명령을 쓰면 worker 하나일 때만 느리다.** 프로세스를 띄우는 비용(명령 하나에 약 1 ms)이 worker를 늘리면 나뉘고, 그 뒤는 kernel 쪽 직렬 구간이 정한다.
- **network namespace는 32개 worker에서 4.6배만 빨라진다.** 그동안 worker CPU 시간 합은 4.7초뿐이다. 32코어 × 2.1초 중 대부분을 lock을 기다리며 잤다.
- **namespace를 만든 뒤 udev가 뒤처리를 끝내는 데 5.4초가 더 걸렸다**(32 worker). TAP에서는 0.05초다.

**제거**

| 종류 | 1 worker | 4 | 16 | 32 | 하나의 지연 p50 (1 → 32 worker) |
|---|---|---|---|---|---|
| TAP | 3.8초 | 2.1초 | 1.5초 | 1.3초 | 9 → 104 ms |
| TAP + bridge | 6.2초 | 3.8초 | 3.7초 | 3.6초 | 16 → 276 ms |
| cgroup | 0.16초 | 0.11초 | 0.012초 | 0.013초 | 0.2 → 0.8 ms |
| VM 객체 | 3.6초 | 1.8초 | 1.2초 | 1.0초 | 9 → 80 ms |
| microVM용 묶음 | 13.9초 | 5.7초 | 4.2초 | 4.1초 | 36 → 277 ms |
| network namespace (장치가 사라질 때까지) | 3.6초 | 3.5초 | 3.6초 | 3.7초 | – |
| container용 묶음 (장치가 사라질 때까지) | 3.8초 | 3.7초 | 3.9초 | 3.8초 | – |

- **TAP 하나를 지우는 데 9 ms, VM 객체 하나를 지우는 데 9 ms가 든다.** 만드는 데는 각각 0.3 ms다.
- **32개 worker로도 microVM용 묶음은 초당 94개까지만 지운다.**
- **namespace는 지우는 호출이 0.7 ms에 돌아온다.** 실제 정리는 kernel worker 하나가 뒤에서 하고, 장치는 초당 약 105개씩 사라진다. worker 수와 무관하다.
- **11-06 실행 끝에서 본 값과 맞는다.** Firecracker 192개를 한꺼번에 종료할 때 3.2~3.6초(초당 55~60개)였다([microVM 시스템 자원 경합](../microvm-system-20261106/README.md) 실행 기록).

## 2. burst 크기에는 비례한다

worker 32개로 객체 수를 바꿨다.

| 종류 | 96개 생성 / 제거 | 384개 | 960개 |
|---|---|---|---|
| TAP + bridge | 0.06초 / 0.95초 | 0.26초 / 3.6초 | 0.76초 / 9.5초 |
| microVM용 묶음 | 0.09초 / 1.1초 | 0.32초 / 4.1초 | 0.83초 / 10.3초 |
| network namespace | 0.51초 / 1.0초 | 2.1초 / 3.7초 | 5.8초 / 8.8초 |
| container용 묶음 | 0.52초 / 0.9초 | 2.2초 / 3.8초 | 5.9초 / 9.1초 |

- 객체 하나당 비용은 burst 크기와 무관하게 같다. 생성은 microVM용 묶음 약 0.9 ms, container용 묶음 약 6 ms다. 제거는 둘 다 약 10 ms다.
- 이미 있는 장치가 960개로 늘어도 하나당 비용이 커지지 않았다.

## 3. 제거 중에는 생성이 묶인다

worker 16개가 384개를 지우는 동안, 다른 코어의 worker 16개가 새로 384개를 만들었다.

| 종류 | 생성만 할 때 | 제거와 겹칠 때 | 지연 p90 | 지연 p99 |
|---|---|---|---|---|
| TAP + bridge | 0.25초 | 3.9초 | 15 → 687 ms | 18 → 1,017 ms |
| microVM용 묶음 | 0.32초 | 4.5초 | 20 → 545 ms | 33 → 737 ms |
| network namespace | 2.8초 | 5.6초 | 151 → 171 ms | 185 → 2,911 ms |
| container용 묶음 | 2.9초 | 5.7초 | 156 → 202 ms | 190 → 2,099 ms |
| VM 객체 | 0.024초 | 0.027초 | 0.7 → 0.8 ms | 13 → 12 ms |
| cgroup | 0.26초 | 0.30초 | 24 → 25 ms | 45 → 53 ms |

- **생성이 끝나는 시각이 제거가 끝나는 시각과 같다.** TAP + bridge에서 제거는 3.8초, 그와 겹친 생성은 3.9초다.
- **network 장치를 건드리는 종류만 묶인다.** VM 객체와 cgroup은 영향이 없다.
- **제거 쪽은 느려지지 않는다.** 겹칠 때 3.8초, 혼자일 때 3.9초다.
- **11-06 실행의 드문 긴 준비 시간(1.5~4.2초)은 이것으로 설명되지 않는다.** 그 31건 주변에 다른 VM의 종료가 겹친 경우가 없었다.

## 4. 어느 lock인가

worker 32개, 384개에서 bpftrace로 lock 대기를 호출 위치별로 더했다. 대기 합은 기다린 task를 모두 더한 값이라 걸린 시간보다 크다.

| 종류 | 단계 | 걸린 시간 | lock 대기 합 | 가장 큰 위치 |
|---|---|---|---|---|
| TAP | 생성 | 0.17초 | 3.4초 | network 설정 lock(`rtnl`). netlink 요청과 `dev_ethtool`(새 장치를 조회하는 udev 쪽) |
| TAP | 제거 | 1.4초 | 18.1초 | `rcu_barrier` (장치 등록 해제 뒤 정리, 18.0초) |
| TAP + bridge | 생성 | 0.28초 | 7.0초 | bridge 설정 lock(`br_ioctl`, 5.0초) |
| TAP + bridge | 제거 | 3.7초 | 32.5초 | `rtnl` (30초) |
| VM 객체 | 생성 | 0.03초 | 0.8초 | VM의 kernel thread를 cgroup에 넣는 lock |
| VM 객체 | 제거 | 0.9초 | 17.8초 | `rcu_barrier` (VM의 page table 정리, 17.5초) |
| cgroup | 생성 | 0.20초 | 4.9초 | 부모 디렉터리 lock (같은 부모 아래에 만들어서) |
| microVM용 묶음 | 제거 | 4.2초 | 54.8초 | `rtnl` 40초, `rcu_barrier` 11초 |
| network namespace | 생성 | 3.4초 | 371초 | sysfs 조회 lock(`kernfs`) 145초, `rtnl` 42초 |

- **제거가 느린 이유는 RCU 정리를 기다리기 때문이다.** `rcu_barrier`는 한 번에 하나만 돌고, 한 번이 수 ms다. TAP 제거와 VM 객체 제거가 같은 lock을 탄다.
- **bridge에 붙은 장치를 떼는 동안 `rtnl`이 오래 잡힌다.** 그래서 같은 시간에 새 장치를 만드는 쪽이 기다린다(3절).
- **namespace 생성의 대기는 worker만의 것이 아니다.** 새 장치마다 udev가 sysfs를 읽기 때문에 대기 횟수가 290만 번이다. 추적을 켜면 namespace 생성이 2.1초에서 3.4초로 느려져서, 이 줄은 위치만 본다.

## 5. 왜 생성은 싸고 제거는 느린가

생성과 제거는 같은 lock으로 직렬화된다. 차이는 lock 안에서 객체 하나에 쓰는 시간이다.

**제거는 일하는 것이 아니라 기다린다.** worker 하나로 384개를 처리할 때 객체 하나의 시간과 그중 CPU를 쓴 시간이다.

| 종류 | 생성: 걸린 시간 / CPU | 제거: 걸린 시간 / CPU |
|---|---|---|
| TAP | 0.34 / 0.23 ms | 9.8 / 0.26 ms |
| TAP + bridge | 0.49 / 0.36 ms | 16.1 / 0.44 ms |
| VM 객체 | 0.31 / 0.16 ms | 9.5 / 0.34 ms |
| cgroup | 0.39 / 0.36 ms | 0.43 / 0.49 ms |

- 생성은 걸린 시간이 거의 다 CPU 시간이다. 새 객체는 등록하기 전까지 아무도 보지 못하므로 기다릴 대상이 없다.
- 제거는 97%가 대기다. kernel은 다른 CPU가 그 객체를 더는 읽지 않는다는 것을 확인한 뒤에야 메모리를 돌려준다(RCU grace period). 이 확인은 host 전체에서 한 번에 하나씩 진행되고 한 번에 수 ms가 든다. 그래서 worker를 늘려도 줄지 않는다.
- cgroup 제거가 빠른 것은 기다리지 않고 뒤로 미루기 때문이다.

**bridge에 붙은 장치는 network 설정 lock을 쥔 채로 기다린다.** bridge가 없는 TAP으로 3절을 다시 했다([mixed-tap.json](mixed-tap.json)).

| 종류 | 생성만 | 제거와 겹칠 때 |
|---|---|---|
| TAP (bridge 없음) | 0.15초 | 0.19초 |
| TAP + bridge | 0.25초 | 3.9초 |

- bridge가 없으면 제거 중에도 생성이 묶이지 않는다. 대기가 lock을 놓은 뒤에 일어나기 때문이다(4절의 `rcu_barrier`).
- bridge에서 떼는 동작은 `rtnl`을 쥔 채 기다린다. 4절에서 TAP + bridge 제거의 대기가 `rtnl`에 몰린 것과 맞는다. kernel 코드를 직접 확인한 것은 아니다.

**container용 묶음의 생성이 느린 것은 udev 때문이다.** worker 하나로 100개씩 만들면서 `ip` 명령의 시간과 systemd-udevd가 쓴 CPU를 쟀다(`experiments/contention/create_udev.py`).

| 만드는 것 | 하나에 걸린 시간 | udev CPU |
|---|---|---|
| namespace만 | 1.1 ms | 0 |
| namespace + 장치 쌍, 양쪽 다 namespace 안 | 4.5 ms | 0 |
| namespace + 장치 쌍, 한쪽은 host + bridge 연결 | 25.2 ms | 20.7 ms |
| 장치 쌍, 양쪽 다 host | 21.4 ms | 36.9 ms |
| TAP, host | 0.94 ms | 0.10 ms |

- namespace 자체는 싸다. 느려지는 것은 host namespace에 장치 쌍(veth)이 나타날 때다.
- udev가 veth 하나마다 약 20 ms의 CPU를 쓴다. 그동안 udev가 network 설정 lock과 sysfs lock을 쓰고, 다음 `ip` 명령이 그 뒤에서 기다린다. 4절에서 namespace 생성의 대기가 sysfs 조회에 몰린 것과 맞는다.
- TAP에는 udev가 거의 반응하지 않는다(0.1 ms). 장치 종류에 따라 왜 다른지는 확인하지 않았다. 이 host의 기본 link 정책(`99-default.link`)에는 `MACAddressPolicy=persistent`가 있다.
- udev 설정을 바꾸면 이 비용이 줄어들 수 있지만, host 설정을 바꾸는 일이라 해 보지 않았다.

## 6. 실제 microVM을 만들고 지울 때

1~5절은 객체만 만들었다. 여기서는 Firecracker microVM을 guest가 명령을 받을 준비가 될 때까지 만들고, 모두 준비된 뒤 지웠다.

| 항목 | 값 |
|---|---|
| microVM | vCPU 1개, 메모리 2 GiB, `sandbox.py`와 같은 kernel·디스크 구성. image는 미리 만든 6 GiB rootfs 하나를 읽기 전용으로 함께 쓴다 |
| 생성 단계 | 디스크 준비(명령 디스크 `mkfs`, 8 GiB 쓰기 디스크 `mkfs`) → TAP 생성과 bridge 연결 → Firecracker 시작부터 guest의 준비 신호까지(boot) |
| 제거 단계 | Firecracker 종료(guest 메모리 반환, VM 객체 제거) → TAP 제거 → 디스크 파일 삭제 |
| 방식 | 192개를 worker P개가 나눠 만든다. worker는 앞의 것이 준비되면 다음 것을 만들므로 동시에 P개가 만들어진다. microVM은 코어 0-31에서 돈다 |
| 반복 | worker 수 실험 2회, 제거 중 생성 3회. 표는 중앙값 |
| guest 상태 | 준비된 뒤 아무 명령도 돌리지 않고 대기한다. 이때 microVM 하나가 잡는 메모리는 83 MiB다 |

**생성 (TAP을 그 자리에서 만들 때)**

| worker | 192개 전체 | 초당 | 하나에 걸린 시간 p50 / p99 | 디스크 준비 | TAP | boot (CPU / 코어 대기) |
|---|---|---|---|---|---|---|
| 1 | 59.6초 | 3.2개 | 0.31 / 0.32초 | 65 ms | 0.4 ms | 244 ms (235 / 0) |
| 4 | 16.0초 | 12개 | 0.33 / 0.38초 | 85 ms | 0.7 ms | 246 ms (237 / 0) |
| 16 | 4.5초 | 43개 | 0.36 / 0.42초 | 80 ms | 0.7 ms | 277 ms (264 / 3) |
| 32 | 2.8초 | 68개 | 0.44 / 0.55초 | 89 ms | 2.0 ms | 343 ms (279 / 68) |

- **microVM 하나의 생성은 0.30초이고 거의 다 boot다.** boot는 CPU를 0.23초 쓴다. 디스크 준비가 그다음이다.
- **host kernel 객체는 1% 미만이다.** TAP 생성과 bridge 연결은 0.4~2 ms다.
- **생성은 CPU가 정한다.** worker를 늘리면 코어 수만큼 빨라지고, 32코어를 다 쓰면 코어를 기다리는 시간(68 ms)이 붙는다. 1절의 직렬 구간(초당 약 1,200개)에 닿기 한참 전에 CPU가 먼저 찬다.

**network 조건을 바꿨을 때 (192개 전체, worker 32개 / 1개)**

| 조건 | 생성 | 제거 |
|---|---|---|
| TAP을 그 자리에서 만듦 | 2.81초 / 59.6초 | 2.47초 / 10.8초 |
| TAP을 미리 만들어 둠 | 2.77초 / 57.2초 | 2.58초 / 10.3초 |
| network 장치 없음 | 2.73초 / 56.6초 | 0.58초 / 7.1초 |

- **TAP을 미리 만들어도 생성 시간은 같다.** 차이는 3% 안이다.
- **network 장치가 있으면 제거가 4배 느리다.** 생성에는 영향이 없다.

**제거**

| worker | TAP 있음: 192개 전체 (초당) | 하나에 걸린 시간 (종료 / TAP 제거) | network 장치 없음: 192개 전체 (초당) |
|---|---|---|---|
| 1 | 10.8초 (18개) | 51 ms (31 / 18) | 7.1초 (27개) |
| 4 | 4.1초 (46개) | 89 ms (63 / 27) | 2.9초 (67개) |
| 16 | 2.5초 (76개) | 198 ms (114 / 85) | 0.82초 (235개) |
| 32 | 2.5초 (78개) | 370 ms (190 / 180) | 0.58초 (330개) |

- **TAP이 있으면 초당 77개 안팎에서 멈춘다.** worker를 16개에서 32개로 늘려도 같다. 객체만 잰 값(초당 94개, 1절)과 같은 자리다.
- **network 장치가 없으면 worker를 따라 빨라진다.** VM을 종료하는 것만으로는 초당 330개까지 간다.

**제거 중 생성 (worker 16개가 192개를 지우는 동안 다른 worker 16개가 192개를 만듦)**

| 조건 | 192개 전체: 생성만 → 제거와 겹칠 때 | 하나에 걸린 시간 p50 | p90 | p99 |
|---|---|---|---|---|
| TAP을 그 자리에서 만듦 | 4.6초 → 6.3초 | 0.37 → 0.41초 | 0.41 → 0.76초 | 0.43 → 0.92초 |
| TAP을 미리 만들어 둠 (boot 단계만) | – | 0.27 → 0.37초 | 0.31 → 0.51초 | 0.34 → 0.55초 |
| network 장치 없음 | 4.3초 → 4.4초 | 0.35 → 0.35초 | 0.39 → 0.39초 | 0.41 → 0.42초 |

- **실제 microVM에서도 제거 중에는 생성이 늦어진다.** 꼬리가 두 배가 된다. 객체만 잴 때의 14배(3절)보다 작은 것은 생성 시간의 대부분이 lock과 무관한 boot이기 때문이다.
- **늘어난 시간은 CPU가 아니라 대기다.** boot의 CPU 시간은 266 → 267 ms, 코어 대기는 5 → 4 ms로 그대로다.
- **TAP을 미리 만들어 두어도 boot가 늦어진다.** Firecracker가 TAP을 열고 guest가 network를 켜는 동작도 같은 lock을 거치는 것으로 보인다. 위치를 추적하지는 않았다.
- **network 장치가 없으면 겹쳐도 그대로다.** 원인이 코어 경쟁이 아니라 network 장치 제거라는 대조다.
- **제거 쪽도 조금 느려진다.** TAP이 있을 때 2.7초 → 3.8초다.
- TAP을 미리 만든 조건은 디스크 준비 단계가 회차마다 달라서(81 → 138 ms, 원인 모름) 전체 시간 대신 boot 단계만 적었다.

**미리 만들어 두는 것의 값.** 이 host에서 microVM 하나를 미리 만들어 두면 요청 때 0.30~0.44초를 건너뛰고, 대기하는 동안 83 MiB를 잡는다. kernel 객체만 미리 만들면 건너뛰는 것이 2 ms 이하다. image를 받고 푸는 시간, 생성 요청이 배치를 기다리는 시간, guest 안에서 의존성을 설치하는 시간은 이 측정에 없다.

## 7. 뜻

**우리 환경에서 생성이 안 느려진 이유.** microVM이 쓰는 객체는 직렬이어도 하나에 1 ms 아래다. 우리가 띄운 최대 192개면 0.2초 안쪽이다. 실제 microVM에서는 boot의 CPU 0.23초가 먼저 한계가 된다(6절). container 쪽에서 본 큰 값은 host에 보이는 장치 쌍에 udev가 반응하는 비용(하나 약 20 ms)과 그 위의 network 설정 도구에서 나온다.

**느려지는 조건은 제거다.** 아래 두 경우는 측정값으로 계산한 것이고, 그 조건으로 sandbox를 돌려 본 것은 아니다.

| 경우 | 계산 | 결과 |
|---|---|---|
| LLM 대기마다 sandbox를 내리고 명령 때 다시 만드는 방식 | sandbox 하나가 5.2초마다 명령 경계를 지난다(264개 trace). 노드당 microVM 800개(DSec)면 초당 154번 제거와 154번 생성 | 장치까지 지우면 제거 한계(실제 microVM 초당 77개)를 넘는다. network 장치를 남겨 두고 VM만 종료하면 한계가 초당 약 330개로 올라간다. 처음부터 boot하면 생성에만 CPU가 초당 154 × 0.23초, 곧 35코어가 든다 |
| 동기 RL에서 앞 wave가 끝나는 동안 다음 wave를 만드는 경우 | wave 약 230개를 한꺼번에 지우면 약 2.4초 | 그동안 요청된 생성은 p90 0.5초, 최대 약 0.8초 늦는다 |

**이 repo의 설계와 닿는 곳**
- **VM을 살려 두는 방식은 이 경로를 타지 않는다.** 평소 메모리만 CXL에 두고 VM 객체와 network 장치는 그대로 두면, 명령마다 제거·생성이 없다. snapshot으로 내렸다 올리는 방식과 갈리는 지점이다.
- **hand-off의 도착 쪽은 미리 만들어 둔 객체가 있어야 한다.** 목표가 10 ms 미만인데, 묶음 하나를 그 자리에서 만들면 혼자일 때 1.2 ms지만 burst에서는 p99 49 ms, 다른 제거와 겹치면 p90 545 ms다.
- **hand-off의 출발 쪽은 객체를 바로 지우지 말아야 한다.** 하나를 지우는 데 36 ms이고, 그 사이 같은 노드의 생성이 묶인다. 남겨 두었다가 다음 도착에 다시 쓰는 쪽이 맞다.

**motivation으로서의 한계.** 생성 burst만으로는 문제가 되지 않는다. 문제가 되는 것은 제거가 잦거나 몰릴 때이고, 실제 workload에서 제거가 그만큼 잦은지는 아직 재지 않았다. RL rollout은 sandbox를 10~30분에 한 번 지우므로 노드당 초당 1개쯤이다.

## 8. 측정이 다루지 않은 것

- **1~5절에는 guest와 VMM이 없다.** Firecracker 시작, guest boot, 디스크 준비는 6절에서만 쟀다.
- **일을 한 microVM의 제거.** 6절의 microVM은 준비만 되고 명령을 돌리지 않아 83 MiB만 잡고 있다. 명령을 돌려 메모리를 수 GiB 쓴 microVM은 page를 돌려주는 비용이 더 든다.
- **image 준비와 guest 안 준비.** rootfs는 미리 만들어 둔 것을 쓴다. image를 받고 푸는 시간, 의존성 설치, 생성 요청의 대기열은 없다.
- **snapshot에서 복원하는 생성.** 6절은 매번 guest kernel을 처음부터 boot한다. 복원 호출 시간과 복원 뒤 명령 시간은 11-18에 따로 쟀다([snapshot 복원 뒤 명령 시간](../restore-first-cmd-20261118/README.md)).
- **network 설정 도구.** 주소 할당, 방화벽 규칙, 경로 설정을 하는 도구(CNI)는 쓰지 않았다. 논문의 400개 20.7초에는 이것과 microVM 시작이 들어 있다.
- **격리 도구.** Firecracker jailer의 chroot와 권한 내리기는 없다.
- **다른 kernel.** 6.6 하나에서 쟀다. RunD는 4.19였고, 최근 kernel은 `rtnl`을 namespace별로 나누는 작업이 들어갔다.
- **규모.** 한 서버, worker 32개, 객체 960개까지다. bridge 하나에 붙일 수 있는 장치는 1,024개다.
- **cgroup 배치.** 모든 cgroup을 같은 부모 아래에 만들었다. 부모가 다르면 부모 디렉터리 lock은 나뉜다.
- **udev와 systemd-networkd.** 켜 둔 채 쟀다. 새 장치마다 이들이 반응하는 비용이 포함돼 있고, 따로 떼지 않았다.

## 다시 돌리는 방법

```
sudo -n python3 -I experiments/contention/create_burst.py --out scale.json --n 384 --workers 1 4 16 32 --rounds 3
sudo -n python3 -I experiments/contention/create_burst.py --out size.json --kinds tap-br netns microvm container --n 96 960 --workers 32 --rounds 3
sudo -n python3 -I experiments/contention/create_burst.py --out mixed.json --mixed --kinds tap-br kvm cgroup microvm netns container --n 384 --workers 16 --rounds 3
sudo -n python3 -I experiments/contention/create_burst.py --out trace.json --n 384 --workers 32 --trace
```

만드는 것은 모두 `cb`로 시작한다(bridge `cbbr0`, 장치 `cbt*`·`cbv*`, namespace `cbn*`, cgroup `/sys/fs/cgroup/cbench`). 끝날 때 지운다.

6절의 실제 microVM 측정이다. `experiments/contention`에서 돌린다.

```
sudo -n python3 create_vm.py --candidates .local/reward-eval/candidates.json --entry Fatal1ty__mashumaro-116_14600-eval --n 192 --workers 1 4 16 32 --net ondemand pre none --rounds 2 --out .local/create-vm/scale.json
sudo -n python3 create_vm.py --candidates .local/reward-eval/candidates.json --entry Fatal1ty__mashumaro-116_14600-eval --n 192 --workers 16 --net ondemand pre none --rounds 3 --mixed --out .local/create-vm/mixed.json
```

bridge `cvbr0`와 장치 `cvt*`를 만들고 끝날 때 지운다. 작업 디렉터리는 `.local/create-vm/work`다.
