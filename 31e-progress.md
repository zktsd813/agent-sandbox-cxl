# 31e 진행

- 2026-11-24 06:53 UTC 시작. branch `codex31e-dsa`, base `0ee1fa9` 확인. 다른 갈래 파일은 수정하지 않는다.
- UAPI `/usr/include/linux/idxd.h`, Intel 341204-005US Rev 2.1, kernel v6.8 idxd cdev/sysfs ABI를 확인했다. dsa0은 disabled, NUMA0, version 0x100, PASID enabled. 장치 open/sysfs 쓰기는 하지 않았다.
- 명세 차이 발견: Rev 2.0에서 Cache Flush writeback-only 지원 제거. retain은 1.x 장치용 명시적 legacy 실험으로 제한한다. CC=0 memmove는 memory 방향 hint이며 비일관 host 간 가시성의 증명은 아니다.
- 구현 중: 정적 C bench, TCP 기반 두 host probe, sysfs 설정/해제, 장치 없는 검증, Firecracker 인터페이스 설계.
- 07:04 UTC: 정적 빌드·초기 장치 없는 11 tests 통과. 2 MiB batch leaf·NOOP padding·다중 WQ·fault/timeout 실패·CPU 비교군·TCP 네 조건·설정/복원 fixture를 확인했다.
- 07:08 UTC: tests 12개로 확대(4-WQ memmove 포함), UBSan selftest/짧은 batch 통과. 실제 장치 없이 strace에서 DAX/DSA open 0건. dsa0 GENCAP[3]=0을 확인해 retain을 안전하게 거절하도록 했다.
- 07:12 UTC: bud04 새 `dsa-20261124/` 배포 완료. binary 포함 7 SHA256 일치, bud04에서도 12 tests 통과. 실제 장치 실행 명령을 `.codex-runs/31e.report.md`에 작성했다.
- 구현 완료: `experiments/dsa-bench/`만 추가했고 Firecracker/KVM/runner는 변경하지 않았다. 물리 DSA/CXL 성능·coherency 검증은 운영자 실행 대기다. 07:14 UTC 로컬 commit 완료. working tree clean, push 없음.
