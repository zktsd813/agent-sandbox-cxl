# EPT adopt의 비일관 cache 정리

Guest RAM 쓰기는 KVM dirty bitmap과 Firecracker 장치 bitmap의 합집합으로 기록한다.
VM 생성 때부터 dirty tracking을 켠다. KVM의 새 mapping·guest write helper는 bitmap,
이미 매핑한 page의 CPU 쓰기는 PML, 장치의 쓰기 전 표시는 vm-memory bitmap이 맡는다.
장치 저장과 비동기 I/O drain 뒤 마지막 합집합을 수집한다.
Promotion의 직접 복사는 전체 RAM을 내려쓰고 새 dirty 경계를 만든다.

보내는 host는 합집합의 page에 `clwb` → `sfence`를 실행하고 쓰기 기록과 epoch를 발행한다.
받는 host는 아직 소비하지 않은 기록의 합집합에 `clflushopt` → `mfence`를 실행한다.
기록은 Firecracker가 직접 mmap한 VM별 CXL metadata 영역에 있다. 8개를 넘겨 지연되면 RAM 전체를 무효화한다.
Packet·mailbox·소유자 표시의 identity와 발행 순서도 검사한다.
공유 kernel 객체 영역이나 host별 공유 장부는 없다.

EPT의 A/D bit는 CPU도 쓰므로 page 목록을 따로 만들지 않는다.
Release 뒤 `[EPT base, base+bump)` 전체를 `clwb`·`sfence`로 내려쓴다.
받는 쪽은 같은 구간을 `clflushopt`·`mfence`로 무효화한 뒤 adopt한다.
실제 명령 발행 지점에서 bytes·line 수를 센다.

미리 정리는 기존 VMM event loop에서 소유자의 수집·내려쓰기·발행을 끝낸 뒤,
준비된 수신자에게 RAM 선무효화를 요청한다. 보조 thread는 없다.
이후 guest·장치 쓰기는 다음 기록에 다시 모인다. 최종 export에서도 마지막 기록을 발행한다.
`--preclean`으로 켜고, `--cache-maintenance` / `--no-cache-maintenance`로 RAM·EPT 정리를 고른다.
빈 EPT 비교도 같은 RAM 정리 경로를 쓴다.

L0 정답지는 중지 경계의 4 KiB page hash와 실제 명령 영수증을 독립 비교한다.
Adopt 전후와 비소유 host 종료 전후의 전체 16 MiB 표 hash도 비교한다.
오류 주입은 영역 밖 root, 잘못된 bump, EPT·RAM 무효화 생략 네 가지다.
Line hash 회계, perf·schedstat 꼬리 진단과 수동 보호 최적화는 없다.
정답지 gate는 lab용 관찰 장치이며 hand-off protocol에는 들어가지 않는다.
DRAM으로 에뮬레이트한 일관성 있는 lab의 검증이다. 실제 비일관 장비의 전기적 동작을 뜻하지 않는다.

## EPT 나누기

Chunk의 DRAM 사본은 로컬 memfd mapping이고 CXL 집 주소는 선형 offset으로 고정된다.
매 기록 수집의 KVM·장치 합집합을 로컬 chunk 누적 bitmap에 OR한다.
미리 정리로 현재 기록을 비워도 이 누적 집합은 내릴 때까지 남는다.
내리기에서 복사한 page를 로컬 pending bitmap에 넣는다. 다음 record 발행 후에만 지운다.
이미 앞 record에 있던 page도 다시 넣는다. 앞 record를 소비한 host도 새 집 값을 보아야 한다.
Eager fault는 guest 정지 중 RAM 값을 바꾸지 않는다. 이때 생긴 보수적 dirty bit는
최종 수집 뒤 새 chunk의 시작 경계에서 지운다. 그 뒤 guest·장치 쓰기는 모두 누적한다.

기존 lab은 L1 RAM도 파일로 backing하여 L0가 mapper의 실제 DRAM PFN을 읽었다.
25번에서는 이 실행 경로를 복구하지 않았다. 아래 내용은 이전 결과의 설명이다.
올린 사본 = 집, 올린 뒤 변경 ⊆ 누적 bitmap, 내린 집 = 직전 DRAM을 각각 hash로 비교한다.
내리기 page가 바로 다음 record에 있는지도 별도로 검사한다.
Q35 RAM의 2~4 GiB hole을 보정한다. L1 mmap·KVM leaf와 독립인 읽기 전용 경로다.

DRAM 사용 중 미리 발행한 기록은 무효화할 page의 안내다. 집이 최신이라는 완료 표시는 아니다.
내릴 때 복사 page를 새 record에 다시 넣어, 앞 기록을 이미 소비한 host도 새 집 값을 무효화한다.
부분 내리기나 export에 실패하면 VMM도 재개를 막는다. HTTP와 native 경로 모두 같은 조건이다.


