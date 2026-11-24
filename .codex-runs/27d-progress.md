# 27d 진행

- worktree `27d`, branch `codex27d-timing-v2`, base `c76afae`. main checkout와 bud04 fast 경로는 읽기 전용.
- 지정 문서/금지 사항 확인. NUMA0, no_new_privs. sudo/module/DAX/VM/push 사용 안 함.
- dirty 크기와 v2 suite/선택 필터 구현 중. guest의 크기 whitelist에 4MiB가 없고 dirty0도 16MiB retained payload를 검증하므로 수정 필요.
- 조합 preinvalidate가 release 생략 fault를 가릴 수 있어 release 완료 표시가 있으면 RAM preinvalidate도 생략하도록 수정 예정. FC 재빌드 필요, KVM 유지.
- 산출물은 `.local/metal/20261124-v2`, 재사용 bundle/toolchain/FC는 fast에서 독립 복사 중(하드링크 사용 안 함).
- v2 51개(정확성3+시간48), 총 timing12,800hop 구현. 기존29개 유지. only regex/no-match 검사 추가.
- source/export·receiver/import 및 양쪽 preclean line 영수증 연결. warm release import RAM=0 검사.
- release 완료 표시를 preinvalidate에서 참조하고 import에서만 소비하도록 FC 좁게 수정.
- Python60개 통과(실제 C loop를 파일로 연결해0/4/1024MiB,2epoch 확인 포함). FC 빌드 및 build.sh test의 Rust 진행 중.
- guest shared-probe 정적 재빌드와 initramfs3개 재포장 완료. guest kernel/KVM은 그대로 재사용.
- 최종 build.sh test 통과: Python60, Rust 고유19/실행20, 실패·ignored0. full patch reverse --dry-run --fuzz=0 통과.
- file/page-hash + localhost agent4hop dry-combo 통과. mock warm import 0line(물리 검증 아님).
- 기존29개 case 정의를 base c76afae와 비교해 완전히 동일함 확인.
- bud04 v2-20261124 새 경로에 code48개/bundle 복사, 전체 SHA256 검증 및 FC --version 성공. fast 경로 수정 안 함.
- 첫 비root preflight는 A node0 MemFree<12GiB만 실패. 기준 유지, 자기 .local 파일에만 fadvise(DONTNEED) 후 재확인 중. 다른 session 메모리나 전역 cache/sysfs는 건드리지 않음.
- 최종 비root preflight failures=[]/ready=true. node0 free A18.42/B58.84GiB; 현재 다른 suite 실행 중이므로 root idle admission은 미실행.
- report에 독립27d 정확성/시간 only 명령과 timing12,800hop, 준비·background 포함45–110분 계획 계산을 기록.
- main checkout 수정 금지와 결과물 latest 경로 요청이 충돌하므로 worktree의 보고서/progress만 작성. latest/fast 쓰기 없음.
