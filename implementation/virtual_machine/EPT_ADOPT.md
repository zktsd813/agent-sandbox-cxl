# EPT 표만 CXL에 두는 hand-off

CXL에는 guest RAM과 VM별 16 MiB EPT 표 영역만 둔다.
VMCS, KVM·vCPU 객체, PML page, dirty bitmap, `kvm_run`, EPT 장부는 로컬 DRAM이다.
표는 소유 host의 로컬 bump와 회수 bitmap으로 할당한다.
영역이 차거나 검증에 실패하면 guest 진입을 막는다.

실험용 VM-fd ioctl은 `KVM_EPT_RELEASE`, `KVM_EPT_ADOPT`, `KVM_EPT_TIER`다.
ADOPT의 INIT은 영역 등록, WAIT는 준비된 수신자다. 공유 descriptor는 없다.
Packet은 공개 KVM CPU·VM 상태, 장치 상태, RAM 선형 배치·소유 세대와 EPT 위치·bump·role을 담는다.
RAM·EPT 내용과 kernel pointer는 직렬화하지 않는다.

Release는 모든 vCPU가 멈춘 상태에서 root 참조와 로컬 장부를 제거한다.
일반 zap은 쓰지 않는다. 표의 칸은 한 byte도 바꾸지 않는다.
release는 장부를 분리하고 header-only 회수를 call_rcu로 미룬다.
이 VM의 CXL EPT에 걸린 이전 callback이 남아 있으면 완료를 기다린다.
그 뒤 root 목록과 vCPU root는 비어 있고, adopt 전 일반 KVM_RUN은 거절한다.
Notifier, memslot 변경, munmap, fd·VMM 종료가 공유 표에 도달할 경로가 없다.
그래서 비소유 kernel 진입 감사와 공유 객체 refcount·parking이 필요 없다.
이 성질은 release 뒤 이전 host 종료 전후의 전체 표 hash로 검사한다.

Adopt는 상위 표를 걸어 하위 표 주소를 검증하고 로컬 장부·page_private를 만든다.
Leaf 칸은 읽지 않는다. 영역·bump 밖 주소, 중복·순환, 다른 root role은 거절한다.
Root를 로컬 TDP MMU 목록에 넣는다. 다음 MMU load가 같은 root와 EPTP를 쓴다.
기존 KVM의 INVEPT와 TLB 요청으로 이전 변환을 비운다.
세 leaf mapping gauge도 packet으로 넘겨 leaf 순회 없이 로컬 통계를 잇는다.

보내기: pause → 장치 저장·I/O drain → 마지막 KVM·장치 dirty log 수집 →
RAM 내려쓰기·쓰기 기록 발행 → release → EPT 사용 구간 내려쓰기 → 상태 직렬화·전달.
받기: packet 검사 → RAM·EPT 무효화 → adopt → CPU·장치 상태 복원 → 재개.
마지막 KVM_GET_DIRTY_LOG는 PML을 비우고 D bit를 지운다. 이후 source guest 쓰기는 없다.
수신 bitmap은 비어 있고, 재개 뒤 D=0→1 쓰기는 새 PML에 기록된다.
새 mapping과 장치 쓰기도 각각 KVM bitmap과 vm-memory bitmap이 기록한다.
빠른 왕복의 TSC 역행은 공개 TSC-offset 복원으로 막는다.

`--baseline`은 같은 worker 경로에서 adopt를 끈다. 이전 로컬 EPT를 버리고 빈 표를 채운다.
별도 hand-off 모드는 없다. Cache 정리와 상태·장치 복원은 같은 순서다.

Lab은 DRAM에서 부팅한 뒤 CXL로 promotion한다.
영역 좌표는 VMM 생성 때 받고, 등록은 promotion 직후 첫 CXL 실행 전에 한다.
준비된 수신자의 고정 HVA에 같은 선형 CXL RAM mapping을 붙인다.
`dax_nested_root_sync`는 L0의 오래된 nested shadow를 버리는 lab 전용 보완이다.
Adopt 때 같은 byte를 다시 쓰며 표 내용은 유지한다. 기본값은 꺼짐이다.
QEMU의 CXL direct RAM과 4 KiB page metadata 구성도 lab 전용이다.

지원 범위는 같은 CXL 물리 배치, 단일 RAM memslot, 같은 root role, 읽기 전용 block,
vCPU 1·2개다. Dirty ring, manual protect, nested guest와 NX 큰 page 완화는 거절한다.
24번 mapper 버전은 2026-11-23 실제 두 서버 시험을 통과했다.
25번 직접 mapping 버전의 실제 장비 재검증은 아직 하지 않았다.

