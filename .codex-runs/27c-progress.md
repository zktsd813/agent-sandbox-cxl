# 27c 진행

- base 827d952, branch codex27c-lanes. 지정 worktree에서만 코드 수정.
- 24/26 인계·26 report·METAL.md·metal.py 읽음. 누락 인계는 latest checkout에서 읽기만 함.
- sudo/module/sysfs/DAX open/실제 VM 실행 금지 유지. NUMA1 제외.
- 전역 VM·KVM refcount 검사가 lane 병렬화를 막음. 장치별 점유 admission으로 대체 예정.
- 기존 flush8 유지: lane0 CPU0–15, lane1 CPU16–31, lane2 CPU64–79 (NUMA0), 역할 분리.
- lane 구현, queue suite, 구/신 report 비교 및 기준 재현 시험 진행 중.

- CPU topology 실측: CPU64는0의 SMT sibling. 최종 배치는8N..8N+7, 세 lane 모두0–23.
  기본 flush는4+8N, observer는7+8N. flush8은 자기8개 CPU만 재사용.
- 정확성 queue/실패 수집/시간 barrier 및 모든 선택 lane의 idle 검사를 구현.
- 기존 기준 suite의 모든1600 timing hop과 정확성 영수증을464KB gzip fixture로 보존.
  ACK33.888272ms/export42.520ms, time-A1 첫 ACK1.681524397s 재현.
- 별도 FC 소스에 현재 patch를 적용하고 release 빌드 성공. ACK CPU 환경변수 지원.
- lane0/1 동시 file+loopback dry-run 성공: 실제agent4개/TCP2개/각4hop,
  CPU0–1 /8–9 pin 확인, 실행 구간 겹침, stale page hash 검출.
- 첫 build.sh test Python63개 통과, Rust 검사 실행 완료(최종 변경 뒤 다시 확인 예정).
- bud04 새 배포 경로 여유46GiB 확인. 문서와 복사/hash 대조 진행 중.

- 최종 build.sh test 성공: Python65, Rust고유19(실행20), 실패0. 추가 multi-suite 회귀11개도 성공.
- bud04 code51개 전체 SHA256 일치, bundle19개 전체 대조(최종 preflight에서도 양쪽 일치).
  FC --version 성공. 26 guest/SWE/KVM modules 재사용, FC만 다시 빌드.
- 세 lane 비root preflight 완료: 양쪽 dax58–63 모두 device_dax/4096/2GiB,
  CPU·코드·자산·module identity 대조 통과. Claude가 준비한 모듈이 양쪽 ours로 관측됨.
- 차단: bud05 node0 MemFree5.23GiB < 기존 예산8+여유4GiB, 세 lane 모두 같은 이유로 refused.
  bud04는58.6GiB. 검사 완화·cache drop·다른 세션 종료는 하지 않음.
- 실제 CXL/KVM 병렬 correctness와 timing은 미실행. root/DAX/VM 금지 범위 유지.
- 기준 표 .codex-runs/27c-baseline-table.md 작성. 코드 로컬 commit과 최종 보고서 작성 중.

- 코드·기준 표 로컬 commit d99a65b 완료. source_reference가 해당 commit blob과 일치함.
- 최종 report를 이 worktree와 요청한 latest/.codex-runs/27c.report.md에 작성.
- 준비 범위 완료. 현재 실제 실행 admission은 node0 memory 때문에 거절되며,
  실제 CXL/KVM/VM 실행은 하지 않았다. push 없음.
