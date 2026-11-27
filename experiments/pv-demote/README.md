# Guest demotion, explicit promote-back, bulk copy와 node balloon

47m의 여러 VM 실험은 `fleetvm.py --condition`으로 선택한다. 기본값은 E2다. 실행기는 전용 tier.py에 42·44·47 통합 patch를 순서대로 적용한다. [8개 조건, 검증 결과와 bud05 실행 명령](../../.codex-runs/47m.report.md)

## 42a–42e. 4 KiB node balloon

0001–0005 다음에 `0006-mm-pv-balloon.patch`, `0007-mm-pv-reclaim-workqueues.patch`, `0008-mm-pv-balloon-pressure.patch`를 순서대로 적용한다. 단위는 4 KiB page다.

| `/sys/kernel/mm/pv_balloon/` | 기본값 | 동작 |
|---|---|---|
| `enabled` | 0 | 1이면 policy worker를 시작한다. 0으로 되돌리면 새 inflate와 SYNC를 멈추고, returned를 해제하며 pending은 ACK까지 재시도한다. |
| `mode_node<N>` | guest | `guest`는 로컬 target을 사용한다. `host`는 SYNC 응답의 flags bit 0이 설정된 경우에만 target을 갱신한다. |
| `target_node<N>` | 0 | guest mode에서 쓸 수 있는 비동기 목표 크기. host mode에서도 현재 목표를 읽을 수 있다. |
| `sync_ms` | 100 | host mode 주기 및 실패 후 재시도 간격(ms). 양의 정수. |
| `node0_after_demote_floor` | -1 | node 0의 zone high watermark 합 위에 추가로 남길 page 수. 0 이상이면 0→1 demote_all 직후 이 한도까지 inflate한다. −1이면 추가 floor와 경계 inflate를 끈다. |
| `pressure_hold_ms` | 1000 | shrinker 또는 OOM notifier가 page를 해제한 node의 inflate 정지 시간(ms). 0이면 바로 재개할 수 있다. |
| `stats` | 0 | 아래의 공백 구분 숫자 한 줄. 누적 카운터와 node별 현재 상태. |

| E 조건 환경 스위치 (tier-init3 정책은 42c) | 값 | sysfs |
|---|---|---|
| `PV_BALLOON` | 0 / 1 | `enabled` |
| `PV_BALLOON_NODE0_FLOOR` | -1 또는 page 수 | `node0_after_demote_floor` |
| `PV_BALLOON_MODE0` | guest / host | `mode_node0` |
| `PV_BALLOON_MODE1` | guest / host | `mode_node1` |

`stats`의 전역 카운터는 42e에서 21열이다. 42a–42d는 처음 18열을 제공한다.

```text
inflate_calls inflate_pages inflate_ns inflate_failures deflate_calls deflate_pages deflate_ns discard_requests discard_bytes discard_status1 discard_status2 discard_transport_errors discard_host_ns sync_requests sync_errors demote_pre_deflate_pages demote_post_inflate_pages promotion_nospace_pages shrinker_deflate_pages oom_deflate_pages watermark_stops
```

이후에는 nid 0부터 `nr_node_ids - 1`까지 **held, returned, pending, target, last_sync_target** 5열씩 이어진다. held = returned + pending이다. 마지막 값은 이 node에 실제 적용한 최근 host target이다. flags가 꺼진 응답은 기존 값을 유지한다. inflate/deflate 횟수는 최대 1024 page씩 처리한 batch 단위이고 inflate_ns는 할당과 DISCARD 응답·재시도에 worker가 쓴 경과 ns를, deflate_ns는 해제 경과 ns를 센다. 할당이 막히면 그 pass에서 멈추고 부분 할당분만 보고한다. DISCARD 요청·bytes에는 재시도가 포함된다. discard_host_ns는 유효한 응답에 실린 host wall ns 합이다. pre/post는 0→1 demote_all 경계에서 실제 해제/할당한 누적 page 수다. promotion_nospace_pages는 node 0이 balloon을 보유할 때 다른 node에서 0으로 NUMA migration을 시도하다 watermark 또는 목적 folio 할당에서 실패한 page 수다.

`shrinker_deflate_pages`와 `oom_deflate_pages`는 각각 NUMA shrinker와 전역 OOM notifier가 실제로 해제한 누적 page 수다. 두 값은 `deflate_pages`에 포함된다. `watermark_stops`는 zone high 합과 floor 때문에 inflate batch가 짧아지거나 demote 직후 inflate가 한도에 도달해 멈춘 횟수다.

42e bzImage로 replay할 때는 이 버전의 `tier-init3.sh`와 `trx3`를 함께 사용한다. 두 도구는 `pressure_hold_ms` 유무로 18열과 21열을 구분한다.

`trx3 balloon-stat OUT`은 monotonic t_ns, stats 전체, guest_wall_ns를 탭으로 구분해 한 줄 append한다. `trx3 balloon-set NODE PAGES OUT`은 같은 행 앞에 요청한 node와 pages를 붙인다. 목표를 줄일 때에는 이미 ACK된 초과분이 풀릴 때까지 기다리며, 미응답 page가 남아 있으면 행의 pending에 표시한다. 목표를 키울 때의 행은 요청 직후 snapshot이다.

**순서와 소유권.** ordered workqueue가 pending 목록을 소유하고, ACK를 마친 page를 잠금 아래 returned 목록에 추가한다. 목록 링크는 별도 `struct page`에 있다. DISCARD는 한 node의 오름차순 GPA를 최대 2 MiB씩 합친다. PVCP COPY worker와 socket mutex가 한 스트림의 sequence, 헤더, 응답 및 SYNC 꼬리 전체를 보호한다. 완전한 status 0과 n_done·bytes가 맞을 때만 요청 전체를 returned로 옮긴다. status 1·2, EOF, 잘못된 응답에서는 같은 page 집합을 고정해 두고 다시 보낸다. 호스트가 같은 CID의 이전 처리를 마친 뒤 새 연결의 성공을 응답하므로 재시도한 hole도 안전하게 해제할 수 있다.

각 page는 order-0 allocator reference를 보유한다. `__GFP_MOVABLE`는 할당 위치의 migratetype을 정한다. balloon은 LRU나 movable_operations에 page를 등록하지 않으므로 compaction·kswapd·demote_all이 GPA를 바꿀 수 없다. memory hot-remove에서는 해당 block을 offline하기 전에 held page를 ACK와 deflate로 비워야 할 수 있다.

**Watermark와 reclaim.** 42e의 SYNC `free`는 `max(0, node free − node의 zone high watermark 합)`이다. host headroom은 이 값에서 차감한다. guest는 host와 guest target 양쪽에서 매 inflate batch를 이 여유량으로 제한하며, node 0에는 설정한 floor를 추가로 남긴다. shrinker는 요청받은 node에서 최대 `nr_to_scan`개의 returned page를 해제한다. OOM notifier는 모든 node의 returned page를 해제한다. 두 경로 모두 pending은 ACK까지 유지하고, 해제한 node의 새 할당은 마지막 해제 시점의 `pressure_hold_ms`가 지나야 재개한다.

**demote_all.** 0→1 스캔 전 node 0의 LRU page 수와 node 1에서 high 위로 쓸 수 있는 page 수의 차이만큼 node 1 returned를 해제한다. 스캔 중에는 일반 target 조정을 멈춘다. 스캔 뒤 node 0의 여유량을 batch마다 다시 읽어 high 합 위에 floor를 남긴다. allocator의 per-CPU free 목록을 buddy에 반영한 뒤 경계를 측정한다. host mode에서는 마지막 SYNC를 마치고 sysfs write가 반환한다. 11열의 kernel_ns 및 COPY 차분은 migration 구간이고 trx3의 guest_wall_ns에는 두 balloon 경계가 포함된다. 새 op는 pv_balloon/stats에 계측하며 기존 8열 pv_copy/stats와 14열 bulk_stats의 COPY·migration 계측을 유지한다.

**TCG 재현.** bud04의 42a worktree에서 아래 명령은 sparse memfd 두 개와 최종 static 도구를 사용한다. guest에서 compaction을 요청한 뒤 host가 두 node의 32,768개 held page에 대해 실제 memfd hole과 중복 여부를 확인한다. `checkpoints.json`은 guest가 응답을 기다리는 시점의 `st_blocks`이고, `server.jsonl`에는 이전 연결이 끊긴 뒤의 늦은 punch와 재시도의 PFN 집합 digest가 남는다. 마지막에는 node 0을 실제 할당 실패까지 채우고 lower-tier ext4의 buffered read로 NUMA promotion 공간 부족 카운터도 확인한다.

```sh
OUT="$PWD/.local/42a/out"
nice -n 19 taskset -c 24-27 numactl --membind=0 \
  python3 experiments/pv-demote/tcg-check.py balloon --cid 6113 --port 9613 \
    --kernel "$OUT/bzImage" --binaries "$OUT" --bulk-pages 8192 \
    --max-entries 8192 --inflight 4 --out .local/42a/new-balloon-check
```

42e fixture는 guest의 `/proc/zoneinfo`에서 zone high 합을 읽어 floor와 SYNC headroom을 확인한다. guest에서 slab reclaim을 호출해 미응답 DISCARD의 pending 유지, 고정 host target 아래의 shrinker 해제와 재할당 간격도 확인한다. bud04에서 42e fixture의 TCG CPU는 24–31, CID는 6400–6499, host port는 9900–9999다.

## 41a: step 끝 bulk demotion (기본 OFF)

`0005-mm-pv-copy-bulk.patch`를 0001–0004 위에 적용한다. 기본값
`bulk_pages=0`, `max_entries=1024`, `inflight=1`은 기존 512-page 절단,
entry 순서·인접 범위 합치기, 요청별 worker/응답 대기 경로를 유지한다.
`pv_copy/stats`의 8열과 `page_idle/demote_all`의 11열은 바뀌지 않는다.

| `/sys/kernel/mm/pv_copy/` 파일 | 기본 | 허용 값 / 적용 시점 |
|---|---:|---|
| `bulk_pages` | 0 | 0 또는 512..262144 base pages. 0은 512. demote_all 시작 때 snapshot |
| `max_entries` | 1024 | 1..65536. 각 pv_copy_batch 시작 때 snapshot |
| `inflight` | 1 | 1..64. 각 pv_copy_batch 시작 때 snapshot |
| `bulk_stats` | 모두 0 | 아래 14열, read-only. 누적값/최댓값이며 reset은 VM 재부팅 |

`bulk_pages`는 demote_all의 isolation과 migration list 절단 양쪽에 적용된다.
`migrate_pages_demote()`가 공통 구현에 호출별 한도를 명시적으로 넘긴다.
다른 호출자의 `migrate_pages()`는 항상 `NR_MAX_BATCHED_MIGRATION=512`를
넘기므로 kswapd, 기존 turn, NUMA balancing, compaction과 중첩 reclaim은
bulk 값을 상속하지 않는다. reason은 **MR_DEMOTION=8** 그대로이며 vmstat
집계 경로도 그대로다. 기존처럼 마지막 folio를 쪼개서 한도를 맞추지 않아
THP 하나의 크기만큼 batch가 초과할 수 있다.

bulk는 **더 많은 source folio를 복사 완료까지 lock·unmap 상태로 유지**한다.
해당 folio를 읽거나 쓰는 다른 task는 기다릴 수 있다. workload가 LLM 응답을
기다리는 step 끝에만 사용한다. 배열은 `kvcalloc`/`kvmalloc_array`의
`GFP_KERNEL | __GFP_NOWARN`으로 확보하고, 잠긴 folio로 reclaim이 재진입하지
않도록 `memalloc_noreclaim_save()` 범위에 둔다. contiguous 할당 실패는
vmalloc으로 우회하며 최종 실패는 `array_alloc_failures`로 드러난다.
그 경우 folio는 원래 CPU migration 경로로 간다. 배열 실패는 host 요청 전이므로
기존 stats의 host-attempt fallback 수에는 포함되지 않는다.

