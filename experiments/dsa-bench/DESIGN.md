# DSA 복사·cache 정리 bench와 Firecracker 설계

이 디렉터리는 독립적인 사용자 공간 실험이다. Firecracker·KVM·runner 파일은 바꾸지 않는다.
실제 장치 bench와 두 host probe는 운영자가 실행한다. `--fake`는 제어 경로 모형이며 물리 증거가 아니다.

## 현재 장치에서 가능한 범위

2026-11-24 bud05에서 읽기만 한 dsa0 값은 `version=0x100`, `gen_cap=0x40915f0107`,
`numa_node=0`, `pasid_enabled=1`, `state=disabled`이다.
Memory write의 CC 지원인 GENCAP[2]는 1이지만, 구형 Cache Flush의 CC 지원 GENCAP[3]은 **0**이다.
따라서 현재 bud05에서 DSA writeback-only/retain을 사용할 근거는 없다. `--flush retain --legacy-retain`은
이 비트가 없으면 장치를 열기 전에 거절한다. CPU clwb가 preclean의 기본 경로다.
장치 정보는 실제 복사·cache flush 실행 결과와 구분한다. bud04의 같은 비트는 운영자가 확인해야 한다.

[Intel 341204-003US Rev 1.2](https://kib.kiev.ua/x86docs/Intel/DSA/341204-003.pdf)의
§8.3.17, §9.2.2는 CC에 따른 invalidate/retain과 별도 지원 비트를 정의한다.
[341204-005US Rev 2.1](https://cdrdv2-public.intel.com/671116/341204-Intel-Data-Streaming-Accelerator-Spec.pdf)의
revision history에는 Rev 2.0에서 writeback-only 지원을 제거했다고 명시되어 있다.
새 명세의 §3.11, §8.1.3에서는 Cache Flush의 CC를 reserved로 둔다.
오래된 예제의 CC=1을 새 장치에 그대로 보내면 안 된다.

## 도구의 계약

- 시스템 `<linux/idxd.h>`의 `dsa_hw_desc`와 completion record를 직접 사용한다. descriptor는 64-byte,
  completion은 32-byte 정렬이 필요하며, 이 구현은 둘 다 64-byte 정렬한다. reserved 영역은 0이다.
- dedicated user WQ만 지원한다. open → 4 KiB write-only portal mmap → SFENCE → MOVDIR64B →
  completion status acquire-load polling 순서다. 일반 메모리를 portal에 memcpy하지 않는다.
- CRAV|RCR을 모든 descriptor에 설정한다. BOF/CC는 memmove·flush leaf에만 설정한다.
  Batch·NOOP의 reserved BOF/CC는 0이다. PASID/priv는 0으로 두며 dedicated WQ의 PASID를 사용한다.
- Batch는 연속 2 MiB memmove descriptor 배열이다. 마지막 payload가 하나면 NOOP 하나를 추가한다.
  top과 모든 leaf completion의 성공 및 completed descriptor 수를 검사한다.
- 모든 TC selector는 0이므로 data·leaf completion·batch completion은 같은 group TC-A를 사용한다.
  leaf 사이 순서에는 의존하지 않는다. 서로 겹치는 복사나 nested batch는 만들지 않는다.
- queue마다 outstanding top descriptor는 최대 하나다. 한 wave를 모든 WQ에 제출한 뒤 전부 완료해야
  다음 wave를 낸다. WQ가 full인데 MOVDIR64B로 밀어 넣는 일을 피한다. 대기열이 작은 실험이므로
  최대 outstanding 수를 늘리는 최적화와 구별해야 한다.
- batch가 데이터 전체를 소비하면 뒤 WQ는 idle일 수 있다. `wqs_used`, 실제 batch min/max,
  `payload_descriptors`, `padded_noops`를 기록한다. configured WQ 수만 보고 병렬도를 추정하지 않는다.
- memmove는 남은 범위를 WQ에 분배하고 WQ의 max transfer로 제한한다. Batch leaf는 항상 2 MiB다.
  크기는 `--chunks` × 2 MiB이며 1..512를 허용한다. suite는 {1,16,128,512}를 사용한다.
- CXL은 단일 `/dev/daxN.0`의 지정 offset에 MAP_SHARED|MAP_POPULATE로 매핑한다. DRAM은
  anonymous 또는 memfd MAP_POPULATE다. DAX offset·크기는 해당 devdax align도 만족해야 한다.
  CXL 방향의 cache 연산 대상은 CXL 자체이고, d2d에서는 DRAM destination이다.
- memmove `--cc`와 `--bof`는 각각 0/1이다. `--flush invalidate`는 CC=0,
  `--flush retain --legacy-retain`은 지원하는 1.x 장치에서만 CC=1이다.
  cache flush의 source 필드는 reserved 0이고 destination에 범위를 넣는다.
- CPU 비교군은 libc memcpy, SSE2 streaming store NT(1/4 threads), clwb+SFENCE,
  clflushopt+MFENCE다. NT worker마다 SFENCE하고 전부 join한다. 4-thread 시간에는 생성/join도 포함된다.
  worker는 기본 CPU24..27, main은 CPU24다. `--cpus`는 0..31만 허용하고 inherited affinity도 검사한다.
  메모리 node0 바인딩은 실행 명령의 `numactl --membind=0`로 지정한다.
- 매 반복 전에 source pattern과 destination sentinel을 다시 쓴다. 준비·flush·검증 시간은 측정 밖이다.
  `cold`는 양쪽 invalidate, `warm`은 양쪽을 clean 상태로 읽어 채움, `dirty`는 destination 쓰기 후
  flush 생략이다. cache 정리는 선택한 target에 적용한다. residency는 보장할 수 없으며 의도한 조건이다.
- wall은 CLOCK_MONOTONIC, 제출 main CPU는 CLOCK_THREAD_CPUTIME_ID다. process CPU와 NT worker
  CPU 합도 별도로 기록한다. busy polling이므로 DSA가 main CPU 시간을 자동으로 절감한다고 가정하지 않는다.
  DSA 수치는 descriptor 준비·제출·polling을 포함하며 mmap·prefault는 제외한다.
- `--verify`는 timed operation 뒤 byte 비교다. cache 연산에서는 target byte 보존만 확인한다.
  복사 뒤 로컬 CPU 비교 성공만으로 장치까지 도달하거나 peer가 최신 값을 읽는다고 주장하지 않는다.
- 완료 오류는 raw status, bytes/descs completed, fault address/info, invalid flags를 JSONL error로 남기고
  nonzero 종료한다. 자동 재제출·CPU fallback은 없다. timeout도 성공으로 집계하지 않는다.
  실패 종료에서는 backing을 먼저 재사용하지 않고 FD/portal을 닫는다. 커널 drain이 막히면 종료도
  지연될 수 있다. 운영자는 진행 중인 DMA의 quiescence 없이 같은 범위를 덮어쓰면 안 된다.

Linux 근거: [idxd UAPI](https://github.com/torvalds/linux/blob/v6.8/include/uapi/linux/idxd.h),
[cdev open/mmap/release](https://github.com/torvalds/linux/blob/v6.8/drivers/dma/idxd/cdev.c),
[sysfs ABI](https://github.com/torvalds/linux/blob/v6.8/Documentation/ABI/stable/sysfs-driver-dma-idxd).
실제 머신의 커널 차이는 장치 시험에서 별도로 확인해야 한다.

## 두 host 비일관 probe

CXL과 제어 TCP는 별개다. A가 listen하고 B가 연결한다. 크기·invalidate·dirty·fake 여부가
일치해야 한다. offset은 양쪽 JSONL에 서로 기록하며 DAX geometry에 따라 다를 수 있다. 양쪽 DAX 이름이 같아도 같은 물리 범위를 뜻하는지 운영자가 HPA 기준으로 확인해야 한다.
VM/EPT/metadata와 겹치지 않는 전용 scratch 범위를 사용한다. A는 그 범위를 파괴적으로 초기화한다.

1. A는 0x11을 CPU로 CXL에 쓰고 clwb+SFENCE한다. TCP로 초기화 완료를 보낸다.
2. B는 invalidate한 뒤 **전체 byte**가 0x11인지 검사해 자기 cache에 옛 사본을 만든다. READY를 보낸다.
3. `--dirty 1`이면 A는 0x3c로 CXL을 덮어써 자기 cache를 dirty하게 둔다. 그 뒤 source DRAM에서
   offset별 pattern을 DSA memmove CC=0으로 복사한다. A는 이 사이 CXL을 다시 읽지 않는다.
4. DSA 완료 뒤 A가 TCP로 알리면 B는 `--invalidate 1`에서만 clflushopt+MFENCE하고 pattern을 검사한다.
   `first_bad`가 최초 전체 scan의 mismatch다. 0x11/0x3c 진단 count는 그 다음 scan이다.
5. B의 검사 뒤 A는 CXL 전체에 clwb+SFENCE해 남아 있을 수 있는 dirty 옛 줄을 강제로 내린다.
   B는 이때 항상 invalidate한 뒤 다시 검사한다. `after_a_writeback_bad`가 늦은 덮어쓰기 검출값이다.

네 조합은 receiver invalidate 유/무 × writer dirty 유/무다. invalidate 유인 첫 검사와 모든 마지막 검사는
mismatch 0을 요구한다. invalidate 무인 첫 검사는 mismatch가 있어도 관측 결과로 남긴다.
무효화 없이도 최신 값이 보이는 결과는 eviction·prefetch·플랫폼 snoop의 영향일 수 있어 무효화 생략의 증명이 아니다.
작은 기본 2 MiB로 반복해야 오래된 줄이 cache에 남을 가능성이 높다. dirty 조건도 순간 residency를 증명하지는 않는다.
B의 옛 줄은 clean이어야 한다. 비소유 host가 dirty를 보유한 일반 경쟁 쓰기는 이 프로토콜의 범위 밖이다.

CC=0은 memory 방향 **hint**이며 host 간 fence가 아니다. 정상 completion은 로컬 DMA 완료 조건이다.
장치·bridge까지의 posted write 전파가 관측에 영향을 줄 수 있다. readback/barrier 요구가 확인되면 별도 변형으로
측정해야 한다. 현재 baseline에는 destination readback을 몰래 추가하지 않았다.
이 실험은 실제 CXL coherency domain과 토폴로지에 종속되며 통과해도 임의 장애·소유권 위반을 보장하지 않는다.

`--fake --fake-file regular-file`로 두 프로세스가 일반 파일을 공유하는 TCP 시험이 가능하다.
이는 coherent page cache를 쓰므로 stale-line 결과를 흉내 내거나 물리 검증 통과로 집계하지 않는다.

## sysfs 설정·원복

`configure.py setup --wqs 1..4 --engines 1|4 --size 32 --priority 10 --bof 0|1`을 root 운영자가 실행한다.
항상 dsa0의 group0 하나에만 연결하고 나머지 WQ·engine은 group -1로 둔다. dsa2는 접근하지 않는다.
총 WQ size 128 한도를 사전 검사한다. 선택한 WQ는 user/dedicated, ATS on, 가능한 경우 PRS on,
max transfer 1 GiB, max batch 1024다. driver_name 속성이 있는 커널은 user로 지정한다.
`drivers/idxd/bind`로 device를, `drivers/user/bind`로 WQ를 켠다. accel-config/module/chmod 호출은 없다.

원래 disabled·clients 0이어야 시작한다. 모든 변경 속성을 일반 JSON 파일에 exclusive-create해 보존한다.
setup 실패는 복원을 시도한다. `reset --state-file ...`은 clients 0을 확인하고 WQ/device unbind 후
속성과 원래 disabled 상태를 검증한 다음 snapshot을 지운다. 복원 실패 시 snapshot을 남기므로 원인을 해결하고
같은 reset을 다시 실행한다. `--dry-run`은 sysfs를 읽고 예정 write만 출력하며 snapshot도 만들지 않는다.
테스트의 `--sysfs`는 일반 파일 fixture만 위한 대체 root다.

## Firecracker 적용 지점과 완료 조건

기존 [NONCOHERENT.md](../../implementation/virtual_machine/NONCOHERENT.md)의 소유권·dirty record·fence 순서를
보존한다. 이 문서는 31a의 `FC_COPY_CPUS` 옆에 넣을 인터페이스 **초안**이며 FC에 구현하지 않았다.

| 용도 | DSA 후보와 배치 | commit 전에 기다릴 조건 |
|---|---|---|
| demotion | DRAM→CXL memmove, 2 MiB chunk 또는 dirty page run | DMA 전부 완료, 필요한 home writeback, pending dirty record 재등록 뒤 KVM mapping/tier commit |
| background promotion | CXL→staged DRAM/memfd memmove | 소유자·generation 고정, source invalidate, dirty 추적 또는 최종 정지 재복사 뒤 mapping 교체 |
| preclean | 원래는 writeback-only | 이 장치는 retain 미지원이므로 CPU clwb+SFENCE 유지; invalidate로 바꾸면 성능/계약 변화를 별도 검증 |
| preinvalidate | clean stale CXL 범위에 CFLUSH CC=0 | 모든 range 완료 뒤 consumed epoch 및 응답 |
| release invalidate | retire/PROT_NONE 이후 유지 view에 CFLUSH CC=0 | background 완료를 다음 import/preinvalidate가 join한 뒤 local clean 표시 사용 |

Promotion source가 비소유 기간에 stale해졌을 수 있다면 **DSA read 전에** receiver invalidate가 필요하다.
Demotion에서 CC=0만으로 기존 CPU home writeback을 즉시 없애지 않는다. probe·반복 guest/hash 검증 후에만
장치별 최적화를 opt-in한다. release background는 vCPU/I/O/alias가 접근하지 않는 기존 협력 계약을 따른다.
EPT·owner·metadata·mailbox cache 정리와 identity 검사는 작은 CPU 경로를 유지한다.

인터페이스 초안:

```text
FC_COPY_ENGINE=cpu|dsa                 # 기본 cpu
FC_COPY_CPUS=24,25,26,27               # 31a의 CPU 경로 및 DSA 제출 worker affinity
FC_DSA_WQS=/dev/dsa/wq0.0[,/dev/dsa/wq0.1,...]
FC_DSA_BATCH=128
FC_DSA_CC=0
FC_DSA_BOF=0                          # BOF=1은 별도 fault-stall 정책 검토 뒤
FC_CACHE_ENGINE=cpu|dsa               # 별도 기본 cpu; dsa여도 preclean retain은 CPU
```

Rust 쪽은 `copy_ranges(src, dst, ranges) -> Result<CompletedCopy, CopyError>`와
`maintain_ranges(kind, ranges) -> Result<CompletedMaintenance, Error>`를 공통 경계로 둔다.
2 MiB에 맞지 않는 dirty 4 KiB run도 descriptor 길이로 표현하고 range 수에 따라 batch한다.
성공 토큰은 전 range와 generation을 포함하며 mapping 전환·record publish는 토큰을 받은 뒤에만 한다.
성능 log에는 engine 선택, fallback 사유, 제출/완료/정리 bytes, WQ 수, wall/CPU 시간을 남긴다.

### SVA/PASID와 lifecycle

최종 exec를 마친 **Firecracker 자신의 mm**에서 WQ를 연다. 커널 open이 iommu_sva_bind_device와
전용 WQ PASID 설정을 담당한다. 동일 mm의 copy worker들은 같은 context를 쓸 수 있다.
Jailer가 미리 연 FD를 다른 mm/exec에 넘기고 PASID도 자동으로 바뀐다고 가정하면 안 된다.
portal은 VM_DONTCOPY이므로 open 후 fork도 지원 경로로 삼지 않는다.

Jail 내부에 해당 WQ 장치와 접근 권한을 준비하고, seccomp 설치 **전에** open/mmap·worker 생성·
completion/descriptor prefault를 끝낸다. init 실패는 CPU로 선택을 바꾼다. 실행 중 필요한 clock/futex/exit 등은
실제 FC filter와 대조한다. MOVDIR64B와 completion polling은 syscall이 아니다. bench의 libc/thread/socket
syscall 목록을 그대로 VMM seccomp에 허용하지 않는다. host DSA의 PASID이며 guest PASID는 필요하지 않다.

DAX MAP_POPULATE는 SVA 지원의 증명이 아니다. 해당 devdax VMA/PFN과 IOMMU fault 경로의 호환성을
실제 장치에서 확인해야 한다. staging memfd는 정상 RAM VMA로 유지하고 mapping 교체·munmap·free 전에
모든 outstanding descriptor를 drain한다. completion·descriptor list는 DRAM에 두고 수명과 정렬을 보장한다.

### 기다림·page fault·fallback

먼저 짧은 busy poll로 latency를 측정한다. background promotion/release에는 별도 기존 worker에서
bounded polling/backoff를 사용하고 event loop에 완료를 전달하는 방법을 검토한다.
WQ FD의 poll은 커널 cdev에서 **오류 알림**이지 descriptor별 완료 event가 아니다. FD epoll을 완료 대기로
오해하면 안 된다. 새 보조 thread의 seccomp/affinity·join 순서도 FC 수명과 맞춘다.

BOF=0에서 page fault는 partial completion이다. bytes completed를 기록하고 전체 성공으로 처리하지 않는다.
BOF=1은 PRI/SVA가 fault를 해결할 때까지 막힐 수 있고 MAP_POPULATE만으로 영구 residency가 보장되지 않는다.
completion/list 자체 fault는 BOF 설정과 별개로 stall할 수 있다. locked/prefault DRAM 및 안정된 DAX mapping,
작업 deadline, 오류 처리 경계를 함께 설계한다.

제출 전 open/config/feature 실패는 31a CPU 경로로 즉시 fallback할 수 있다. 제출 후 partial fault에서는
일단 전 WQ를 확실히 quiesce하고 source generation이 여전히 유효함을 확인한 뒤 CPU로 해당 복사 전체를
다시 실행한다. timeout·device error로 drain 완료를 확인하지 못하면 CPU와 DMA가 동시에 같은 target을
쓰게 만들지 않고 VM을 정지 상태로 유지한다. 실패 중 성공 record/clean 표시/tier commit을 발행하지 않는다.
cache invalidate 실패도 quiescence 뒤 CPU clflushopt를 다시 완료해야 한다. 이미 발행한 epoch를 되돌리는
식의 fallback은 허용하지 않는다.

## 실행과 해석

빌드·장치 없는 시험:

```bash
nice -n 19 taskset -c 24-31 numactl --membind=0 make -C experiments/dsa-bench
nice -n 19 taskset -c 24-31 numactl --membind=0 make -C experiments/dsa-bench check
python3 experiments/dsa-bench/configure.py setup --wqs 4 --engines 4 --dry-run
```

운영자용 실제 명령은 [31e 보고서](../../.codex-runs/31e.report.md)에 그대로 있다.
`bench.sh DAX OFFSET NEW_OUTPUT_DIR`는 dsa0 설정과 복원을 포함한 전체 matrix다.
`DRAM=memfd`, `VERIFY=1`, `REPEAT=3`를 선택할 수 있다. 새 결과 디렉터리만 허용하며 장시간 걸릴 수 있다.
retain은 미지원이라 matrix에서 제외한다. 다른 1.x 장치에서 지원이 확인되면 별도 retain 명령으로 측정한다.

판정은 물리 정확성 통과가 먼저다. 이후 방향·크기별 median/tail wall과 main/process CPU를 CPU baseline과
비교한다. cache flush는 cold/warm/dirty를 따로 보고 byte/s만으로 cache hit 효과라고 단정하지 않는다.
2 GiB 전송 capability나 4 engines는 CXL 장치 약 10 GB/s라는 주어진 병목을 제거한다는 뜻이 아니다.
현재 물리 실행 결과가 없으므로 demotion/promotion의 속도 향상이나 cache 정리 대체 가능 여부는 미판정이다.
