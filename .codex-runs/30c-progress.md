# 30c progress

- 계획/고정 인터페이스와 29 실제 guard 추적·빌드 기록 확인 완료.
- 29 .local의 FC source/build, rust/cargo/musl을 hardlink 없이 30c .local로 독립 복사.
- 비 ACPI Firecracker 구현 완료: 80-byte KVM mirror/window, node0 초기 DRAM overlay,
  프로세스 pool/선행 부족 검사, 전체 NT demote/eager와 promote 후 반환, homes packet/FNV owner,
  premap/delta/coalescing, cache/proof 번역, aggregate 영수증과 FC_POOL_STATE, homes-tamper.
- baseline에도 node0 이동을 연결하고 retained tier ioctl은 생략; eager_pages=0.
- 실제 guard/handler 추적 완료: prepared는 기존 Clean/Retire/Import로 충분. 확장 불필요.
- 첫 build.sh test 전체 통과: Python73, Rust 고유30/실행31, 새 시험9 포함, failed/ignored0.
- 최종 musl release build 성공. 최종 소스 build.sh test도 전체 통과(73 Python, 30 Rust 고유/31 실행).
- patch fuzz0 적용/reverse dry-run, 28개 대상 source byte 일치 및 비 ACPI 7 section 한정 확인.
- 실제 DAX/KVM hop은 수행하지 않음. 보고서에 한계와 A/B/D 병합 조건 기록.
- 최종 검증 결과/바이너리 SHA256, 실제 action 표와 병합 조건을 30c.report.md에 기록.
- 코드와 보고서·progress를 로컬 commit으로 기록. push 없음.
