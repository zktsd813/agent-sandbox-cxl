# 구현 정리와 확인 (2026-12-02)

표시: [실측]은 bud05(와 bud04)에서 이번에 잰 값, [계산]은 실측 값으로 계산한 값이다. 조건마다 1회다.

## 0. 결론

- **코드:** 지금 이야기에 쓰는 경로만 남기고 새 구조로 옮겼다. 코드는 80,054줄에서 44,903줄로, git 파일은 940개에서 146개로 줄었다. 지운 코드는 tag `pre-clean-20261202`와 `archive/*`에 있다.
- **vanilla 대비 변경:** guest kernel은 +7,114줄에서 +3,627줄로 줄었다. Firecracker(+7,229줄)와 host KVM(+849줄)은 기능별 patch로 나눴지만, 대부분 실제로 쓰는 기능이라 4% 정도만 줄었다.
- **빌드:** `scripts/build.sh all` 하나가 고정한 vanilla 소스와 `/Serverless/agent-sandbox-cxl/inputs/`만으로 bundle 전체를 만든다(처음부터 213초).
- **동작:** 같은 명령끼리 비교하면 정리 전후의 새 방식 느려짐이 같다(1.026 vs 1.029) [실측]. 디스크 복원은 빨라졌고(이미지 읽기 0.80 → 0.40초), guest kernel이 부팅 때 쓰는 메모리는 VM당 약 390 MiB 줄었다(옛 시험용 driver 제거).
- **확인:** VM 84대 600초는 예산 수정 뒤 실패 없이 정리 전보다 조금 나았다(느려짐 1.946, 명령 8,981개) [실측]. 두 서버(bud05↔bud04) 확인은 VM 2대가 6번 옮겨 다니며 통과했다 [실측].
- **정리하다 찾아 고친 문제:**
  1. VM당 metadata가 커서 VM 56대 이상이 metadata lane 하나에 안 들어갔다(밤 실험은 lane 2~3개를 썼다). VM 크기에 맞춰 잡게 바꿔 84대가 lane 하나(1,978 MiB)에 들어간다.
  2. 옛 시험용 pool driver 4개가 guest마다 384 MiB를 잡고 있었다. 뺐다.
  3. 새 세션의 template 복사 중 daemon 연결이 끊기면(`Broken pipe`) 실행 전체가 멈췄다. CPU 복사로 대신하게 했다. 근본 원인은 아직 모른다.
  4. 공유 DRAM 예산이 CXL node까지 꽉 찬 VM에도 DRAM을 거절해 guest가 메모리 부족으로 멈췄다. 이런 VM에는 예산을 넘겨서라도 주게 했다.

## 1. 한 일

| 단계 | 내용 |
|---|---|
| 1단계 정리 | 새 구조(`patches/`, `host/`, `guest/`, `runner/`, `harness/`, `traces/`, `analysis/`, `scripts/`), 죽은 코드 삭제(VMCS 공유 경로, QEMU lab, NFS, 단일 VM daemon, tier-ratio, 옛 실험 6개, Docker replay, git에 들어간 Codex 기록 391개), 문서를 지금 이야기만으로 다시 씀(`RESEARCH.md` 842 → 126줄, 결과 폴더 68 → 4개) |
| 2단계 축소·최적화 | metadata 크기 조정, guest patch 19개 → 6개, daemon 우선순위 기본 -10, 디스크 복원 경로(1 MiB 단위 읽기 + non-temporal store), 수용 계획의 디스크 몫 축소, 빌드 입력 한곳으로, Firecracker patch 11개·KVM patch 4개로 분리 |
| git 밖 정리 | `~/agent-sandbox-cxl-latest`(88 GB), worktree 전부, `/Serverless`의 `wt47`·`wt48`과 Codex 빌드 폴더 삭제. 기준 실행과 밤 원자료는 `/Serverless/agent-sandbox-cxl/reference-runs/`, 옛 Codex 기록은 `archive-20261202/`로 옮겨 남김 |

새 repo는 `~/agent-sandbox-cxl-clean`, branch `clean-20261202`다. push하지 않았다.

## 2. vanilla 대비 변경량

| 부분 | 기준 | 정리 전 | 정리 후 |
|---|---|---:|---:|
| Firecracker | `95f868c8` | +7,393 / −290 | +7,229 / −290 |
| host KVM + CXL | Linux DCD 6.6-rc6 | +860 / −10 | +849 / −15 |
| guest kernel | Linux 6.12.119 | +7,114 / −59 | +3,627 / −48 |