`max_entries>1024`는 41b의 새 pvcopyd와 사용한다. status 1 reject를 받으면
해당 요청 전체를 CPU로 복사하며 기존 fallback 통계와 `rejects`가 증가한다.
이전 daemon이 잘못된 header 뒤 연결까지 닫으면, 함께 보낸 미응답 요청은
아래 transport 실패 규칙을 따른다.

`inflight>=2`는 단일 worker·단일 연결에서 최대 inflight개의 요청을 보내고
같은 순서로 응답을 받는 burst를 반복한다. host도 순서대로 처리·응답해야 한다.
0005에서는 inflight를 처음 2 이상으로 설정할 때 pipeline 전용 reclaim queue를 할당한다.
0007에서는 초기화 때 `WQ_UNBOUND | WQ_MEM_RECLAIM` queue를 만들어 serial COPY, pipeline,
DISCARD/SYNC가 공유한다. 이 요청의 완료를 기다리는 balloon worker에는 별도의 ordered reclaim queue가 있다.
status 1/2는 host가 write를 drain했다는 증거이며 **그 요청만** CPU fallback한다.
EOF, 미완성 응답, write 실패, 잘못된 응답이면 **이미 보내기 시작했지만 유효한
응답이 없는 모든 요청**의 목적 folio를 VM 종료까지 quarantine한다. 새 목적지를
얻어 CPU 복사하고, 새 목적지 확보도 실패하면 원본 mapping을 복원해 failed로
반환한다. 아직 시도하지 않은 요청은 quarantine 없이 CPU 복사한다.
진행 중인 host DMA는 취소할 수 없으므로 **reply timeout은 없다**.
pipeline 전송 실패 뒤 미시도 요청의 CPU 복사도 기존 `fallback_batches/pages`에
합산한다. `requests/entries/bytes`는 요청 시도만 세므로 이 실패 모드에서는
fallback 수가 요청 수/전송량보다 클 수 있다. 미시도분은 아래 별도 열로 구별한다.

`bulk_stats`의 열 순서:

```text
requests max_request_entries max_inflight array_alloc_failures rejects demote_calls demote_batch_calls last_demote_batch_calls max_demote_batch_calls quarantine_pages transport_failures status_errors pipeline_unsent_fallback_pages submitted_requests
```

- `requests`: 기존 stats와 같은 요청 시도 수(연결 실패 포함).
- `max_request_entries`: 요청 시도의 최대 entry 수. `max_inflight`: 보내기 시작한 미응답 요청 수의 최댓값(부분 write 포함).
- `array_alloc_failures`: pairs/entries/pending 배열의 최종 할당 실패 횟수. `rejects`: 유효한 status 1 응답 수.
- `demote_calls`: 완료한 demote_all 수. `demote_batch_calls`: 그 실행들의 실제 migrate_pages_batch 호출 수 합계.
  `last_demote_batch_calls`와 `max_demote_batch_calls`는 실행당 마지막/최댓값이다.
  최초 async batch와 실패 folio의 sync 재시도 및 split 재시도를 모두 센다.
- `quarantine_pages`: 실제 격리한 destination base pages. rate-limited dmesg가 생략한 page도 포함한다.
- `transport_failures`: 연결/전송/응답 검증 실패 수. `status_errors`: 유효한 status 1/2 응답 수.
- `pipeline_unsent_fallback_pages`: pipeline 전송 실패 뒤 남아 있어 요청 시도조차 하지 않은 eligible base pages.
- `submitted_requests`: header 전송을 시작한 요청 수. write 실패 때 부분 header만 보냈을 수도 있다.

guest 실행 예(같은 kernel에서 스위치만 바꾼다):

```sh
PV=/sys/kernel/mm/pv_copy
echo 1 > "$PV/enabled"
echo 0x100 > "$PV/reasons"
# 기준
echo 0 > "$PV/bulk_pages"
echo 1024 > "$PV/max_entries"
echo 1 > "$PV/inflight"
echo '0 1' > /sys/kernel/mm/page_idle/demote_all
# bulk: host는 41b의 새 daemon
echo 8192 > "$PV/bulk_pages"
echo 8192 > "$PV/max_entries"
echo 4 > "$PV/inflight"
echo '0 1' > /sys/kernel/mm/page_idle/demote_all
cat "$PV/stats" "$PV/bulk_stats"
```

bud04 빌드/복사에는 `nice -n 19 taskset -c 8-23 numactl --membind=0`,
kernel make에는 `-j16` 이하를 쓴다. TCG는 CPU24–31, nice19, membind0이다.
`.local/41a/out/bzImage.base40b`는 같은 gcc 11.4로 빌드한 0004까지의 비교 이미지다.
out의 `config.diff`는 두 로컬 이미지 사이 차이이며, `config.compiler.diff`는
bud05 gcc 13.3 설정에서 바뀐 compiler capability/stack-init 등의 차이다.

```bash
PV=$PWD/experiments/pv-demote
K=$PWD/.local/41a/out/bzImage
B=$PWD/.local/41a/out
nice -n 19 taskset -c 8-23 numactl --membind=0 make -C "$PV" OUT="$B" \
  "$B/trx3" "$B/guest-check" "$B/guest-copy" "$B/guest-kswapd"
nice -n 19 taskset -c 24-31 numactl --membind=0 python3 "$PV/tcg-check.py" cpu \
  --kernel "$K" --binaries "$B" --port 9451 --cid 4951 --tcg-notify \
  --bulk-pages 8192 --max-entries 8192 --inflight 4 --out .local/41a/NEW-BULK
# entry cap을 작게 해 실제 4개 요청이 첫 응답 전에 도착했는지 검증
nice -n 19 taskset -c 24-31 numactl --membind=0 python3 "$PV/tcg-check.py" status2 \
  --kernel "$K" --binaries "$B" --port 9451 --cid 4951 --tcg-notify \
  --bulk-pages 8192 --max-entries 64 --inflight 4 --gate-requests 4 \
  --status-request 2 --out .local/41a/NEW-STATUS2
# 중간 EOF: 첫 응답만 보낸 뒤 나머지 target 모두에 late poison
nice -n 19 taskset -c 24-31 numactl --membind=0 python3 "$PV/tcg-check.py" disconnect \
  --kernel "$K" --binaries "$B" --port 9451 --cid 4951 --tcg-notify \
  --bulk-pages 8192 --max-entries 64 --inflight 4 --gate-requests 4 \
  --reply-before-disconnect 1 --out .local/41a/NEW-EOF
```

Python server는 65536 entries, 같은 연결의 연속 header와 순서 보존을 지원한다.
`--status-request N`은 전체 N번째 요청만 status 2(partial overwrite 후)로 만든다.
`reconnect --close-after N`은 burst에서 N개까지 응답한 뒤 닫고,
`reject`는 1024보다 큰 요청에만 status 1을 보낸다. gate의 마지막 짧은 burst도
처리하며 disconnect는 미응답 target 전체에 late write를 가한다. `result.json`은
실제 quarantine 합계와 서버가 확인한 미응답 page 수를 대조한다.

`--tcg-notify`는 Python server의 외부 shared-RAM write 뒤 QEMU를 잠시 멈추고
동일 byte를 QEMU GDB physical-memory 경로로 다시 써 TCG 번역을 무효화한다.
40b에서 확인한 QEMU 8.2의 stale translated-code 문제를 피하기 위한 시험 옵션이다.
guest kernel/binary와 PVCP wire는 그대로이며 **이 모드의 시간은 성능 수치가 아니다**.
실제 compiled kernel과 static guest-check/trx3를 VM에서 끝까지 실행한다.
번역 무효화는 burst 전체를 처리하는 한 정지 구간에서 끝낸 뒤 VM을 재개하고
응답을 보낸다. 응답 사이에 VM을 정지·재개하지 않는다.

`make -C "$PV" OUT="$B" "$B/guest-kswapd"`로 압박 binary를 추가로 빌드하고,
위 cpu 시험에 `--kswapd --tcg-notify`를 주면 384/256 MiB 구성에서 node0에
최대 336 MiB를 순차 할당한다. 실제 `pgdemote_kswapd` 증가와 모든 압박 byte를
검사하고, 해당 구간의 host 요청이 512 page 이하인지 확인한다.

40은 39a–39d 위에 `promote_back`, P-sync/P-bg, 계측 및 독립 분석기를 추가한다. guest가 대상 선택·PTE·migration을 처리하고 host `pvcopyd`는 복사만 한다. **측정은 tier-ratio 소유 세션이 한다.** 40은 tier-ratio, 39c 및 39d 원본에 쓰지 않는다. 기존 설계/실측은 `/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/39-PLAN.md`, 39a/39c/39d report를 참고한다.

40b는 반환 집합을 기본 OFF인 node별 영구 bitmap으로 바꾸고, 기존 tier-ratio CPU 기본값을 복원한다.

## 빌드와 인계

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/40
PV=$PWD/experiments/pv-demote
PV_KERNEL=$PWD/.local/40/out/bzImage
nice -n 19 taskset -c 24-31 numactl --membind=0 make -C "$PV" static check
```

40의 `trx3.c` / `tier-init3.sh`와 `.local/{trx3,pvcopyd}`를 한 쌍으로 쓴다. 39c 원본 및 실행 중인 39c binary를 교체하지 않는다. `trx2`/`tier-init2.sh`도 적용 대상이 아니다. 이미지와 동일 config는 `.local/40/out/{bzImage,config}`, SHA256과 시험 결과는 `.codex-runs/40b.report.md` 및 `out/manifest.json`에 있다.

kernel 적용 순서는 Linux 6.12.119 + 기존 turn patch → `kernel/0001-mm-pv-copy-batched-vsock.patch` → `0002-mm-page-idle-demote-all.patch` → `0003-mm-promote-unmapped-pagecache.patch` → `0004-mm-page-idle-promote-back.patch`다. 39d source와 O=를 **nice/taskset/membind 제한 아래 cp -a로 40에 복사**, `source` symlink/Makefile만 40 경로로 바꿔 `nice -n 19 taskset -c 24-31 numactl --membind=0 make ... -j4 bzImage`로 incremental build했다. config 변경은 없다. 모든 비교 조건에 같은 40 kernel을 사용한다.

## pvcopyd의 복사, 메모리 반납과 host target (41b·42b)

공유 memfd를 쓰는 QEMU에서 `pvmap.py`로 GPA, 길이, fd 경로와 파일 offset을 얻는다. QEMU를 `prealloc=off,share=on,host-nodes=N,policy=bind`로 설정하고 daemon에 `--populate none`을 주면 목적지 page를 COPY 직전에 할당한다. 일반 shmem memfd의 bind 정책은 inode의 파일 페이지 범위에 저장되므로 pvcopyd의 별도 mapping에서 생기는 fault에도 적용된다.

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/42b
nice -n 19 taskset -c 28-31 numactl --membind=0 make -C experiments/pv-demote static check
# 정적 바이너리 사본은 .local/42b/out/pvcopyd
nice -n 19 taskset -c 28-31 numactl --membind=0 experiments/pv-demote/.local/pvcopyd \
  --cid 4942 --map "$MAP0" --map "$MAP1" --listen unix:/tmp/pvcopyd-42b.sock \
  --engine cpu --populate none --control unix:/tmp/pvcopyd-42b.ctl \
  --account-ms 100 --log /tmp/pvcopyd-42b.jsonl
```

