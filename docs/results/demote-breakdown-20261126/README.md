# Step-end demotion을 단계별로 나눈 측정 (2026-11-26)

이 측정은 guest `demote_all 0 1` 한 번이 어디서 시간을 쓰는지 단계별로 나눈다. kernel은 pv-demote 40b(`37d60f5c…`)다.

**결론.** 2 MiB 복사 요청 한 번은 약 1.4 ms다. 그중 DSA가 실제로 복사하는 시간은 0.8 ms이고, 나머지 약 0.6 ms는 guest와 host 사이를 오가며 기다리는 시간이다. 이 왕복 시간이 page table 작업보다 열 배 이상 크다.

## 측정 방법

**구성**
- VM: QEMU KVM, vCPU 8개. guest node 0과 node 1은 각각 2 GiB다.
- 서버:
  - bud05: node 1을 host node 2(CXL)에 둔다. CPU는 tier-ratio와 같은 자리를 쓴다(vCPU 20–27, VMM 28–29, pvcopyd 30).
  - bud04: node 1을 host DRAM에 둔다.
- 작업: page 한 종류로 512 MiB를 채운 뒤 내린다. 한 번 부팅에 두 번 반복한다.
  - 1회차는 node 1 page를 guest가 처음 쓰는 경우다.
  - 2회차는 이미 한 번 쓴 page를 다시 쓰는 경우다.
- page 종류:
  - `cache`: 파일 cache, 깨끗하고 프로세스가 매핑하지 않음
  - `dirty`: 파일 cache, 아직 디스크에 안 씀
  - `anon`: 프로세스 메모리
  - `mapped`: 파일을 공유 매핑한 page
  - `thp`: 2 MiB page
- 실제 SWE 실행에서 내릴 때 node 0에 있던 내용은 파일 cache 79%, 프로세스 메모리 21%였다(pv40 C의 `cmds.tsv`).

**계측**
- guest kprobe(TSC 시각)를 세 수준으로 걸었다.
  - `batch`: 512 page 묶음 단위
  - `folio`: page 단위. probe 비용 때문에 전체 시간이 1.5–2배로 부풀므로 비율만 본다.
  - `rtt`: 복사 요청 한 번의 왕복
- host에서는 KVM debugfs counter(EPT fault, exit), vCPU와 pvcopyd 스레드 CPU, pvcopyd 요청 로그를 모았다.

## 결과: bud05, CXL, DSA 복사, 파일 cache, 2회차

1 GiB당 0.88초가 걸린다.

| 단계 | 초/GiB |
|---|---|
| node 0 훑기 + LRU에서 빼기 | 0.021 |
| 새 page 받기 + 매핑 끊기 | 0.029 |
| TLB flush | 0.000 |
| 복사 요청 준비 | 0.006 |
| **복사 요청 대기** | **0.686** |
| ㄴ host DSA 처리(pvcopyd 기준 wall time) | 0.405 |
| ㄴ 왕복 overhead | 0.28 |
| 주소 기록 갱신 + LRU 넣기 + 옛 page 해제 | 0.053 |

**복사 요청 한 번의 왕복** (2 MiB, 중앙값, `rtt` probe)

| 구간 | 시간 |
|---|---|
| guest 일꾼 스레드에 넘기기 | 15 µs |
| 보내기 | 7 µs |
| 답 기다리기 | 1.18–1.30 ms (host pvcopyd wall 0.8 ms 포함) |
| 답을 받은 뒤 원래 스레드가 깨어나기 | 150 µs |

- 요청 한 번에 guest vCPU가 약 10번 halt한다. 2.8k halt exit / 258 요청이다.
- 왕복 시간의 대부분은 잠든 쪽이 깨어나기를 기다리는 시간이다.

**page table과 EPT**
- page table 비용(파일 cache 대비 추가분):
  - anon: +0.02초
  - mapped: +0.04초
  - TLB flush: 0. 내리는 동안 대상 프로세스가 자고 있어서 IPI가 없다.
- EPT: DSA 경로에서는 바뀌지 않는다. EPT fault는 1 GiB당 수백 번으로 잡음 수준이다.

**guest CPU로 복사할 때(B 조건)**
- 걸리는 시간: 2회차 0.73초, 1회차 0.97초.
- 1회차가 느린 이유: node 1 page를 처음 쓰면 page마다 EPT fault가 한 번 난다(1 GiB에 26만 번). 이 비용이 약 0.24초다.
- CPU 사용량: DSA 경로는 0.35 core-초/GiB(vCPU 0.23 + pvcopyd 0.12)이고, guest CPU 복사는 0.75 core-초/GiB다.

**다른 page 종류와 서버**
- THP: DSA 0.52초, guest CPU 0.47초. page 수가 512분의 1이라 정리 작업이 거의 사라진다.
- bud04(node 1이 DRAM)
  - guest CPU 복사: 0.27–0.31초로 가장 빠르다.
  - DSA 경로: 0.78–0.85초다. 왕복 시간은 서버와 상관없이 비슷하다.
