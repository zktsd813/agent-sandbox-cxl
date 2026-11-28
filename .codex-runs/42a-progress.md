# 42a 진행 기록 (UTC, bud04)

- 12:02. bud04 143.248.188.22, codex42a-demeter, base 8dd204c 확인. 42-PLAN C와 41a/40b 보고서, guest ABI, 패치 0001–0005를 읽었다. CPU 8–15, nice 19, membind 0에서 41a의 base39d source/O=를 개인 복사하고 0004·0005를 check/apply했다.
- 12:08. 0006 초안이 6.12.119 #15로 빌드됐다. 부팅 기본값은 off이고 최초 enable에 작업 큐를 만든다. COPY worker와 순서 번호, 소켓, mutex를 DISCARD/SYNC에도 사용한다. 응답 대기 중에도 guest가 target을 내리거나 pending 통계를 읽을 수 있다. 실제 QEMU memfd를 사용하는 TCG fixture와 guest 도구를 작성 중이다.

- 12:13–12:17. 두 node에서 DISCARD와 재쓰기에 따른 memfd 블록 감소·회복을 관측했다. node 1 압박 후 첫 floor 구현은 PCP 반영 전 free의 한 번 측정으로 목표보다 3,294 page 많이 남겼다. node 1의 해제 page를 buddy로 보내고 node 0은 batch마다 free를 다시 읽게 수정했다. floor 검사는 실제 kernel 경계의 SYNC에서 수행한다. 뒤이어 실행되는 trx3의 TSV 기록·프로세스 종료 후 메모리 수도 별도 보존한다.
- 12:20. Linux 6.12.119 #18을 최종 빌드했다. checkpatch 0 errors / 0 warnings. base39d의 0001–0003을 희소 복사본에서 역적용한 뒤 0001–0006 각각 check/apply, 최종 25파일과 build source byte equality PASS. 기존 41a snapshot 21파일, out/config도 일치했다. 호스트 CPU C core, UNIX daemon/map 11개, report 6개 통과.
- 12:24–12:29. 켜진 balloon으로 guest compaction 뒤 32,768개 held page의 실제 memfd hole과 중복 부재를 검사했다. node 0 압박 아래 ext4 buffered read를 실행해 NUMA promotion 공간 부족 계측을 확인했다. 기존 huge/kswapd fixture에서 실제 압박이 부족한 초기 부팅이 있어 반환 후보와 압박 상한을 늘렸다. clean ext4 PTE 퇴거는 내용을 재fault해 확인한다. late-punch marker가 worker를 깨우기 전에 시간을 기록하도록 고쳤다. 최종 도구로 회귀 행렬과 41a 이미지/도구 교차 부팅을 시작했다.
- 12:32. 수정한 시험 서버로 bulk·serial balloon VM을 재부팅했다. 2건 모두 status 1·2와 응답 전 끊김 뒤 같은 PFN 집합을 재시도했고 target 0에서 ACK 전 1,024페이지가 계속 pending이었다. bulk의 node 1 free 132페이지에서 pre-deflate 4,138페이지, post-inflate 78,091페이지, 직후 node 0 free 8,183페이지를 관측했다.
- 12:33–12:35. 최종 26건의 정상 종료, serial, initrd 내 guest 도구와 커널 SHA, 8/11/14열 ABI, affinity·NUMA 정책을 대조했다. 전체 소스 일반 파일 86,678개를 byte 비교했다. 배포 파일 7개 SHA 검증을 통과했고 private source/O=·중간 디스크 등을 정리해 5.20 GiB를 회수했다. 상세 수치, 초기 실패, 재현 경로를 42a.report.md에 기록했다.
