# Guest demotion / explicit promote-back (40)

40은 39a–39d 위에 `promote_back`, P-sync/P-bg, 계측 및 독립 분석기를 추가한다. guest가 대상 선택·PTE·migration을 처리하고 host `pvcopyd`는 복사만 한다. **측정은 tier-ratio 소유 세션이 한다.** 40은 tier-ratio, 39c 및 39d 원본에 쓰지 않는다. 기존 설계/실측은 `/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/39-PLAN.md`, 39a/39c/39d report를 참고한다.

## 빌드와 인계

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/40
PV=$PWD/experiments/pv-demote
PV_KERNEL=$PWD/.local/40/out/bzImage
nice -n 19 taskset -c 24-31 numactl --membind=0 make -C "$PV" static check
```

40의 `trx3.c` / `tier-init3.sh`와 `.local/{trx3,pvcopyd}`를 한 쌍으로 쓴다. 39c 원본 및 실행 중인 39c binary를 교체하지 않는다. `trx2`/`tier-init2.sh`도 적용 대상이 아니다. 이미지와 동일 config는 `.local/40/out/{bzImage,config}`, SHA256과 시험 결과는 `.codex-runs/40.report.md` 및 `out/manifest.json`에 있다.

kernel 적용 순서는 Linux 6.12.119 + 기존 turn patch → `kernel/0001-mm-pv-copy-batched-vsock.patch` → `0002-mm-page-idle-demote-all.patch` → `0003-mm-promote-unmapped-pagecache.patch` → `0004-mm-page-idle-promote-back.patch`다. 39d source와 O=를 **cp -a로 40에 복사**, `source` symlink/Makefile만 40 경로로 바꿔 `nice -n 19 taskset -c 24-31 numactl --membind=0 make ... -j4 bzImage`로 incremental build했다. config 변경은 없다. 모든 비교 조건에 같은 40 kernel을 사용한다.

## Kernel ABI와 정확성

`demote_all` 쓰기 `<from> <to> [drop_clean]`, 읽기 11열은 그대로다:

```
scanned isolated migrated failed dropped kernel_ns pv_requests pv_bytes pv_host_wall_ns pv_host_cpu_ns fallback_pages
```

**새 demote_all마다 이전 반환 집합 전체를 지운다.** migration 성공 지점에서 실제 destination folio의 head PFN과 base-page 크기를 목적지 node별 목록에 넣는다. demote_all 호출 task가 성공시킨 folio만 들어가므로 동시 kswapd/turn의 MR_DEMOTION은 집합에 섞이지 않는다. 기록은 folio 참조를 보유하지 않아 LLM 대기 동안 해제/재사용을 막지 않는다.

`/sys/kernel/mm/page_idle/promote_back`:

- 쓰기 `<from_node> <to_node> [max_pages]`; 생략/0은 무제한, 단위는 base page다. 기록 순서로 후보를 선택하며 cap을 넘는 large folio 앞에서 중단한다. cap을 맞추려고 folio를 나누지 않는다.
- 읽기는 다음 **13열**이다.

```
scanned eligible migrated skipped_gone skipped_moved failed nospace kernel_ns pv_requests pv_bytes pv_host_wall_ns pv_host_cpu_ns fallback_pages
```

`scanned`, `eligible`, `migrated`, skip/failed는 base page 단위다. eligible은 LRU에서 실제 격리에 성공한 수, migrated는 성공 callback의 **실제 destination** 수다(표준 migration이 해제된 source를 성공으로 계산하는 경우를 제외). `failed = eligible - migrated`. LRU 밖/잠금 경합 후보는 eligible이 아니며, 이 ABI의 합들이 scanned와 항상 같지는 않다. `nospace`는 이번 호출이 목적지 high watermark/할당 실패 때문에 중단됐으면 1이다. 그때 이미 성공한 batch는 유지하고, 남은 격리는 반환한다. 재호출로 아직 살아 있는 집합의 나머지를 시도할 수 있다.

`/sys/kernel/mm/page_idle/promote_back_records`는 다음 6열을 보여 준다:

```
records recorded_pages overflow_records overflow_pages slab_bytes cap_bytes
```

slab object bytes의 상한은 **64 MiB**, hash head는 별도 128 KiB, node head는 `MAX_NUMNODES × sizeof(list_head)`다. 64-byte slab object이면 1,048,576 folio(모두 4 KiB이면 4 GiB)를 기록한다. 상한 또는 메타데이터 할당 실패에 도달하면 그 demote_all의 이후 기록을 멈추고, 누락된 folio/page를 overflow로 센다. metadata는 새 demote_all 때 반환하며 실제 node used에 포함된다. 따라서 `migrated`와 `recorded_pages` 및 overflow를 함께 확인한다.

안전성은 세 지점에 근거한다.

1. `free_pages_prepare()`가 allocator 재사용 **전에** live record를 GONE으로 바꾼다. migration 성공 hook은 옛 PFN을 먼저 MOVED로 무효화하므로 이후 free가 이동 사실을 지우지 않는다. 기록용 PFN만 다시 읽어 같은 크기인지 추측하지 않는다.
2. promote는 일시적 folio ref를 얻은 **뒤**, free hook과 같은 spinlock 아래 identity를 재검사한다. 이미 재사용됐다면 GONE으로 건너뛴다. ref와 LRU isolation이 동시 free를 막고, 실제 page table/address_space/refcount 처리는 기존 동기 migration에 맡긴다. 동시 unmap으로 참조가 사라지면 실제 destination hook이 없으므로 migrated로 세지 않는다.
3. folio lock 아래 head PFN/크기/node를 검증한다. 다른 경로가 기록 뒤 split한 folio는 보수적으로 skip한다. MR_PROMOTE_BACK은 ENOMEM·deferred/unsupported THP 경로에서 자체 split 재시도를 하지 않아, 공간 부족 뒤 재호출할 때 원래 identity를 유지한다. 유지된 large folio는 전체 크기로 옮긴다. 목적지는 reclaim 없는 `__folio_alloc_node()`로 할당한다. 일반 `alloc_migration_target()`는 large folio에서 GFP_TRANSHUGE로 reclaim을 다시 켜므로 promote에는 사용하지 않는다. watermark/할당 실패 후 재시도·fallback node allocation을 하지 않는다.

migration reason은 끝에 추가한 **MR_PROMOTE_BACK=10**이다. `MR_DEMOTION=8`, `MR_NUMA_MISPLACED=5` 번호는 유지한다. tracepoint/page-owner 이름은 `promote_back`이다. NUMA balancing의 `pgpromote_success` accounting은 `migrate_misplaced_folio()` 경로에 있고 이 경로는 호출하지 않으므로 수동 promotion과 섞이지 않는다. `pgmigrate_success`는 원래처럼 모든 migration을 포함한다. pv reasons의 bit 10을 켜면 기존 batch offload가 수동 promotion에도 적용된다. `0x500 = BIT(8)|BIT(10)`이며 자동 NUMA promotion(bit 5)은 guest CPU 복사로 남는다. CXL→DRAM은 host DSA read/write 경로를 그대로 사용한다. 이 방향의 실제 성능은 소유 세션에서 측정한다.

## 조건과 대기/동시성

모든 조건은 `numa_balancing=2`, **`pagecache_promotion=0`**이다. A–E도 같은 40 도구/kernel을 사용한다.

| --pv-condition | step 끝 | 다음 명령 시작 | pv enabled / reasons | 복사 |
|---|---|---|---|---|
| A | 추가 demotion 없음 | 자동 guest tiering | 0 / 0x100 | guest CPU |
| B | demote_all 0 1 | 자동 guest tiering | 0 / 0x100 | guest CPU |
| C | demote_all 0 1 | 자동 guest tiering | 1 / 0x100 | host DSA |
| D | demote_all 0 1 | 자동 guest tiering | 1 / 0x100 | host CPU |
| E | heavy 뒤 기존 turn K=1 | 자동 guest tiering | 1 / 0x100 | host DSA |
| **P-sync** | demote_all → promote_back 1 0 | 위 작업 뒤 남은 LLM 대기 | **1 / 0x500** | **둘 다 host DSA** |
| **P-sync-cpu** | P-sync와 같음 | 같음 | **0 / 0x500** | **둘 다 guest CPU** |
| **P-bg** | demote_all 0 1 | **별도 guest process가 promote_back 1 0** | **1 / 0x500** | **둘 다 host DSA** |
| **P-bg-cpu** | P-bg와 같음 | 같음 | **0 / 0x500** | **둘 다 guest CPU** |

`/job/promote-back`은 `sync|bg 1 0 MAX`, `--promote-max-pages` 기본 0이다. `trx3 promote-back IDX FROM TO MAX OUT`은 **idx/from/to/max + kernel 13열 + guest_wall_ns = 18열**을 append한다. demote-all은 기존 16열이다. 둘의 정확한 시작/끝과 wrapper의 `RUSAGE_SELF.ru_stime` 차분은 `operations.tsv`에 함께 기록한다. `kernel_ns`는 CPU가 아닌 경과 시간이다.

P-sync는 demote 직후 post-demote boundary를 찍고 같은 LLM 대기 안에서 동기 promotion한다. `trx wait`는 이전 명령의 실제 종료시각 + trace의 cap 적용 gap까지 absolute CLOCK_MONOTONIC으로 기다린다. 복사·계측이 gap보다 길면 sleep하지 않고 다음 명령이 늦어지며 `schedule.tsv`에 계획/실제 시작과 lateness가 남는다. 단순히 복사 시간만 gap에서 빼지 않으므로 계측·background tail도 정확히 대기 예산을 쓴다.

P-bg는 `trx3 run`이 command boundary에서 promotion child와 workload child를 생성한다. 첫 명령에는 이전 demotion이 없어 promotion하지 않는다. command 종료는 workload 종료시각이고, promotion이 남았으면 **다음 demote_all 전에 fence**한다(이전 반환 집합을 실행 중에 reset하지 않는다). `bg-overlap.tsv`는 command/promote 시작·끝, 교집합 ns, command 이후 tail ns를 남긴다. promotion은 workload process group 밖이라 workload timeout이 복사 중 process를 죽이지 않는다. 마지막 명령 뒤에도 demotion을 수행하며, P-bg에는 다음 명령이 없어 마지막 반환은 하지 않는다. P-sync는 마지막 promotion까지 한다. 최종 maintenance는 replay 시간에 포함된다.

## tier.py 제안 patch (소유 세션만 적용)

`tier-ratio-40.patch`는 **39c `tier-ratio.patch`가 이미 적용된 tier.py + 소유 세션의 queue no-lock 수정** 위의 incremental patch다. 2026-11-25 08:03 preimage SHA256:

```
33867af30696600026e2bac4adb4298df34d4ffee25548d80b9e7c321db8db18
```

현재 측정 파일에는 적용하지 않는다. 소유 세션은 별도 측정 작업을 준비할 때 다음을 검토한다. preimage가 달라졌다면 먼저 diff를 확인한다. 39c patch 자체는 역사적 인계용으로 그대로 보존한다.

```bash
# 소유 세션의 별도 checkout에서, 기존 39c patch가 적용된 상태
PV=/home/ijkim/agent-sandbox-cxl-wt/40/experiments/pv-demote
git apply --check "$PV/tier-ratio-40.patch"
git apply "$PV/tier-ratio-40.patch"
nice -n 19 taskset -c 24-31 numactl --membind=0 python3 "$PV/test_40.py" --tier experiments/tier-ratio/tier.py -v
```

`--pv-dir "$PV" --kernel /home/ijkim/agent-sandbox-cxl-wt/40/.local/40/out/bzImage --pv-condition P-bg`를 쓴다. guest/vCPU affinity 24–27, VMM 28–29, daemon 30이 기본이다. P-sync/P-bg/C/E는 DSA engine, D는 host CPU, 나머지는 daemon을 띄우지 않는다. DSA 측정은 기존 소유 세션의 root setup/lock/drain/reset 절차를 그대로 쓴다. QEMU는 -S에서 memfd share/GPA mapping 및 listener 준비 뒤 재개한다. 모든 DSA 조건의 pv_valid는 guest/host 요청·바이트·시간 일치와 fallback/오류/거절 0을 요구한다.

## 많은 trace를 위한 queue

기존 `runs` 배열도 받으며 새 `grid`는 trace × node-0 비율 × 조건을 펼친 뒤, 기존 queue가 반복 round마다 조건 순서를 shuffle한다. DRAM reference는 trace당 한 번씩 각 round에 넣는다. 동일 총 RAM·image·trace hash·gap cap·kernel을 유지한다.

```json
{
  "out": "/ABS/OWNED/NEW-RUNS",
  "reps": 3,
  "defaults": {
    "mode": 2, "vcpu_cpus": "24-27", "vmm_cpus": "28-29", "pv_cpus": "30",
    "gap_cap": 2, "timeout": 900, "drop_clean": 0,
    "kernel": "/home/ijkim/agent-sandbox-cxl-wt/40/.local/40/out/bzImage",
    "pv_dir": "/home/ijkim/agent-sandbox-cxl-wt/40/experiments/pv-demote"
  },
  "grid": {
    "dram_reference": true, "granularity_mib": 8,
    "node0_ratios": [0.5, 1.0],
    "conditions": ["A", "B", "C", "P-sync", "P-sync-cpu", "P-bg", "P-bg-cpu"],
    "traces": [{"name": "TRACE_FROM_EXISTING_CANDIDATES", "vm_mib": 4096,
                "heavy_peak_mib": 1000, "heavy_idx": "3,8"}]
  }
}
```

1000은 **형식 예시**다. 실제 node0는 `max(128, ceil(heavy_peak_mib × ratio / 8) × 8)` MiB다. 총 RAM 이상이 되면 CXL node가 없어지므로 거절한다. 중복 반올림 크기는 한 번만 실행한다. E를 넣으면 heavy_idx도 준다. ratio는 MemTotal−MemFree나 명령의 증가분이 아닌, **DRAM reference의 heavy 명령 중 동시 anon + file의 절대 peak**에 대한 비율이다. kernel/metadata 예산은 별도이며 ratio=1도 모든 promotion 성공을 보장하지 않는다.

기존 footprint를 사용하는 방법:

- `docs/results/tier-ratio-20261124/commands.csv`에서 `condition=dram`, `class=heavy`, `compared=True`를 고른다. 이 **기존 report.py의 n0_used_peak_mib는 anon+file**이다. 그 열의 trace별 최대를 heavy_peak_mib로 사용한다(전부 DRAM이므로 node1=0). `runs.csv`의 file 최대 + anon 최대를 더하면 서로 다른 시점의 최대가 섞이므로 쓰지 않는다. 기존 bat 1024/512/204, druid 2600/1300/563은 종전 격자 참고값이다.
- 원시 reference result 폴더가 있으면 아래 pvreport 실행에서 나오는 `footprints.csv`를 사용한다. reference CPU ≥1 s heavy 구간의 **동시** node0+node1 anon+file 최대와 heavy_idx를 낸다. 0.5초 사이 peak는 놓칠 수 있으므로 sampled peak로 기록한다.
- `experiments/footprint/.local/queue/20261118T2014`의 CI/RL 자료는 2초 간격이다. trace/image 일치와 heavy 구간을 먼저 확인하고 anon+cache의 절대 peak로 환산한다. `nextstep/footprint_rows.py`의 grow는 시작 대비 증가분이라 그대로 ratio 분모로 쓰지 않는다. 후보/image가 없는 trace는 기존 tier.py 후보 등록·image 준비 절차가 먼저다.
- DSA queue에서 root가 setup부터 drain/reset까지 lab→quiet lock을 소유한다면 defaults에 `no_lock: true`를 사용한다. CPU/off 조건도 같은 round에 넣어 한 VM씩 순차 실행한다. 40은 이 queue를 실행하거나 장치를 설정하지 않았다.

## 수집 및 pvreport

| 위치 | 값과 의미 |
|---|---|
| out/samples.tsv (500 ms) | node별 MemTotal, MemFree, **Used=Total−Free**, FilePages, AnonPages 및 vmstat/CPU 누적 tick |
| out/cmds.tsv (header 포함) | monotonic 시작·끝, wall, child CPU, guest 전체 user(+nice)/sys/softirq/iowait/irq/steal 차분, 양 node used 시작·끝 |
| out/boundaries.tsv | ready/complete, 명령 start/end, **post-demote(즉시)**, sync post-promote의 양 node used/file/anon와 CPU 누적 tick |
| out/records.tsv | step별 recorded pages, overflow folio/pages, slab bytes와 cap |
| out/operations.tsv | demote/promote t0/t1, 동기 sysfs 호출을 감싼 process의 system CPU ns(µs 해상도) |
| out/{demote-all,promote-back}.tsv | 이동량, 실패/skip/공간 부족, kernel wall, host copy 통계 |
| out/{schedule,bg-overlap}.tsv | 실제 command lateness, background 겹침과 종료·tail |
| result.commands[].host_vcpu | START/END `/proc/QEMU/task/*/stat` utime/stime 차분. TID의 starttime도 맞아야 유효 |
| result.commands[].host_pvcopyd | host monotonic 요청 t0/t1와 명령 marker 구간의 교집합 wall/CPU. 경계 요청 CPU는 wall 비례 추정, crossing 수 표시 |
| result.host | ready/complete QEMU vCPU 누적 CPU; 1초 host node0 FilePages, node2 **used**, live cache snapshots |

`pvcopyd` 40 복사본은 wire 응답은 그대로 두고 요청 JSONL에 host CLOCK_MONOTONIC `t0_ns,t1_ns`를 더한다. CPU는 CLOCK_THREAD_CPUTIME_ID다. 시작 mmap/transport/log CPU는 request 합계 밖이다. guest와 host 시계는 직접 빼거나 섞지 않는다. 명령별 QEMU CPU는 serial marker 수신 지연과 USER_HZ 해상도를 가진다. CPU/FilePages는 marker 수신 직후 먼저 읽으며, overlay mincore는 별도 worker에서 수행하고 overlay_t0_ns/overlay_t1_ns를 남긴다. 따라서 overlay delta는 비동기 관측이며 exact boundary 값으로 간주하지 않는다.

```bash
nice -n 19 taskset -c 24-31 numactl --membind=0   python3 "$PV/pvreport.py" /ABS/RUNS1 /ABS/RUNS2 --out /ABS/OWNED/REPORT40
```

`runs.csv`, trace×condition 반복 중앙값 `summary.csv`/`summary.md`, `commands.csv`, 모든 개별 step 값 `boundaries.csv`/`boundaries.md`, `footprints.csv`를 쓴다. summary의 step 값은 phase별 평균이며 개별 값은 boundaries에 보존한다. 동일 trace hash/image/총 RAM/gap cap/kernel SHA256(옛 결과는 kernel path)끼리만 reference와 반복을 묶는다.

- heavy tax는 DRAM reference의 command별 CPU 중앙값 ≥1 core-s를 heavy로 정하고, CPU 가중 wall slowdown을 계산한다. RC/명령/개수 불일치, timeout, 미완료 또는 pv_valid=false(오류/fallback/카운터 불일치)는 NA로 보존한다. `heavy_tax_pct`는 percent다.
- DRAM/CXL 사용량은 **실제 node MemTotal−MemFree**의 GiB·s 시간 적분, 명령 중/명령 종료→다음 시작(LLM 대기, migration과 overrun 포함) 평균, phase별 boundary 평균, sampled max다. ready→complete replay 적분은 마지막 maintenance도 포함한다. 보간은 piecewise linear이며 없는 구간을 extrapolate하지 않는다.
- 옛 결과에 실제 MemTotal이 없으면 `nodes-end.txt`/layout에서 찾고, 그것도 없으면 NA다. nominal node 크기나 anon+file로 사용량을 대체하지 않는다. 옛 USER_HZ 파일이 없을 때만 x86 guest 관례 100을 사용하고 guest_hz_assumed를 표시한다.
- manual demote/promote의 양·kernel wall·guest wall·wrapper system CPU와 pgpromote_success/hint fault 전체 replay 차분을 따로 낸다. 자동 promotion/hint fault의 개별 latency는 vmstat가 제공하지 않는다. pgmigrate_success를 자동 promotion 양으로 쓰지 않는다.
- guest 전체 core-s는 user+nice+sys+irq+softirq이며 iowait/steal은 별도 열이다. kernel wall을 core-s로 더하지 않는다. host pvcopyd request CPU와 QEMU vCPU CPU도 각각 낸다. 둘과 guest CPU는 실행 주체가 겹칠 수 있어 더하지 않는다.
- host page cache 증가는 **VM 생존 중** ready→complete node0 FilePages의 signed delta와 양수 증가분·sampled 최대다. FilePages에는 memfd와 다른 host 작업도 포함된다. overlay mincore와 더하면 중복 계상이며, teardown 이후 delta를 live DRAM 사용량으로 쓰지 않는다. preread된 base image의 기존 DRAM도 별도 예산이다.
- missing metric은 NA다. `runs.csv` warnings, incomplete reps/tax_reps, fallback/overflow/nospace를 함께 확인한다. 많은 trace의 실패를 0 tax나 0 CPU로 만들지 않는다.

## 기능 시험 (TCG만)

```bash
nice -n 19 taskset -c 24-31 numactl --membind=0   python3 "$PV/tcg-check.py" daemon --promote --kernel "$PV_KERNEL" --cid 4940 --out .local/40/NEW-CHECK
nice -n 19 taskset -c 24-31 numactl --membind=0   python3 "$PV/tcg-check.py" daemon --replay-policy bg --kernel "$PV_KERNEL" --cid 4940 --out .local/40/NEW-BG
nice -n 19 taskset -c 24-31 numactl --membind=0   python3 "$PV/test_40.py" --tier .local/40/tier40.py -v
```

`disabled --promote`는 guest CPU, `daemon --promote --huge`는 large folio, 옵션 없는 daemon은 기존 anon/shmem/ext4/drop_clean/turn 회귀다. `--replay-policy sync|bg`는 실제 40 init/trx 쌍을 부팅하며 daemon/disabled 각각 실행한다. `test_40.py --tier PRIVATE_TIER --tcg-out NEW_DIR --kernel BZIMAGE -v`는 patched tier.replay의 host 계측까지 TCG로 통합 검사한다. TCG offload 시험은 **host CPU engine**으로 reason/wire/내용을 검증한다. DSA 성능을 주장하지 않는다.

TCG VM은 384/256 MiB, 2 vCPU, HMAT 119/661 ns·116G/10G, distance 14, shared memfd 두 개 모두 **host node0**, -accel tcg다. anon/shmem/ext4 각 4 MiB의 매 byte와 placement, 실제 PFN 재사용 1,024 page, untracked node1 불변, moved/gone skip, cap, 공간 부족 후 재시도, 집합 reset, P-bg overlap을 확인한다. 최종 raw evidence는 `.local/40/check40-*`, 분석 fixture는 `.local/40/fixtures*`에 있다. 실제 patched tier.replay도 개인 snapshot에서 TCG로 실행했다(`check40-tier/`). 이 기능 fixture는 QEMU 생성과 image/trace 입력만 작은 로컬 자료로 대체하고, production replay/CPU·mincore worker/daemon 수명/추출/parser/report를 그대로 실행한다. network는 쓰지 않고 offload engine만 host CPU로 강제해 DSA device를 열지 않는다.

기존 wire LE 24/24/48 byte, CID 2/port 9407, share/GPA 검증, DSA close/drain 후 CPU fallback 및 불명확한 응답의 guest destination quarantine은 유지한다. daemon은 진행 중 강제 종료/reset하지 않는다. 기존 `kvm-dsa-smoke.sh`는 39 계열 root operator용이며 40 세션에서는 실행하지 않는다. 40에서 sudo/module/KVM/DAX/DSA device/host sysfs 쓰기/host NUMA1/push는 수행하지 않는다.