실제 두 host 경로는 `metal.py`와 [METAL.md](METAL.md)에 있다. EPT와 metadata의 장치를 명시하고,
연속 DAX 장치들을 같은 HPA 순서의 HVA에 직접 이어 붙인다. lab gate는 켜지 않는다.
선택한 page 집합은 preclean 사이에도 누적한다. 선택적으로 송신 writeback 뒤와 수신 invalidate 뒤
기존 `page_hash`로 비교하고 adopt 전후 사용된 EPT 구간도 비교한다. hash 실패는 재개 전에 차단한다.
이 비교는 dirty 기록 자체의 누락을 독립적으로 찾는 L0 정답지가 아니다.
실제 명령 지점의 line 수를 기록하며, RAM/EPT writeback 또는 invalidate 생략은 합성 부하만 허용한다.


25번은 RAM 정리·metadata 정리의 mapper ioctl을 모두 사용자 공간 clwb/clflushopt/fence로 옮겼다.
RAM 정리는 원래 자리 view에서 선형 offset을 계산한다. metadata 정리는 직접 mmap 주소를 쓴다.
원래 자리 view와 guest mapping은 같은 물리 byte의 별도 alias다. kernel은 cache 정리를 대행하지 않는다.
DRAM 사본을 쓰는 동안의 preclean record는 무효화 안내이며 최신 집 값 완료 표시가 아니다.
내리기는 누적 dirty page만 원래 자리로 복사·clwb+sfence하고 pending record에 다시 OR한다.

metadata 첫64byte의 소유 표시도 cache 정리한다. source의 released 표시를 sfence한 뒤에만
packet을 보내며, destination은 무효화·대조 후 자신을 owner로 sfence하고 재개한다.
run 시작의 A zero+writeback → B invalidate는 EPT와 metadata 예약 범위만 대상으로 한다.
line 수와 시각을 report에 남긴다. 초기화 전 VM0·장치 사용자0과 새 B run 경로를 요구한다.
협력적 소유권의 한계와 notifier 근거는 [EPT_ADOPT.md](EPT_ADOPT.md)에 있다.

## 병렬 정리와 release 무효화 (26)

원래 자리 RAM view와 EPT 정리 view는 promotion/EptAdoptInit에서 MAP_POPULATE하고 run 동안 재사용한다.
hash도 같은 populate된 alias를 쓴다. import마다 home view를 새 mmap하지 않는다.
RAM bitmap을 word 단위로 N개의 연속 구간에 나누므로 page가 빠지거나 겹치지 않는다.
FC_FLUSH_CPUS로 각 worker에 NUMA0 affinity를 명시한다. 모든 worker가 자기 cache 명령 뒤 fence하고
parent가 전부 join한다. parent의 fence만으로 다른 core의 writeback 완료를 보장한다고 가정하지 않는다.
빈 CPU env는 기존 한 thread 경로다. line 수는 실제 cache 명령을 발행한 page 수×64로 센다.

선택적 release-invalidate는 packet 송신 뒤 retire의 PROT_NONE 이후 RAM 전체를 background로 비운다.
다음 import는 진행 중인 작업을 join하고 local clean 표시를 한 번만 소비한다. 표시가 없으면 기존
record 기반 RAM 무효화다. 어느 경우든 EPT·metadata·mailbox 무효화와 owner 대조는 생략하지 않는다.
표시는 process-local이며 source generation을 넘겨 공유하지 않고 새 VMM은 항상 표시 없이 시작한다.
실험 run 중 crash recovery나 임의 RAM alias 접근을 지원하지 않는다.

source는 release 전에 모든 dirty line을 내려썼다. retire 뒤 guest mapping은 PROT_NONE이고 vCPU·I/O·
subscriber는 RAM을 만지지 않는다. maintenance view는 flush와 owning 상태의 hash/계층 복사에만 쓴다.
따라서 정상 코드에서 nonowner 기간에 그 host에 새 stale RAM line을 만드는 load가 없다.
남는 위험은 CPU의 speculative load·hardware prefetch다. 다른 metadata는 RAM 밖에 떨어져 있고,
background는 load 대신 clflushopt만 발행하지만 이것이 모든 마이크로아키텍처의 speculative refill을
금지하는 증명은 아니다. 이 모드는 실험용 기본 꺼짐이며 반복 hash·guest 검증으로 물리 효과를 검증한다.

