# 26 진행 기록

- 시작: vm-cleanup / b72223f, bud05, no_new_privs. 24의 금지·작업 트리 규칙과 25 결과, METAL/EPT_ADOPT/NONCOHERENT를 읽음. 다른 session의 untracked 파일은 수정/stage하지 않음.
- runner: run 범위 agent 2개와 TCP 1개, JSON-line controller, API/FIFO/log-tail, packet/ACK, preclean→preinvalidate 연결. 기존 send/receive entrypoint와 per-hop SSH/process 제거. localhost 실제 agent 프로세스 2개의 4hop 왕복 시험 통과.
- VMM: packet 발행 뒤 EptAdoptRetire로 irqfd/PIT/ioevent/PROT_NONE teardown. RAM 접근 가능한 device event subscriber 차단은 export 정지·drain 경계에 유지. import는 남은 retire를 먼저 끝냄.
- 측정: CLOCK_MONOTONIC ns, pause_request/packet_ready/import/resume, CPU12의 25us ACK observer(5s), dirty guest polling 옵션. host 시계를 빼지 않고 source 구간 + run-start RTT 중앙값/2 + destination 구간 합산. 기존 controller→verified 별도 유지.
- cache: NUMA0 affinity 지정 worker별 bitmap word 분할·각 core fence. populate된 원래자리/EPT view를 run 중 재사용. release-invalidate 선택 구현, background 완료 receipt를 import 한 번만 소비; 생략 fault 추가.
- KVM: header-only call_rcu와 CXL EPT callback 수로 conditional rcu_barrier. 외부 tree 읽기 전용 빌드 성공(최종 host-final), CRC mismatch0. 초기 전체 guest 빌드 도중 실행 중인 build.sh를 편집해서 shell 마지막 parse 오류가 생김. guest 산출물은 빌드됐지만 별도 최종 재실행 guest-final은 정상 종료. 실행 중 source/script 편집을 멈추고 최종 전체 checks 재실행 중.
- DRAM memfd 256MiB 참고 측정(동시 빌드 부하): 1/8 thread clwb 7.436/2.520ms, clflushopt 7.547/2.483ms. 실제 CXL 값 아님.
- 준비 중: hot-path 점검표·runbook, 최종 checks/package/dry-run, bud04 새 경로 복사·hash와 비root preflight. root/module/DAX/실제 VM 시험은 하지 않음.

- 완료: 최종 checks-verified(Python54/Rust고유19·실행20) 통과. bundle 새 bud04 경로 복사, bundle19/code48 파일 SHA256 일치, 비root preflight failures=[](양쪽 stock KVM·VM0). 실제 module/DAX/hop은 미실행. METAL 새29trial suite와 hot-path 점검표/정확성 논리/위험·복구를 문서화. 자기 파일만 로컬 commit 준비.
