# 32 progress

- 2026-11-24 07:30 UTC: base e82a03e / codex32-bg-hang, clean worktree 확인. 31d 실제 시험 경로는 읽기만 함. CPU24–31, nice19, no_new_privs, NUMA0에서 독립 FC/toolchain 복사.
- 일반 pause와 background pause는 동일 pause_vcpus·IO drain·kvmclock_ctrl를 호출. lazy tier ioctl은 zap 뒤 remote TLB flush 수행, MAP_FIXED MMU notifier에 CXL 예외 없음.
- commit에서 hashes-on DRAM/CXL page memcmp와 fatal fence 추가. recopy는 pending 혼입 전 fresh harvest로 분리, handoff 누적은 유지. direct fill 성공/errno fallback/retry 수집 추가.
- guest timeout에 /proc thread 상태 선저장 + VcpuDiagnostics action 추가 중. 기존 guest kernel은 softlockup/hung detector 비활성이라 private rebuild 필요.
- Python90/Rust42 고유(43회) 전체 build.sh test 통과. guest detector private kernel build 성공. 실제 guest에서 detector sysctl/RCU 설정 9개를 읽어 기대값과 일치 확인.
- 실제 KVM 일반 pause/resume1200회와 worker FC_EPT_ADOPT IO-drain 분기1500회(+5ms guest 실행) 통과. 실제 timeout handler→/proc 저장→diagnostic API→2 vCPU RIP/LAPIC/TSC/MP-state 로그 확인, 소유 PID만 종료/reap.
- 새 bundle 생성 및 bud04 bg2-20261124 code+bundle74개 SHA 검증. raw3개는 각 호스트 내 이전 bg bundle hardlink, 다른 파일은 독립 복사. lane0/1/2 nonroot preflight 모두 ready=true/failures=[].
- 31d 추가 읽기: hashes-off n1024 background-1도7hop 뒤 guest timeout, background-2는50hop 통과. 원인 확정 불가. serial/controller stall과 guest execution 정지를 가르는 timeout 전 heartbeat 10ms 두 샘플을 진단 action에 추가 중.
- 최종 heartbeat 진단 포함 FC release 재빌드, 전체 build.sh test 재실행 exit0(Python90/Rust42 고유·43회, 실패/ignored0). 최종 binary worker pause1500회+실제 timeout 성공, heartbeat 77282→77378 확인.
- 최종 bundle/code74개 bud04 SHA 재검증, lane0–2 nonroot preflight 재검증 모두 ready=true/failures=[]. root 재현/분석 명령과 가설별 근거·검사 한계를 .codex-runs/32.report.md에 기록.
- 최종 audit: FC/toolchain regular file18,362쌍 공유 inode0, source/artifact/manifest 일치, raw3 hardlink, modules/host KVM patch 동일. bud05 약47GiB/bud04 약28GiB 여유. git diff --check 및 root-run.sh 문법 통과.
- 원인 미확정 상태를 명시하고 진단·재현 장치를 완료. 로컬 commit으로 기록, push 없음.
