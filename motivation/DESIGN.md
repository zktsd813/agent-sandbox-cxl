# Motivation 실험 공통 설계

실험 10개가 같이 따르는 하드웨어, kernel, VM 모양, trace 출처, 선정 규칙, 반복과 통제를 정한다. 실험마다 다른 부분은 각 디렉토리 README의 "설계 상세"에 있다.

표시 규칙: [실측]은 우리 서버에서 잰 값, [trace 기록]은 trace에 적힌 값, [가정]은 근거를 두고 정한 값, [미정]은 아직 정하지 않은 것이다.

## 1. 하드웨어

| 항목 | bud05 (A) | bud04 (B) |
|---|---|---|
| CPU | Xeon Gold 6548Y+ 2소켓, 소켓당 32코어 | 같음 |
| 실험에 쓰는 범위 | NUMA 0만: CPU 0-31, DRAM 128 GB(node 0) | 같음 |
| NUMA 1 | 다른 사용자 몫. Codex 빌드만 여기서 돈다(측정에 쓰지 않음) | 다른 사용자 몫 |
| SMT | 끔(부팅 옵션 `nosmt`) | 같음 |
| 주파수 | governor `performance`, turbo 켬(`boost=1`) | 같음 |
| CXL | SK Niagara DCD. HPA 창 128 GiB(`memmap=128G^0x2880000000`). 이 중 64 GiB extent를 2 GiB devdax lane 32개로 쓴다(시작 0x3880000000). metadata lane 1개, data lane 31개(62 GiB). 두 서버가 같은 장치를 나눠 쓰고 서버 사이 일관성은 없다. 지연 661 ns, 읽기 10 GB/s [실측, 11-12] | 같은 장치 |
| DSA | dsa0 work queue(복사, 반납) | 같음 |
| disk | Samsung 990 PRO 1 TB(`/Serverless`). snapshot 이미지와 실행 기록 | 같은 모델 |

turbo는 켜 둔다. 기존 DRAM-only 기준 실행(12-01, 12-02)이 모두 turbo를 켠 채 돌았기 때문이다. 끄면 그 기준 실행을 전부 다시 돌아야 한다.

### 실행 전에 맞출 host 설정 (바꾸려면 승인 필요)

| 설정 | 지금 | 실험 중 값 | 이유 |
|---|---|---|---|
| host swap | 두 서버 모두 swap 장치 1개가 켜져 있음 | 끔(실행 동안 `swapoff`, 끝나면 되돌림) | DRAM을 한도까지 채우는 실험(2.1 (c), 2.4)에서 guest RAM(memfd)이 swap으로 나가면 "VM이 잡은 DRAM"이 실제보다 작게 잡힌다 |
| KSM | bud05 켬(`run=1`), bud04 끔 | 두 서버 모두 끔 | 서버마다 다르다. memfd guest RAM은 KSM 대상이 아니라 영향은 작을 것으로 보이지만, ksmd의 CPU 사용과 차이를 없앤다 |
| THP | `enabled=madvise`, `shmem_enabled=never` | 그대로 | guest RAM(memfd)이 4 KiB page로 잡힌다. 2.3 (a)의 4 KiB 접근 측정에 따로 바꿀 것이 없다 |
| host NUMA balancing | 켬 | 그대로 | Firecracker와 daemon이 NUMA 0에 membind돼 node 사이로 옮겨지지 않는다 |
| page cache | 실행마다 비움(`E2_DROP_CACHES=1`) | 그대로 | |

측정 중에는 두 서버의 lab.lock과 quiet.lock을 잡는다(`scripts/root-lab.sh`). 측정하는 host에서는 Codex 빌드를 NUMA 1에서만 돌린다. host daemon `pvcopyd-fleet`의 우선순위는 nice −10이다(12-02 결정).

## 2. Kernel

### host

- **지금:** 두 서버 모두 `6.6.0-rc6-roam-20261128`이다. Roam 프로젝트 kernel에 IOMMU SVA 수정을 더한 것이다(11-28). Roam 소스는 다른 프로젝트 소유다.
- **새 host kernel [계획].** repo의 `kernel/host/`에서 빌드한다. guest kernel(`kernel/guest/`)과 분리한다.
  1. 기반: SK DCD 기본 kernel. Ira Weiny DCD v3(6.6.0-rc6, commit `d3da9e88`)에 SK의 DCD 지원을 더한 것이다.
     - SK가 더한 것: `drivers/cxl` mbox DCD 처리, `drivers/dax/hmem`, `drivers/base/memory.c`, e820 `memmap=^` 옵션, `fs/namei.c`의 dax node 생성, `tools/dcd_tools`.
     - 출처: `~/Serverless-CXL` commit `91d105f49`(2025-11-17)의 `niagara_kernel/`. 이 경로는 그 뒤 바뀐 적이 없다.
     - Niagara 연구 수정이 들어간 `~/Niagara-serverless/kernel`은 쓰지 않는다.
  2. IOMMU SVA flush 수정(upstream e7ad6c2a4b1a). 없으면 DSA가 hand-off나 반납 뒤 잘못된 변환을 쓸 수 있다.
  3. 우리 host patch: `cxl-static-capacity`, KVM EPT 재사용(`kvm-dax-*`). 지금은 Roam kernel용 module로 빌드한다.
  4. `dcdctl`(SK `dcs-app` 패키지)과 `dcd_handler`가 이 kernel에서 그대로 도는지 부팅 뒤 확인한다.
