# guest NUMA node와 내릴 때 CXL 자리 할당 (구현 계획)

2026-11-24 작성. 구현 전 계획이며 코드는 아직 없다. 근거 코드는 `vm-cleanup` 1603255 기준이다.

## 목표

- guest는 node 0과 node 1을 본다.
  - node 0: vCPU 전부와 빠른 메모리. 평소에는 DRAM에 있다.
  - node 1: CPU가 없는 CXL 메모리.
- node 1은 지금처럼 VM의 고정 CXL 위치(선형 집)에 산다.
- node 0은 평소 DRAM에만 있고 CXL 자리가 없다.
  - 내릴 때 host의 빈 덩어리 목록에서 2 MiB 자리를 받는다.
  - 다시 올리면 그 자리를 목록에 돌려준다.
- 넘기기는 node 0이 모두 CXL에 있을 때만 한다. packet이 "node 0 덩어리 → CXL 위치" 표(homes)를 싣는다.
- 바꾸지 않는 것: release/adopt, 소유권 순서, 16 MiB EPT 영역, 단일 memslot admission.

## CXL 배치 (lane 0, VM 2 GiB, node 0 크기 N0)

- dax62.0과 dax63.0은 HPA가 이어진 4 GiB다. `metal.layout()`이 이미 연속 장치만 허용한다.
- EPT 16 MiB와 metadata 64 MiB를 dax63.0 끝으로 옮긴다.
  - `ept_offset` = 1968 MiB(16 MiB 정렬 유지), `metadata_offset` = 1984 MiB.
  - lane 1·2도 같은 규칙을 따른다.
- CXL 창: span offset [0, 4 GiB − 80 MiB). KVM은 CXL 계층 leaf가 이 창 안인지만 본다.
- node 1의 집: GPA g(g ≥ N0)는 `ram_offset + g`. 지금 식을 그대로 쓴다.
- 덩어리 pool: [0, N0) ∪ [2 GiB, 4 GiB − 80 MiB). N0 = 1 GiB이면 1,496개다.
- pool은 host마다 반씩 나눠 시작한다.
  - 덩어리는 VM을 따라 host를 옮긴다.
  - 올린 host의 목록으로 돌아간다.
  - host 사이에 공유하는 구조는 없다.

## KVM (`kvm-dax-state.patch`)

1. `struct kvm_ept_adopt`에 `window_bytes`를 더한다.
   - 0이면 `data_bytes`와 같다(기존 동작).
   - 2 MiB 정렬이어야 하고, EPT 영역과 겹치면 거절한다.
   - adopt는 packet 값과 같은지 비교한다.
2. fault 검사(`tdp_mmu.c` 추가 블록)를 바꾼다.
   - CXL 계층 leaf PFN ∈ [`data_base`, `data_base + window_bytes`).
   - DRAM 계층 leaf는 창과 EPT 영역 밖에 있어야 한다.
3. `KVM_EPT_TIER`의 eager를 내리기(`dram=0`)에도 허용한다.
   - 기존 fault 경로로 512 page를 채우면 PT가 CXL EPT 영역에 생기고, leaf가 새 집을 가리킨다.
   - 그러면 adopt한 뒤 node 0을 다시 채울 일이 없다.
   - 6.6 `make_spte`는 dirty 추적 중에 쓰기 가능한 칸을 만들면 page를 dirty로 표시한다(`spte.c:241`). 새 집으로 통째로 복사한 덩어리는 어차피 전부 쓰기 기록에 들어가므로 추가 비용은 없다.
4. release 검사와 admission(GPA 0, 크기 = `data_bytes`, 고정 HVA인 단일 memslot)은 그대로 둔다.

## Firecracker

### ACPI 표 (`src/acpi-tables`, `src/vmm/src/acpi/mod.rs`)

- `FC_GUEST_NODE0_BYTES`가 있을 때만 SRAT과 SLIT을 만든다. 없으면 지금과 같다.
- SRAT
  - 모든 vCPU의 Local APIC affinity를 domain 0에 둔다.
  - memory affinity는 [0, N0) → 0, [N0, RAM) → 1이고, 둘 다 enabled다.
  - 모든 RAM을 덮어야 한다. 덜 덮으면 Linux가 NUMA를 끈다.
