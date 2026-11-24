# 30a 진행

- 2026-11-24 05:17 UTC 시작, base 3181d9f, branch codex30a-acpi.
- 계획·고정 인터페이스·28/29 보고서 확인. 29의 FC source/build, Rust/Cargo/musl/cache를 hardlink 없이 자체 .local에 복사.
- ACPI 6.5 SRAT/SLIT 규격 확인. MADT가 8-bit Local APIC ID 0..nr_vcpus이므로 SRAT type 0을 사용한다.
- ACPI만 수정 중. N0 없음/0은 SLIT 환경 변수와 NUMA 제약도 무시하며 기존 allocation 순서를 유지한다.
- 빌드: CPU24–31, numactl node0 CPU/memory binding, nice19, JOBS8.
- Host eno1=143.248.188.122, stock kvm_intel/kvm loaded, ijkim kvm group, NoNewPrivs=1. bud05 SSH alias는 없으므로 로컬 host에서 실행한다.
- 초기 build에서 GuestMemoryBackend import 누락을 발견해 고침. pin 순서는 numactl 다음 taskset으로 수정(numactl이 CPU affinity를 다시 넓힐 수 있음). 자체 build process도 CPU24–31로 재고정.
- 05:22 UTC: build.sh test 전체, acpi_tables24개, 신규 VMM2개 시험 통과. 실제 stock KVM에서 N0=1GiB/256MiB/없음/0/이전 binary/remote20 정상 부팅 확인; 잘못된 설정5개는 guest 시작 전 거절.
- 05:24 UTC: guest raw RSDP/XSDT까지 수집·검사. env 없음/0/이전 binary의 ACPI6표가 모두 byte 동일. 활성 Firecracker·vCPU CPU24–31, bind:0/N0 resident 확인. 11개 실제 실행 PID 전부 reap.
- ACPI 세 파일 diff만 원본 patch 앞에 추가. 기존 patch193,779바이트 전부 보존. 전체 patch reverse/apply/reverse dry-run fuzz0, source 비교 차이0.
- compact serial/sysfs·hash/affinity 증거와 report 작성. 소스 가독성 정리 후 최종 전체 시험/ACPI 시험/release 재빌드 진행 중.
- 05:27–05:28 UTC: 최종 build.sh test(73 Python, Rust21고유/22실행), ACPI24+VMM2 시험, musl release 빌드 모두 성공. 최종 binary b0ca846c007007aff5268b129bdc3508d47ea6e916893925849f175686d49287로 11개 실제 guest 조건 재검증, 전부 기대대로 종료·reap. 결과 표와 compact 증거 갱신 완료.
- 원본29 source와 최종source 비교도 ACPI 세 파일만 다름. 30c/30d 파일 변경 없음. 로컬 commit 완료; push하지 않음.
