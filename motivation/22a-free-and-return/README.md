# 2.2 (a) VM 크기별, 메모리를 비웠다가 되돌리는 시간과 CPU

**목적.** 대기 중인 VM의 메모리를 비우고 다음 명령 전에 되돌리는 데 드는 시간과 CPU(core-초)를 방식별로, VM 크기에 따라 잰다. 슬라이드: `e-cost.html`.

## 조건

- 서버: bud05 NUMA 0. CXL pool과 DSA를 쓴다(방식 3, 4).
- VM: 크기 사다리 5단계(host DRAM 0.65~4.6 GiB). 실제 session을 측정한 크기로 고른다. 목록은 아래 "설계 상세"에 있다. 합성 부하는 쓰지 않는다.
- 대기마다 아래 방식 하나로 메모리를 비우고, 다음 명령 전에 되돌린다. 비우는 시점은 대기 시작이다(타이머 0).

| # | 방식 | 비우기 | 되돌리기 |
|---|---|---|---|
| 1 | snapshot | 로컬 NVMe에 저장, 프로세스 종료 | 이미지를 다 읽고 재개 |
| 2 | 압축 | VM 메모리를 압축해 DRAM에 둠 | 풀고 재개 |
| 3 | host가 VM 전체를 CXL로 | host가 VM의 DRAM page를 전부 CXL로 복사하고 DRAM 반납 | 다음 명령 전에 전부 DRAM으로 복사 |
| 4 | guest가 안 쓴 page만 CXL로 | guest가 마지막 명령이 안 쓴 page를 CXL node로 옮김 | 없음(건드린 page만 나중에 올라옴) |

- 동시성: 기본은 한 번에 VM 하나다. 시간이 모자라면 크기 5개를 동시에 돌린다. 이때 NVMe와 DSA를 나눠 쓴 구간을 기록에서 표시한다.
- 반복: 크기·방식마다 session 하나에서 나오는 대기 수십 번을 표본으로 쓴다. session은 1번 재생한다.

## 설계 상세

| 항목 | 정한 것 |
|---|---|
| VM 선정 | 같은 종류(자동 coding)에서 크기만 다른 실제 session 5개. v8h DRAM-only 실행(12-01)의 host DRAM 최대치 [실측]로 고른다: `fluent__fluentd-3466` 0.65 GiB, `google__gson-2311` 1.3 GiB, `burntsushi__ripgrep-2209` 2.3 GiB, `gohugoio__hugo-12343` 3.5 GiB, `sharkdp__bat-3108` 4.6 GiB. 8 GiB에 맞는 실제 session은 이 catalog에 없다. 더 큰 점이 필요하면 Terminal-Bench나 RL fmt(7 GiB VM)에서 찾는다 |
| VM 모양 | vCPU 8, guest RAM 6 GiB(모두 같은 RAM 크기로 맞춰, 바뀌는 것은 실제로 잡은 메모리만이 되게 한다) |
| trace | 각 session의 기록된 명령과 모델 대기. 15분에서 자른다. VM마다 대기 60~90번이 표본이 된다 |
| 동시성 | 조건마다 5대를 동시에 돈다. 대기 시작이 겹치면 NVMe와 DSA를 나눠 쓰므로, 겹친 대기는 따로 표시하고 겹치지 않은 대기만으로도 값을 낸다 |
| 방식 1 snapshot | `--boundary snapshot-direct --snapshot-after-s 0`: direct I/O로 써서 복원이 disk에서 읽게 한다. VM당 DRAM 상한은 넉넉히(8 GiB) 둬서 압력 때문에 생기는 snapshot은 없게 한다 |
| 방식 2 압축 [미정, 제안] | host가 VM을 멈추고 snapshot을 tmpfs(DRAM)에 쓴다. 메모리 파일을 zstd `--fast=1 -T4`로 압축하고 원본을 지운다. 되돌릴 때는 풀고 복원한다. CPU core-초에 압축과 풀기를 넣는다 |
| 방식 3 host가 전체를 CXL로 | pool VM의 node 0을 guest RAM 전체로 둔다(guest는 DRAM만 본다). 대기 시작에 멈추고 node 0 page를 전부 CXL 자리로 복사(DSA)한 뒤 DRAM을 반납하고 재개한다. 다음 명령 전에 멈추고 전부 DRAM으로 복사한 뒤 재개한다. EPT 항목은 옮긴 page마다 무효가 된다 |
| 방식 4 guest가 안 쓴 page만 | `--boundary idle-budget --boundary-t 0 --boundary-t2 inf`: 첫 단계(마지막 명령이 안 쓴 차가운 page)만 하고 나머지 전부 내리기는 끈다. VM당 예산은 넉넉히 둬서 명령 중 승격이 거절되지 않게 한다 |
| 하드웨어 | bud05 NUMA 0, CXL lane 31개, DSA, snapshot은 `/Serverless` NVMe |
| kernel | 새 host kernel(SVA 수정 필수: DSA 복사와 반납이 있다). guest는 방식 3·4에서 node 2개 + HMAT |
| 반복 | 조건마다 1회. 대기 수백 번이 표본이다 |

