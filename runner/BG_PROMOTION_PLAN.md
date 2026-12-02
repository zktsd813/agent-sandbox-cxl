# 도착 뒤 background promotion과 빠른 demotion (구현 계획)

2026-11-24 작성. 기준 코드는 `vm-cleanup` ded30cf(guest NUMA node 0 집 할당)이다. 설계 근거는 [GUEST_NUMA_PLAN.md](GUEST_NUMA_PLAN.md)와 같은 날 "DRAM handoff" 논의다.

용어: **demotion = DRAM → CXL**, **promotion = CXL → DRAM**.
- 코드의 처음 CXL 배치 단계(`cxl_ram.rs` apply promote, `metal.py`의 `operation='promote'`)는 이름과 달리 demotion이다.
- 아래 문서는 사용자 뜻으로만 쓴다.

## 지금 (ded30cf, 실측 1 GiB node 0)

1. demotion (VM 멈춤, 대기 시간): 0.95–1.37초
   - 복사 0.53초(thread 1개), EPT 미리 채우기 0.48초(page마다 fault 경로 26만 번), mapping 0.1초
2. 넘기기: VM 멈춤 4.7 ms
3. promotion (runner가 VM을 다시 멈춤): 1.33초. 대부분 CXL에서 읽는 복사다.

## 목표

- **promotion을 VM이 도는 동안 뒤에서 한다.** 도착하면 node 0이 CXL 자리에 있는 채로 바로 돈다. 뒤에서 덩어리씩 DRAM으로 옮기고, 묶음마다 아주 짧게만 멈춘다.
- **demotion을 빠르게 한다.** 멈춘 채로 하는 것은 그대로 두고 세 부분을 줄인다.
  - 복사를 여러 thread로 나눈다.
  - KVM이 이어진 CXL 자리의 512칸을 계산으로 바로 채운다.
  - 이어진 덩어리는 한 번에 mapping한다.
- 넘기기 경로, 소유권, node 0 자리 표, cache 정리 규칙은 바꾸지 않는다.

## background promotion (Firecracker)

- `FC_BG_PROMOTE=1`이면 Import가 내부 resume한 직후(목적지가 owner가 된 뒤) promoter thread를 시작한다.
- 대상은 집(`homes[c] != MAX`)이 있는 node 0 덩어리 전부다. chunk 번호 오름차순으로 처리한다.
- 묶음(`FC_BG_PROMOTE_BATCH`개) 하나의 순서
  1. **도는 중 복사:** CXL 집 → 새 DRAM(memfd overlay 자리). 아직 guest 주소에 붙이지 않는다. copy thread는 `FC_BG_PROMOTE_CPU`에 고정한다.
  2. **짧게 멈춤:** 기존 vCPU pause를 쓴다.
     - 복사 중 guest가 쓴 page를 KVM dirty log로 찾아 그 page만 다시 복사한다.
     - 거둔 dirty bit는 넘기기의 cache 정리 누적에도 그대로 남겨야 한다. 지금 dirty 수집 경로와 같은 누적을 쓴다.
     - guest HVA를 DRAM overlay로 `MAP_FIXED`한다.
     - `KVM_EPT_TIER {dram=1}`(eager 없이). 첫 접근 때 채워진다.
     - `homes[c] = MAX`로 바꾸고 owner marker(word 7 = homes hash)를 갱신한다.
  3. **재개.**
  4. **도는 중 정리:** 비운 CXL 집을 clflushopt(내려쓰기 + 무효화)로 정리한 뒤 이 host의 빈 목록에 돌려준다. 이 host cache에 남은 dirty line이 나중에 다른 VM 데이터를 덮는 일을 막기 위해서다.
- **중단:** owner에게 Pause, MemoryTier, EptAdoptClean, EptAdoptExport가 오면 먼저 promoter를 멈추고 join한다.
  - 진행 중 묶음은 commit 전이면 버린다. 버린 DRAM 사본은 해제하고 집은 그대로다. commit 후면 끝낸다.
  - 아직 CXL에 있는 덩어리는 집을 그대로 갖는다. 다음 demotion은 promotion된 덩어리만 다시 옮긴다.
- **영수증:** 끝나거나 중단될 때 한 줄을 남긴다.
  `EPT_BGPROMOTE_JSON {"chunks":n,"promoted":k,"batches":b,"cancelled":bool,"copy_ns":..,"recopy_pages":..,"pause_ns":[...],"pause_max_ns":..,"start_mono_ns":..,"end_mono_ns":..,"total_ns":..}`
  - `start_mono_ns`은 Import resume 시각(CLOCK_MONOTONIC)이다.
  - 이때 `FC_POOL_STATE`도 갱신한다.
- `FC_BG_PROMOTE`가 0이거나 없으면 지금 동작 그대로다.

## 빠른 demotion

### Firecracker
- 복사: `FC_COPY_CPUS`(CPU 목록)의 thread들이 덩어리를 나눠 non-temporal 복사 + sfence한다. 없으면 지금처럼 thread 1개다.
- mapping: guest GPA와 CXL 집이 함께 이어지는 덩어리 묶음은 `MAP_FIXED` 한 번으로 붙인다. 30c의 `mapping_runs`를 재사용한다.
- KVM: 덩어리마다 `KVM_EPT_TIER {dram=0, flags=1|4}`를 부른다. KVM이 `EINVAL`이면 `flags=1`(fault 경로)로 다시 부른다.
- `EPT_TIER_JSON` field는 그대로다. `eager_pages`는 direct fill로 채운 칸도 센다.

