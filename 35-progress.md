# 35 — serial resume kick

- Branch `codex35-serial-kick`, base `3ac2786`; worktree 35 only.
- 확인: vm-superio 0.8.1은 RX/THRE pending bit가 이미 있으면 재trigger하지 않으며 IER write 자체는 IRQ를 만들지 않는다. 기존 resume은 virtio만 kick한다. 실제 guest 6.6-rc6 8250은 IIR_NO_INT를 무해하게 무시한다.
- 구현: resume ACK 뒤 RX nonempty 또는 THRE+ETBEI이면 serial IRQ 재전달. UART IER/IIR/LCR/MCR/LSR/RXlen/성공 trigger count를 requested/stopped 진단과 timeout JSON에 추가했다.
- private FC/toolchain/build를 33에서 독립 복사했다. 실제 FC source 변경은 legacy/mod.rs, legacy/serial.rs, lib.rs만이다. DSA/cxl_ram/ept_tier와 나머지 patch section은 byte 동일하다.
- 최종 전체 `build.sh test` exit0: Python94, Rust53고유/55실행, failed0/ignored0. musl release 재빌드 SHA `4b1f4c406f0fde9a6a113811b975ca130c93b23bc896018e808a4848d9e4f382`. patch34파일 fuzz0 왕복/최종 byte 일치 통과.
- stock KVM raw tty 전후 각21,000 pause/resume 통과(512 B/2 KiB). 실제 SWE controller 전후 각26,000회도 완료했다. **총94,000 pairs / 238,998 serial 왕복, timeout0·응답 오류0. 수정 전에도 자연 timeout 미재현이므로 원인 확정/수정 효과 입증으로 해석하지 않는다.**
- sudo/modules/DAX/DSA/sysfs 쓰기/NUMA1/push 없음. CPU24–31/nice19/bind0. 각 소유 PID만 정리한다. bundle 생성 없음.
- 보고서 `.codex-runs/35.report.md`, 재실행 harness/원래 장비 근거/전후 compact 결과/시험·patch audit를 확정했다. 로컬 commit에 저장하며 물리 CXL 통합 재시험은 34 병합 뒤 수행한다.
