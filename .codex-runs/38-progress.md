# 38 진행 기록

- 2026-11-25 04:49 UTC: `/home/ijkim/agent-sandbox-cxl-wt/38`, `codex38-cpu-saving`, base `ec72110` 확인. 다른 worktree는 읽기만 함. FC/rust/cargo/musl 독립 복사, CPU24–31/nice19/membind0/jobs3으로 빌드 시작.
- 04:57 UTC: 첫 musl release 빌드 성공. DSA demotion·Cache Flush·sleep/spin 새 함수, dirty-home credit 검사, thread CPU clock 계측, runner 4 arm 및 lane1 정확성 case 구현.
- 05:00 UTC: Python98 통과 후 전체 `build.sh test` Rust 부분 진행 중. 초기 미사용 timer 변수의 CPU affinity 이름 가림 컴파일 오류와 빈 CPU 표가 기존 baseline fixture를 바꾸던 문제를 수정. DSA Cache Flush destination ABI와 timeout drain-before-fallback 유지.
- runner preinvalidate를 source clean 앞에서 시작하도록 겹침. 성공한 tier 변경 뒤 manifest checkpoint 추가, 기존 tier 내부 clean 영수증이 다음 preclean에 붙는 문제 수정. pause→collect→install→KVM→verify→commit 순서는 유지.
- Claude용 root-run.sh 작성: 공유 lock·양쪽 KVM/DSA 복원 trap 유지, lane1 stale-negative-control DSA flush probe, lane1 50 iteration 정확성, lane0 각25 iteration 4 arm. 실제 root/DSA/DAX 실행하지 않음.
- 05:16 UTC: 기존 dry_agent_hops가 외부 CPU mask를 덮어 0–1에서 loopback agent를 실행했던 점 발견. 초기 시험의 CPU 제약 이탈을 보고서에 명시하고 helper가 inherited 24–31 mask를 유지하도록 수정, 실제 자식 affinity 회귀검사를 추가. 전체 시험 재실행.
- 05:21 UTC: 최종 전체 시험 Python101/Rust61고유·63회 모두 통과, musl release 성공. bg7 local/bud04 각각74 SHA256 OK. source8/보호파일20/patch왕복35/독립inode 감사 통과. cargo 중간1.19GiB 정리. 실제 root·DSA·DAX 실행 없이 local commit 준비 완료.
