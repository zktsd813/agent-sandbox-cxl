# Guest demotion + host copy: tier-ratio 인계

39a guest kernel(a9fae81)과 39b host daemon(728c49a)을 합친 인계물이다. 기준 설계는 `/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/39-PLAN.md`(11-25)다. guest가 page 선택·PTE·migration을 처리하고 host는 복사만 한다. promotion은 guest NUMA balancing이 담당한다.

## 1. 빌드와 kernel

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/39c
PV=$PWD/experiments/pv-demote
PV_KERNEL=/home/ijkim/agent-sandbox-cxl-wt/39a/.local/39a/out/bzImage
nice -n 19 taskset -c 24-31 numactl --membind=0 make -C "$PV" static check
```

`.local/{pvcopyd,trx3,guest-check,guest-copy}`를 만든다. guest 도구는 **trx3 + tier-init3.sh 한 쌍**이다. `trx2`/`tier-init2.sh`를 수정하는 39b 안과 예전 `tier-init3.patch`는 대체했다. kernel tree를 복사하거나 새로 빌드할 필요가 없다.

kernel SHA256은 `111cfad859b72beb53cfad3650e3f4624da6c9db5d2e1108448d9ed8578307a0`이다. config는 같은 `out/config`; 기존 NUMA_BALANCING/ACPI_HMAT/MIGRATION을 유지하고 VSOCKETS/VIRTIO_VSOCKETS 및 선택 의존성을 켰다. 다시 만들 때만 `kernel/0001-...patch` → `0002-...patch`를 **6.12.119 + 기존 turn patch** 위에 적용한다.

## 2. tier-ratio patch 적용

아래 변경은 **tier-ratio 소유 세션이** 수행한다. 39c는 원본을 읽기만 했다. patch는 `tier.py`만 바꾸고 `--pv-dir` 안의 canonical init와 `.local/trx3`를 job에 넣는다. 기본 경로는 sibling `pv-demote`, 또는 환경변수 `PV_DEMOTE_DIR`이다. 기존 `trx2.c`/`tier-init2.sh`는 적용 대상이 아니다.

```bash
cd /home/ijkim/agent-sandbox-cxl-latest
PV=/home/ijkim/agent-sandbox-cxl-wt/39c/experiments/pv-demote
export PV_DEMOTE_DIR="$PV"
git apply --check "$PV/tier-ratio.patch"
git apply "$PV/tier-ratio.patch"
nice -n 19 taskset -c 24-31 numactl --membind=0 python3 -m py_compile experiments/tier-ratio/tier.py
nice -n 19 taskset -c 24-31 numactl --membind=0 \
  python3 "$PV/test_handoff.py" --tier experiments/tier-ratio/tier.py -v
```

patch preimage SHA256(tier.py): `ff54a9827df4c66d7eb103bf048816cb4a4764fb5c68fbe584a0f3aa11fbeddc`. 소유 세션에서 파일을 바꿨다면 먼저 diff를 검토한다. fixture는 실제 patched 함수로 A–E job 생성, trx3 16열/header, 짧은 행 거절, stats 8열, guest IO/공정 비교 표, mincore 무접촉, smoke 실패 정리를 검사한다.

## 3. 현재 세션에서 허용되는 TCG 통합 검사

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/39c
nice -n 19 taskset -c 24-31 numactl --membind=0 \
  python3 "$PV/tcg-check.py" daemon --kernel "$PV_KERNEL" --out .local/39c/tcg-new
```

새 output 경로를 사용한다. `-accel tcg`, 두 shared memfd(384/256 MiB, **둘 다 host node 0**), HMAT 119/661 ns·116G/10G, distance 14, `vhost-vsock-pci`를 사용한다. `-S` 상태에서 `pvmap.py`로 실제 GPA/offset/share를 확인하고 `pvcopyd --engine cpu --wait sleep`가 준비되면 재개한다.

guest는 anon/shmem/ext4에 각 4 MiB 패턴을 쓰고 **trx3 demote-all**을 실행한다. 전 페이지 node 이동과 모든 byte를 검사한다. 반대 방향 `drop_clean=1`에서 clean ext4 cache eviction·재읽기를 검사하고, 기존 `turn K=1`도 실행해 offload 요청 증가와 내용 일치를 확인한다. 마지막 guest stats와 daemon total의 requests/entries/bytes/wall/CPU가 정확히 같고 fallback/오류/거절이 0이어야 PASS다. 전체 검사는 실제 `trx3 run/sample`으로 감싸 명령별 diskstats/pgpgin도 확인한다. 이것은 기능 시험이며 성능 측정값으로 쓰지 않는다.

