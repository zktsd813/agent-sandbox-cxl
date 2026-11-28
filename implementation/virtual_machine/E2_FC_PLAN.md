# Firecracker E2와 두 host hand-off

E2는 명령이 끝날 때 guest가 node 0의 이동 가능 페이지를 node 1로 옮기고 비운 CXL 4 KiB를 반환하는 조건이다. 새 실행기는 이 조건을 고른다. 기존 metal 실행은 플래그 없이 기존 경로를 탄다. core-초는 측정 구간의 프로세스 CPU 나노초 합을 10⁹로 나눈 값이다.

## 병합 기준

공통 조상 ec72110, 출발점 07dc584(38), 병합 대상 28048d1(37), pv-demote 디렉터리 기준 46f2de2(44)다. FC 95f868c8 원본 위 실제 Rust 소스를 3-way 병합하고 배포 patch를 다시 만든다. 38 보고서의 중첩 표를 기준으로 검토한다.

| 파일 | 보존할 동작 |
|---|---|
| dsa.rs | descriptor 수명, drain, fallback과 38의 sleep 대기 및 전송별 영수증 |
| cxl_ram.rs | staging lease·alias 수명, copy proof, 38의 clean credit·worker CPU |
| ept_tier.rs | pause → block drain → dirty 수확 → remap → KVM → 37 leaf PFN 검사 → commit → resume |
| noncoherent.rs | cache fence, release/import 세대, 38의 청소와 CPU 회계 |
| ept_adopt.rs | 38의 CPU scope와 37 proof |
| persist.rs, lib.rs, cpu_time.rs | restore 단계별 thread CPU, worker 합산 |
| io_uring, block, kvm-dax-state.patch | 37의 SQ/CQ drain 및 reachable EPT PFN query |

37은 SWE에서 inode 913의 EXT4 오류 7건을 추적했다. io_uring 결함과 해당 오류 사이의 인과관계는 미확정이다. 38 보고서 이후 bg7의 operator-20261125T072154Z-937053/suite-rc.log에는 flush probe와 correctness lane 실패가 기록되어 있다. E2의 FC hand-off demote/flush/promote는 CPU로 시작한다. 게스트 PV COPY의 공유 daemon은 독립된 엔진이다.

## 부팅과 등록

base42e/build-turnend/.config는 NUMA, ACPI_NUMA, VSOCKETS, VIRTIO_VSOCKETS, VIRTIO_BLK, EXT4_FS, OVERLAY_FS가 built-in이고 VIRTIO_MMIO가 꺼져 있다. 개인 복사본에서 VIRTIO_MMIO, VIRTIO_MMIO_CMDLINE_DEVICES, MEMORY_HOTREMOVE와 0010의 PV_HANDOFF를 켜고 vmlinux ELF를 만든다. guest 6.12의 movable_node_is_enabled()에는 MEMORY_HOTREMOVE가 필요하다. 같은 config로 부팅한 TCG의 체크는 아래에 있다. vstate/memory.rs::anonymous의 고정 HVA와 단일 memslot, 30a의 MMIO SRAT/SLIT을 사용한다. guest의 로컬 CID는 VM마다 다르다. guest가 host CID 2의 port 9407로 연결한다. ept_adopt.rs::devices_ok와 device_manager/persist.rs::restore_worker가 block 전용이라 vsock의 세 큐, transport, reset 및 로컬 UDS 수명도 복원해야 한다.

47c DAEMON_API.md v1을 사용한다. 파일당 고유 inode인 VM RAM fd를 guest NUMA 구간별로 나누어 한 번의 SCM_RIGHTS에 붙인다. 논리 파일은 mmap 및 PUNCH_HOLE을 구현하므로 register의 punch 가능 backing 타입 memfd를 사용한다. raw devdax 타입은 DISCARD 때 scrub만 수행한다. FC는 자신의 vsock UDS와 fd를 알고 있다. 정책은 node 1 headroom 8192 pages, E2 node 0 target 0이다. 준비된 목적지는 export 전 PV COPY를 접수하지 않는다. 출발 VM을 pause하고 daemon unregister ACK로 admitted IO를 drain한 뒤 dirty 수확·cache write-back·EPT release를 한다. 목적지의 import, queue 복원, register ACK가 끝나야 resume한다. 각 RPC는 같은 host monotonic clock으로 잰다. guest smoke도 같은 fleet daemon에 한 VM을 등록한다.

