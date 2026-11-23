# 24 진행
- 2026-11-23: vm-cleanup / 753c00d에서 시작. 기존 untracked desktop/trace 결과는 읽기만 한다. root/장치/실제 hop은 실행하지 않는다. 모든 후속 명령은 NUMA0에 제한한다.
- 필독 보고서·설계·결과 확인. bud04 여유 60GiB, bud05 157GiB, node0 free 약104GiB. SSH 가능. 기존 .local에는 run22/23 최종 tree가 없다. 별도 metal tree에서 현재 patch를 다시 적용하고 빌드한다.
- .local/linux의 8개 파일은 옛 patch 상태여서 base hash와 다르다. 외부 source의 8개는 전부 기준 hash와 같다. 복제한 우리 source에서 이 8개만 검증한 base byte로 복원하고 현 patch를 적용한다. 원본 source/build는 읽기 전용 유지.
- 09:45 UTC: host2 격리 모듈 빌드 통과(미해결 symbol 0, 외부 build newer 0). 기존 cache source의 옛 direct 변경도 DCD import 28ec385에서 KVM subtree를 복원해 제거했다. 현재 FC 패치 기준 빌드 통과, 명시 장치/연속 mmap 및 stopped-boundary page_hash 검증을 추가 중이다. guest kernel은 별도 tree에서 build.sh kernel 실행 중. 실제 장치 열기·root 명령·hop은 전혀 실행하지 않았다.

- 09:55 UTC: module core import448, Intel import330(새 KVM CRC202), mapper50(새 CRC2), 불일치0. 기존 ordinary PFN write-fault 보완을 등록 mapper VMA에만 제한했다. guest build.sh kernel/FC와 Python46+Rust계약 통과. bundle20개 hash 양쪽 일치. file/TCP 왕복·변조 검출, shm 4KiB–64MiB 실제 line 수30조건 통과. 비root preflight는 bud04 kmem/align 외에 bud05 SMT on vs bud04 off를 발견해 거절. sysfs 변경은 하지 않았다. METAL.md에 운영자 조치/복구·단계별 기준을 작성 중.

- 2026-11-23T10:08:20.545381+00:00: 현재 core header를 사용한 host-current 재빌드/CRC 감사 통과. MM header 차이를 중간 빌드에서 발견해 고쳤으며 어느 module도 적재하지 않았다. bud04 GLIBC_2.38 의존성 오류도 실제 파일 시험으로 발견·정적 probe 재빌드 후 해결. 최종 자산20/runner hash 양쪽 일치, Python48/Rust16실행 통과, 두 preflight 거절 조건은 보존. 코드 commit88a53cf, 보고서/요약 작성 완료.

- 2026-11-23T10:12:44.798377+00:00: 최종 코드 c2a7c68. 사용 중인 Intel/mapper refcount도 runtime preflight가 거절하도록 고정. 최종 module/asset20개와 코드 hash가 양쪽에서 다시 일치. 남은 거절은 SMT active 불일치와 bud04 dax62/63 kmem/2MiB뿐. 실제 module/장치/VM/hop 실행 없음.

- 2026-11-23T10:15:01.634604+00:00: 일반 파일만으로 TCP19124 bud05→bud04→bud05 packet/proof/ACK 일치까지 확인. KVM API 호출은 False로 막았다. 보고서·최종 요약을 로컬 commit한다.