### KVM (`kvm-dax-state.patch`)
- `KVM_EPT_TIER` flags bit `4` = **이어진 CXL 자리 direct fill**. `dram=0`일 때만 허용한다. struct는 그대로다.
  1. 덩어리 PT zap, DRAM bit clear, TLB flush를 지금처럼 한다.
  2. memslot HVA로 덩어리 첫 page와 마지막 page의 PFN을 지금 쓰는 hva→pfn 경로로 구한다.
  3. `last == first + 511`이고 둘 다 CXL 창 안이어야 한다. 아니면 `-EINVAL`(Firecracker가 fault 경로로 다시 부른다).
  4. CXL EPT extent에서 PT page를 할당하고, 512개 4 KiB leaf를 `first + i`로 채운 뒤 PMD에 연결한다. 위층이 없으면 기존 helper로 만든다.
  5. leaf bit는 dirty logging 중 fault 경로가 만드는 쓰기 가능 leaf와 같아야 한다. 이후 guest 쓰기가 PML/dirty log에 잡혀야 하므로 D bit 처리를 fault 경로와 맞춘다.
  6. `eager_pages = 512`.
- 그 밖의 경로(창 검사, release, adopt, `dram=1`)는 바꾸지 않는다.

## runner (`metal.py`, guest)

- `--bg-promote`(node 0 > 0일 때)
  - 양쪽 Firecracker에 `FC_BG_PROMOTE=1`, `FC_BG_PROMOTE_BATCH`, `FC_BG_PROMOTE_CPU`(lane의 flush CPU 옆 빈 CPU), `FC_COPY_CPUS`를 넘긴다.
  - 도착 뒤 runner의 멈춘 채 promotion(`promote_node0`)은 하지 않는다.
  - `--bg-promote-wait complete`(기본): 다음 hop 전에 `EPT_BGPROMOTE_JSON`을 기다린다.
  - `--bg-promote-wait <ms>`: 그만큼만 기다리고 다음 hop을 시작해 중단 경로를 탄다.
- guest `node0_bench`: node 0의 확인 영역 밖 고정 구간(기본 256 MiB)을 4 KiB마다 읽고 쓰는 pass를 반복한다. pass마다 guest monotonic 시각과 걸린 ns를 남긴다.
  - 도착 직후 시작해 promotion 동안과 끝난 뒤의 속도를 비교한다.
- 수집: `EPT_BGPROMOTE_JSON`(끝날 때까지 시간, 묶음별 pause, 다시 복사한 page), demotion `EPT_TIER_JSON`, `node0_bench` pass, 기존 VM 멈춤, pf_fixed, pool 보존 검사.
- suite case(이름 `numa-bg-` 접두)
  - **정확성** (lane queue 병렬, hashes on, node 0 = 1 GiB, dirty node 0, 25 iteration)
    - `numa-bg-correct-complete`: promotion이 끝난 뒤 다음 hop
    - `numa-bg-correct-cancel`: 도착 뒤 200 ms에 다음 hop(중단 경로)
    - 두 case 모두 promotion 중 guest dirty workload가 돌아 다시 복사 경로를 탄다.
    - 매 hop 두 node 확인 영역 검사와 덩어리 보존 검사를 한다.
  - **시간** (lane0 단독 순차, adopt, hashes off, 25 iteration)
    - node 0 = 256 MiB, 1 GiB × {background, 멈춘 채} × {1, 2}
    - VM 멈춤, demotion 시간(새 방식), promotion 끝날 때까지 시간, 묶음 pause 분포, `node0_bench` pass 시간을 잰다.
  - **SWE** (선택): `numa-bg-swe-n1024`. 기존 `numa-swe-n1024`(멈춘 채 promotion)와 명령 시간을 비교한다.
- `metal_report.py`: 위 값을 표로 만든다.

## 고정 인터페이스 (병렬 구현용)

| 이름 | 형식 | 없을 때 |
|---|---|---|
| `FC_BG_PROMOTE` | `0` 또는 `1` | 0: 지금 동작 |
| `FC_BG_PROMOTE_BATCH` | 묶음당 덩어리 수, 10진 | 16 |
| `FC_BG_PROMOTE_CPU` | CPU 번호. lane은 base+5 | 고정 안 함 |
| `FC_COPY_CPUS` | 쉼표 CPU 목록. lane은 base+2..base+6. demotion은 VM이 멈춘 동안이라 vCPU CPU도 쓴다 | thread 1개 |
| `KVM_EPT_TIER` flags | 1 = eager(fault 경로), 2 = lab skip flush(기존), **4 = 이어진 CXL direct fill(dram=0 전용)** | — |
| `EPT_BGPROMOTE_JSON` | 위 형식, 끝나거나 중단될 때 한 줄 | — |
| `NODE0_BENCH_JSON` | guest가 pass마다 `{"pass":i,"start_ns":..,"ns":..,"bytes":..}`, 끝에 요약 한 줄 | — |

lane CPU 배치: main base, base+1; vCPU base+2, base+3; flush base+4; promoter base+5; 남는 base+6; observer base+7.

## 나누어 맡기기

| 갈래 | 범위 |
|---|---|
| A | Firecracker: background promoter, 중단, 영수증, 여러 thread demotion 복사, 묶음 mapping, direct fill 호출과 fallback |
| B | KVM: `flags & 4` direct fill |
| C | runner와 guest: `--bg-promote`, `node0_bench`, case, 보고 |

D가 병합하고 통합 추적과 bundle을 맡는다.