`tcg-check.py disabled`는 동일 내용 검사에서 pv 요청 0을 확인한다. 기존 protocol 실패 모드(cpu/status2/absent/reconnect/disconnect)도 남아 있다. `tcg-test.py`는 작은 userspace wire/PCI-hole 검사다.

## 4. Claude root용 KVM·DSA smoke

**39c는 KVM/DSA를 실행하지 않았다.** 별도 root operator가 stock KVM 교체 작업을 마친 뒤 실행한다. 준비된 `/dev/kvm`, vhost-vsock와 dsa0 user WQ 지원이 필요하며, script가 module을 적재하지 않는다.

```bash
PV=/home/ijkim/agent-sandbox-cxl-wt/39c/experiments/pv-demote
bash "$PV/kvm-dsa-smoke.sh" --out "$PV/.local/kvm-dsa-NEW"
```

script는 nice 19, CPU 24–31, membind 0으로 재실행한다. 공용 `/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/{lab.lock,quiet.lock}`을 **lab → quiet** 순서로 잡고, 전체 구간에서 유지한다:

`node2/kmem·stock KVM·다른 VMM 없음 확인 → 31e configure.py setup --wqs 1 --engines 4 → DSA → CPU → off → daemon drain → reset → lock 해제`.

QEMU는 한 번에 하나만 실행한다(세 모드를 새 guest로 순차 실행). 각 guest는 2 vCPU, node 0 2 GiB→host 0, node 1 2 GiB→**host 2**, shared/preallocated memfd, HMAT, vsock를 사용한다. anon/shmem/ext4 각각 384 MiB, 합계 1.125 GiB를 검사한다. DSA daemon은 `--wait sleep`이다. 내용 검사를 결정적으로 만들기 위해 smoke guest의 자동 balancing은 0이며, 아래 실제 replay는 mode 2다. node2에 online kmem와 2304 MiB 이상 free가 없으면 실패하며, memory online/sysfs 설정을 바꾸지 않는다. 일부 hotplug block이 offline이어도 이미 online인 용량이 충분하면 허용한다.

EXIT/INT/TERM trap은 실행 중 Python의 정리(daemon 종료·DSA drain)를 기다리고, snapshot이 있으면 reset을 시도한 뒤 두 lock을 해제하고 `result.json`을 쓴다. reset 실패는 실패 exit/`reset_ok=false`와 보존된 snapshot으로 기록한다. 강제 SIGKILL·전원 손실에는 trap을 보장할 수 없다. raw `dsa/cpu/off/result.json`, serial, map, daemon JSONL, setup/reset 명령과 결과가 남는다. DSA fallback이면 smoke는 실패다.

비특권 검증은 실제 장치·공용 lock·sysfs를 사용하지 않는다:

```bash
nice -n 19 taskset -c 24-31 numactl --membind=0 \
  bash "$PV/kvm-dsa-smoke.sh" --stub --out "$PV/.local/stub-NEW"
nice -n 19 taskset -c 24-31 numactl --membind=0 bash -n "$PV/kvm-dsa-smoke.sh"
```

fixture는 setup/각 모드/reset 실패와 SIGTERM을 주입해 reset 시도, snapshot 보존, JSON과 실제 lock 재획득까지 확인한다.

## 5. A–E와 drop_clean 실측 순서

모든 조건에서 같은 39a kernel, 총 RAM, node-0 크기, trace, gap, 반복 수를 맞춘다. 기존 turnend 격자는 bat **1024/512/204 MiB**, druid **2600/1300/563 MiB**다. 기준 결과는 `docs/results/tier-ratio-20261124/turnend/` 및 `next-step-memory.md`다.

| 조건 | step 끝 정책 | pv_copy | 복사 |
|---|---|---:|---|
| A | 추가 demotion 없음 | 0 | 기존 guest tiering |
| B | 명령마다 demote_all 0 1 | 0 | guest CPU |
| C | B와 같음 | 1 | host DSA |
| D | B와 같음 | 1 | host CPU |
| E | 기존 heavy 명령 뒤 turn K=1 | 1 | host DSA |

B/C/D는 `--drop-clean 0|1`. A-drop1은 demotion 없는 no-op 대조군이다. E는 `--heavy-idx`를 반드시 주며 자동으로 기존 `turnend=h`를 선택한다. 기존 turn ABI에 drop 옵션이 없어 **E-drop1은 거절**한다. 직접 `--turnend`와 A–E를 병용하지 않는다. 기존 turn은 `MIGRATE_ASYNC, MR_DEMOTION`, reasons는 `0x100`; TCG에서 이 경로의 실제 offload도 확인했다. E에서 남은 node 0을 넘기기 직전 host 자리 경로로 처리하는 일은 기존 hand-off 세션이 이어간다.