| 옵션 | 동작과 기본값 |
|---|---|
| `--cid CID`, `--vm CID` | 이후의 map을 소유하는 VM 등록. 여러 VM은 반복 지정 |
| `--map GPA:LEN:PATH:OFFSET` | 4 KiB 정렬된 shared writable 영역. GPA와 동일 파일 offset의 alias, 범위 overflow를 검사한다. `/proc/PID/fd/N`은 원래 프로세스의 shared VMA와 대조한다 |
| `--listen vsock:PORT`, `--listen unix:PATH` | vsock은 peer CID로 VM 선택(guest가 접속하는 host CID 2, 통상 port 9407). 여러 VM의 UNIX listener는 소속 `--vm` 뒤에 둔다 |
| `--max-entries N` | COPY·DISCARD 요청당 상한 1..65536, 기본 65536 |
| `--populate all\|none` | 기본 `all`은 시작 시 모든 map에 MAP_POPULATE. `none`은 시작 시 sparse mapping을 열고, 검증에 성공한 COPY마다 모든 dst에 MADV_POPULATE_WRITE를 마친 뒤 복사한다. 옵션 위치는 자유롭다 |
| `--engine cpu\|dsa` | 기본 cpu. CPU는 한 thread에서 NT copy. DSA는 `--wq /dev/dsa/wq0.0..7` 지정 |
| `--wait sleep\|spin`, `--bandwidth BYTES_PER_SECOND` | 기본 sleep과 3972844748 B/s. 첫 sleep은 제출 후 남아 있는 bytes / bandwidth × 0.8 |
| `--timeout-ms N` | DSA 요청 deadline, 기본 30000, 범위 1..3600000 |
| `--control unix:PATH` | 선택. 모드 0600인 UNIX stream에서 줄 단위 명령 수신 |
| `--account-ms N` | 0이면 끔(기본). 양수이면 준비 시점과 이후 N ms마다 backend별 할당량 기록 |
| `--log FILE` | append JSONL, 기본 stdout. SIGTERM/SIGINT에서 진행 중 요청과 WQ drain을 마친 뒤 total 출력 |

**데이터 연결.** wire v1은 모두 little-endian이다. 24 B header의 flags는 0이고, 뒤에 24 B entry가 `n`개 온다. op가 entry의 의미와 응답 길이를 결정한다.

| op | entry와 검증 | 성공 응답 |
|---|---|---|
| 1 COPY | `{src_gpa,dst_gpa,len}`. 각 범위는 하나의 소속 map 안에 있고, GPA와 len은 4 KiB 정렬, len은 4 KiB..2 MiB. src↔src 공유 허용. dst↔dst, src↔dst 겹침은 전체 요청 거절 | 48 B, `n_done=n`, `bytes=복사 길이 합계` |
| 2 DISCARD | `{gpa,0,len}`. 각 범위는 하나의 소속 map 안에 있고 4 KiB 정렬, len>0, entry 간 비중첩. 검증 후 파일 offset으로 바꾸어 같은 memfd의 연속 범위를 합쳐 `fallocate(PUNCH_HOLE \| KEEP_SIZE)` | punch가 모두 끝나면 48 B, `n_done=n`, `bytes=요청 길이 합계`. 기존 hole의 재반납도 성공 |
| 3 SYNC | `n=1..8`. node 번호 순서의 `{free_pages,held_pages,total_pages}`. 42e의 free_pages는 zone high 합을 뺀 가용 page 수. held는 returned와 pending의 합. VM별로 마지막 표본을 보존 | 48 B, `n_done=n`, `bytes=0`, 이어서 n × 24 B의 `{target_pages,flags,returned_pages_host_view}` |

SYNC의 flags bit 0이 1이면 target을 적용한다. 0이면 guest가 기존 target을 유지한다. 세 번째 열은 host가 마지막으로 관측한 guest의 held 값이다. 반납의 확정은 guest가 DISCARD의 status 0으로 판단한다. deflate는 guest 안에서 일어나고 동일 GPA를 반복해서 punch할 수 있다.

모든 op에서 n=0 또는 해당 op 상한을 넘는 header는 status 1(48 B)을 보낸 뒤 연결을 닫는다. 데이터 범위 오류도 status 1이며 실행량은 0이다. 실행 중 실패는 status 2다. populate 실패 시 이미 fault한 page가 남을 수 있고 COPY의 `n_done=0, bytes=0`이다. DISCARD 실패 시 `n_done,bytes`는 성공한 syscall들이 포함한 원래 entry 수와 바이트 합계다. 파일 offset 정렬 때문에 이는 wire 순서의 prefix를 뜻하지 않는다. guest는 요청 전체를 pending에 두고 재시도한다. 실제 바이너리의 시험 옵션 `--test-discard-fail-after K`는 entry가 K개보다 많은 유효한 DISCARD에서 K개 성공 직후 EIO를 한 번 주입한다.

한 연결의 COPY·DISCARD·SYNC는 도착 순서대로 실행한다. header와 body는 남은 길이만 읽는다. SYNC의 마지막 응답 entry까지 전송한 후 다음 header를 읽는다. 부분 송신에서 현재 응답 위치를 보존하며, entry 거절과 실행 오류 뒤에도 같은 연결을 쓸 수 있다. 불완전한 요청은 EOF에서 폐기하고, 전송 오류는 연결을 닫는다. 종료 신호는 진행 중인 요청을 마친 뒤 대기 중인 요청을 버린다.

데이터 client의 heap 수신 버퍼는 연결당 `24 + 24 × max(max_entries, 8)` B다. 기본값에서 1,572,888 B이며 동시에 최대 64개다. SYNC 포함 응답은 연결당 최대 240 B다. 요청 thread는 src/dst 포인터와 정렬용 구간 배열을 재사용한다. 겹침 검증은 O(n log n)이다.

**DSA.** 기본 `all`에서 MAP_POPULATE는 best effort이므로 DSA 모드일 때는 시작 시 모든 map에 MADV_POPULATE_WRITE가 성공하는지도 확인한다. 확인된 eager map은 기존 COPY 경로로 바로 제출한다. `none`일 때, eager 확인이 실패했을 때, 또는 이 daemon이 한 번이라도 punch syscall을 했을 때는 제출 직전에 병합한 dst에 MADV_POPULATE_WRITE, src에 MADV_POPULATE_READ를 수행한다. punch는 동일 inode를 공유하는 모든 mapping의 PTE를 지울 수 있고, guest에 이미 있는 src도 daemon 주소 공간에 read PTE가 필요하다. 해당 준비가 성공한 뒤에만 WQ로 제출한다. DSA는 WQ의 `max_batch_size` 이하로 leaf를 나누고 마지막 singleton은 NOOP으로 2개를 채운다. inflight parent 수를 WQ `size`로 제한하고 parent와 모든 leaf가 완료된 slot을 재사용한다. sleep 모드는 최초 sleep 후 50 µs 간격으로 확인한다. DSA failure/partial/timeout이면 descriptor와 mapping을 유지한 채 WQ를 close·unmap/drain하고 요청 전체를 CPU로 재복사한다. 이후 요청은 재시작까지 CPU fallback이다.

**Control.** 여러 client가 독립적으로 접속할 수 있다. 한 줄에 한 명령이고 숫자는 부호 없는 10진수다. 응답 마지막 줄은 `ok` 또는 `err 이유`다. 각 명령은 지정한 CID에만 적용된다. 첫 SYNC 전에 node 0..7의 규칙을 설정할 수 있다.

| 명령 | 다음 SYNC에 쓸 규칙 |
|---|---|
| `set CID NODE PAGES` | 고정 target, flags=1. PAGES=0도 고정값 |
| `headroom CID NODE PAGES` | `held + max(0, free − PAGES)`, flags=1. wire 정수 범위를 넘으면 UINT64_MAX |
| `clear CID NODE` | target=0, flags=0 |
| `get CID` | 마지막 SYNC에 나온 node마다 `node free held total target mode`를 한 줄씩 반환. target은 현재 규칙과 마지막 표본으로 계산하고 mode는 `none`, `set`, `headroom`. 첫 SYNC 전에는 `ok` 한 줄 |

**JSONL.** 시간 단위는 ns다. CLOCK_MONOTONIC의 `t0_ns,t1_ns`는 요청 처리 구간이고 CPU는 CLOCK_THREAD_CPUTIME_ID다. transport, 로그 출력, 시작 mmap은 요청 시간 밖이다.

| kind | 주요 열과 단위 |
|---|---|
| `request` | COPY의 cid, seq, status, entries, bytes, engine, fallback, wall_ns, cpu_ns, wait_ns, t0_ns, t1_ns, batches, max_inflight_batches. `populate_ns`는 dst 준비 wall 시간이고 생략 시 0 |
| `populate` | COPY가 dst 준비를 시도할 때 한 줄. cid/seq, `ranges`(syscall 횟수), n_done/bytes(성공 구간), populate_ns, t0_ns/t1_ns, errno. DSA src 준비는 `src_ranges,src_populate_ns` |
| `discard` | cid/seq, status, entries, n_done, bytes, ranges, discard_ns(punch 구간), wall_ns, cpu_ns, t0_ns/t1_ns, errno |
| `sync` | cid/seq, status, entries, n_done, wall_ns, cpu_ns, t0_ns/t1_ns, node별 free/held/total/target/flags |
| `control` | t_ns, command, cid, node, pages, status(`ok` 또는 `err`) |
| `account` | `cid,map,bytes,t_ns`. `bytes=fstat(fd).st_blocks × 512`은 파일 전체의 실제 할당량이다. 같은 inode의 여러 GPA slice는 첫 `--map` index(0부터)로 한 번 기록한다. `backend`는 고유 memfd 등록 순번, `dev,inode`는 QEMU fd와 대조할 값이다. 전용 sampler가 긴 COPY 중에도 측정하며, 스케줄링 지연 시 실제 관측 시각을 기록한다 |
| `total` | 기존 pv_copy 대조용 COPY 집계. requests, rejected, errors, entries, bytes, fallback, wall_ns, cpu_ns, wait_ns |

`make check`는 C core와 실제 daemon의 UNIX/memfd 시험을 실행한다. 65,536-entry COPY, WQ 분할·재충전, 1바이트 부분 I/O, 혼합 op 순서, sparse 할당·NUMA 배치, punch 재시도, CID별 control과 account를 검사한다. 정적 바이너리 해시, sanitizer 결과와 실기 확인 항목은 `.codex-runs/42b.report.md`에 있다.

## Kernel ABI와 정확성

`demote_all` 쓰기 `<from> <to> [drop_clean]`, 읽기 11열은 그대로다:

```
scanned isolated migrated failed dropped kernel_ns pv_requests pv_bytes pv_host_wall_ns pv_host_cpu_ns fallback_pages
```

`/sys/kernel/mm/page_idle/promote_back_track`는 **0/1, 기본 0**이다. `tier-init3.sh`는 `/job/promote-back`이 있는 P 네 조건에서만 1을 쓴다. A/B/C/D/E와 DRAM reference는 추적을 켜지 않는다. 꺼진 hook은 `READ_ONCE(pb_track)` 한 번 뒤 반환하며 demote_all도 bitmap 할당/reset/RCU 대기를 하지 않는다. trx3도 P에서만 records.tsv를 기록한다. track=0일 때 promote_back 쓰기는 EINVAL이다.

처음 켤 때 각 memory node의 `node_spanned_pages`에 대해 **PFN당 1 bit**를 할당한다. bitmap과 32-byte node header는 `kvzalloc_node(..., nid)`로 해당 guest node에서 할당을 시도하며, allocator fallback/rounding은 적용될 수 있다. pointer를 publish한 뒤에는 **절대로 해제하지 않는다**. 0으로 끄면 집합은 지우고 hook은 즉시 반환하지만 할당은 남는다. 실패하면 스위치는 0으로 남고 이미 publish한 map도 보존한다. 재시도 때 빠진 node만 할당한다.

