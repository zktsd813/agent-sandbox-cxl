# 42c 진행 기록 (bud04, UTC)

- 12:02 — 143.248.188.22, `codex42c-demeter`, base `8dd204c` 확인. 공통 설계, 42a/b 브리프, 이전 보고서와 실제 tier 경로를 읽었다. 개인 복사본의 기준 SHA256은 `dfeeed06a0f9f6579a6bc9d3e2a4a78eee9e62f98ec8fae414bb66daaa0b8b70`이다.
- 12:04 — 41a kernel/trx3와 41b daemon을 `.local/42c/41/`로 복사했다. E1/E2 grid의 C에도 bulk를 적용하고 기존 C 단독 실행은 보존한다. 42a/b out 완성 여부를 통합 시험 시 다시 확인한다.
- 12:07 — 개인 checkout에서 patch check/apply 후 전체 tier.py를 import했다. 실제 queue/CLI와 make_job, ext4, QEMU/daemon 인자를 검사했다. 첫 C VM의 두 번째 명령은 BusyBox가 지원하지 않는 `cmp -n`으로 rc=1이었다. 바이너리 파일 복사와 전체 `cmp`로 fixture를 고치고 원래의 rc=0 검사를 다시 통과했다.
- 12:13 — 41a+41b C와 단일 DRAM TCG 통과. C는 bulk 65536/65536/1을 readback했고 매 경계의 독립 memfd 실측값은 256/512 MiB였다. 41b에는 account가 없다. 분석 fixture 4종의 적분, tax, 비용, 원천 누락·오류 경로와 기존 report 회귀를 확인했다.
- 12:17 — 지정 out에서 복사한 42a kernel/trx3와 42b 정적 daemon으로 C, E1, E2, DRAM을 통합 실행했다. E1/E2 모두 첫 guest SYNC 전에 control OK, node 1 target 적용, 두 JSON 측정 원천 및 COPY 총계 일치를 확인했다. E1의 명시적 sysfs 경로(24 MiB headroom)와 41 trx3의 자동 sysfs 대체도 실제 부팅해 통과했다.
- 12:19 — 42a가 갱신한 kernel로 행렬을 반복했다. E1의 목표 재설정 전후 상태를 pre-command/start에 각각 기록하고, 실제 명령 시작 시 node0 target/returned가 0인지 검사한다. 분석에는 동일 phase의 guest used와 held/returned를 싣는다.
- 12:22 — 24 MiB·sysfs 진단의 #17 kernel 경고를 확인했다. #18의 별도 실행에서 guest COPY stats를 쓴 뒤 종료 중 COPY가 3회 더 생겼다. guest marker 전·후의 로그 합계를 기록하고 guest 일치와 전체 daemon 일치를 각각 검증하도록 수정했다. 두 명령 종료와 무관하게 guest 경고·SIGSEGV도 통합 시험을 실패로 처리한다.
- 12:26 — 이전 42b와 #18의 24 MiB·sysfs에서 guest SIGSEGV 및 panic 로그를 보존했다. 32 MiB·sysfs, 41 trx3 자동 대체, E2 48 MiB를 개별 검증했다.
- 12:28 — `handoff/`에 42a·42b 산출물을 다시 복사했다. 기본 C·E1·E2·단일 DRAM과 24 MiB·sysfs 모두 명령, serial, 메모리, COPY 검사를 통과했다. `handoff/analysis/`에 각 tier의 원천별 평균과 step 경계값을 출력했다.
- 12:32 — SHA256을 64회 비교하는 실제 heavy 명령의 DRAM CPU는 2.36초였다. C/E1/E2 모두 원래 기준으로 heavy tax가 집계됐다(`heavy/analysis/`). 분석 fixture 4개 시험, 기존 report 6개 시험, shell/Python 구문 및 patch 적용 결과를 확인했다.
- 12:35 — 같은 #18과 daemon으로 E1의 32 MiB 기본·sysfs는 각각 5/5, 24 MiB sysfs·trx3는 3/5와 1/5였다. 두 setter에서 reclaim 경고와 SIGSEGV를 확인했다. 명령 RC와 COPY가 맞으면서 guest 도구가 죽은 실행도 있어서 pvmem이 serial/dmesg와 RC를 함께 확인하도록 하고 회귀 시험을 추가했다.
- 12:39 — 최종 guest stats는 shell 메모리에 읽어 즉시 serial marker를 보낸 뒤 ext4에 저장한다. 이 init의 기본/무거운 명령/41/두 setter/48 MiB 검증을 다시 완료했다.
- 12:42 — printk가 step marker와 같은 줄에 섞여 reader가 종료된 실제 입력을 재현했다. 온전한 필드만 파싱하고 전체 경계 순서를 검증한다. 개인 checkout의 실제 모듈로 섞인 printk 및 기본/확장 주소 범위 회귀 시험을 통과했다.
- 12:44 — 추가 20회에서 32 MiB 기본 E1도 1회 reclaim 경고가 났다. 24 MiB의 이전 reader timeout 1회는 원래 로그에 남겨 뒀다. 생성된 JSON 19개를 유효 여부와 함께 집계했다.
- 12:45 — 최종 patch와 init으로 기본 C·E1·E2·DRAM, SHA256 heavy trace 및 41/추가 setter·headroom까지 7개 시험 묶음, 14개 VM을 모두 통과했다. `.local/42c/42c-final/audit.json`의 postimage와 binary 해시를 대조했다. 분석 시험 5개와 기존 회귀 6개도 통과했다. 허용된 9개 파일을 로컬 커밋 대상으로 확인했다.