## 측정

대기 한 번마다 잰다.

- 왕복 시간 = 비우기 시작부터 되돌리기 끝까지. 방식 4는 비우기만 잰다. 나중에 올라오는 비용은 2.2 (b), 2.3 (b)에서 본다.
- CPU core-초 = host 쪽(Firecracker 프로세스, runner, daemon)과 guest 쪽(`guest_system_cpu_ns`)의 합. 따로도 낸다.
- 옮기거나 쓴 바이트.

출력: 가로 VM 크기, 세로 왕복 시간 그래프(방식별 선)와 CPU core-초 그래프. 2.1 (b)에서 잰 짧은 모델 대기의 범위를 띠로 그린다.

## 실행

공유 실행 3(크기 사다리)을 쓴다. 같은 실행에서 2.2 (b)와 2.3 (b)를 함께 얻는다.

```bash
bash motivation/22a-free-and-return/run-ladder.sh          # 조건별 준비 상태와 계획 검사
RUN=1 bash motivation/22a-free-and-return/run-ladder.sh    # 실측(승인 뒤)
```

예상 시간

- 조건 7개(DRAM 기준, 방식 4개, lazy restore, CXL에서 바로 실행) × 크기 5개다.
- 크기 5개를 동시에 돌리면 조건마다 약 15분, 합 약 2시간이다.
- 한 번에 VM 하나씩 돌리면 약 5시간이다.

## 구현 상태: 일부

있는 것

- 방식 1: DRAM VM의 매 대기 snapshot(`--boundary snapshot-direct`, `--snapshot-after-s 0`). 저장과 복원 각 단계 시간, Firecracker·runner CPU를 기록한다(`runner/e2_host.py`의 `suspend_snapshot`, `restore_snapshot`).
- 방식 4: `--boundary idle-budget`(`--boundary-t 0`).
  - guest kernel이 page를 고르고, 복사는 host DSA가 한다(PVCP vsock).
  - `boundary` 기록에 guest 시간, guest CPU, 반납 page 수, balloon 시간이 있다.
- 방식 3의 부품: hand-off 경로에 있다.
  - 멈춘 VM의 node 0 DRAM page를 CXL 자리로 복사한다(daemon `copy_homes`).
  - 도착 뒤 DRAM으로 되돌린다(`--promote-after-handoff`).
  - 11-24 guest node-0 CXL 자리 실험에서 node 0 1 GiB 정지 4.7 ms, 멈춘 상태 승격 1.34초를 쟀다.

빠진 것

1. 방식 2(압축) 전체. 방법을 아직 정하지 않았다.
   - 후보 (가): host가 snapshot 메모리 파일을 lz4나 zstd로 압축해 DRAM에 둔다. snapshot 경로를 재사용하므로 쉽다.
   - 후보 (나): guest 안 zram으로 압축한다.
2. 방식 3을 한 서버의 대기 경계 동작으로 묶는 것. 대기 시작에 VM을 멈추고, node 0을 전부 CXL로 복사하고, DRAM을 반납하고, 재개한다. 다음 명령 전에는 다시 멈추고 DRAM으로 복사한다. 지금은 hand-off 안에서만 이 순서로 돈다.
3. 크기 사다리 manifest. 실제 session 5개를 골라 한 서버 manifest로 만든다(작음).
4. 대기마다 왕복 시간과 CPU를 모으는 분석(작음).

## 막는 문제

- disk 복원 뒤 guest가 serial에 답하지 않는 일이 드물게 있다(3,621번 중 1번). 방식 1에서 VM 하나를 잃을 수 있다. `--keep-going`으로 나머지는 계속한다.
- CXL DCD extent가 두 서버 모두 올라와 있어야 한다. 12-02 현재 `/dev/dax*`가 보인다. 실행 직전에 다시 확인한다. `dcdctl add/release`는 먼저 묻는다.
- 첫 hand-off 뒤 드문 guest 메모리 오류는 이 실험과 상관없다. 서버 사이 이동이 없다.