- SLIT는 [[10,14],[14,10]]이다.
  - 14는 bud05 host의 node 0–CXL 값이다.
  - `FC_GUEST_SLIT_REMOTE`로 바꿀 수 있다.
- XSDT에 두 표를 추가한다. Cloud Hypervisor의 SRAT·SLIT 생성 코드를 참고한다.
- 제약
  - RAM ≤ 3 GiB: 32-bit MMIO가 3 GiB에서 시작하므로 단일 region이어야 한다.
  - N0는 2 MiB의 배수이고 4 MiB 이상이다.

### 부팅 배치 (`cxl_ram.rs`의 `apply` promote)

- node 1 [N0, RAM)만 선형 집에 복사하고 mapping한다.
- node 0 덩어리는 `local_overlay`로 DRAM overlay에 둔다.
- KVM INIT 직후 node 0 덩어리마다 DRAM 계층 bit를 켠다.
- 처음부터 node 0은 CXL 자리를 갖지 않는다.

### 빈 덩어리 목록

- `FC_POOL_FREE`는 `offset:bytes,...` 형식이고, offset은 장치 span 기준이다. 목록은 FC 프로세스 메모리에 둔다.
- 각 host의 FC 프로세스는 hop 뒤에도 준비된 수신자로 남는다. 그래서 host 목록을 계속 갖고 있다. lane당 VM 1개를 전제한다.
- 가장 낮은 offset부터 준다. 그래야 연속 구간이 생겨 mapping 횟수가 준다.

### 내리기 (node 0 덩어리)

1. 목록에서 offset을 받는다. 모자라면 요청 전체를 시작하기 전에 거절한다.
2. 2 MiB 전체를 non-temporal로 복사하고 sfence한다.
3. 그 offset을 guest HVA에 `MAP_FIXED`한다.
4. KVM 계층을 CXL로 바꾸고 eager로 채운다.
5. `homes[c]`에 offset을 적는다. 512 page 전부를 pending 기록에 넣는다.

node 1 덩어리를 올린 적이 있다면, 내릴 때는 지금처럼 선형 집에 dirty page만 복사한다.

### 올리기 (node 0 덩어리)

1. 현재 HVA(pool 덩어리)에서 memfd overlay로 복사한다.
2. `MAP_FIXED`한다.
3. KVM 계층을 DRAM으로 바꾼다(eager 선택).
4. `homes[c]`를 목록에 돌려주고 "없음"으로 표시한다.

### packet과 소유권

- Manifest에 `node0_bytes`와 `homes: Vec<u64>`를 더한다.
  - `homes`는 node 0 덩어리마다 한 칸이고, "없음"은 `u64::MAX`다.
  - release 때 "없음"이 하나라도 있으면 거절한다. 지금의 `local` 비어 있음 검사와 같은 자리다.
- owner word 7에 `homes`의 64-bit hash(FNV-1a)를 넣는다.
  - 지금 이 칸은 0이다.
  - 받는 쪽은 기존 marker 전체 비교로 이 값도 함께 검사한다.

### 받는 쪽 mapping

- node 1 선형 구간과 `homes`를 mapping한다. offset이 연속인 덩어리는 한 번에 mapping한다.
- preclean으로 manifest를 받을 때 미리 mapping한다. import 때는 달라진 칸만 다시 mapping한다.

### cache 정리 (`noncoherent.rs`)

- 지금은 page i의 주소를 `home + ram_offset + i×4096`으로 계산한다.
- 덩어리 단위 번역으로 바꾼다.
  - c < N0/2 MiB이면 `home + homes[c]`.
  - 아니면 `home + ram_offset + c×2 MiB`.
- 적용할 곳
  - source 내려쓰기
  - 받는 쪽 preinvalidate와 import 무효화
  - 이전 owner의 `release_invalidate`: 지금은 RAM 2 GiB 전체를 무효화한다. 바꾸면 node 1 선형 구간과 그 VM이 가졌던 `homes`만 무효화한다.

### 올리기 속도 (재 보고 필요할 때)

- 지금은 2 MiB당 2.59 ms다.
- 줄이는 방법
  - 한 번 멈춘 동안 여러 덩어리를 처리한다.
  - TLB 비우기를 1번만 한다.
  - node 0 memfd를 하나만 두고, 내릴 때 punch hole로 DRAM을 푼다.

### 실험용 원칙

- lab oracle과 hash 검사는 timing 경로에 넣지 않는다.
- 로그는 tier 요청 하나에 JSON 한 줄만 남긴다.