## 3. 확인 실행 [실측, bud05 NUMA 0, DRAM 상한 31.5 GiB]

**느려짐**은 DRAM만 실행 대비 (명령 시간 + 다음 명령 시작 지연) 합의 비율이다. 새 실행은 300초라 밤 실험(600초)과는 새 실행에서 끝난 같은 명령끼리 비교했다.

| 조건 | 정리 전 (밤 실험) | 정리 후 |
|---|---:|---:|
| 새 방식, VM 56대 (같은 명령 2,530개) | 1.029 | 1.026 |
| 디스크 층 30초, CXL로 복원, VM 56대 (같은 명령 2,518개) | 1.136 | 1.103 |

- 디스크 복원 한 번의 이미지 읽기: 0.80초(296 MiB) → 0.40초(250 MiB).
- guest 부팅 직후 kernel이 쓰는 메모리(파일·익명·balloon 몫 제외, VM별 중앙값): 436 → 48 MiB.

**VM 84대, 600초** (밤 실험은 daemon -10 두 번)

| 지표 | 밤 실험 | 정리 후 1차 (예산 수정 전) | 정리 후 2차 (예산 수정 뒤) |
|---|---:|---:|---:|
| 느려짐 | 2.153 / 1.997 | 2.038 | 1.946 |
| 끝낸 명령 | 8,819 / 8,956 | 8,850 | 8,981 |
| host DRAM 시간 평균 | 23.1 / 22.8 GiB | 22.5 GiB | 22.1 GiB |
| 실패한 VM | 0 / 0 | 1 (아래 4.2) | 0 |

- 느려짐은 같은 trace의 같은 명령을 VM 56대 DRAM만 실행과 비교한 값이다(`wslow.py --trace-identity`).
- 2차에서 예산을 넘겨 준 경우는 170번이었다. host에 실제로 붙은 DRAM은 상한을 넘지 않았다(최대 27.98 GiB, backed 기준 초과 0). daemon 기록의 "최대 초과량"은 guest가 보고한 빈 page까지 세는 값이라 수정 전에도 컸다(밤 실험 1,423,242 page, 1차 2,436,535 page, 2차 2,005,855 page).
- 실행 끝에 끊긴 명령(세션 시간 종료)은 1·2차 모두 12건으로, 실패로 세지 않는다.

## 4. 고친 버그

### 4.1 template 복사 중 daemon 연결 끊김
- 증상: 새 세션 VM을 띄울 때 template 메모리를 daemon에 복사 요청하는 소켓이 `Broken pipe`(때로는 연결 reset 또는 빈 응답)로 끊기면, 그 오류가 그대로 올라가 실행 전체가 멈췄다. 12-01 밤 70대 중단 1건, 12-02 84대 1차 중단이 이것이다.
- 고침(`bb5b148`): daemon이 닫은 연결은 그 요청을 처리하지 않았거나 이미 끝낸 것이므로(복사는 daemon 주 thread에서 동기로 돈다) CPU 복사로 대신하고 VM 생성 기록에 남긴다. 응답을 기다리다 시간이 지난 경우는 그대로 실패로 둔다. host agent는 실패한 요청의 traceback을, daemon은 응답 전에 닫는 제어 연결을 기록한다.
- 확인: 84대 재확인에서 한 번 다시 났고, CPU 복사로 넘어간 세션의 명령 5개가 모두 정상으로 끝났다. daemon 쪽 종료 기록은 0건이라 daemon이 정상 경로로 닫은 것은 아니다. 근본 원인은 아직 모른다.

### 4.2 공유 예산이 CXL node가 찬 VM을 굶김
- 증상: 2 GiB RL VM(DRAM node 1,920 MiB, CXL node 128 MiB 고정)이 명령 도중 DRAM을 더 원했지만 예산이 286번 거절했다(그때 DRAM node 중 1,410 MiB는 balloon이 host에 돌려준 상태). 새 할당이 CXL node로 가서 122 MiB까지 찼고, guest가 page 회수에 빠진 뒤 멈췄다.
- 고침(`9aa936e`): 예산이 거절할 상황이라도 그 VM의 CXL node 여유(남은 page + balloon으로 다시 받을 수 있는 page)가 한 번에 주는 양(64 MiB)보다 적으면 준다. `--budget-starve-mib`로 문턱을 바꾸고 0이면 끈다. daemon log `budget_starved_grant`, 합계 `budget_starved_grants`로 센다.