- 실제 SWE 실행(pv40 C)에서는 1.16초/GiB였다. 이 측정은 한 종류만 채운 단순한 경우다.

## 최적화: 복사 요청을 크게 묶기 (같은 날, Codex 41a/41b)

**변경 내용**
- guest patch 0005(`codex41a-bulk-guest`)에 sysfs 스위치 세 개를 더했다.
  - `pv_copy/bulk_pages`: demote_all이 한 번에 내리는 page 수. 이 값은 demote_all 전용 진입점(`migrate_pages_demote`)에만 쓰인다.
  - `pv_copy/max_entries`: 요청 하나에 담는 entry 수
  - `pv_copy/inflight`: 답을 기다리지 않고 이어 보내는 요청 수
  - 기본값(0/1024/1)은 40b와 같게 동작한다.
- pvcopyd(`codex41b-bulk-pvcopyd`)
  - 요청 하나에 최대 65536 entry를 받는다.
  - DSA batch를 WQ 크기 안에서 여러 개 동시에 넣는다.
  - 겹침 검사를 O(n²)에서 O(n log n)으로 바꿨다. 옛 pvcopyd는 512 entry 요청 하나에 CPU를 약 0.2 ms 썼고, 대부분이 이 검사였다.
- 두 branch를 합친 것이 `codex41-merge` 8dd204c다.

**측정 조건**
- kernel `c7bc49bf…`(bud04 gcc 11.4), pvcopyd `22e0e2cb…`
- 크게 묶은 설정: `bulk_pages=65536 max_entries=65536 inflight=1`
- 표는 2회차 값이다.

### 결과: 1 GiB를 내리는 데 걸린 초 (bud05, CXL)

| page 종류 | 40b + 옛 pvcopyd | 새 pvcopyd, 기본 스위치 | **크게 묶음** |
|---|---|---|---|
| 파일 cache | 0.88 | 0.77 | **0.42** |
| anon | 0.89 | 0.76 | **0.44** |
| dirty 파일 cache | – | – | 0.42 |
| mapped | – | – | 0.46 |
| THP | 0.52 | – | 0.29 |
| (참고) guest CPU 복사 | 0.73 | 0.73 | – |

**크게 묶은 경우의 단계(파일 cache)**

| 단계 | 초/GiB |
|---|---|
| 훑기 | 0.02 |
| unmap | 0.026 |
| 요청 준비 | 0.012 |
| 복사 요청 대기 | 0.304 (host DSA 0.290) |
| move | 0.056 |

- 요청은 1 GiB에 6번이다. 이전에는 514번이었다.
- 왕복 overhead는 0.28초에서 0.014초로 줄었다.
- host DSA 0.29초/GiB는 device 쓰기 한계(약 0.27)에 거의 닿았다.

**CPU 사용량(1 GiB당)**

| 방식 | vCPU | pvcopyd | 합계 |
|---|---|---|---|
| 크게 묶음 | 0.14 | 0.024 | 약 0.16 core-초 |
| 40b + 옛 pvcopyd | 0.23 | 0.12 | 0.35 core-초 |
| guest CPU 복사 | 0.74 | – | 0.74 core-초 |

**bud04(node 1이 DRAM)**
- 파일 cache: 0.78초에서 0.26초로 줄었다.
- anon: 0.83초에서 0.29초로 줄었다.

**같은 조건이 아닌 시험**
- 요청을 작게 나눠 이어 보낸 경우(`max_entries=16384 inflight=4`)는 bud04에서 0.35초로, 큰 요청 하나보다 느렸다. 시험한 당시 vCPU는 4개였다.
- host는 요청을 차례대로 처리하므로, 요청이 클수록 DSA batch를 더 많이 동시에 돌린다.

**남은 시간과 아직 확인하지 않은 것**
- 남은 시간은 DSA 복사(device 한계)와 guest 정리 0.12초다.
- 정리를 복사와 겹치면 더 줄일 수 있다.
- 실제 SWE trace에서는 아직 재지 않았다. tier-ratio harness에 41 kernel과 스위치를 넣어야 한다.

## 파일

| 파일 | 내용 |
|---|---|
| `summary.txt` | 표 전체. 열 설명은 `scripts/dbsum.py`에 있다. |
| `an-bud05.txt`, `an-bud04.txt`, `an-bud04-rtt.txt` | 실행별 세부 |
| `*.json` | 분석 원자료 |

원시 trace는 아래 두 곳에 있다. git에는 넣지 않았다.
- bud05 scratchpad의 `dbd/runs5`
- bud04 `~/dbd/runs`

`scripts/`

| 파일 | 하는 일 |
|---|---|
| `dbd.py` | 실행 1회 |
| `dban.py` | 분석 |
| `matrix1.sh` | bud04 측정 묶음 |
| `matrix5.sh` | bud05 측정 묶음 |
| `fill.c` | guest 안에서 메모리를 채우는 프로그램 |
