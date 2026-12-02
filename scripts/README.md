# 빌드와 실행

모든 명령은 bud05 NUMA 0에서 돌린다. 실측(VM 실행)은 사용자 승인 뒤에만 한다.

## 빌드

`build.sh`는 고정한 vanilla 소스(Firecracker `95f868c8`, Linux DCD 6.6-rc6, guest Linux 6.12.119)에 `patches/`를 적용해 bundle을 만든다. 출력은 `E2_BUILD_ROOT`(기본 `/Serverless/agent-sandbox-cxl/clean-build`)의 `bundle/`이다.

| 명령 | 하는 일 |
|---|---|
| `build.sh all [MANIFEST...]` | 아래 전부. manifest를 주지 않으면 `v8h`의 실행 목록을 묶는다 |
| `build.sh firecracker` | patch를 적용한 Firecracker |
| `build.sh native` | host daemon `pvcopyd-fleet`, `metal-probe` |
| `build.sh guest-live` | 지금 실행에 쓰는 guest kernel과 config |
| `build.sh modules` | Roam host kernel(`6.6.0-rc6-roam-20261128`)용 `e2pool.ko`, `kvm.ko`, `kvm-intel.ko` |
| `build.sh pack MANIFEST...` | guest initramfs와 rootfs 연결 |
| `build.sh metal-pack BASE_ASSETS HEAVY_PLAN` | 두 서버 bare-metal 시험용 initramfs |
| `build.sh test`, `build.sh test-e2` | Python, C, Firecracker 단위 시험 |

`scripts/paths.sh`와 `harness/input_paths.py`의 기본 입력은 `/Serverless/agent-sandbox-cxl/inputs`다. 다른 입력 디렉터리는 `E2_INPUTS`로 지정한다. `archives/`에는 고정한 vanilla 소스, `toolchain/`에는 Rust·Cargo cache·musl·Roam 컴파일러, `roam-kbuild/`에는 module 빌드 입력이 있다. `E2_PAYLOAD` 및 `E2_MANIFESTS`는 실행 자료를 바꾸고, `E2_ROOTFS`는 manifest의 `rootfs` 파일명으로 찾을 이미지 디렉터리를 바꾼다. 기본 `rootfs/`에서 core-trace 이미지는 원래 위치에 연결하고, TB2 이미지는 하드 링크로 연결한다. 생성 절차는 [trace 안내](../traces/README.md)에 있다.

bare-metal 시험 입력은 `build.sh metal-pack "$E2_INPUTS/metal/assets" "$E2_INPUTS/metal/heavy.json"`으로 묶는다. `runner/metal.py`가 bud04에서 쓸 실행 디렉터리는 `E2_METAL_RUNS_ROOT`로 지정한다(기본 `/Serverless/agent-sandbox-cxl/metal-runs`).

## 실행

모두 `--describe`를 먼저 붙여 root, 잠금, 장치를 건드리지 않고 실행 계획을 검사할 수 있다. `run-budget.sh`는 기본으로 `manifests/v8e`를 읽고, `run-b.sh`, `run-tiers.sh`, `run-keepalive.sh`는 `manifests/v8h`를 읽는다. 실측은 `root-run.sh`, `root-lab.sh`를 거쳐 root로 돈다.

| 스크립트 | 조건 |
|---|---|
| `run-tiers.sh COND...` | 서버 한 대, VM 56대. `idle-N`(새 방식), `step-N`, `trad-N`(Linux tiering), `tiers-N`(디스크 층), `tiers-small-N`, `tiers-small-unguarded-N`(작은 CXL 몫, 보호 켬/끔). N은 VM당 DRAM 예산 MiB. 환경 변수 `TIER_DISK_S`, `TIER_RESTORE`, `POOL_RESERVE_MIB`, `PVCP_NICE`, `PVCP_DISCARD_NICE` |
| `run-b.sh COND...` | 자동 DRAM 예산과 수용. `stepauto`, `idleauto`, `idle-u2048`(모든 VM 같은 2 GiB node 0), `idle70`, `idle84` |
| `run-keepalive.sh` | 일반 DRAM VM keep-alive snapshot(T초 쉬면 디스크로, 압력이면 오래 쉰 VM부터) |
| `run-budget.sh COND...` | DRAM만 기준과 snapshot 매 대기 비교 |
| `run-long.sh LABEL MANIFEST POLICY DURATION_S` | 두 서버, 긴 trace(cross-node context switch) |
| `root-run-two-host.sh` | 두 서버 실행 진입점 |

두 서버 실행에는 bud04에도 같은 bundle과 rootfs 경로가 필요하다. 기본 peer bundle은 `$E2_INPUTS/metal/bundle`이고, `run-long.sh`는 양쪽에서 `$E2_INPUTS/metal/long/bundle`을 쓴다. `E2_BUNDLE`과 `E2_PEER_BUNDLE`로 bundle 위치를 바꾸고, `E2_PEER_RUNS_ROOT`로 bud04의 출력 위치(`$E2_BUILD_ROOT/runs`)를 바꾼다. 복사된 long manifest를 pack할 때는 `E2_PAYLOAD=$E2_INPUTS/long-payload`를 지정한다.

**metadata lane:** CXL은 2 GiB lane 32개이고 1개만 metadata(EPT와 VM별 표)에 쓴다. 지금 VM 한 대가 metadata 32 MiB를 써서 lane 하나에 64대까지 들어간다. harness는 이보다 많은 VM의 실행을 거부한다. 12-02 밤 실험의 56·70·84대 조건은 lane 2~3개를 썼으므로, VM당 metadata를 줄이기 전에는 그대로 다시 돌릴 수 없다.

분석은 `analysis/wslow.py`(가중 느려짐), `analysis/tierreport.py`(디스크 층), `analysis/snapreport.py`(snapshot)로 한다.