**새 tracked demote_all마다 이전 집합 전체를 bitmap_zero로 지운다.** 성공한 migration의 실제 destination **head PFN**에만 bit를 둔다. demote_all 호출 task가 성공시킨 folio만 들어가므로 동시 kswapd/turn은 섞이지 않는다. 참조를 보유하지 않아 LLM 대기 동안 해제/재사용을 막지 않는다. 크기는 page 수나 이동량이 아닌 node span에 비례한다: 4 KiB page에서 **16 GiB node → 512 KiB bitmap**, 2개면 1 MiB다. word rounding, header, allocator rounding/page tables는 별도다. 테스트 VM(384/256 MiB)은 bitmap 합계 20,480 bytes다. cap/overflow 및 folio별 slab object는 없다. boot 후 memory topology를 고정한다. 처음 할당한 span 밖의 hot-added PFN은 기록하지 않는다.

`/sys/kernel/mm/page_idle/promote_back`:

- 쓰기 `<from_node> <to_node> [max_pages]`; 생략/0은 무제한, 단위는 base page다. from node bitmap을 find_next_bit로 낮은 PFN부터 훑으며 cap을 넘는 large folio 앞에서 중단한다. cap을 맞추려고 folio를 나누지 않는다.
- 읽기는 다음 **13열**이다.

```
scanned eligible migrated skipped_gone skipped_moved failed nospace kernel_ns pv_requests pv_bytes pv_host_wall_ns pv_host_cpu_ns fallback_pages
```

`scanned`, `eligible`, `migrated`, skip/failed는 base page 단위다. scanned는 이번 scan의 현재 folio 크기이며 참조/잠금을 얻지 못한 후보는 1로 센다. eligible은 LRU 격리에 성공한 수, migrated는 성공 hook의 실제 destination 수다(해제된 source를 표준 migration이 성공 처리하는 경우는 제외). `failed = eligible - migrated`다. `skipped_gone`/`skipped_moved`는 이 from node에서 **최근 tracked demote_all 이후** hook이 지운 page 수의 snapshot이다. 재호출하면 누적값이 반복되므로 합산할 때 주의한다. promote_back 자신의 이동은 migrated로만 센다. free는 실제 free order, 외부 migration은 당시 folio 크기를 더한다. 외부 split 후에는 기록된 head의 현재 크기만 세므로 원래 large folio 전체를 나타내지 않는다. tombstone을 다시 훑지 않으며 이 열들의 합은 scanned와 같지 않다.

`nospace`는 목적지 high watermark/할당 실패로 중단했으면 1이다. 이미 성공한 batch는 유지하고 남은 격리는 LRU로 반환한다. 여유 복원 뒤 남은 bit들을 재시도할 수 있다.

`/sys/kernel/mm/page_idle/promote_back_records`는 다음 **6열**이다. trx3의 `out/records.tsv`에는 앞에 idx가 붙는다.

```
recorded_folios recorded_pages gone_pages moved_pages bitmap_bytes bitmap_nodes
```

- recorded_folios/pages: 최근 tracked demote_all이 기록한 head 수/그 당시 base page 수. free/promotion 뒤에도 초기 합계다.
- gone_pages/moved_pages: 모든 node의 무효화 누적값. 자신의 promote_back 성공은 moved에 포함하지 않는다. live hook과 동시에 읽는 snapshot이다.
- bitmap_bytes: 영구 bitmap payload의 word-rounded byte 합계. node header/allocator rounding은 제외한다.
- bitmap_nodes: publish된 node bitmap 개수. 한 번도 켜지 않은 VM은 여섯 열 모두 0이다.

안전성은 다음 순서에 근거한다.

1. `free_pages_prepare(page, order)`의 hook은 allocator 재사용 **전에** head bit를 `test_and_clear_bit`로 지운다. 성공한 외부 migration도 source bit를 먼저 지운다. 미기록 page는 pointer/range와 bit 검사 뒤 끝나며 spinlock/hash/atomic RMW/공유 카운터/RCU 진입이 없다. bit가 있던 hook만 짧은 RCU read-side section에서 원자적 clear와 node별 accounting을 한다.
2. promote는 `folio_try_get` 뒤 memory barrier와 bit 재검사를 한다. 이전 소유자가 free되어 재사용된 PFN이면 allocator 이전의 fully ordered clear가 보인다. 검사가 성공한 임시 ref는 free를 막는다. folio lock 아래 bit/head/node를 다시 확인하고 현재 크기를 읽으며 LRU 격리 뒤 표준 migration이 PTE/address_space/refcount를 처리한다. bitmap publish는 release store와 READ_ONCE pointer의 dependent field/bit reads를 사용하고 map을 영구 보존한다.
3. reset 중 turn_lock은 collector/promoter/스위치 writer를 막는다. hook들은 clear만 하므로 bitmap_zero와 경합해도 새 bit를 잃거나 옛 bit를 살릴 수 없다. synchronize_rcu는 이미 clear한 hook의 accounting을 마친 뒤 카운터를 초기화하게 한다. RCU 진입 전에 늦어진 hook은 bit가 이미 0이며 그 hook이 반환하기 전에는 해당 PFN을 재사용할 수 없다. 새 수집은 reset 완료 뒤 시작한다. 이 grace-period 비용은 P에서만 낸다.
4. **외부 split 뒤에는 원래 head에서 살아남은 현재 folio만 반환한다.** former tail에 새 bit를 만들지 않으며 해제/재사용된 head bit도 복원하지 않는다. MR_PROMOTE_BACK은 ENOMEM·deferred/unsupported THP 경로에서 자체 split을 하지 않는다. 목적지는 reclaim 없는 `__folio_alloc_node()`이며 공간 부족 뒤 reclaim/fallback node allocation을 시도하지 않는다.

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

## 42. 탄력 조건과 tier별 host 실제 메모리

소유 세션의 `experiments/tier-ratio/tier.py` 개인 복사본에 `tier-ratio-42.patch`를 적용한다. 기준 SHA256은 `dfeeed06a0f9f6579a6bc9d3e2a4a78eee9e62f98ec8fae414bb66daaa0b8b70`이다. 이 파일에는 40 이후의 queue, pagecache 및 mapfile 변경이 들어 있다.

| tier.py 조건 | demote와 host 복사 | memfd / daemon populate | node 0 | node 1 |
|---|---|---|---|---|
| 기존 A, B, C, D, E, P-* | 기존 설정. E는 heavy 명령 다음에만 legacy turn | prealloc on / all | 기존 정책 | 기존 정책 |
| C + `--pv-42` | 매 step demote_all, DSA, 41 bulk | on / all | balloon off | balloon off |
| E1 | 매 step demote_all, DSA, 41 bulk | off / none | guest mode. demote 후 floor 4,096 pages (16 MiB), 다음 명령 직전 target 0 | host mode, headroom 기본 8,192 pages (32 MiB). 42e에서 floor와 headroom 모두 zone high 합 위에 남긴다 |
| E2 | 매 step demote_all, DSA, 41 bulk | off / none | guest mode, floor −1, target 0 유지 | E1과 동일 |
| 단일 DRAM + `--pv-42` | heavy 명령 tax의 기준 실행 | on, daemon 없음 | host sampler | 없음 |

42 비교의 C·E1·E2는 모두 `bulk_pages=8192 max_entries=8192 inflight=1`(32 MiB 단위)이다. 11-27 측정에서 32 MiB부터 bulk 효과가 포화했고(1 GiB당 0.43초), 더 크면 batch 하나가 page를 잡고 있는 시간과 pvcopyd 점유만 늘었다. 11-26 실측(runs42e)은 65536이었다. E1/E2는 42 설정을 자동 선택한다. `grid.conditions`나 명시적 `runs` 목록에 E1/E2가 있으면 같은 계획의 C와 단일 DRAM 기준에도 `--pv-42`가 적용된다. 기존 C를 단독 실행하거나 기존 grid를 다시 돌리면 종전 설정을 쓴다. 결과 디렉터리 이름에는 42 기준, node1-full, E headroom 및 E1 setter 설정이 구별된다.

`--node1-full`을 주면 node 1에 `vm_mib` 전체를 배정한다. 예를 들어 `--vm-mib 2048 --node0-mib 256`은 기본 256+1792 MiB, full은 256+2048 MiB다. `result.json`의 `vm_mib`는 trace 데이터 기준 크기이고 `gpa_ram_mib`는 두 RAM 객체 크기의 합이다. grid가 만드는 단일 DRAM 기준은 원래 데이터 크기를 쓴다.

**병합 후 실행 예.** Claude가 결정할 42 병합 worktree를 아래에서는 `42m`으로 가정한다. `PV_DEMOTE_DIR`과 각 실행의 `--pv-dir`은 모두 그 worktree의 `experiments/pv-demote`를 가리킨다. 병합본의 `.local/{trx3,pvcopyd}`, `tier-init3.sh`, `pvmap.py`를 함께 사용한다. `KERNEL42`는 같은 병합의 0001–0006을 적용한 bzImage 위치로 지정한다. 다음은 tier-ratio 소유 세션의 별도 checkout 루트에서 실행하는 예다.

```sh
MERGE=/home/ijkim/agent-sandbox-cxl-wt/42m
export PV_DEMOTE_DIR="$MERGE/experiments/pv-demote"
KERNEL42="$MERGE/.local/42a/out/bzImage"
PATCH42="$PV_DEMOTE_DIR/tier-ratio-42.patch"
sha256sum experiments/tier-ratio/tier.py
git apply --check "$PATCH42" && git apply "$PATCH42"

TIER=experiments/tier-ratio/tier.py
RUNS="$PWD/.local/pv42-gson"
TRACE=google__gson-1100
python3 "$TIER" run "$TRACE" --kernel "$KERNEL42" --pv-dir "$PV_DEMOTE_DIR" \
  --vm-mib 2048 --node0-mib 2048 --pv-42 --out "$RUNS/DRAM"
for condition in C E1 E2; do
  python3 "$TIER" run "$TRACE" --kernel "$KERNEL42" --pv-dir "$PV_DEMOTE_DIR" \
    --vm-mib 2048 --node0-mib 256 --node1-full --pv-condition "$condition" --pv-42 \
    --headroom-mib 32 --guest-cid 6220 --pv-port 9720 --out "$RUNS/$condition"
done
python3 "$PV_DEMOTE_DIR/pvmem.py" "$RUNS" --out "$RUNS/analysis"
```

실기 기본값은 vCPU 20–27, VMM 28–29, pvcopyd 30, `--pv-wait sleep`, `--gap-cap 2.0`, `--timeout 900`이다. E에서는 daemon 준비 뒤 `headroom CID 1 PAGES`를 보내고 마지막 `ok`를 받아야 QMP `cont`를 보낸다. `--headroom-mib` 1 MiB는 256개의 4 KiB page다.

### guest 경계와 결과 파일

`make_job`은 42 job에 `/job/pv-42`를 넣고 E1/E2에는 `/job/pv-balloon`도 넣는다. 후자의 열은 `PV_BALLOON PV_BALLOON_NODE0_FLOOR PV_BALLOON_MODE0 PV_BALLOON_MODE1 PV_BALLOON_SET` 순서다. init이 게스트의 `/sys/kernel/mm/pv_balloon/`에 두 mode, node0 target과 floor를 쓴 뒤 enabled를 켠다. E1은 trace gap 대기가 끝나면 `trx3 balloon-set 0 0 /job/out/balloon-set.tsv`를 수행하고 명령을 실행한다. `--balloon-set auto`는 예전 trx3의 미지원 종료 코드 2를 받으면 직접 sysfs 경로를 쓴다. `trx3`와 `sysfs`로 경로를 지정할 수도 있다. 직접 쓰기에서도 returned page의 deflate를 기다리며, pending page의 ack를 기다리느라 명령을 막지 않는다.