## EPT 나누기

2 MiB chunk마다 데이터 계층을 고른다. 모든 데이터 page의 집은 기존 CXL offset이다.
PML4·PDPT·PD 등뼈는 항상 VM의 CXL 영역이다. 4 KiB leaf만 쓴다.
CXL chunk의 PT는 CXL, DRAM chunk의 PT는 소유 host의 DRAM이다.
Firecracker의 고정 HVA에 로컬 memfd MAP_FIXED overlay를 두어 memslot·집 주소를 유지한다.
계층 bit와 올린 뒤 쓴 page bitmap, DRAM 사본·PT는 공유하거나 직렬화하지 않는다.

올리기: vCPU 정지 → 장치 저장·I/O drain → 기록 수집 → 2 MiB 로컬 복사 →
populate·mlock한 memfd로 MAP_FIXED 교체 → chunk PT zap → 계층 bit 설정 → 변환 비움. 다음 fault가 로컬 PT를 만든다.
내리기: 정지·drain → 기록 수집 → 누적 dirty page만 집에 복사·clwb·sfence →
복사 page를 다음 쓰기 기록에 합침 → 집 mapping 복원 → 로컬 PT zap·해제 →
계층 bit 해제 → 변환 비움. 미리 내리기도 같은 정지 경계를 쓴다.
Hand-off는 모든 DRAM chunk를 내린 뒤 기존 export를 따른다.
Release는 등뼈를 걸어 모든 존재하는 PD 칸의 PT 주소가 VM CXL 영역 안인지 확인한다.
검증 실패는 guest 진입을 막는다. 받는 host는 전부 CXL로 시작한다.

조건 1: release 전 계층 bitmap이 비고 등뼈의 모든 non-leaf 주소를 검증한다.
따라서 공유 표에 로컬 PT 주소가 남은 채 넘어갈 수 없다.
조건 2: 매 KVM·장치 기록 수집 합집합을 DRAM chunk별 누적 bitmap에 OR한다.
중간 clean으로 원래 bitmap을 지워도 누적 bitmap은 내리기까지 보존한다.
조건 3: 내리기의 복사 집합을 pending bitmap에 보존하고 다음 record에 OR한다.
조건 4: 전환 API는 paused·장치 drain 경계만 허용하고 마지막에 KVM 변환을 비운다.
조건 5: metadata의 host id·소유 세대·상태를 검사한다. 로컬 상태는 packet·공유 표에 담지 않는다.

16 MiB 한도는 유지한다. 기존 append-only 방식은 절반 chunk의 반복 왕복 전에 소진된다.
따라서 변환 비움과 RCU(읽기 경로의 지연 회수) 종료 뒤 도달 불가능한 표를 재사용한다.
재사용 bitmap도 소유 host 로컬이다. Adopt는 상위 표 순회로 도달 집합을 구하고
그 밖의 이전 할당 page만 free로 만든다. Release는 공유 page를 건드리는 이전 callback만 조건부로 비운다.
붙이는 순간 공유 EPT byte는 바꾸지 않는다. 실행 중 새 fault의 할당만 재사용한다.

`KVM_EPT_TIER`는 한 chunk의 PT를 떼고 계층을 바꾸거나 PT 위치를 조회한다.
CXL chunk의 leaf PFN은 RAM 범위 안이어야 한다. DRAM chunk는 RAM 범위와 EPT 영역 밖이어야 한다.
PFN은 KVM의 원래 HVA fault/GUP 경로에서 얻는다. 별도 PFN snapshot은 저장하지 않는다.
따라서 host가 DRAM page를 옮기면 원래 MMU notifier가 이전 SPTE를 지우고 새 PFN으로 재fault한다.
Eager 옵션은 정지한 vCPU 문맥에서 기존 KVM fault 경로로 512 page를 채운다.
유효한 root는 reload 검사로 보존한다. 새 root 참조를 중복 획득하지 않는다.
비동기 RCU callback이 끝난 표만 재사용 가능하므로 chunk마다 RCU를 기다릴 필요는 없다.
Release는 CXL EPT callback이 있을 때만 기다린 뒤 소유권을 보낸다.

시험 driver는 `MemoryTier`에 기존 요청 파일을 사용한다.
`FC_EPT_TIER_REQUEST`가 가리킨 JSON의 `chunks`가 DRAM 목표 집합이고 `eager`는 선택이다.
요청 파일은 한 번 소비한다. 기존 전체 promotion·checkpoint 요청과 구분한다.
API는 paused 상태를 검사하고 장치 저장·I/O drain 뒤 전환한다.
실패 후에는 worker를 다시 실행하지 않는다.