`release-invalidate` fault는 background 명령만 건너뛰고 완료 표시를 거짓으로 남긴다.
다음 import는 RAM 무효화를 건너뛰므로 source가 보유한 stale line이 남으면 hash가 재개 전에 검출해야 한다.
첫 hop의 B에는 clean 표시가 없으므로 검출 지점은 보통 다음 A import다. eviction으로 항상 mismatch가
생기는 것은 아니다. suite는 일반 오류/SSH 실패를 성공으로 세지 않고 METAL_HASH_REJECT와 정지·cleanup
영수증을 요구하며 미검출이면 중단한다. coherent memfd 시험은 실제 비일관 검출을 입증하지 않는다.

preclean은 source running dirty 발행 → 같은 persistent TCP로 manifest 전송 → observer EptAdoptClean의
preinvalidate까지 연결한다. guest 쓰기 완료 후 호출하고 마지막 export record는 이후 쓰기를 포함한다.
consumed epoch의 임시파일·rename은 제거했다. run-scoped Shared의 메모리 값만 보존하며 crash 복구는 없다.
`noncoherent::complete`의 mailbox/identity 검사는 정확성 계약이므로 timing에도 남긴다. lab oracle gate와
hash executable은 timing에 실행하지 않는다. 세부 hot-path 점검표는 `.codex-runs/26.report.md`에 있다.

## 27d: preclean + release-invalidate와 dirty 크기

두 옵션은 함께 쓸 수 있다. source의 preclean은 guest payload 검증·쓰기가 완료된 뒤 dirty를
내려쓰고 기록을 발행한다. peer preinvalidate의 응답까지 기다린 후 export한다. export는
preclean 뒤 새로 쓴 page만 내려쓴다. heartbeat·guest kernel·진행 중 race writer의 page는 이
잔여 집합에 포함될 수 있으므로 source RAM line 수 전체가 반드시 0인 것은 아니다.

수신 host가 이전 owner였으면, 그 host의 release background는 guest HVA를 PROT_NONE으로
바꾼 뒤 **RAM 전체 2GiB**를 무효화한다. nonowner가 RAM을 다시 읽지 않는 위 협력 계약 아래에서
이 작업은 peer의 이후 쓰기 여부와 무관하게 그 host의 stale RAM cache line을 제거한다.
다음 preinvalidate는 background를 join하되 완료 표시를 소비하지 않는다. 표시가 있으면
RAM 명령은 0개이고 metadata record replay/consume은 수행한다. 실제 import가 표시를 한 번
소비하여 RAM 무효화 0개로 처리한다. EPT·owner·metadata·mailbox 검증은 원래대로다.
따라서 background가 늦으면 기다림은 다음 preclean에 포함된다. preclean을 쓰지 않는 release
단독 팔은 이 기다림이 import/hop 안에 남을 수 있다. 정리 비용 자체가 사라지는 것은 아니다.

첫 B는 release 표시가 없으므로 preinvalidate가 초기 full-RAM 기록을 처리한다. 이 비용도
hop 전이다. 첫 import는 preclean 뒤 추가 발행된 page만 무효화한다. 이후 warm import는
release 표시가 있어 RAM line 수가 0이어야 한다. `report.transitions[].ram_maintenance`는
source export와 destination import의 실제 RAM 명령 수를 따로 기록하고, warm release 표시와
0-line import를 검사한다. preclean 양쪽 영수증도 같은 hop의 `preclean`에 남긴다.
원본 `NONCOHERENT_JSON`과 `RELEASE_INVALIDATE_JSON`은 VMM 로그에 보존한다. 숫자는 EPT나
metadata cache 명령을 포함하지 않으며, file/localhost dry-run의 mock 숫자는 물리 증거가 아니다.

release 생략 fault는 완료 표시만 거짓으로 남긴다. 조합에서도 preinvalidate가 그 표시를
따라 RAM 정리를 생략해야 fault를 가리지 않는다. hash 모드는 기존 CHANGED 합집합으로
preclean에서 발행한 payload까지 export proof에 포함한다. 다음 A import에서 stale line이
남으면 재개 전 hash 거절을 요구한다. cache eviction 탓에 검출되지 않을 수 있으며, 이 경우
suite는 통과시키지 않는다. 실제 비일관 CXL에서의 검출은 별도로 실행해야 한다.

`--dirty-mib`는 기본256, 정수0..1024다. guest heartbeat 예약은 GPA64..66MiB,
payload 예약은 GPA128..(128+N)MiB이며 2GiB RAM 안에서 겹치지 않는다. 0은 payload memmap,
payload mapping 및 기존16MiB retained heap 검증이 모두 없는 heartbeat다. guest kernel과
heartbeat 자체의 dirty는 남는다. controlled dirty는 모든 크기에서 숨은 retained heap을 제거했다.
VM은2vCPU여도 기존 dirty generator는 한 CPU에서 돌며, race case는 기존 SMP writer를 쓴다.