소유 세션의 A/B/D 예시(각 변수는 기존 trace 설정 사용):

```bash
nice -n 19 taskset -c 24-31 numactl --membind=0 python3 experiments/tier-ratio/tier.py run "$NAME" \
  --vm-mib "$VM_MIB" --node0-mib "$N0_MIB" --kernel "$PV_KERNEL" \
  --vcpu-cpus 24-27 --vmm-cpus 28-29 --pv-cpus 30 --pv-dir "$PV" \
  --pv-condition D --drop-clean 1 --guest-cid 1939
```

A/B/D는 harness가 공용 lock을 잡는다. C/E는 root operator가 공용 lock 둘을 **setup부터 측정·daemon drain·reset까지 계속 소유**해야 한다. dsa0 전체를 설정하므로 다른 WQ를 골라도 Claude의 다른 DSA 실측과 겹칠 수 없다. root terminal의 별도 세션에서:

```bash
LOCKS=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
CONFIG=/home/ijkim/agent-sandbox-cxl-wt/31e/experiments/dsa-bench/configure.py
STATE="$PV/.local/tier-dsa-state.json"
exec 9>>"$LOCKS/lab.lock"; flock -x 9
exec 8>>"$LOCKS/quiet.lock"; flock -x 8
nice -n 19 taskset -c 24-31 numactl --membind=0 \
  python3 "$CONFIG" setup --wqs 1 --engines 4 --state-file "$STATE"
# 두 lock을 계속 유지한 채 사용자 세션의 C/E --no-lock 실측 종료를 기다린다.
# daemon 정상 종료/drain 및 /sys/bus/dsa/devices/wq0.0/clients=0 확인 후:
nice -n 19 taskset -c 24-31 numactl --membind=0 \
  python3 "$CONFIG" reset --state-file "$STATE"
flock -u 8; flock -u 9
```

이 setup/reset도 지정 resource prefix 안에서 실행한다. 사용자 세션은 위 replay 명령의 조건을 `C --drop-clean 0 --pv-wq /dev/dsa/wq0.0 --no-lock`으로 바꾼다. E는 `--pv-condition E --drop-clean 0 --heavy-idx "$HEAVY_IDX" --no-lock`. root가 lock을 들고 있을 때만 `--no-lock`을 쓴다. spin 비교는 `--pv-wait spin`과 별도 `--out`을 사용한다.

## 6. 결과와 공정 비교

`result.json`과 `fairness.tsv`를 함께 본다. 한 step은 기존 replay **명령 하나**이며 demotion 시간을 다음 LLM wait에서 뺀다. 마지막 명령 뒤에도 demotion·계측한다.

| 지표/열 | 위치와 의미 |
|---|---|
| 무거운 명령 tax | commands wall, 같은 trace/크기의 A 및 기존 기준과 비교 |
| demotion wall/kernel_ns/migrated/failed/dropped | demotions + out/demote-all.tsv; kernel 11열을 그대로 보존 |
| 남은 guest node 0 | out/post-demote.tsv 및 commands/demotions node0_free/used_kib; kernel 메모리 포함 |
| host 복사 CPU/wall/wait | pvcopyd total·요청 JSONL; 시작 mmap/transport/log 시간 제외 |
| 다음 명령 promotion/hint fault | commands[].vmstat.pgpromote_success / numa_hint_faults |
| guest disk read bytes·pgpgin | commands[].diskstats, guest_disk_read_bytes, vmstat.pgpgin(KiB); 전체 virtio disk만 합산, sector=512 B |
| **guest 밖으로 옮겨 간 DRAM(host page cache 증가분)** | fairness.tsv 및 outside_guest_dram_increase_kib: 명령 START→STEP_END의 host node0 FilePages 증가분(음수는 0, signed 원값 별도 보존) |
| overlay cache residency | commands[].host_cache의 START/END/STEP_END mincore pages와 overlay_cache_delta_kib; fault/read 없이 조사 |
| 시간별 host 메모리 | host.samples_1s: node2 free와 node0 FilePages; cache_at_ready/cache_at_complete는 VM 생존 중 snapshot |