정상 경로의 계층 상태는 로컬에만 있다. 기존 nested lab의 mapper 기반 L0 PFN 관찰은
25번에서 복구하지 않았다. `lab.py`, `dirty_oracle.py` 등의 실제 실행은 호환되지 않는다.
일반 파일 Python 계약 시험의 통과가 nested 실행 호환성을 뜻하지 않는다.

## 직접 RAM mapping과 소유권 (25)

Firecracker의 `cxl_ram.rs`가 devdax를 고정 HVA `0x400000000000`에 MAP_SHARED한다.
2개 장치이면 예약된 HVA에 MAP_FIXED로 이어 붙인다. GPA0의 단일 memslot을 유지한다.
page i는 RAM offset+i×4096이다. per-page 위치 표와 mapper device/ioctl/provider는 없다.
처음 DRAM에서 부팅·준비한 뒤 기존 정지·I/O drain 경계에서 CXL로 복사하고 mapping을 바꾼다.
별도의 원래 자리 view를 cache 정리와 DRAM chunk 내리기에 쓴다.

Metadata 첫64byte는 magic·run 식별자·host id·소유 세대·상태·RAM offset/크기다.
로그 epoch는 preclean에도 증가하므로 소유 세대와 별개다. packet에 둘을 싣는다.
소유자는 KVM release와 EPT 내려쓰기를 마친 뒤 released(host,세대)를 쓰고 clwb+sfence한다.
그 뒤에만 packet을 전송한다. 수신자는 RAM/EPT와 marker를 무효화한 뒤 packet의 marker 전체와
대조한다. 같은 run, 다른 host, 증가하는 세대, released 상태가 아니면 재개하지 않는다.
자기를 다음 세대 owner로 쓰고 clwb+sfence한 뒤 adopt·상태 복원·재개한다.
매 Resume에서도 owner 표시를 무효화하고 다시 검사한다.

**Trade-off:** mapper의 kernel lease와 SIGBUS 차단은 제거했다. KVM은 metadata 소유권을
강제하지 않는다. 정상 VMM은 release 후 guest HVA를 PROT_NONE으로 덮고 Resume를 거절하지만,
원래 자리 view나 임의의 devdax mapping까지 kernel이 봉쇄하지는 않는다.
단일 소유권은 신뢰하는 두 Firecracker와 순차 TCP/ACK가 지키는 협력적 계약이다.
동시 claim을 해결하는 distributed CAS/fencing이나 crash recovery는 없다.
실패 후 source를 임의로 재개하지 않는다. 양쪽 VM/fd가 모두 없어야 새 run 초기화가 가능하다.

## stock KVM 지원과 notifier 감사

현재 host의 읽기 전용 소스 `/Serverless/Niagara-serverless/.work/kernel-l-page-source`에서 확인했다.
`virt/kvm/kvm_main.c:kvm_pfn_to_refcounted_page`는 PG_reserved여도 ZONE_DEVICE page를
refcounted page로 받아들인다. `hva_to_pfn`은 GUP fast/slow와 remapped VMA 경로를 사용하고,
`hva_to_pfn_remapped`의 `kvm_try_get_pfn`/release 쌍이 devmap page 참조를 관리한다.
`drivers/dax/device.c:__dev_dax_pte_fault`는 PFN_DEV|PFN_MAP을 vmf_insert_mixed로 넣는다.
`mm/memory.c:__vm_insert_mixed`는 vma의 vm_page_prot를 사용한다. devdax에는 이전 mapper의
쓰기 시 CoW가 없으므로 mapper 전용 pfn_mkwrite/fixup 보완을 제거했다.
이것은 코드 확인이며 실제 devdax memslot 실행은 smoke로 다시 확인해야 한다.

DRAM 이동·MAP_FIXED 교체는 `kvm_mmu_notifier_invalidate_range_start`의 kvm_unmap_gfn_range와
flush 경로를 거친다. `arch/x86/kvm/mmu/mmu.c:is_page_fault_stale`의
mmu_invalidate_retry_hva가 이동과 겹친 fault를 재시도한다. TDP fault의 기존 mmu_lock/sequence
검사를 유지했으며, 새 범위 검사는 이 문맥의 현재 PFN에만 적용한다.
DRAM chunk는 hand-off 전에 모두 내리므로 공유 EPT에 DRAM leaf/PT가 남아 전달되지 않는다.
실행 중 notifier가 칸을 지워도 로컬 소유자가 새로 fault하면 된다. release 후에는 로컬 root/장부가
없어 이전 host의 notifier가 공유 표에 도달하지 않는다. 실제 강제 page migration 시험은 미실행이다.

