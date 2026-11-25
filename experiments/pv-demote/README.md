# Guest migration copy offload

Apply `kernel/0001-mm-pv-copy-batched-vsock.patch`, then
`kernel/0002-mm-page-idle-demote-all.patch` to the tier-ratio Linux 6.12.119
source **after its existing page_idle turn patch**. The existing `turn` API is
preserved. The fixed ABI is `.codex-runs/39-PLAN.md` in the main worktree.

`migrate_pages_batch()` pre-copies after source unmapping and the batched TLB
flush. Eligible folios use `migrate_folio`, `filemap_migrate_folio`, or
`buffer_migrate_folio`; anonymous memory, shmem and ordinary ext4 page cache
are supported. Buffer-backed folios retain all buffer locks through copy and
mapping transfer. A failed move releases those locks and retries with CPU copy.
Custom callbacks and `buffer_migrate_folio_norefs`,
writeback, extra references/pins and folios larger than 2 MiB keep the normal
CPU path. Adjacent source and destination ranges coalesce in either direction;
each request has at most 1,024 entries, each at most 2 MiB.

The client connects to AF_VSOCK host CID 2, default port 9407. Set another port
with `pv_copy.port=PORT`. The wire structs are little-endian, 24-byte header,
24-byte entries and 48-byte response. Status 0 requires matching magic,
version, sequence, completed-entry count and byte count. Status 1/2 invokes the
original guest CPU copy for the whole request, including any partial host copy.
The host must finish/drain all writes before sending a response.

Socket I/O runs in a kernel worker. The migration task sleeps on a completion;
user signals cannot abandon an in-flight request. There is no response timeout
because timing out cannot cancel host DMA. A stopped host therefore stalls the
migration until it replies or disconnects. On transport/protocol failure after
submission, old destination folios are quarantined until VM shutdown and fresh
destinations use the CPU path. Late host writes cannot corrupt published or
reused pages. If replacement allocation fails, the source is restored and
reported as failed. Quarantine consumes guest RAM; the kernel emits a
rate-limited `pv_copy: quarantined ...` message. Connection refusal before
submission and valid error responses do not quarantine pages.

Configure the copied tier-ratio build with:

```sh
scripts/config --file "$BUILD/.config" -e VSOCKETS -e VIRTIO_VSOCKETS \
  -d VSOCKETS_DIAG -d VSOCKETS_LOOPBACK
make O="$BUILD" olddefconfig
nice -n 19 taskset -c 24-31 numactl --membind=0 make O="$BUILD" -j4 bzImage
```

The delivered `.local/39a/out/config` includes the existing config and normal
VSOCKETS dependencies. See the report for the complete config diff and hashes.

## Guest controls

```sh
echo 0x100 > /sys/kernel/mm/pv_copy/reasons   # BIT(MR_DEMOTION), default
echo 1 > /sys/kernel/mm/pv_copy/enabled      # default disabled
echo '0 1 0' > /sys/kernel/mm/page_idle/demote_all
cat /sys/kernel/mm/page_idle/demote_all
cat /sys/kernel/mm/pv_copy/stats
```

`demote_all` reads one line of base-page counts and nanoseconds:

```text
scanned isolated migrated failed dropped kernel_ns pv_requests pv_bytes pv_host_wall_ns pv_host_cpu_ns fallback_pages
```

It scans the source node's PFNs once, selects all LRU folios regardless of age,
active/inactive/unevictable state or memory cgroup, and completes synchronous
migration in bounded chunks. `failed = scanned - migrated - dropped`, including
isolation failures. Concurrent allocations/access can leave pages behind; this
is a best-effort scan, not a stop-the-world snapshot. `drop_clean=1` evicts clean,
unmapped file-cache folios using `mapping_evict_folio`; "unmapped" means no
userspace PTE mapping, while the folio still has a page-cache address_space.
Dirty, mapped, pinned and shmem folios are not discarded. Offload fields are
global counter deltas across the operation and can include concurrent migration.

`pv_copy/stats` uses the fixed field order:

```text
requests entries bytes host_wall_ns host_cpu_ns guest_wait_ns fallback_batches fallback_pages
```

`requests`, `entries`, `bytes` count attempts, including failed connections.
`fallback_pages` counts guest CPU fallback after a host request attempt; ordinary
CPU-only/custom-callback migration is excluded. Host times sum valid responses.

## Replay integration

Compile `trx3.c` statically and install as `/job/trx`. The new command is:

```sh
/job/trx demote-all IDX FROM TO DROP_CLEAN OUT.tsv
```

It appends `idx from to drop_clean`, the eleven kernel fields, and guest wall
nanoseconds, separated by tabs. Stdout is wall seconds, like `trx turn`; failures
return nonzero. Existing sample/run/snap/turn commands retain their interfaces.

`tier-init3.sh` and `tier-init3.patch` are a proposed replacement/diff for
`tier-init2.sh`; no tier-ratio-owned file was modified. A job file `demote-all`
containing `0 1 0` enables step-end demotion and takes precedence over `turnend`.
Optional `pv-copy` contains `ENABLED REASONS`, e.g. `1 0x100`. Init records
`out/demote-all.tsv`, subtracts demotion wall time from the next LLM wait, and
writes final `out/pv-copy-stats.txt`. The harness must use a shared QEMU memory
backend and pass its actual GPA/backing ranges to the host daemon.

## TCG checks

`guest-check.c` writes known patterns to anon, shmem page cache and an ext4 mmap;
checks every byte and every page's node with `move_pages`; logs `numa_maps`;
exercises legacy `turn`, invalid sysfs inputs, trx3, and clean-file eviction plus
readback. `tcg-check.py` builds a minimal initramfs, boots QEMU with **TCG only**,
two HMAT nodes (both backed by host NUMA 0), shared memfd memory and
`vhost-vsock-pci`, and serves the fixed protocol in Python. It discovers actual
RAM ranges using QMP `info mtree -f` and maps QEMU's memfds through `/proc/PID/fd`.
Host copies complete and are checked before status 0. Responses are deliberately
fragmented to exercise short reads.

```sh
nice -n 19 taskset -c 24-31 numactl --membind=0 \
  cc -O2 -Wall -Wextra -Werror -static trx3.c -o ../../.local/39a/out/trx3
# Compile guest-check.c with the same flags; run from the worktree root:
nice -n 19 taskset -c 24-31 numactl --membind=0 \
  python3 experiments/pv-demote/tcg-check.py cpu
```

Modes: `disabled`, `cpu`, `status2` (partial host write then error), `absent`,
`reconnect` (close after each successful response), `disconnect` (close without
response then write poison to abandoned destinations, exercising quarantine).
`--huge` additionally verifies 4 MiB of anonymous THPs and 2 MiB wire entries.
Evidence is under `.local/39a/tcg-MODE/`; timings are functional TCG checks,
not hardware performance measurements. Production host DSA is task 39b.
