# EPT adopt: Firecracker 직접 CXL RAM

CXL에는 guest RAM·EPT 표와 작은 제어 metadata를 둔다. VMCS, KVM·vCPU 객체, PML,
dirty bitmap, EPT 장부는 각 host의 DRAM이다. 두 host가 같은 HPA를 쓰며 EPT 칸을 고치지 않고
release/adopt한다. `--baseline`은 같은 준비 worker에서 빈 로컬 EPT를 채우는 비교 스위치다.

| 구성 | 파일 |
|---|---|
| EPT 할당·release/adopt·tier·leaf 범위 검사 | `kvm-dax-state.patch` |
| 직접 RAM mapping·소유 marker·cache 정리·준비 worker | `firecracker.patch` (`cxl_ram.rs`, `noncoherent.rs` 등) |
| 실제 두 서버 runner·suite·비root preflight·run 초기화 | `metal.py` |
| 현재 kernel용 private module 빌드·CRC 감사·bundle | `metal_build.py` |
| 플랫폼 cache probe·page hash | `metal_probe.c`, `page_hash.c` |
| SWE fixture·검증 | `swe_handoff_prepare.py`, `verify_swe_handoff.py` |

mapper module/UAPI와 `/dev/cxl_pool`을 제거했다. RAM은 고정 HVA `0x400000000000`의
MAP_SHARED devdax mapping이다. 장치가2개이면 MAP_FIXED로 이어 붙이고 단일 memslot을 유지한다.
GPA page i는 RAM offset+i×4096이다. page 위치 표는 없다.
2MiB chunk를 로컬 memfd에 populate/mlock해 올리고, 내릴 때 누적 dirty page만 집에 복사한다.
소유권은 metadata host·세대·상태와 packet을 대조하는 협력적 계약이다. kernel SIGBUS 차단은 없다.

실제 경로의 명령·권한·module 교체·복구·suite는 [METAL.md](METAL.md)에 있다.
설계와 trade-off는 [EPT_ADOPT.md](EPT_ADOPT.md), cache 순서는 [NONCOHERENT.md](NONCOHERENT.md)다.
24번 mapper 버전의 실제 bud05↔bud04 시험은 통과했다. 25번은 재빌드·비root 검증을 준비하며
실제 새 module 적재와 물리 suite는 운영자의 검토·승인 범위에서 실행한다.

원본은 Firecracker `95f868c8`, Linux DCD6.6.0-rc6, QEMU10.2.2다.
출처는 `kernel-source.json`, `ram-backend-source.json`, `kvm-dax-source.json`이다.
Firecracker 원본에 `firecracker.patch`를 fuzz0으로 적용한다.
`CXL_LAB_FC_SOURCE`와 `CXL_LAB_KERNEL_SOURCE`로 private tree를 선택한다.
`build.sh firecracker`, `build.sh test`를 NUMA0·nice19·공유 quiet.lock·최대16jobs에서 실행한다.
현재 host module은 `metal_build.py`로 Niagara의 header/config/symvers를 private 복사해 빌드한다.
외부 tree는 읽기만 한다. guest 전체 빌드는 순수 DCD 소스의 별도 tree를 사용한다.

기존 `lab.py`, `dirty_oracle.py`, QEMU CXL direct RAM, L1 제어기, NFS 공급 코드는 남긴다.
이들은 제거한 mapper를 전제로 하므로 실행 호환성이 깨졌고 이번에는 복구하지 않았다.
Python의 파일 기반 계약 시험 통과와 nested VM 실행 호환성을 혼동하지 않는다.
이전 구현은 annotated tag `vm-pre-mapper-removal-20261123`에 보존했다.
`vm-pre-ept-adopt-cleanup-20261119`, `vm-pre-cleanup-20261111`과 과거 결과·원시 자료도 유지한다.
태그·commit은 로컬에만 두고 push하지 않는다.


## Firecracker E2 hand-off

`harness/trace-replay/experiment.py fc-e2`는 47c 공유 pv-copy daemon, 4 KiB sparse devdax pool과 두 가지 node 0 배치를 사용한다. `root-run-merge.sh`는 E2 플래그가 없는 부팅을 확인한다. [설계와 주소 배치](E2_FC_PLAN.md) · [장비 실행 순서와 판정 기준](../../.codex-runs/47d.report.md)