## devdax 용량

기존 cxl_ram.rs::page_offset은 node 1에서 ram_offset+GPA를 계산한다. Linux devdax 장치의 파일 offset에는 shmem punch의 의미가 없다. 다음은 node 1 주소 공간 **1 GiB당** 비용이다.

| 선택 | EPT와 구현 | packet·별도 metadata의 상한 | VMA와 memslot | 점유량 |
|---|---|---|---|---|
| 2 MiB home 첫 접근 | 512개 연속 PFN이라 direct fill 가능. 첫 fault와 소유권 필요 | u64 512개, 4 KiB | 흩어지면 512 VMA, 1 slot | 한 page만 써도 2 MiB |
| 4 KiB home | 선택. 작은 Linux fault mapper가 동일 GPA fd를 FC·daemon에 제공. EPT는 실제 PFN을 가리키고 변경된 PTE만 notifier가 무효화 | u32 262144개, 1 MiB. 64 KiB mailbox에는 세대와 checksum, 표는 VM 전용 metadata에 저장 | 주소별 MAP_FIXED면 최대 262144 VMA. fault mapper에서는 한 VMA/slot | 사용한 4 KiB의 합 |
| 4 KiB balloon + 2 MiB group | 512개 상태와 재접근 추적, 마지막 page 반환 때 chunk 해제. guest grouping 또는 compaction 필요 | 4 KiB homes + 32 KiB page 상태 | 최대 512 VMA, 1 slot | 완전히 비운 chunk만 절약 |

47-PLAN이 가리키는 host-vs-guest-tiering-20261127의 CXL **파일 전체 할당** 평균은 bat/hugo/druid 0.56/1.54/0.64 GiB, 최대는 0.77/2.03/1.55 GiB다. 선형 고정 배치 C의 CXL 크기 1.48/3.00/4.24 GiB에서 뺀 4 KiB 방식의 평균 절약 추정은 0.92/1.46/3.60 GiB다. 2 MiB 방식은 이상적으로 이 값에 근접하고 흩어진 경우 0까지 내려간다. 기존 자료에는 chunk별 분포가 없다. 이 수치는 QEMU 사용량에서 외삽했다. 47r의 FC는 3 GiB를 넘으면 4 GiB부터 두 번째 memslot을 등록한다.

mapper는 host마다 하나의 free 목록을 쓰며 두 host는 서로 겹치지 않는 절반에서 시작한다. 출발이 넘긴 slot은 로컬 할당에서 제외하고 도착이 검증 후 인수한다. 반환 시 VM과 daemon의 alias를 끊고 idxd DMAengine으로 0을 복사한다. DMA 완료 IRQ를 기다린 뒤 local cache line을 flush·invalidate하고 free로 게시한다. DSA를 사용할 수 없거나 요청이 실패하면 CPU가 0을 채운다. mapper는 할당·반환 쪽 수와 scrub 경과 ns를 집계한다. 호출자에서 사용한 kernel CPU는 host별 프로세스 core-초에 들어간다. EPT는 node 1에 재사용하고 비연속 PFN에 기존 2 MiB direct-fill 산식을 적용하지 않는다. 비일관 host 사이에 mapper가 DMA와 CPU를 포함한 실제 CXL data를 publish/invalidate해야 한다.

## 두 방법