KVM에는 EPT 영역 할당·release/adopt·tier bit·release 검사만 남긴다.
INIT 이후 admission은 GPA0·정확한 RAM 크기·고정 HVA인 단일 memslot을 확인한다.
INIT이 없는 VM의 ept_adopt는 NULL이므로 기존 할당·fault·RUN 경로다.
물리 실행·비root 준비와 새 module 적재는 [METAL.md](METAL.md)를 따른다.

## 빠른 실험 경로 (26)

Export의 pause 요청부터 packet 파일 완성까지 monotonic 시각을 기록한다.
정지·장치 save/drain 뒤 subscriber를 event manager에서 제거한다. 이후에는 KVM release,
RAM/EPT/metadata publication과 상태 저장만 하고 packet을 반환한다.
agent는 packet을 TCP로 먼저 넘기고 EptAdoptRetire를 호출한다.
retire는 baseline의 옛 local EPT 폐기, irqfd 해제, PIT 정지, ioevent 해제와 guest HVA의
PROT_NONE 재매핑을 한다. 완료 여부는 VMM 로컬 ept_retire_epoch에만 있다.
다음 import도 미완료 retire를 먼저 처리한다. worker_restore_failed는 export부터 retire 완료까지
Resume와 tier 전환을 거절한다. retired worker도 prepared 상태이므로 일반 Resume가 거절된다.

새 owner가 source retire보다 먼저 실행해도, source vCPU는 pause ACK를 마쳤고 비동기 block I/O는
drain됐다. guest RAM을 읽고 쓰는 device event subscriber는 packet publication 전에 제거됐다.
이벤트가 남아 있는 irqfd/PIT는 옛 local APIC/interrupt 상태만 바꾼다. ioeventfd는 정지한 vCPU가
더 이상 signal하지 않으며 source의 event handler도 없다. serial FIFO는 agent가 새 owner에게만 쓴다.
따라서 늦춘 정리가 RAM/EPT를 쓰지 않는다. 강제 보호는 cooperative VMM 계약이며 임의 API나
임의 DAX alias를 허용하는 production fencing은 아니다.

RCU의 두 용도를 나눈다. release는 mmu_lock 쓰기·slots_lock·모든 vCPU mutex를 잡고, 단일 valid
root와 refcount1(TDP 자체 참조만)을 검사한다. 모든 vCPU root 참조를 제거했고, notifier/MMU의
writer·root 취득도 mmu_lock으로 배제한다. root를 list_del_rcu하고 local s->pages를 떼어
page_private를 지운다. lockless RCU reader가 들고 있을 수 있는 local header는 바로 free하지 않는다.
각 header에 ept_header_free_rcu를 걸어 grace period 뒤 slab만 free한다. 이 callback은 spt,
page_private, adopt state, CXL byte를 읽거나 쓰지 않는다. 다음 adopt가 새 header/page_private를
만들어도 이전 callback은 영향을 주지 않는다. root link는 RCU reader를 위해 그대로 둔다.

일반 unlink의 tdp_mmu_free_sp_rcu_callback은 page_private와 재사용 bitmap을 건드린다.
두 call_rcu 지점(root put과 subtree unlink)에서 CXL extent에 있는 sp만 pending_callbacks를
증가시키고 callback 마지막 접근 뒤 감소시킨다. DRAM PT callback과 header-only callback은
세지 않는다. release는 root를 분리한 뒤 이 수가0이면 기다리지 않고,0이 아니면 rcu_barrier한다.
RUN/slots/root 생성이 배제된 상태이므로0에서 새 CXL callback이 생길 경로가 없다.
VM 파괴의 원래 rcu_barrier는 유지해 adopt state의 수명을 보호한다. INIT의 기존 barrier도 유지한다.
release ioctl flags의4/8은 waited/skipped 영수증이다. Firecracker는 이를 기록한 뒤0으로 지워
기존 packet ABI2와 adopt 입력을 유지한다. 실제 waited/skipped 분포는 물리 suite에서 확인한다.

이전 callback의 종료 없이 EPT page를 재사용하면 안 된다. header-only 회수만 늦췄고 일반 callback의
조건부 대기는 유지했으므로 EPT 재사용 bitmap과 source 종료 후 byte 불변 조건은 같다.
새 모듈은 INIT 없는 VM에서 기존 NULL 경로다. 새로운 RCU 경로는 아직 물리 검증 전이다.
