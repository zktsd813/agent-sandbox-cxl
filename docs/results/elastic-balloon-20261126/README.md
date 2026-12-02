# guest가 옮기는 설계 + tier별 balloon(Demeter식) 실측 (2026-11-26)

**결론.** host가 실제로 잡은 메모리(DRAM + CXL, 평균)가 지금 방식(C)보다 33–75% 줄었다. 실행 시간은 0–4% 늘었다. 대가는 반납했다가 다시 잡는 비용(page를 0으로 채우기, 재fault)이다. step마다 DRAM까지 반납하는 E1에서는 한 실행에 21–64 GB를 반납하고 다시 잡았다.

## 측정 조건

- **장소**: bud05. guest node 1은 host CXL(node 2)이다. 복사는 DSA, 요청 묶음(bulk) 스위치는 켰다.
- **trace**: bat, hugo, druid. 조건마다 1회씩 돌렸다.
- **코드**: `codex42e-pressure` 6e4ebe6 (kernel 0001–0008, bzImage `12ba9df0…`). pvcopyd는 42b(`95d825cc…`)다. tier.py는 tier-ratio 원본(`dfeeed06…`)의 개인 복사본에 `tier-ratio-42.patch`를 적용했다. 실행 스크립트는 `run42e.sh`다.

**조건**

| 조건 | memfd | balloon |
|---|---|---|
| C | prealloc on | 없음 |
| E1 | prealloc off | node 1: host headroom 32 MiB(watermark 위), SYNC 100 ms. node 0: step 끝에 floor 16 MiB만 남기고 반납, 명령 직전에 되돌림 |
| E2 | prealloc off | E1과 같지만 node 0은 반납하지 않음 |
| E1s / E2s | prealloc off | E1/E2에 headroom 256 MiB, SYNC 1000 ms |

**node 크기**

| trace | node 0 (MiB) | VM (MiB) | node 1 |
|---|---|---|---|
| bat | 536 | 2048 | VM − node 0 |
| hugo | 1536 | 4608 | VM − node 0 |
| druid | 1288 | 5632 | VM − node 0 |

E 조건에서는 node 1을 VM 크기 전체(`--node1-full`)로 잡았다. 주소일 뿐이다.

## host 실제 할당 (평균 GiB, memfd `st_blocks`)

| trace | C (DRAM + CXL) | E1 | E2 | E1s | E2s |
|---|---|---|---|---|---|
| druid | 1.26 + 4.24 = **5.50** | 0.68 + 0.69 = **1.37 (−75%)** | 0.94 + 0.72 = **1.66 (−70%)** | 1.46 | 1.73 |
| hugo | 1.50 + 3.00 = **4.50** | 0.57 + 1.60 = **2.17 (−52%)** | 1.40 + 1.63 = **3.03 (−33%)** | 2.25 | 3.08 |
| bat | 0.52 + 1.48 = **2.00** | 0.16 + 0.58 = **0.74 (−63%)** | 0.42 + 0.57 = **0.99 (−50%)** | 0.76 | 1.01 |

- DRAM만 보면 E1이 C보다 46–69% 적다. 내용은 E1과 E2 모두 1회 측정이다.

  | trace | C | E1 | E2 |
  |---|---|---|---|
  | druid | 1.26 | 0.68 | 0.94 |
  | hugo | 1.50 | 0.57 | 1.40 |
  | bat | 0.52 | 0.16 | 0.42 |

- CXL 최대는 E1/E2에서 druid 1.7–1.8, hugo 2.1, bat 0.8 GiB였다. C는 node 1 전체(4.24, 3.00, 1.48)를 처음부터 잡는다.

## 시간과 비용

| trace | 조건 | replay (초) | 무거운 명령 tax (DRAM 대비) | 반납 GB | populate (초) | pvcopyd CPU (초) | guest kernel CPU (초) |
|---|---|---|---|---|---|---|---|
| druid | C | 174.6 | 10.2% | 0 | 0 | 0.28 | 15.6 |
| druid | E1 | 180.8 (+3.6%) | 16.3% | 52.4 | 0.98 | 2.99 | 21.2 |
| druid | E2 | 181.4 (+3.9%) | 17.0% | 7.8 | 1.08 | 2.11 | 17.9 |
| hugo | C | 123.3 | 13.1% | 0 | 0 | 0.10 | 25.2 |
| hugo | E1 | 125.7 (+1.9%) | 16.1% | 64.0 | 1.29 | 3.22 | 30.6 |
| hugo | E2 | 123.9 (+0.5%) | 14.0% | 4.9 | 1.26 | 1.76 | 25.5 |
| bat | C | 90.5 | 10.7% | 0 | 0 | 0.14 | 10.2 |
| bat | E1 | 91.0 (+0.6%) | 9.2% | 20.8 | 0.31 | 1.11 | 11.7 |
| bat | E2 | 90.3 (−0.2%) | 8.1% | 1.8 | 0.28 | 0.72 | 10.7 |

**E1의 반납량이 큰 이유**: step마다 node 0 DRAM(약 node 0 크기)을 반납하고, 다음 명령 직전에 되돌려 다시 잡는다. druid는 38 step × 약 1.3 GiB = 약 50 GB다.

**E1s/E2s의 효과**: headroom을 키우고 SYNC를 늦추면 E2의 반납량이 13–25% 줄었다(예: druid 7.8 → 6.6 GB, pvcopyd CPU 2.11 → 1.72초). E1에는 효과가 거의 없다. E1의 반납은 node 0 주기가 결정하기 때문이다.

**tax 차이**: 모두 1회 측정이다. bat에서는 E가 C보다 오히려 낮게 나왔으므로, 몇 %p 차이는 잡음 범위로 본다. druid에서 E가 6–7%p 높은 것은 반복해서 확인해야 한다.

## 그 전 단계에서 나온 문제와 수정

**42a–c 첫 실기 측정**
- E1이 세 trace 모두에서 guest OOM(`System is deadlocked on memory`)으로 멈췄다. balloon이 zone watermark 아래까지 page를 가져간 것이 원인이었다. 예: node 1 Normal의 min이 63.8 MB인데 headroom은 32 MiB였다.
- E2도 bat에서 명령 실패, druid에서 OOM kill이 났다.
- 42e에서 고쳤다:
  - 반납 기준을 high watermark 위로 잡는다.
  - NUMA-aware shrinker로 압박이 오면 deflate한다.
  - 1초 동안 hold한다.
  - OOM notifier를 둔다.

**TCG에서만 나던 guest segfault/panic**
- KVM에서 40회 돌려도 재현되지 않았다. host가 guest RAM에 직접 쓸 때 TCG가 번역 캐시를 무효화하지 않는 문제로 본다.

**kswapd의 workqueue 경고**
- 경고: `PF_MEMALLOC kswapd0 is flushing !WQ_MEM_RECLAIM events_unbound:pv_copy_workfn`
- 42d(patch 0007)에서 reclaim workqueue로 바꿔 고쳤다.

## 파일

| 파일 | 내용 |
|---|---|
| `analysis/` | `pvmem.py` 출력: summary, runs, boundaries, commands의 CSV와 MD |
| `run.log`, `run42e.sh` | 실행 기록과 스크립트 |

원시 결과는 bud05의 `/home/ijkim/agent-sandbox-cxl-wt/42e/.local/runs42e/`에 있다.