1. guest LRU demote_all → 47b의 reserved 포함 4 KiB bitmap → 선택 page copy → stopped dirty 차이 → hand-off → 도착 후 node 0 DRAM으로 batch promotion. dirty epoch는 bitmap보다 앞에서 시작하고 KVM·FC 장치 bitmap을 모두 포함한다. 아직 bitmap exporter가 없으면 실제 backing을 가진 node0 page 전부를 보존하는 보수적 모드로 기능을 시험한다. 이 경우 복사량을 47b의 실측으로 쓰지 않는다. node0의 모든 옛 DRAM EPT leaf는 빈 chunk까지 release 전에 제거한다. 기존 실측 node0 잔량의 중앙값은 70/159/115 MiB이고 boot 예약 약 27 MiB가 추가된다.
2. node 1에 GPA 0부터 RAM−N0까지 boot RAM을 두고 바로 뒤의 N0만 SRAT enabled|hot-pluggable(domain 0)로 표시한다. APIC는 전부 0, SLIT 거리는 14다. kernel ELF와 ACPI 저주소 구조는 node 1에 있고 movable_node와 nokaslr를 사용한다. 47a의 QEMU boot RAM/pc-dimm 배치와 동일한 NUMA 의미를 x86 RAM memslot에 구현한다. source 주소 산술·bitmap·daemon region도 같은 경계를 써야 한다. zoneinfo와 잔여 page를 확인하고, 0이라고 가정해 RAM을 버리지 않는다.

## 공유 DSA와 실행기

38에서 1 GiB 예상 전송은 promotion 105 ms, demotion/flush 271 ms였다. shared WQ/ENQCMD는 양쪽 PASID/SVA, host별 queue 설정과 혼잡 시 재제출이 필요하고 FC마다 completion 대기가 생긴다. daemon에 위임하면 dedicated WQ 하나와 sleep을 쓰며 IPC·queue 대기가 붙는다. 47c v1에는 FC 물리 home 간 전송 op가 없다. E2는 guest copy만 shared daemon으로 보내고 hand-off는 1 CPU 경로를 쓴다. 별도 장비 측정에서만 shared WQ 경로를 비교한다. 80% 예상 sleep과 이후 50 µs 확인은 completion wall 대기이며 core-초는 thread CPU clock으로 측정한다. 47c의 K=3 tiny TCG CPU-copy 실행에서 VM별 legacy daemon 합은 0.055777 core-초, 단일 shared-off는 0.051244 core-초였다. 47d에서 512 MiB 논리 memfd를 64회 등록·해제한 idle 중앙값은 각각 37.6/38.5 µs였다. 한 쌍당 daemon CPU는 평균 42.3 µs였다. shared WQ/ENQCMD의 실제 재시도와 sleep CPU를 두 host에서 잰 값은 아직 없다. [47c 실측](</home/ijkim/agent-sandbox-cxl-wt/47c/.codex-runs/47c.report.md>) · [FC 제어 비용](</Serverless/agent-sandbox-cxl/wt47/47d/control-cost.json>)

host별 VM 목록·active 명령 수·pool 잔량을 추적한다. trace에서 관측한 도착 간격을 monotonic 시각으로 재생하고 VM 내부 명령 순서를 보존한다. heavy 요청이 도착하면 현재 active 수와 용량으로 정하고 동률이면 현재 host에 둔다. 예약과 배치 갱신을 한 임계구역에 둔다. hop을 하지 않는 명령도 종료 뒤 demote한다. host별 FC 및 daemon CPU 전체를 한 번만 합산한다. guest vCPU 포함 여부, 예정·실제 시각과 lateness를 기록한다. smoke는 bud05에서, 이후 두 host에서 VM 둘 이상을 실행한다.

## bud04 읽기 확인, 2026-11-27 UTC

bud04 실행 kernel은 6.6.0-rc6-roam-20261127, bg7 bundle의 kvm.ko vermagic은 6.6.0-rc6-niagara-lreclaim-20260923 SMP preempt mod_unload modversions다. 양쪽 stock kvm.ko.zst SHA256은 bud04 cf105115…와 bud05 d9647d0f…, boot config는 197180c9…와 8af28cb0…다. bud04의 /lib/modules/$(uname -r)/build/Module.symvers도 없다. 47r은 bud04의 /home/ijkim/Niagara-serverless/.work/host-kernel-20261127/linux에서 실행 중 릴리스의 설정과 symvers를 확인하고 전용 module pair와 mapper를 준비했다.

