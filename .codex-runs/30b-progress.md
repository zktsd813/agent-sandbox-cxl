# 30b progress

- branch `codex30b-kvm-window`, base `3181d9f`에서 작업.
- 완료: 고정 ABI window_bytes tail, 0 정규화, 창 검증, fault/release 창 검사, adopt 비교, CXL eager.
- 완료: KVM private out-of-tree module 빌드, nice19/NUMA0/8 jobs. 외부 kernel source/build find-newer 전후 0.
- 완료: vermagic 일치, 미해결 symbol 0, CRC mismatch 0, KVM 컴파일 경고 0.
- 완료: build.sh test 전체(Python73, Rust 고유21/실행22) 및 실제 release 검사 함수 직접 호출16건, ABI static assertion.
- 보고서: `.codex-runs/30b.report.md`; 실제 경로별 호출→검사→결과 표, SHA256/srcversion, 병합 주의점 기록.
- module: `implementation/virtual_machine/.local/30b-kvm/modules/{kvm.ko,kvm-intel.ko}`.
- 적재/제거, sudo, DAX open, sysfs write, 실제 VM 시험, push는 하지 않음. 실장비 확인은 Claude 적재 뒤 수행.
- 로컬 커밋 완료. commit ID는 이 보고서를 포함한 branch HEAD로 확인.