host FilePages는 시스템 전체이며 QEMU memfd(shmem)도 포함한다. 명령별 delta는 preallocation 완료 후 찍어 guest backing의 고정량을 상쇄하지만, 다른 host 작업·reclaim의 영향을 받는다. mincore는 overlay 파일에 한정되지만 NUMA 위치를 구분하지 않는다. **두 열을 더하면 중복 계상**이다. overlay 삭제 뒤의 after-teardown delta는 live cache 사용량으로 쓰지 않는다. 이미 host node 0에 preread된 base image의 기존 DRAM도 별도 예산으로 센다. 증가분이 0이라고 host DRAM 사용량이 0인 것은 아니다.

`drop_clean`은 unmapped clean page cache를 버려 다음 read가 node 0에 새로 할당되도록 한다. `read()` page cache는 hint fault로 자동 promotion되지 않는다. 이득이 virtio-blk/host cache로 비용·DRAM을 옮긴 결과일 수 있으므로 tax만으로 결론내리지 않는다.

`pv_valid`는 C/D/E의 완료, 정상 daemon 종료, 작업 존재, guest/host requests·entries·bytes·wall·CPU 일치, fallback/거절/오류 0을 모두 요구한다. guest stats 8열, trx3 demote TSV는 header + **idx/from/to/drop_clean + kernel 11열 + wall = 16열**이다. `pv_copy` 통계는 global이어서 동시 MR_DEMOTION도 포함한다.

## 7. 프로토콜·운영 주의

- `pvcp.h` ABI는 LE 24/24/48 byte, CID 2 port 9407이다. guest CID는 동시에 살아 있는 VM마다 고유해야 한다. port에는 daemon 하나만 둔다.
- `pvmap.py`: QMP/PID 확인 → share=true memfd → system FlatView GPA/offset → RAMBlock HVA → /proc/PID/maps inode → fd. PCI hole을 반영하며 모르는 배치는 거절한다. QEMU 재시작/hotplug마다 다시 만든다.
- daemon은 MAP_SHARED|MAP_POPULATE, 전체 batch 범위/정렬/overflow/겹침 검사를 먼저 수행한다. CPU는 NT copy+sfence. DSA는 CC=0 batch, parent와 모든 leaf 완료 확인, 예상시간 80% sleep 후 50µs polling이다.
- DSA 실패 시 dedicated WQ close/drain 뒤 CPU로 전체 batch를 다시 복사한다. 진행 중 daemon을 SIGKILL하거나 dsa0을 reset하지 않는다. guest는 응답 불명확 시 옛 destination을 격리한다. 무응답 host는 안전한 완료/연결 종료까지 기다린다.
- 일반 사용자 39c 작업은 no_new_privs다. KVM·DAX·DSA device 접근, host sysfs 쓰기, module 적재, host NUMA 1, push를 하지 않는다. smoke script의 실제 KVM/DSA 실행은 Claude root 담당이다.

## read()로 읽는 page cache의 guest promotion (39d)

`kernel/0003-mm-promote-unmapped-pagecache.patch`를 0001·0002 뒤에 적용한다. config 변경은 없다. 이미지는 `/home/ijkim/agent-sandbox-cxl-wt/39d/.local/39d/out/bzImage`이고, 설계와 안전성 근거, TCG 결과는 `.codex-runs/39d.report.md`에 있다.

guest NUMA balancing은 hint fault로 page를 찾는데, hint fault는 PTE로 mapping된 page에만 생긴다. 그래서 `read()`로만 읽는 page cache는 node 1에 내려가면 다시 올라오지 않는다. 이 patch는 `folio_mark_accessed()`에서 이미 active이면서 referenced인 mapping 없는 file folio를 재접근하면 후보로 모은다. 그런 다음 syscall이 끝나기 전에 task_work에서 node 0으로 옮긴다(`MR_NUMA_MISPLACED`, 기존 watermark와 promotion 속도 한도 공유). 참고한 것은 Gregory Price의 RFC v4 "Promotion of Unmapped Page Cache Folios"(2025-04)다.

```sh
echo 2 > /proc/sys/kernel/numa_balancing
echo 1 > /sys/kernel/mm/numa/pagecache_promotion   # 기본 0
grep pgpromote_pagecache /proc/vmstat              # candidate, success, fail (base page)
```

- 제외: dirty, writeback, locked, mapped, shmem/anon folio. 추가 참조는 folio lock 아래에서 다시 확인한다.
- 측정 조건에서는 A–E 각각에 `pagecache_promotion=1` 변형을 둘 수 있다. 같은 0003 이미지를 off로 둔 것이 대조군이다.
- TCG 확인 script는 39d 판을 `tcg-pagecache-check.py`로 남겼다(`pagecache-on`, `pagecache-off` mode, `--local` 아래 `out/`에 39d 이미지와 `guest-pagecache-check` 필요).