두 host 모두 memmap=128G^0x2880000000, firmware/memmap의 Soft Reserved 범위는 0x2880000000–0x487fffffff이고 decoder0.0 크기는 0x2000000000이다. CEDT 원본, decoder start, DAX resource는 일반 계정에서 EACCES다. 동일 HPA 확정에는 root의 CEDT 및 실제 선택 장치 resource 대조가 필요하다. bud04 dax62.0/63.0 align은 2097152, bud05 기존 FC admission은 4096을 요구한다. root 사전 검사에서 module·HPA·정렬을 모두 확인한다. 두 host의 cmdline은 intel_iommu=on,sm_on을 포함한다.


## 구현과 비특권 부팅 검증

확정한 입력은 47a e2bbcda, 47b 35a1c7b, 47c 202044a다. Firecracker는 v1 register에 기존 RAM fd 하나와 같은 inode의 NUMA별 GPA 범위를 싣는다. 47r은 MMIO 구멍의 양쪽도 분할한다. 첫 EptAdoptClean은 vCPU pause, unregister 및 device drain 뒤 dirty epoch를 연다. 두 번째 호출은 실행 중 0010의 선택 페이지를 복사한다. export의 정지 구간에서 dirty를 다시 복사하고 node 0의 이전 EPT leaf를 제거한다. node 1의 4 KiB SPTE와 공유 EPT root를 넘긴다. packet과 slot table 양쪽에 대한 checksum, VM id, run 세대, owner와 epoch가 일치한 뒤 import한다. 실행기는 두 worker가 처음 KVM_RUN에 들어가기 전 기록한 vCPU별 CPUID·MSR·TSC를 사전에 대조한다. 각 hop 뒤 출발이 export한 root HPA와 도착이 채택한 HPA도 대조한다.

방법 2는 47a의 낮은 boot node 1과 높은 hotplug node 0을 따른다. 두 범위를 RAM 파일에서 연속 배치하고 3–4 GiB의 GPA는 MMIO용으로 비운다. 512 MiB 중 node 0이 192 MiB인 구성에서 CXL은 GPA 0–320 MiB, DRAM은 320–512 MiB다. vmlinux ELF entry는 16 MiB이고 initrd의 상한은 320 MiB다. ACPI는 FC의 SYSTEM_MEM_START부터 1 MiB 아래에 쓴다. Linux mm/numa_memblks.c의 numa_clear_kernel_node_hotplug()는 초기 memblock 예약 하나로 node 전체의 hotplug를 해제한다. 이를 재현한 QEMU 공용 BIOS의 상단 예약을 TCG 검사에서는 guest의 두 SRAT 범위 밖에 둔다. 동일 guest의 node 0은 Movable 49,152쪽, 다른 zone 0쪽으로 부팅했다. 0010은 demote 직후에도 이전 부팅에서 2쪽, 최종 bundle 재부팅에서 3쪽을 검출했다. 방법 2도 이 bitmap과 이후 dirty를 보존한다.

실행기는 experiment.py fc-e2이며 host마다 e2_host.py 하나가 stdio RPC와 FC·daemon 수명을 맡는다. 커널 mapper가 source의 node 0 크기만큼 staging 용량을 잠시 예약한다. pool allocator가 다른 VM의 fault 및 다른 hand-off를 포함해 이 예약을 지킨다. 예약이 부족하면 현재 host에서 명령을 시작한다. VM별 80 MiB 주소 범위에는 EPT 16 MiB와 metadata 64 MiB가 있다. sparse table은 metadata의 +52 MiB에서 시작하는 12 MiB 안에 owner cache line, 한 쪽의 헤더 공간과 8 GiB RAM까지의 u32 표를 둔다. 이 주소 공간 및 먼저 잡는 용량을 게스트의 실점유량과 별도로 기록한다. Host CPU와 PV 시간은 results.json 및 events.jsonl로 남긴다.

bud04의 glibc는 2.35였다. 배포 daemon과 probe는 정적으로 링크한다. 47r에서 실행 중인 Roam의 정확한 build tree와 symvers를 확인하고 별도 모듈을 빌드했다. 원본 SWE trace·ext4의 변환, 물리 lane 준비, 두 커널의 배포와 복구 순서는 [47r 보고서](../../.codex-runs/47r.report.md)에 있다. 47d 당시의 검증 기록은 [47d 보고서](../../.codex-runs/47d.report.md)에 있다.