- **원칙:** motivation 실험 전체를 한 kernel에서 돈다. 새 kernel로 바꿀 거면 실험 시작 전에 두 서버를 함께 바꾼다. 바꾸면 기존 기준 실행도 새 kernel에서 다시 돈다. 바꾸는 데는 두 서버 재부팅이 필요하다(승인 필요).

### guest

- Linux 6.12.119 + patch 6개(`patches/linux-guest`, 합친 뒤 `kernel/guest/`). 모든 실험이 같은 guest kernel과 config(`guest.config`)를 쓴다.
- DRAM-only VM: guest NUMA node 하나.
- pool VM:
  - node 0 = DRAM, node 1 = CPU 없는 CXL node.
  - HMAT로 node 1을 느린 메모리로 알린다(`--guest-hmat on`). 끄면 Linux tiering이 node 1을 같은 계층으로 봐서 내리기와 올리기를 하지 않는다(11-30에 겪음).
- guest 메모리 기록: 5초마다(`--guest-memlog 5`). 공유 예산 조건은 balloon을 켠다(`--guest-balloon on`).

## 3. VM 모양

| workload | vCPU | guest RAM | 근거 |
|---|---|---|---|
| coding (사람 있음, 자동) | 8 또는 2 | 6 GiB(혼합 trace), 16 GiB(v8h) | image의 명령이 vCPU 8 폭 실행에서 3코어 이상으로 퍼지면 8, 아니면 2 [실측 폭 실행 + 가정] |
| RL rollout | 같은 규칙 | 2 GiB(fmt 묶음은 7 GiB) | 기록된 RL 실행 크기 |
| Terminal-Bench | 과제 선언값 | 과제별(대부분 2 GiB) | Terminal-Bench 2.0 선언 |

Firecracker guest RAM은 크기가 고정이고, host DRAM은 guest가 처음 건드릴 때 잡힌다. 그래서 "VM 메모리"는 guest RAM 크기가 아니라 host가 실제로 잡은 양으로 잰다. 측정한 VM은 guest RAM과 host가 잡은 양 두 축을 모두 적는다.

v8h 56대 DRAM-only 실행(12-01)의 host DRAM 최대치는 0.1~4.7 GiB였다 [실측]. guest kernel 바닥은 12-02 driver 정리 뒤 약 48 MiB다.

## 4. trace 출처

| workload | 명령 | 대기 | 출처 |
|---|---|---|---|
| 자동 coding | SWE-bench Multilingual의 mini-SWE-agent trajectory. 실제 image에서 명령 그대로 | 모델 대기 = trajectory 기록 간격 [trace 기록] | `inputs/manifests/fixed78.json` 목록과 core-trace image |
| 사람 있는 coding | 위와 같은 실제 명령 | turn 안은 모델 대기. turn 사이는 Azure Copilot agent session(2026-10, 30만 개)의 사용자 대기 [trace 기록]. 30분에서 자름 [가정] | `inputs/traces/azure-copilot` |
| RL rollout | 한 repo의 서로 다른 trajectory 8개를 함께 시작 [가정: 한 과제의 rollout 8개를 대신함] | 기록된 모델 대기 ×1 | fixed78 RL 묶음, iter2 기록 |
| Terminal-Bench | Terminus-2 trajectory. network 설치가 있는 것은 뺌 | 기록 간격 | `inputs/tb2`, `traces/tb2_convert.py` |

- 모든 생성기는 seed를 고정한다(혼합 trace 기본 11). seed와 생성 명령을 실행 기록에 남긴다.
- 끝나지 않는 명령이 알려진 session은 뺀다(`fluent__fluentd-3616` 34번).
- 종료 코드가 기록과 다른 명령은 계속 재생한다(`--allow-diverged`). 다만 따로 세어 보고한다.

## 5. 반복과 통제

- 그림 하나를 만드는 표본은 VM 수십 대, 명령 수천 개, 대기 수천 번이다. 그래서 조건마다 실행은 1회를 기본으로 한다.
- 두 조건의 비율을 보는 실험(2.2 (b), 2.3 (c))은 잡음 바닥을 잰다. DRAM 기준 실행을 두 번 돌아 "DRAM ÷ DRAM"의 차이를 낸다. 이 차이보다 작은 효과는 효과로 보지 않는다.
- 시간이 되는 비교 실험은 조건 순서를 ABBA로 바꿔 2회씩 돈다.
- 지표는 평균과 중앙값, 비율을 쓴다. tail 지표(p99 등)는 쓰지 않는다.
- 배치와 수용은 현재 상태만 본다(남은 메모리, 살아 있는 VM 수, 요청값). 예측은 쓰지 않는다.
- 실험 코드에 audit, hash, checksum 검사를 넣지 않는다.

## 6. 실행 순서와 kernel 전환

1. 새 host kernel을 `kernel/host/`에서 빌드한다(NUMA 1, 설치 안 함).
2. 사용자 승인 뒤 두 서버에 설치하고 재부팅한다. DCD reprobe와 `dcdctl` 확인을 한다(`dcdctl add/release`는 먼저 묻는다).
3. 새 kernel에서 기준 실행부터 다시 돈다: v8h 56대 DRAM-only, 혼합 trace DRAM-only.
4. 그다음 motivation 실험을 README의 순서대로 돈다.

새 kernel이 늦어지면 2.3 (c)만 지금 kernel에서 미리 볼 수 있다. 이 결과는 그림에 쓰지 않는다.