- `out/bulk-knobs.txt`, `out/balloon-knobs.txt`, `out/balloon-set-method.txt`에 실제 설정과 E1에서 사용한 setter가 남는다.
- `out/balloon.tsv`는 ready, pre-command(목표 재설정 직전), start(재설정 직후), end, post-demote, complete마다 한 행이다. `idx phase` 뒤에 커널 stats의 전역 21열(42a–42d는 18열), 각 node ID의 held/returned/pending/target/last_sync_target 5열이 따른다. 42 kernel에서는 C의 비활성 상태도 기록한다.
- `result.json.host_memory`에 `backends`, 독립 `samples`, 실제 경계 `boundaries`, daemon `account`, `discard`, `populate` 행이 들어간다. QMP RAMBlock m0/m1의 HVA와 QEMU VMA의 dev/inode를 대조해 `/proc/<qemu-pid>/fd`에서 backend를 찾는다. sampler는 fd마다 100 ms 간격으로 `st_blocks * 512`를 읽는다. PCI hole로 나뉜 복수 GPA map도 같은 inode의 할당을 한 번만 센다. `pv_42_configured`는 ready부터 complete까지 모든 명령의 경계 순서와 실제 bulk/balloon readback을 확인한 결과다. m0가 DRAM, m1이 CXL 역할이다.
- 42 job에서는 guest 샘플 주기도 100 ms다. host ready·post-demote·complete는 guest 경계에서 내보낸 serial marker에 연결하고 명령 start·end는 trx3 marker에 연결한다. host와 guest의 monotonic 시각은 각각의 구간 안에서 사용한다.
- 42의 COPY 검증에서는 guest shell이 마지막 stats를 읽고 `SWE_PV_STATS_END`를 보낸 뒤 ext4에 그 값을 쓴다. guest가 읽은 COPY 요청 수를 N이라 하면, 같은 CID의 순서가 보장된 host COPY 로그 중 처음 N건이 `pvcopyd_at_guest_stats`, 나머지가 `pvcopyd_after_guest_stats`다. 처음 N건의 requests/entries/bytes/wall/CPU가 guest와 같고 N번째 COPY의 host 완료 시각이 marker 수신 시각 이하여야 한다. 두 부분의 합과 daemon 전체 total을 대조하고 전체 error/reject/fallback도 검사한다.

### pvmem 결과 읽기

| 파일 | 값과 단위 |
|---|---|
| `summary.csv`, `summary.md` | trace × 조건별 유효 반복 중앙값. tier별 host 할당과 guest used의 GiB·s, 평균·최대 GiB, 주소 용량 및 용량−할당. 두 sampler의 평균도 비교 가능 |
| `runs.csv` | 개별 반복과 경로, 유효성, DRAM 기준 heavy tax, 전체 replay 초, guest kernel·daemon·vCPU CPU 초, balloon과 host 작업 비용 |
| `boundaries.csv`, `boundaries.md` | step별 host account 보간값, marker에서 직접 읽은 memfd 할당, guest used, balloon의 held/returned/pending/target, guest used−held, 반납 후 용량(주소 용량−returned)과 그 용량에서 host 실제 할당을 뺀 값 |
| `commands.csv`, `commands.md` | 명령의 RC, heavy 여부, DRAM 대비 wall tax, 명령 시작 후 최대 100 ms의 guest pgfault와 tier별 host 순할당 변화율(MiB/s) |

host 적분은 ready부터 complete까지 선형 보간하고 최대는 그 구간의 관측 최대다. daemon account가 양 끝을 덮으면 그 값을 쓰고, 그렇지 않으면 독립 fd sampler를 쓴다. 각 tier의 `source`에 선택이 남는다. guest used는 기존 `MemTotal − MemFree`라서 guest가 쥔 balloon page도 포함한다. 주소 용량은 backend 크기다. C에서는 prealloc으로 이 크기만큼 실제 할당이 관측된다. 결측치는 CSV의 빈칸과 Markdown의 NA로 표시한다.

`runs.csv`는 실패한 실행도 보존한다. 종료 코드가 trace와 다르거나, guest serial/dmesg에서 kernel panic·BUG·general protection fault, trx/PID 1의 SIGSEGV, `pv_copy_workfn` reclaim 경고가 확인되면 `replay_issue`에 근거를 기록하고 집계에서 제외한다. 경계와 명령 상세에는 원래 실행 경로와 `valid`가 있어 같은 rep 번호를 쓴 실행을 찾을 수 있다.

비용 기본 열은 replay 구간이다. `vm_` 열은 guest 누적 카운터의 부팅~complete 또는 daemon 전체 로그를 사용해 초기 inflate 비용도 보인다. DISCARD는 완료 시각 기준 요청 수, 처리한 bytes, host 요청 wall 및 punch 시간이다. populate는 COPY 직전 dst 시간이며 src 시간도 별도 열에 있다. 명령 시작 시점의 refault 지표는 명령 첫 100 ms 또는 더 짧은 명령 전체를 쓴다. 긴 명령의 guest pgfault는 누적 vmstat 보간, 짧은 명령은 trx3의 명령 delta다. 이 값은 guest 전체 fault이고 host 순할당 변화율에는 동시 DISCARD도 반영된다. EPT fault 자체를 세려면 KVM에서 추가 계측해야 한다.

guest kernel CPU는 guest 전체 system ticks, pvcopyd CPU는 해당 PID의 user+system ticks, vCPU CPU는 동일 thread의 user+system ticks 차분이다. 각각 실제 clock tick 주파수를 사용한다. COPY 요청 CPU 합도 별도 제공한다. heavy tax는 기존 pvreport의 동일 trace/image/kernel/VM 기준 및 DRAM CPU 가중치를 쓴다. 동일 trace에 42와 종전 DRAM 실행이 모두 있으면 해당 측정 설정의 기준을 우선한다. 사용한 기준은 `tax_reference_source`에 남는다.

**bud04 기능 시험 재현.** 42c worktree에서 아래처럼 새 출력 디렉터리를 지정한다. 시험이 preimage와 binary를 복사하고 패치를 적용한 모듈 전체를 import한다. TCG fixture는 host NUMA 0의 두 memfd와 CPU copy engine을 사용한다.

```sh
PV=experiments/pv-demote
nice -n 19 taskset -c 16-23 numactl --membind=0 python3 "$PV/test_tier42.py" \
  --out .local/42c/new-tcg --kernel ../42a/.local/42a/out/bzImage \
  --trx ../42a/.local/42a/out/trx3 --daemon ../42b/.local/42b/out/pvcopyd \
  --tcg C E1 E2 DRAM --heavy -v
nice -n 19 taskset -c 16-23 numactl --membind=0 python3 "$PV/test_pvmem.py" \
  --fixtures .local/42c/new-fixtures -v
nice -n 19 taskset -c 16-23 numactl --membind=0 python3 "$PV/pvmem.py" \
  .local/42c/new-fixtures --out .local/42c/new-analysis
```

`--heavy`는 guest가 demote된 파일의 SHA256을 64회 검증하는 명령을 실행한다. DRAM 기준과 함께 돌리면 원래 기준인 CPU 1초로 heavy tax가 실제 집계되는지 검사하고 같은 출력 디렉터리 아래 `analysis/`를 만든다. 기본 기능 trace는 파일 복사와 전 바이트 비교를 수행한다.

## 44. host 이동(EPT 변경) 조건

같은 42e guest에서 host가 QEMU의 `m0` memfd 뒤에 있는 4 KiB page를 옮긴다. guest node 0의 GPA, NUMA topology, memfd inode와 QEMU HVA는 유지된다. KVM에서는 host page migration의 MMU notifier가 기존 EPT 매핑을 무효화하고, 다음 접근 때 KVM이 새 물리 page를 매핑한다.

| `--pv-condition` | step 끝 | 다음 명령 시작 | 기본 prealloc |
|---|---|---|---|
| C + `--pv-42` | guest `demote_all 0 1`, DSA COPY | guest NUMA balancing | on |
| E1 / E2 | C의 이동과 node 1 balloon. E1은 node 0도 반납 | E1은 node 0 target을 0으로 복원 | off |
| H-bulk | VM을 정지하고 m0의 host N0 상주 page 전부를 N2로 이동 | 직전 step에서 옮긴 page를 정지 중 N0로 돌린 뒤 명령 시작 | off |
| H-bulk-bg | 같은 demotion | 명령을 풀고 같은 집합을 host thread에서 N0로 이동. 다음 demotion 전에 join | off |
| H-none | 같은 demotion | CXL에 둔 채 명령 시작 | off |

H는 `numa_balancing=2`, `demotion_enabled=1`, PV COPY reasons `0x100`을 쓴다. 일반 reclaim에는 C와 같은 guest 설정이 적용된다. H의 pvcopyd는 `--populate none`으로 같은 memfd를 공유한다. reclaim COPY는 기본 host CPU이고, 실기에서 `--host-reclaim-dsa`를 주면 C와 같은 DSA를 쓴다. 세 H 조건의 step 이동은 모두 host kernel이 복사한다. `--host-prealloc on`은 H의 두 backend를 처음부터 채운다.