## 실험 driver (`metal.py`, `handoff_bench.py`)

- lane 배치를 바꾼다. EPT와 metadata를 장치 끝으로 옮긴다.
- `--node0-mib`를 더한다. 0이면 지금 동작이다. host별 pool 반쪽은 env로 넘긴다.
- guest 검사 payload: memmap 예약을 node 0 안에 하나, node 1 안에 하나 둔다.
- hop 순서 옵션
  1. 대기 중 내리기(`chunks=[]`, eager)
  2. preclean
  3. export
  4. 도착 뒤 node 0 올리기(선택)
- 보고 항목
  - hop별 `homes` 수
  - host별 빈 덩어리 수
  - 내리기, mapping, 올리기 시간
  - adopt 뒤 EPT violation 수

## 측정

1. 정확성
   - node 0과 node 1의 payload가 왕복 N번 뒤에도 맞는지 본다.
   - packet의 `homes`를 한 칸 바꾸면 받는 쪽이 거절하는지 본다.
   - 모든 덩어리가 정확히 한 곳(어느 host의 목록 또는 VM)에만 있는지 본다.
2. 시간 (N0 = 0, 256 MiB, 1 GiB)
   - 대기 중 내리기의 덩어리당 시간
   - 멈춤부터 도착 확인까지
   - 받는 쪽 mapping
   - adopt 뒤 EPT 다시 채우기. eager면 0이어야 한다.
   - 도착 뒤 올리기
   - 지금 구현(고정 집)과 비교한다.
3. 용량: VM이 잡은 CXL 바이트를 시간에 따라 본다. 고정 집은 RAM 전체이고, 할당 방식은 node 1과 내린 node 0의 합이다.
4. guest 배치: guest에서 SWE trace를 돌리며 node별 meminfo를 본다. node 0 크기별 test·build 시간도 잰다.

## 나누어 맡기기

- 인터페이스를 위 이름으로 고정하면 넷을 동시에 시작할 수 있다.
  - A: Firecracker ACPI 표와 guest 확인
  - B: KVM 창과 eager 내리기
  - C: Firecracker 할당, packet, mapping, 정리 번역
  - D: 실험 driver와 보고
- A와 C는 둘 다 `firecracker.patch`를 바꾼다. FC tree에 둘 다 적용한 뒤 patch를 다시 만든다.
- 실제 두 host 측정에는 module 적재와 DAX 사용이 필요하다. 사용자 승인 뒤에 한다.

## 한계 (실험용)

- lane당 VM 1개다. host 사이 목록 재분배와 crash 복구는 없다.
- KVM은 덩어리별 정확한 집이 아니라 창 안인지만 본다. 지금과 같은 협력 계약이다.
- VM은 3 GiB 이하여야 한다.
- guest 6.6은 CPU 없는 부팅 node를 DRAM tier로 둔다.
  - guest 안에서 demotion은 일어나지 않는다.
  - node 0을 먼저 쓰고, 넘치면 node 1을 쓴다.
- virtio-mem 크기 조절은 빠졌다. 나중에 node 1도 같은 `homes` 표로 덩어리를 할당하면 그대로 이어진다.

## 고정 인터페이스 (2026-11-24, 병렬 구현용)

네 갈래(A ACPI, B KVM, C Firecracker 할당, D driver)는 아래 이름과 형식을 그대로 쓴다. 바꿔야 하면 바꾸지 말고 보고서에 적는다.

### KVM ABI (B가 정의, C가 그대로 mirror)

```c
struct kvm_ept_adopt {
    __u64 base, bump, root;
    __u64 data_base, data_bytes;
    __u64 pages[3];
    __u32 role, flags;
    __u64 window_bytes; /* 새 칸, 맨 뒤. 0이면 data_bytes와 같다. */
};
struct kvm_ept_tier { __u64 chunk, dram, flags, local_pt, cxl_pt, eager_pages; }; /* 그대로 */
```

