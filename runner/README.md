# EPT adopt: Firecracker 직접 CXL RAM

CXL에는 guest RAM·EPT 표와 작은 제어 metadata를 둔다. VMCS, KVM·vCPU 객체, PML,
dirty bitmap, EPT 장부는 각 host의 DRAM이다. 두 host가 같은 HPA를 쓰며 EPT 칸을 고치지 않고
release/adopt한다. `--baseline`은 같은 준비 worker에서 빈 로컬 EPT를 채우는 비교 스위치다.

| 구성 | 파일 |
|---|---|
| EPT 할당·release/adopt·tier·leaf 범위 검사 | `patches/linux-host/kvm-dax-state.patch` |
| 직접 RAM mapping·소유 marker·cache 정리·준비 worker | `patches/firecracker/firecracker.patch` (`cxl_ram.rs`, `noncoherent.rs` 등) |
| 실제 두 서버 runner·suite·run 초기화 | `runner/metal.py` |
| pinned source·host module 빌드와 bundle | `scripts/build.sh` |
| 플랫폼 cache probe | `host/metal_probe.c` |
| SWE guest 초기화와 heartbeat·NUMA probe | `guest/metal-init.sh`, `guest/swe-handoff-guest-run.sh`, `guest/metal-guest.c` |

mapper module/UAPI와 `/dev/cxl_pool`을 제거했다. RAM은 고정 HVA `0x400000000000`의
MAP_SHARED devdax mapping이다. 장치가2개이면 MAP_FIXED로 이어 붙이고 단일 memslot을 유지한다.
GPA page i는 RAM offset+i×4096이다. page 위치 표는 없다.
2MiB chunk를 로컬 memfd에 populate/mlock해 올리고, 내릴 때 누적 dirty page만 집에 복사한다.
소유권은 metadata host·세대·상태와 packet을 대조하는 협력적 계약이다. kernel SIGBUS 차단은 없다.

실제 경로의 명령·권한·module 교체·복구·suite는 [METAL.md](METAL.md)에 있다.
설계와 trade-off는 [EPT_ADOPT.md](EPT_ADOPT.md), cache 순서는 [NONCOHERENT.md](NONCOHERENT.md)다.
24번 mapper 버전의 실제 bud05↔bud04 시험은 통과했다. 25번은 재빌드·비root 검증을 준비하며
실제 새 module 적재와 물리 suite는 운영자의 검토·승인 범위에서 실행한다.

원본은 Firecracker `95f868c8`, Linux DCD 6.6.0-rc6, guest Linux 6.12.119다.
원본 pin과 patch 순서는 `patches/`에 있다.
`scripts/build.sh all`은 replay bundle을 만든다. `scripts/build.sh metal-pack BASE_ASSETS HEAVY_PLAN`은
빌드한 바이너리와 trace 입력으로 bare-metal suite용 initramfs를 묶는다.
이전 구현과 실행 기록은 `pre-clean-20261202`와 `archive/*` 태그에 있다.

## Firecracker E2 hand-off

`harness/experiment.py fc-e2`는 공유 pv-copy daemon, 4 KiB sparse devdax pool과 두 가지 node 0 배치를 사용한다.
두 host의 물리 실행은 `scripts/root-run-two-host.sh`에서 시작한다. [설계와 주소 배치](E2_FC_PLAN.md)