실기 기본은 `move_pages(..., MPOL_MF_MOVE_ALL)`이다. 두 프로세스에 PTE가 있는 공유 page까지 옮기려면 호출자에 `CAP_SYS_NICE`가 필요하다. bud05에서 `policy=bind,host-nodes=0`인 m0의 N2 이동과 복귀가 확인되어 두 backend 모두 기존 bind 정책을 쓴다. 도구는 QMP RAMBlock과 VMA의 dev/inode로 m0를 식별하고, 8,192 page씩 위치를 조회해 출발 node 상주분만 요청한다. inode에는 상주하지만 QEMU PTE가 없는 page는 `mincore`로 찾아 해당 HVA를 읽고 다시 조회한다. sparse hole은 보존된다. [move_pages(2)](https://man7.org/linux/man-pages/man2/move_pages.2.html)

**경계와 시간.** H의 `SWE_MEM_BOUNDARY … post-demote`와 `SWE_CMD_START`에서 guest는 serial 응답을 기다린다. 동기 이동은 QMP `stop`부터 `cont`까지 VM을 멈춘다. host는 이전 `SWE_CMD_END` 수신 시각에 trace의 capped gap을 더한 시각까지 남은 시간만 잔다. VM 정지가 guest clock에 미치는 영향과 관계없이 demotion은 이 대기 예산에 들어간다. `host_tier.schedule`에 목표·명령 해제·지각·종료 marker 시각이 남는다. guest 명령 wall과 tax는 기존 trx3의 실제 명령 구간을 쓴다.

**빈 page 비용.** guest는 demotion 직전 m0의 실제 GPA 구간에서 `/proc/kpageflags`의 `KPF_BUDDY`를 bitmap에 기록한다. 실행 후 같은 memfd offset에서 host의 상주 및 이동 bitmap과 교차한다. `free_resident_pages`는 이미 CXL에 있던 빈 page도 포함하고, `free_moved_pages`는 이번 DRAM→CXL 복사에 들어간 빈 page다. 한 page를 여러 step에서 옮기면 그때마다 센다. bitmap은 스캔 시점의 관측이며 `out/free-scan.tsv`에 스캔 전후 node 0 MemFree, 경과시간과 guest thread CPU가 남는다. [Linux의 PFN별 free 판정](https://github.com/torvalds/linux/blob/v6.12/fs/proc/page.c#L152-L159)

**실행 예.** 원본 `dfeeed06…`의 개인 사본에 42 patch, 44 patch 순서로 적용한다. 이 worktree의 `trx3`, `pvcopyd`, `tier-init3.sh`, `pvmap.py`, `hosttier.py`를 사용한다. 아래는 준비된 개인 checkout에서 Claude가 실행할 bat의 stock CPU 조건이다. H용 Python에는 NumPy와 libnuma가 필요하다. 세 trace의 DRAM·C·E1·E2·H 전체 명령과 checkout 준비는 보고서에 있다. [44 실측 명령](../../.codex-runs/44.report.md#claude-실측-명령)

```bash
W=/home/ijkim/agent-sandbox-cxl-wt/44
P="$W/experiments/pv-demote"
T="$W/.local/tier44-live/experiments/tier-ratio/tier.py"
K=/home/ijkim/agent-sandbox-cxl-wt/42e/.local/42e/out/bzImage
L=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
OUT="$W/.local/host44-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT"
sudo -n taskset -c 0-7 nice -n 19 numactl --membind=0 \
  flock -x "$L/lab.lock" flock -x "$L/quiet.lock" \
  env PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 PV_DEMOTE_DIR="$P" \
  taskset -c 6 python3 "$T" run sharkdp__bat-562 --kernel "$K" --pv-dir "$P" \
  --vm-mib 2048 --node0-mib 536 --pv-condition H-bulk --kvm-stats \
  --vcpu-cpus 0-5 --vmm-cpus 6 --pv-cpus 7 --pv-wait sleep --no-lock --out "$OUT/H-bulk"
taskset -c 0-7 nice -n 19 numactl --membind=0 python3 "$P/pvmem.py" "$OUT" --out "$OUT/analysis"
```

| 측정 열 | 구간과 단위 |
|---|---|
| `{dram,cxl}_host_{gib_s,avg_gib,max_gib}` | host ready–complete. m0와 m1의 `numa_maps`를 물리 N0·N2별로 합산한 GiB·s와 평균·관측 최대 GiB. H는 자동 수집, C/E/DRAM은 `--host-residency`. 42의 고정 배치 원자료는 inode 할당을 사용한다. |
| `host_memory.samples[].residency` | 100 ms마다 memfd별 host node별 bytes. 경계와 이동 직후에도 읽는다. `numa_maps`는 QEMU PTE로 보이는 상주량이고, 같은 표본의 `n0_bytes/n1_bytes`는 각 inode의 할당이다. |
| `demote_wall_s/cpu_s`, `promote_wall_s/cpu_s` | 명시적 이동 합계. H는 위치 조회·이동·결과 처리의 host wall 및 호출 thread core-초다. C/E demotion은 guest sysfs 호출 wall, 호출자 system CPU와 해당 PV COPY의 host CPU 합이다. 자동 guest promotion의 개별 비용은 NA, H-none의 명시적 promotion은 0이다. |
| `host_tier.events`, `boundaries.csv` | step별 시각·이동/실패 page·빈 page 교집합. JSON의 `pause_wall_ns`는 동기 정지 구간, `overlap_ns`는 background 이동과 host 명령 해제~종료 marker 구간의 교집합이다. |
| `kvm_pf_fixed`, `kvm_exits` | `--kvm-stats`가 `sudo -n`으로 VM별 debugfs 값을 각 경계에서 읽는다. 표는 ready–complete 차이이며 원자료는 누적값이다. `pf_fixed`는 KVM이 처리한 fault 수여서 EPT 재채움 외의 fault도 들어간다. TCG·미수집·읽기 실패는 NA다. |
| `heavy_tax_pct`, `replay_s`, `host_replay_s` | 같은 trace/image/kernel/VM 크기·vCPU 수·가속기의 DRAM 기준에서 CPU ≥ 1초인 명령의 가중 wall tax. 뒤 두 열은 각각 guest와 host의 ready–complete 초다. |
| `vcpu_s`, `guest_kernel_s`, `pvcopyd_cpu_s`, `host_total_cpu_s` | 앞 세 열은 42 방식의 core-초. 물리 상주를 수집한 실행의 host 합계는 QEMU 전체, daemon, 이동 thread를 포함한 harness, 그 구간에 회수된 계측 자식의 CPU 합이다. `step_end_total_cpu_s`는 같은 CPU를 명령 end~post-demote마다 합산한다. vCPU와 guest CPU는 이 합계에 중복해서 더하지 않는다. |

## 47a. node 0 movable(방법 2)

`--pv-condition E2 --node0-movable`은 guest node 0의 DRAM 전체를 `ZONE_MOVABLE`로 부팅한다. 커널 이미지와 unmovable 할당은 guest node 1의 CXL을 쓴다. 이 조건을 E2-mov라고 한다. 플래그 기본값은 off다. E2와 E2-mov 모두 두 memfd를 `prealloc=off,share=on,policy=bind`로 열고, 명령 끝에 `demote_all 0 1`을 실행한다. E2 balloon은 node 1에만 hole을 낸다.

개인 사본의 44 harness에 47a patch를 적용한다. QEMU 8.2의 q35에서는 CXL `m1`을 boot RAM(PXM 0)으로, DRAM `m0`를 cold-plug pc-dimm(PXM 1)으로 기술한다. vCPU를 전부 PXM 1에 두면 Linux가 이를 guest node 0으로 번호 매긴다. `movable_node`와 DIMM 실크기만큼의 `memmap=SIZE@GPA`를 함께 넘긴다. PXM 1이 유일한 initiator인 HMAT를 공급해 기존 DRAM/CXL 거리와 자동 demotion 대상도 보존한다. base42e의 6.12.119에 `CONFIG_MEMORY_HOTREMOVE=y`를 켜서 빌드한 이미지는 `/Serverless/agent-sandbox-cxl/wt47/47a/out/bzImage`에 있다. [harness patch](tier-ratio-47a.patch) · [부팅 및 커널 빌드 근거](../../.codex-runs/47a.report.md#부팅-구성)

E2-mov는 부팅 때 zone 용량, vCPU 위치, tier 순서를 검사한다. 비교할 E2에는 `--kernel-layout`을 준다. 두 조건에 같은 guest kernel과 계측을 쓴다.

| 원자료 | 내용 |
|---|---|
| `out/post-demote.tsv` | 기존 형식의 step 번호, node 0 free KiB, `MemTotal − MemFree` KiB |
| `out/kernel-memory.tsv` | boot, ready, 매 post-demote, complete에서 node별 total/free, Slab, PageTables, KernelStack, anon/file KiB |
| `out/zones.tsv` | 같은 시점의 zone별 present, managed, present − managed, per-CPU free list 수량. 단위는 4 KiB 페이지 |
| `out/samples.tsv` | 100 ms 간격의 node별 Slab, PageTables, KernelStack을 포함한 replay 표본 |
| `out/zoneinfo-boot.txt`, `nodes-boot.txt`, `iomem-boot.txt`, `SRAT.bin`, `dmesg.txt` | boot의 원본 zoneinfo, node meminfo, 커널 GPA, SRAT CPU affinity, zone과 tier 로그. 모두 `out/`에 있다. |

bud05에서 Claude가 아래 명령을 실행하면 bat, hugo, druid 각각의 E2와 E2-mov를 KVM·DSA로 순차 측정한다. vCPU는 20–27이고, 비교 기준은 runs44의 같은 trace DRAM이다. 날짜별 결과와 표는 `/Serverless/agent-sandbox-cxl/wt47/47a/runs/` 아래에 생긴다. [실측 스크립트](../../.codex-runs/47a/root-run.sh)

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/47a
sudo bash .codex-runs/47a/root-run.sh
```

`node0mov.py`는 `runs.csv`, `placement.csv`, `summary.md`를 쓴다. DRAM의 heavy 명령을 기준으로 CPU 가중 wall tax를 구하고, replay wall, guest system time, 명령 끝 demotion의 CPU·양, CXL kernel 메모리를 표로 낸다. step별 node 0 잔여량은 원래 값과 per-CPU free list를 차감한 값을 함께 남긴다. tiny TCG에서는 E2-mov의 차감 후 잔여가 두 step에서 136·92 KiB였고 node 0의 세 kernel 카운터와 예약량이 모두 0이었다. [분석기](node0mov.py) · [TCG 결과 및 리스크](../../.codex-runs/47a.report.md)

## tier.py 제안 patch (소유 세션만 적용)

`tier-ratio-40.patch`는 **39c `tier-ratio.patch`가 이미 적용된 tier.py + 소유 세션의 queue no-lock 수정** 위의 incremental patch다. 최초 요청의 preimage는 `33867af30696600026e2bac4adb4298df34d4ffee25548d80b9e7c321db8db18`이었다. 작업 중 소유 세션이 QMP socket을 짧은 /tmp 경로로 바꿨으므로 그 변경을 보존해 다시 만들었다. **40b 최종 preimage SHA256** (2026-11-25 09:36 확인):

```
abb180dacde485aec74a6bf43c0496dde5d156e0fbe7cddbf0dc0290be750003
```

현재 측정 파일에는 적용하지 않는다. 소유 세션은 별도 측정 작업을 준비할 때 다음을 검토한다. preimage가 달라졌다면 먼저 diff를 확인한다. 39c patch 자체는 역사적 인계용으로 그대로 보존한다.

```bash
# 소유 세션의 별도 checkout에서, 기존 39c patch가 적용된 상태
PV=/home/ijkim/agent-sandbox-cxl-wt/40/experiments/pv-demote
export PV_DEMOTE_DIR="$PV"
git apply --check "$PV/tier-ratio-40.patch"
git apply "$PV/tier-ratio-40.patch"
nice -n 19 taskset -c 24-31 numactl --membind=0 python3 "$PV/test_40.py" --tier experiments/tier-ratio/tier.py -v
```

실행 예는 다음과 같다. 메모리 크기는 형식 예시이며 실제 trace의 peak에 맞춰 정한다.

```bash
PV_DEMOTE_DIR="$PV" python3 experiments/tier-ratio/tier.py run TRACE \
  --vm-mib 4096 --node0-mib 1000 --pv-dir "$PV" \
  --kernel /home/ijkim/agent-sandbox-cxl-wt/40/.local/40/out/bzImage --pv-condition P-bg
```

**PV_DEMOTE_DIR는 import 전에 설정해야 한다**: module 상수 TRX/INIT이 여기서 정해지므로 --pv-dir만 바꾸면 다른 worktree의 trx/init이 들어갈 수 있다. daemon도 --pv-dir로 40 것을 지정한다. 기존 기본값은 vCPU 20–27(8개), VMM 28–29, daemon 30, pv-wait=sleep, gap-cap=2, timeout=900 그대로다. CPU24–31 제약이 있는 TCG fixture만 명령줄/fixture 인자로 vCPU를 24–25에 둔다. P-sync/P-bg/C/E는 DSA engine, D는 host CPU, 나머지는 daemon을 띄우지 않는다. DSA 측정은 기존 소유 세션의 root setup/lock/drain/reset 절차를 그대로 쓴다. QEMU는 -S에서 memfd share/GPA mapping 및 listener 준비 뒤 재개한다. 모든 DSA 조건의 pv_valid는 guest/host 요청·바이트·시간 일치와 fallback/오류/거절 0을 요구한다.

## 많은 trace를 위한 queue

기존 `runs` 배열도 받으며 새 `grid`는 trace × node-0 비율 × 조건을 펼친 뒤, 기존 queue가 반복 round마다 조건 순서를 shuffle한다. DRAM reference는 trace당 한 번씩 각 round에 넣는다. 동일 총 RAM·image·trace hash·gap cap·kernel을 유지한다.

```json
{
  "out": "/ABS/OWNED/NEW-RUNS",
  "reps": 3,
  "defaults": {
    "mode": 2, "vcpu_cpus": "20-27", "vmm_cpus": "28-29", "pv_cpus": "30",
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
| out/records.tsv (P만) | idx + recorded_folios/pages, gone_pages/moved_pages, 영구 bitmap_bytes/bitmap_nodes |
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
- missing metric은 NA다. `runs.csv` warnings, incomplete reps/tax_reps, fallback/nospace를 함께 확인한다. bitmap 결과는 record_max_bitmap_mib를 내고 overflow는 0이며, 옛 slab 결과는 record_max_slab_mib/overflow를 유지한다. 많은 trace의 실패를 0 tax나 0 CPU로 만들지 않는다.

## 기능 시험 (TCG만)

```bash
nice -n 19 taskset -c 24-31 numactl --membind=0   python3 "$PV/tcg-check.py" daemon --promote --port 9440 --kernel "$PV_KERNEL" --cid 4940 --out .local/40/NEW-CHECK
nice -n 19 taskset -c 24-31 numactl --membind=0   python3 "$PV/tcg-check.py" daemon --replay-policy bg --port 9440 --kernel "$PV_KERNEL" --cid 4940 --out .local/40/NEW-BG
nice -n 19 taskset -c 24-31 numactl --membind=0   python3 "$PV/test_40.py" --tier .local/40/tier40.py -v
```

`disabled --promote`는 guest CPU, `daemon --promote --huge`는 large folio, 옵션 없는 daemon은 기존 anon/shmem/ext4/drop_clean/turn 회귀다. `--replay-policy sync|bg`는 실제 40 init/trx 쌍을 부팅하며 daemon/disabled 각각 실행한다. `test_40.py --tier PRIVATE_TIER --tcg-out NEW_DIR --kernel BZIMAGE -v`는 patched tier.replay의 host 계측까지 TCG로 통합 검사한다. 기존 listener 기본 포트 9407은 유지하며, 동시에 진행 중인 소유 세션 측정을 건드리지 않도록 TCG 명령에는 --port 9440 같은 별도 포트를 준다. tier 함수 통합 fixture는 PV_PORT=9448, production 기본값은 9407이다. TCG offload 시험은 **host CPU engine**으로 reason/wire/내용을 검증한다. DSA 성능을 주장하지 않는다.

TCG VM은 384/256 MiB, 2 vCPU, HMAT 119/661 ns·116G/10G, distance 14, shared memfd 두 개 모두 **host node0**, -accel tcg다. anon/shmem/ext4 각 4 MiB의 매 byte와 placement, track=0 B demotion 뒤 bitmap 미할당, track=1 node0 131,072 page 해제 중 기록 불변, node1 victim 해제의 GONE 증가, OFF/재ON 때 bitmap 보존, 실제 PFN 재사용 1,024 page, untracked node1 불변, moved/gone skip, cap, 공간 부족 후 재시도, 집합 reset, P-bg overlap을 확인한다. 40b 최종 raw evidence는 `.local/40/check40b-*`, 분석 fixture는 `.local/40/fixtures*`에 있다. 실제 patched tier.replay도 개인 snapshot에서 TCG로 실행했다(`check40b-tier/`). 이 기능 fixture는 QEMU 생성과 image/trace 입력만 작은 로컬 자료로 대체하고, production replay/CPU·mincore worker/daemon 수명/추출/parser/report를 그대로 실행한다. network는 쓰지 않고 offload engine만 host CPU로 강제해 DSA device를 열지 않는다.

기존 wire LE 24/24/48 byte, CID 2/port 9407, share/GPA 검증, DSA close/drain 후 CPU fallback 및 불명확한 응답의 guest destination quarantine은 유지한다. daemon은 진행 중 강제 종료/reset하지 않는다. 기존 `kvm-dsa-smoke.sh`는 39 계열 root operator용이며 40 세션에서는 실행하지 않는다. 40에서 sudo/module/KVM/DAX/DSA device/host sysfs 쓰기/host NUMA1/push는 수행하지 않는다.

## 47c. 여러 VM: 공유 daemon과 실행기

`fleetvm.py`는 VM마다 실제 SWE trace 하나를 재생한다. 기본 조건은 공유 daemon을 쓰는 E2다. QEMU는 두 memfd를 `prealloc=off`로 열고, guest는 비운 node 1 페이지를 4 KiB 단위로 반납한다. host에는 epoll 요청 스레드와 dedicated DSA WQ가 하나씩 있다. daemon은 COPY와 DISCARD를 기본 1 MiB씩 나눠 VM들을 순회하고, 여러 VM의 복사 descriptor를 한 batch에 담는다. QEMU는 peer CID와 port로, Firecracker는 VM별 Unix listener로 식별한다. 등록할 때 넘긴 fd와 영역이 VM의 접근 범위를 정한다. [등록·정책·drain API](DAEMON_API.md)

이미 실행 중인 host daemon에 개인 tier 실행을 붙일 때는 tier의 `--shared-control PATH --shared-log FILE`에 제어 socket과 daemon의 `--log` 파일을 지정한다. tier는 해당 VM을 등록하고 종료 시 unregister의 최종 통계와 로그를 받아 기존 결과 형식으로 쓴다.

bud05의 47c worktree에서 다음 명령으로 TCG 기능 시험을 재현할 수 있다. `--out`은 새 디렉터리여야 한다. 실행기가 공유 quiet lock을 잡는다. 빌드에는 C++17과 Boost.JSON 헤더가 필요하다.

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/47c
big=/Serverless/agent-sandbox-cxl/wt47/47c
mkdir -p "$big/build"
test -e experiments/pv-demote/.local || ln -s "$big/build" experiments/pv-demote/.local
prefix=(nice -n 19 taskset -c 6-8,70-72 numactl --membind=0)
"${prefix[@]}" make -C experiments/pv-demote fleet check-fleet
"${prefix[@]}" python3 experiments/pv-demote/fleetvm.py --k 3 --tcg --traces tiny \
    --cpus 6-8,70-72 --vcpus 2 --vm-mib 512 --cxl-mib 256 --upper-gib 1 \
    --stagger-s .01 --tuned --quantum-kib 4 --align-first-demote \
    --out "$big/tcg-$(date -u +%Y%m%dT%H%M%S)"
```

- **Trace와 시간**. `--list-traces`는 trace와 준비된 rootfs의 경로, 과거 CPU 측정값을 출력한다. 기본 묶음은 pv40의 무거운 세션과 core-trace의 가벼운 세션을 번갈아 배치한다. hugo부터 시작하고 seed 47을 사용한다. 모든 guest가 준비된 뒤 시작을 최대 5초 엇갈리게 한다. 기록된 명령 간 대기의 기본 상한은 20초다. `--traces`, `--stagger-s`, `--gap-cap`, `--seed`로 바꿀 수 있다. tier.py는 지정된 44 사본에서 47c의 개인 경로로 복사해 패치를 적용한다. [tier 패치](tier-ratio-47c.patch)
- **CPU와 용량**. 기본은 VM당 4 vCPU로 전체 host CPU 집합을 공유한다. `--pinned`는 vCPU마다 host CPU 하나를 배정한다. KVM에서 guest 총 RAM은 trace별 기준값이고, 그중 VM당 기본 768 MiB가 host node 2에 있다. 실행 직전 요청 합계가 node 2의 MemFree를 넘으면 manifest에 사유를 기록하고 시작을 거부한다. TCG는 두 guest node 모두 host node 0에 만든다.
- **비교 조건**. `--mode shared`가 기본이다. `--mode legacy`는 VM별 daemon을 사용하며 KVM에서 첫 VM만 DSA를 연다. `--mode dram`은 같은 trace 묶음의 명령 시간 기준을 구한다. E2의 기본 headroom은 VM당 32 MiB, pressure hold는 1000 ms다. `--tuned`는 headroom을 8 MiB로 줄이고 `--reuse-populated`와 `--priority`를 켠다. 각각 따로 시험할 수 있고 `--headroom-mib`와 `--pressure-hold-ms`로 값을 정할 수 있다.
- **populate와 경합**. 재사용 플래그는 현재 VM이 이미 쓰기 가능하게 만든 CXL memfd 페이지를 기록해 중복 populate를 생략한다. DISCARD가 그 기록을 지운다. devdax는 기존 extent에 복사하며 반납 때 DSA MEMFILL로 scrub한다. 우선순위 플래그는 다음 명령 시각이 지난 VM을 먼저 서비스하고 한 라운드에 최대 두 quantum을 준다. `--align-first-demote`는 첫 step 끝을 맞춰 경합을 재현하는 시험 옵션이다.
- **출력**. `vm-*/result.json`은 tier 결과다. `manifest.json`은 trace·이미지·배치·실제 시작·완료를 기록하고 `host.jsonl`은 1초마다 host, daemon, QEMU, vCPU CPU tick과 node 0·2 사용량, VM별 DSA 대기를 기록한다. `pvcopyd.jsonl`에는 요청별 CPU·대기, `vm-*/daemon-stats.json`에는 공유 daemon의 drain 시점 누계가 있다. `fleetreport.py CAMPAIGN --out CAMPAIGN/analysis`는 host 합계, VM별 비용, 무거운 명령별 tax를 각각 CSV로 쓴다. [실행기](fleetvm.py) · [분석기](fleetreport.py)

Claude의 bud05 root 실측은 아래 명령으로 실행한다. K=1·4·8에서 공유 E2와 대응하는 DRAM을 돌리고 K=8에서 VM별 daemon, 공유 E2의 다듬기 on/off를 비교한다. 결과는 `/Serverless/agent-sandbox-cxl/wt47/47c/runs/` 아래에 쌓인다. [TCG 측정과 지표 정의](../../.codex-runs/47c.report.md)

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/47c
bash .codex-runs/47c/root-run.sh --cpus 16-31 --cxl-mib 768 --seed 47
```

## 47b. node 0 잔여 page의 host 이동(방법 1)

`E2-hm1`과 `E2-hm1s`는 E2의 lazy memfd, node 0 floor −1, node 1 balloon과 COPY를 쓴다. 선택한 명령의 gap이 지난 뒤 같은 `demote_all 0 1 0`을 한 번 호출한다. hm1s는 이어서 node 0의 dentry와 inode를 회수한다. guest가 bitmap을 게시하면 host가 QMP로 VM을 멈추고, m0의 선택된 상주 backing을 `move_pages`로 host node 2에 옮긴다. GPA와 memfd offset은 유지된다. 재개하고 명령을 풀면 임시 worker가 같은 집합을 host node 0으로 되돌린다. 다음 hand-off와 VM 종료에서만 이전 worker를 기다린다.

| 조건 또는 옵션 | 동작 |
|---|---|
| E2 | 기존대로 매 명령 종료 시 guest demote |
| E2-hm1 / E2-hm1s | 선택 경계 직전 guest demote, 필요시 축소, bitmap, 정지 이동, 재개와 background 복귀 |
| `--handoff-at heavy --heavy-idx 1,4` | 0부터 센 명령 1과 4 직전. heavy가 기본이며 실측 스크립트는 같은 캠페인의 DRAM 명령 CPU ≥ 1 core-s에서 목록을 만든다 |
| `--handoff-at N` | N번째 명령마다. N=2이면 index 1, 3, 5 직전. 일치하는 명령이 없는 VM의 hand-off는 0회 |
| `--nokaslr` | 비교하는 모든 VM에서 부팅 kernel image 위치를 고정한다 |

**47d가 사용하는 guest ABI.** base42e에 `0010-node0-handoff-bitmap.patch`를 적용한다. `/sys/kernel/mm/pv_handoff/prepare`에 `0` 또는 `1`(slab 축소)을 동기 write한 뒤 같은 파일에서 공백으로 구분한 `key=value` 한 줄을 읽는다. sysfs를 택해 QEMU와 Firecracker의 기존 guest 제어 채널로 이 한 줄만 전달하며 `pvcp.h`의 COPY·balloon 프로토콜을 공유한다.

- `version=1 gen=G bitmap_gpa=A base_pfn=P nbits=N bytes=B`. host는 guest node 1의 GPA A부터 B=⌈N/8⌉바이트를 읽는다. byte `i/8`의 하위부터 `i%8`번째 bit가 1이면 GPA는 `(P+i)*4096`이다. 주소는 VM별 memslot에서 변환한다. VM별 요청을 직렬화하고 다음 write 전에 해당 세대의 bitmap을 소비한다. 첫 write 전에 read하면 `ENODATA`다.
- `ram_pages`는 memblock 폐기 전에 기억한 node 0 RAM이다. BIOS·PCI hole을 건너뛰며 boot 예약 RAM, kernel image와 struct page의 실제 backing을 포함한다. 각 zone의 PCP를 drain한 뒤 zone lock 아래 전체 buddy 블록을 지운다. 이후 다시 PCP로 풀린 page는 보수적으로 포함될 수 있다. boot RAM 구성이 hotplug로 바뀌면 새 요청은 `ESTALE`이다.
- `pages`는 set bit 수, `chunks`는 서로 다른 `GPA >> 21` 수다. `slab pgtable stack reserved other`의 합이 pages다. reserved가 우선하며 stack은 살아 있는 thread와 idle task의 stack PFN을 대조한다. 해제되어 캐시된 stack과 별도 IRQ stack 등은 other에 남을 수 있다.
- `sreclaim_before/after`는 node 0의 SReclaimable을 4 KiB page로 센 값이다. `dentries/inodes`는 슈퍼블록별 VFS shrinker의 node 0 LRU에서 격리한 객체 수다. memcg별 sublist도 순회한다. `shrink_ns/scan_ns`는 경과시간, `shrink_cpu_ns/scan_cpu_ns`는 요청 task의 CPU 시간이다. shrink wall에는 지연 해제의 RCU 대기가 들어간다.

**실제 hand-off의 마지막 쓰기 수집.** 47d VMM은 guest에 prepare를 보내기 **전** node 0의 모든 RAM memslot에 `KVM_MEM_LOG_DIRTY_PAGES`를 켜고, 기존 dirty log를 수집·초기화해 추적을 재무장한다. manual protect 모드에서는 `KVM_CLEAR_DIRTY_LOG`까지 완료한 뒤 요청한다. 이때부터 vCPU의 쓰기를 누적한다. VMM의 virtio 쓰기, vhost의 logged writes, pvcopyd/DSA의 destination GPA도 같은 세대의 별도 dirty 집합에 기록한다. [KVM dirty log ABI](https://docs.kernel.org/virt/kvm/api.html#kvm-get-dirty-log) · [manual protect](https://docs.kernel.org/virt/kvm/api.html#kvm-cap-manual-dirty-log-protect2)

47d는 게시된 bitmap의 set bit를 먼저 복사할 수 있다. 마지막에는 vCPU를 모두 exit시키고 장치와 daemon의 새 작업을 차단한 뒤 진행 중인 DMA·COPY·DISCARD 완료를 기다린다. memslot별 최종 dirty bit를 GPA로 변환하고 소프트웨어 dirty 집합과 합친다. 초기 bitmap 밖의 새 page도 home을 확보해 복사하며 이미 복사한 dirty page도 다시 읽는다. 2 MiB home은 합집합에 해당하는 chunk를 최종 상태로 완성하고 DSA 완료와 필요한 flush 후 homes table을 넘긴다. 공유 전 새 home의 미사용 바이트는 0으로 초기화한다. QEMU proxy는 한 호스트의 동일 shmem을 계속 사용한다. proxy의 정지 시간에는 두 호스트의 dirty 재복사와 FC home 설치 비용이 들어가지 않는다.

**관측.** `result.json → handoff.events`와 `handoff-IDX.bin`이 원자료다. set bit 중 실제 backing이 있는 page만 제출하며 `SEEK_DATA`로 sparse hole과 swap entry를 구분한다. 출발·복귀 각각의 4 KiB 위치를 재조회하고 `numa_maps`와 대조한다. 출발 때는 멈춘 m0의 N2 증가량까지 확인한다. `pvmem.py RUN --out ANALYSIS`의 `handoffs.csv`가 hand-off 한 번당 page 종류별 수, MiB, ms, core-s, 명령의 DRAM 대비 지연, 복귀와 명령 구간별 VM `pf_fixed`, DSA 추정을 낸다.

실측은 4 KiB shmem과 권한 있는 MOVE_ALL을 사용한다. 비특권 TCG에서는 정지 중 CPU daemon이 자기 MAP_SHARED PTE를 해제한 뒤 host가 MOVE를 쓴다. TCG 정지 시간에는 선택한 전체 바이트의 전후 SHA-256 검사가 포함된다. 복귀 후에는 node 0에 실린 kernel rodata page의 해시와 guest 작업 파일의 내용도 검사한다. [TCG 결과와 실측 명령](../../.codex-runs/47b.report.md)

## 47e

명령 끝의 `demote_all`과 실행 중 NUMA hint fault 승격을 각각 전환할 수 있다. 기본값은 PFN 순회와 동기 승격이다. 두 기능은 Linux 6.12.119의 0001–0008 위에 적용하며 47b의 0010도 두 패치 앞에 적용할 수 있다. [0011 LRU scan](kernel/0011-mm-demote-lru-scan.patch) · [0012 hint promotion](kernel/0012-mm-batch-numa-hint-promotion.patch)

### node 0 후보와 경계 계수

`/sys/module/page_idle/parameters/demote_lru`에 1을 쓰면 각 memcg에서 출발 node의 active/inactive anon·file 목록과 MGLRU generation 목록을 순회한다. 6.12에서 mlock된 unevictable folio는 목록에 연결되지 않으므로 LRU에 드나들 때 별도 색인에 기록한다. 시험은 보통의 node 0 → 1 명령인 `echo '0 1 0' > /sys/kernel/mm/page_idle/demote_all`을 그대로 쓴다.

후보는 folio head PFN으로 잠시 저장한다. 실제 처리 때 원래의 LRU·node·head 검사를 다시 거친다. mapped file과 THP의 migration, `drop_clean=1`일 때 깨끗하고 unmapped인 파일 folio의 eviction, isolate 실패와 추가 참조가 있는 페이지의 반환은 0002와 0005 경로가 맡는다. 임시 PFN 배열은 LRU 사용량에 따라 자라며 각 memcg 목록을 복사하는 동안 해당 LRU lock을 잡는다.

| guest 파일 | 한 번의 읽기가 돌려주는 값 |
|---|---|
| `/sys/kernel/mm/page_idle/demote_all` | 직전 호출의 scanned, isolated, migrated, failed, dropped (4 KiB page), kernel wall (ns), PV 요청 수, bytes, host wall·CPU (ns), fallback page |
| `/sys/kernel/mm/page_idle/demote_scan_work` | 직전 호출에서 검사한 PFN 수, 목록에서 방문한 head 수. LRU 모드에서는 첫 값이 재검사한 후보 수다. 배열을 늘려 다시 순회하면 방문 수에 포함한다. |
| `/sys/kernel/mm/page_idle/demote_compare` | node 0에서 두 선택기가 공통으로 찾은 head 수, PFN에만 있는 수, LRU에만 있는 수. 정지한 workload의 검증용으로 읽으면 완전한 PFN 순회를 한 번 수행한다. |

### 비동기 hint promotion

`/sys/kernel/mm/pv_promote/` 아래에서 설정한다. PTE와 THP PMD fault는 커널의 hotness·rate limit과 isolate 검사를 거친 뒤 원래 매핑을 복구하고 돌아간다. VM당 `kpromoted` 하나가 목적 node별 목록을 모아 `migrate_pages(MR_NUMA_MISPLACED)`로 넘긴다. 평소에는 잠들어 있다. node별 대기열은 8개 batch 분량으로 제한하며 마지막 THP를 통째로 받는다. 포화된 후보는 LRU로 돌려보내 이후 hint에서 다시 선택할 수 있다. 실제 이주가 시작된 뒤 같은 페이지를 다시 접근하면 커널의 migration PTE 대기가 적용된다.

| 파일 | 기본값 및 의미 |
|---|---|
| `enabled` | 0 동기, 1 비동기. 0으로 전환하거나 step의 demotion을 시작하면 앞서 수락한 작업을 비운다. |
| `batch_pages` | 64. 범위 1–512, 단위 4 KiB page. THP는 나누지 않고 한 번에 처리한다. |
| `delay_ms` | 2. 범위 0–1000 ms. 첫 enqueue부터 묶음을 채우기 위해 기다릴 시간이다. 이미 처리 중인 복사와 스케줄링 지연은 별도다. |
| `retries` | 1. 범위 0–8. 첫 호출에서 남은 folio만 한 tick 쉰 뒤 다시 시도한다. |
| `account` | 0. 1이면 동기 기준 조건에서도 slow-tier hint fault의 task CPU를 잰다. 비동기를 켜면 자동 계측한다. |
| `stats` | 누적 slow-tier fault 수, queued·skipped·moved·failed·pending page, batch 호출 수, 그중 재시도 수, 승격용 PV COPY 요청 수, kthread CPU ns, fault task CPU ns 순서다. pending은 처리 중인 page를 포함한다. |

승격 성공은 실제 migration 시 소유 memcg와 목적 node의 `pgpromote_success`에 반영한다. PV copy를 켠 E2에서는 0001의 COPY v1이 source GPA, destination GPA, byte 길이를 전달한다. 기존 pvcopyd와 47c 공유 daemon이 같은 frame을 받는다. 후보 집합과 내용은 `tcg-check.py disabled --scan lru`, 지연 중 쓰기와 실제 승격은 `tcg-check.py daemon --scan lru --hint-promote`로 검증한다. `--hint-promote sync`는 동기 기준, `--hint-promote retry`는 한 페이지의 추가 참조를 유지한 재시도 시험이다.

### bud05 재현

worktree 루트에서 실행한다. `single`은 bat·hugo·druid를 순서대로, `fleet`은 47c 실행기로 기본 3개 VM을 함께 돌린다. 양쪽 모두 DRAM 기준과 E2, E2-scan, E2-promote, E2-both를 실행한다. 단일·다중 VM의 trace별 총 RAM과 CXL 크기를 맞췄다. 게스트당 CXL 기본값은 1536 MiB다. `tiny`와 `tiny-fleet`은 일반 계정에서 TCG와 host node 0의 CPU 복사로 실행한다. [측정 스크립트](../../.codex-runs/47e/root-run.sh)

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/47e
sudo -n ./.codex-runs/47e/root-run.sh single
sudo -n ./.codex-runs/47e/root-run.sh fleet
```

결과는 `/Serverless/agent-sandbox-cxl/wt47/47e/runs/`의 새 하위 디렉터리에 쓴다. `metrics.csv`의 demotion wall, QEMU vCPU schedstat, 승격 page와 fault·kthread CPU, daemon CPU, DRAM 대비 heavy tax의 정의와 이번 TCG 수치는 보고서에 있다. [47e 실험 보고서](../../.codex-runs/47e.report.md)