- struct 크기가 바뀌므로 `_IOWR` 번호도 바뀐다. 양쪽이 같은 정의를 쓰면 된다.
- 창: [`data_base`, `data_base + window_bytes`). 2 MiB 정렬, `window_bytes ≥ data_bytes`, EPT 영역과 겹치면 거절한다.
- CXL 계층 leaf PFN은 창 안이어야 한다. DRAM 계층 leaf는 창과 EPT 영역 밖이어야 한다.
- release는 leaf를 읽지 않는다. 비-leaf가 EPT extent/bump 안인지와 DRAM bit가 비었는지만 검사한다. CXL leaf의 창 검사는 fault 때 수행하고, ADOPT의 window 비교와 eager 내리기는 유지한다.
- adopt는 넘겨받은 `window_bytes`가 release 때 값과 같은지 비교한다.
- `KVM_EPT_TIER`의 `flags & 1`(eager)을 `dram = 0`에도 허용한다.

### Firecracker 환경 변수 (D가 넘기고 A·C가 읽는다)

| 이름 | 형식 | 없을 때 |
|---|---|---|
| `FC_GUEST_NODE0_BYTES` | 10진 바이트. 2 MiB 배수, 4 MiB 이상, RAM 미만. RAM ≤ 3 GiB | 0과 같다. SRAT/SLIT 없음, 할당 방식 꺼짐, 지금 동작 그대로 |
| `FC_GUEST_SLIT_REMOTE` | 10진 정수 | 14 |
| `FC_CXL_WINDOW_BYTES` | 10진 바이트, `FC_EPT_DATA_BASE` 기준 창 크기 | `FC_EPT_DATA_BYTES`와 같다 |
| `FC_POOL_FREE` | `offset:bytes,offset:bytes`. offset은 `FC_EPT_DATA_BASE` 기준, 모두 2 MiB 정렬 | 빈 목록 |
| `FC_POOL_STATE` | 파일 경로. 있으면 tier 요청·export·import 뒤마다 `{"free":[offset...],"homes":[...]}`를 덮어쓴다. 정확성 시험 전용, 시간 시험에서는 넘기지 않는다 | 쓰지 않음 |

### tier 요청과 영수증 (C가 쓰고 D가 읽는다)

- tier 요청 형식은 지금 그대로다. `tier.json` = `{"chunks":[DRAM에 둘 덩어리 번호...],"eager":bool}`. 목록에 없는 덩어리는 CXL로 간다.
  - 대기 중 내리기 = `{"chunks":[],"eager":true}`.
  - 도착 뒤 node 0 올리기 = `{"chunks":[0..N0/2MiB),"eager":true}`.
- tier 요청 하나에 log 한 줄: `EPT_TIER_JSON {"demoted":n,"promoted":n,"node0_demoted":n,"node0_promoted":n,"homes":k,"free":f,"copy_ns":..,"map_ns":..,"kvm_ns":..,"eager_pages":..,"total_ns":..}`. 덩어리마다 한 줄씩 남기지 않는다.
- import 영수증(`RESTORE_TIMING`의 import timing)의 `stages_us`에 `map_homes`를 더하고, 최상위에 `homes`(mapping한 node 0 덩어리 수)와 `map_calls`(mmap 호출 수)를 더한다.
- preinvalidate 영수증(`NONCOHERENT_JSON` event `preinvalidate`)에 `premapped`(미리 mapping한 덩어리 수)를 더한다.
- export manifest: `node0_bytes`(u64), `homes`(`Vec<u64>`, 덩어리마다 한 칸, 없음 = `u64::MAX`).
- owner word 7 = `homes`를 little-endian u64 바이트열로 본 FNV-1a 64. node 0이 없으면 0이다.
- fault `FC_EPT_FAIL=homes-tamper`: source가 hash를 계산한 뒤 packet의 `homes` 한 칸을 바꾼다. 받는 쪽은 resume 전에 거절하고 `METAL_HOMES_REJECT guest_stopped=true`를 남긴 뒤 fatal로 멈춘다.

### lane 배치 (D)

- 모든 lane: RAM은 첫 장치 offset 0, `ept_offset` = 1968 MiB, `metadata_offset` = 1984 MiB(둘 다 두 번째 장치).
- `FC_CXL_WINDOW_BYTES` = 4 GiB − 80 MiB (span 기준).
- `FC_POOL_FREE`: pool = [0, N0) ∪ [RAM, 4 GiB − 80 MiB)를 2 MiB 덩어리로 나눈다. A는 아래쪽 절반, B는 위쪽 절반을 받는다.
- `--node0-mib 0`이면 지금 동작과 같아야 한다. 이때 EPT·metadata 위치만 바뀐다.