**VM 56대 새 방식, 600초** (최종 빌드, 07:04 UTC)

| 지표 | 밤 실험, daemon 기본 (2회) | 밤 실험, daemon -10 (1회) | 정리 후 (기본이 -10) |
|---|---:|---:|---:|
| 느려짐 (명령 시간만) | 1.088 / 1.078 | 1.130 | 1.130 |
| 느려짐 (시작 지연 포함) | 1.109 / 1.095 | 1.148 | 1.146 |
| 끝낸 명령 | 6,004 / 6,019 | – | 5,996 |
| host DRAM 시간 평균 | 12.1 / 11.9 GiB | – | 12.0 GiB |

- 정리 후 값은 밤 실험에서 daemon을 -10으로 돌린 값과 같다. 차이는 정리 작업이 아니라 이번에 daemon 기본 우선순위를 -10으로 바꾼 데서 온다.
- -10은 CPU가 꽉 차는 70·84대에서 크게 낫고(밤 실험 70대 1.67 → 1.31), CPU가 남는 56대에서는 3~5% 손해다. 기본값을 무엇으로 둘지(또는 CPU 사용률을 보고 바꿀지)는 아직 정하지 않았다. 예전 동작은 `PVCP_NICE=0 PVCP_DISCARD_NICE=5`로 돌릴 수 있다.

## 5. 두 서버 확인 [실측, bud05(A) + bud04(B), 1회]

- 구성: VM 56대 manifest의 앞 2대(coding, 16 GiB guest, CXL node 약 15 GiB), 120초, 서버를 일부러 번갈아 고르는 이동 정책(`alternate`), lazy receiver, Linux tiering. CXL pool은 두 서버에 30 GiB씩 나눴다. 두 서버의 rootfs image는 크기와 앞 256 MiB가 같은 것을 확인했다.
- 결과: `two-host e2 PASS, 2/2 VMs, 6 hand-offs`. 이동은 A→B 4번, B→A 2번이었다. 명령 63개 중 36개는 A, 27개는 B에서 실행됐다. 기록과 종료 코드가 다른 명령은 3개, 오류 기록은 양쪽 모두 0이었다.
- 이동 한 번의 멈춘 구간(`stop_envelope`): 27.3, 29.8, 42.7, 19.3, 18.9, 17.0 ms. 11-30 밤(VM 64대, 2 GiB 위주)에 잰 정지 중앙값 5.6~6.2 ms와는 VM 크기와 측정 구간 정의가 달라 바로 비교하지 않는다.
- 새 metadata 크기 규칙(EPT를 guest 주소 범위에 맞춤)과 새 Firecracker·KVM module이 두 서버에서 함께 동작한다는 것을 확인한 것이다. 성능 비교용 실행은 아니다.
- 실행: `~/agent-sandbox-cxl-builds/merge67/handoff2.sh`, manifest `merge67/handoff2-manifest.json`(VM 56대 manifest에서 2대만 남기고 pool을 반씩 나눔). bud04에는 같은 경로로 bundle과 template을 복사했다.

## 6. 남은 일

**구현**
- `Broken pipe`의 근본 원인. 이제 traceback과 daemon 기록이 남으므로 다음 발생 때 위치를 본다.
- 디스크 복원 뒤 serial 무응답(12-01, 3,621번 중 1번)은 원인 미상으로 남아 있다.
- 두 서버에서 DRAM 예산이 옮겨 가는 VM을 따라가는 경로, 첫 hop 손상(약 1/260)은 그대로다.

**정책**
- daemon 기본 우선순위: -10은 VM 56대에서 3~5% 손해, 70·84대에서 크게 이득이다. 고정값으로 둘지 CPU 사용률에 따라 바꿀지 아직 정하지 않았다.
- 예산 초과 허용 문턱(지금 64 MiB)과 그 양의 상한은 아직 정하지 않았다.
- 디스크 대기 문턱, DRAM node 크기, 이동 규칙은 RESEARCH 6장 그대로다.

## 7. 위치

- 빌드와 실행 결과: `~/agent-sandbox-cxl-builds/merge67` (`physical/`, `check30.log`, `recheck84*.log`)
- 비교 기준: `/Serverless/agent-sandbox-cxl/reference-runs/` (`dram-pool-20261201T085912Z`, `overnight-20261202`)
- 분석: `analysis/wslow.py`, `analysis/tierreport.py`
