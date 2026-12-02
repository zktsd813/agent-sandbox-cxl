# Host memory daemon

`pvcopyd-fleet` serves all registered VMs on one host. Its event loop validates and schedules
guest copy, discard and budget requests. Copy rounds share a dedicated DSA work queue or use
the CPU engine. Discards run on a separate worker and merge adjacent hole-punch ranges.
`pvcopy-core.c` handles mapping and copy primitives, `pvcp.h` defines the guest wire format,
and `daemon_client.py` sends host control requests. `e2-clone-copy.h` handles template copies.

The daemon starts at nice −10. The discard worker inherits that value. Set `PVCP_NICE` to an
absolute nice value and `PVCP_DISCARD_NICE` to a relative adjustment. The implicit default uses
the inherited priority if the process lacks permission to raise it. The live runner normally
starts vCPUs at nice 0.

Build the daemon with `scripts/build.sh native`. Run the CPU-only unit tests with
`make -C host/daemon OUT=/path/to/build/native check`.

## Control API v1

Start one host process with `pvcopyd-fleet --control /run/pvcopyd.sock --engine dsa --wq /dev/dsa/wq0.0`. The default control path is `/run/pvcopyd.sock`. A private absolute path under a run directory or /tmp works too. The daemon creates the Unix SOCK_STREAM listener (0600). Use one connection per operation. Send one UTF-8 JSON object followed by LF and read one JSON object followed by LF. All numbers below are JSON integers. Byte counts, nanoseconds and 4 KiB page counts are unsigned. Maximum control request size is 64 KiB, including LF.

## Register

```json
{"op":"register","vm":"fc-7","guest":{"transport":"firecracker","uds_path":"/tmp/fc7.vsock","port":9407,"cid":77},"regions":[{"gpa":0,"size":536870912,"node":0,"fd":0,"fd_offset":0,"backing":"memfd"},{"gpa":4294967296,"size":536870912,"node":1,"fd":1,"fd_offset":2097152,"backing":"devdax"}],"policy":{"headroom_pages":8192}}
```

* For QEMU use `"guest":{"transport":"vsock","cid":77,"port":9407}`. CID must be unique among live QEMU VMs (3 through 4294967294). The daemon binds the registered port on AF_VSOCK and checks **both** peer CID and listener port on accept. Clients may share a port. For Firecracker the daemon listens on the literal path `<uds_path>_<decimal port>`. The connection carries guest PVCP bytes immediately. CID is optional for Firecracker (default 0 for accounting). Keep the VM id and UDS unique. Ports are 1 through 4294967294. Neither transport changes guest pvcp.h v1.
* `vm` is a nonempty string identifier chosen by the VMM. Supply 1–128 regions. `node` is the guest NUMA node (0–7). GPA, size and fd_offset are in bytes, aligned to 4096. Give devdax slices supported by the device's mmap alignment. Regions cannot overlap in guest space or alias the same backing byte range, including across registered VMs. Each PVCP operand fits inside one registered region. COPY supports page-aligned entries through 2 MiB and validates all source/destination overlaps before its first write. DISCARD can span more bytes within a region. Reuse a pool fd with disjoint offsets. Keep backing extent and ownership stable until unregister acknowledges.
* Attach the open read/write backend fds as one SOL_SOCKET/SCM_RIGHTS message on the **first** sendmsg of the line. `fd` is the zero-based index in that array. Several regions may reference one index. QEMU's harness opens the shared memfd via /proc/PID/fd after QMP FlatView discovery. Firecracker sends its existing backing fds. Registration duplicates ownership in the daemon. The sender may close its sent copies after sendmsg. The daemon keeps its maps and descriptors until drain, or rolls back all of them on register failure.
* Optional `policy.headroom_pages` sets the guest node 1 free target (default 8192, 32 MiB). Node 0 starts in guest control. Guest pressure_hold defaults to 1000 ms and is a guest knob. Memfd DISCARD punches a hole. The discard worker zeroes raw devdax ranges with non-temporal CPU stores and fences before acknowledgment. The pool owner manages extent release. Registering a DAX mapping for DSA requests SVA translations for the existing extent. It does not allocate sparse shmem pages. Memfd populate caching only concerns daemon-side write translations. The caller must route backing invalidations through DISCARD while that cache is enabled.

Firecracker's sparse RAM fd uses `"backing":"memfd"` and implements synchronous PUNCH_HOLE in e2pool. The mapper groups adjacent returned 4 KiB slots (up to 2 MiB), sleeps for the shared idxd kernel WQ completion, then flushes the local cache range before publishing the slots. The existing DISCARD reply covers the whole operation. The kernel WQ uses DMAengine MEMMOVE from one read-only zero buffer. CPU memset handles unavailable DMA and terminal errors. QEMU shmem continues to use filesystem hole punching. Both VMMs launch the same `pvcopyd-fleet` executable.

A successful register returns `ok: true`, the registration `generation` and `control_cpu_ns` after maps and the listener are ready. Resume the guest after this reply. Firecracker can pass `parked: true` and an extra eventfd to gate guest I/O until it activates the prepared worker.

## Control operations

| Request | Use |
|---|---|
| `clone_pages` with `vm`, image and RAM fds | Copy a packed template into a drained VM's RAM. |
| `copy_homes` with `vm`, `src`, `dst`, `bytes` and one RAM fd | Copy mapper-prepared DRAM pages into CXL homes for a drained VM. Offsets and length use 4 KiB alignment and each call serves up to 4 MiB. |
| `disk_restore_dram` with `vm` and `pages` | Reserve up to the requested number of pages against the shared budget. The reply returns the granted `pages` and `control_cpu_ns`. Send zero to release a booking. |

Use `--dram-budget-mib` to share a node-0 budget across VMs. The daemon answers guest SYNC
reports with hold targets and demand grants. The budget low mark, grant chunk and headroom
are configurable in MiB. `PVCP_BUDGET_ACCOUNT=guest` uses guest reports.
`PVCP_BUDGET_ACCOUNT=backed` accounts for the mapper's live backed pages. Booked disk restores
and pending grants reduce available room.

A grant the budget would deny is issued anyway when the VM's CXL node has less room
(free plus balloon-held pages) than `--budget-starve-mib` (default one grant chunk, 0 turns it
off). Without it a VM whose CXL node is full stalls in guest reclaim. These grants are logged
as `budget_starved_grant` and counted in `budget_starved_grants`; they can push the charge
above the budget.

## Policy, stats and hand-off

| Request | Successful response and effect |
|---|---|
| `{"op":"set","vm":"fc-7","node":1,"pages":128}` | `{"ok":true}`. The next guest SYNC receives this absolute held-page target. |
| `{"op":"headroom","vm":"fc-7","node":1,"pages":8192}` | `{"ok":true}`. Target is held + max(0, free − pages). |
| `{"op":"clear","vm":"fc-7","node":1}` | `{"ok":true}`. Return this node to guest control on next SYNC. |
| `{"op":"get","vm":"fc-7"}` | `{"ok":true,"nodes":[...]}`. Each row has node, mode (none/set/headroom), pages (rule), free, held, total and target, all in pages. Free/held/total reflect the most recent SYNC. |
| `{"op":"deadline","vm":"fc-7","at_ns":123456789}` | `{"ok":true}`. Optional host CLOCK_MONOTONIC deadline for the next command. Zero clears it. With --priority, a due VM can lead the next round and gets up to two quanta. |
| `{"op":"stats","vm":"fc-7"}` | `{"ok":true,"stats":{...}}` for this registration. |
| `{"op":"stats"}` | `{"ok":true,"daemon_cpu_ns":123,"waiting_vms":0,"vms":{...}}`. The vms object is keyed by registered VM id. |
| `{"op":"unregister","vm":"fc-7"}` | `{"ok":true,"stats":{...}}` with final counters. The id, backing ranges and listener can now be reused. |

Drain boundary is the moment the event loop processes unregister. Quiesce guest producers first. Every complete PVCP frame already admitted to the request queue finishes, including pending chunks, hardware completion or fallback, and its response write (or peer disconnect). A partial frame or unread socket bytes do not constitute admission. The daemon stops admitting frames for that VM, closes its streams, drops its mapping/fd references and removes its Firecracker listener before replying on the control socket. Work for other VMs continues. A disconnected control caller still initiates drain if its request was accepted. For cross-host hand-off the VMM applies its cache write-back and ownership transfer after this local fence. For disk suspend, `snapshot_residency: true` on unregister adds a `resident` field. Each hex digit encodes four pages in dense RAM-file order, with the first page in the low bit. Firecracker unions it with its own mapping residency.

Per-VM stats include `requests` (completed frames including errors), `copy_requests`, `discard_requests`, `sync_requests`, `errors`, `copy_bytes`, `discard_bytes`, `wall_ns` (sum from admission through service completion), `cpu_ns` (request work on the daemon thread), `queue_wait_ns` (ready but not being serviced, including between quanta), `dsa_wait_ns` (attributed submission/completion wall), and `pending` (admitted unfinished requests). Mixed-copy engine time is charged in proportion to bytes; divide CPU nanoseconds by 1e9 for core-seconds. Global daemon_cpu_ns measures the event-loop thread's CPU clock and includes control, transport and scheduler overhead. Waiting_vms counts distinct VMs with queued work at the snapshot.

The global snapshot also contains cumulative `queue_wait_ns`, `copy_queue_wait_ns` and `dsa_wait_ns`, including retired VMs. `copy_waiting_vms` counts current ready VMs with a COPY at the head, `max_waiting_vms` is the observed peak for all ops, `mixed_rounds` counts CPU or DSA calls serving multiple VMs and `mixed_dsa_batches` counts successful hardware batches with multiple owners. Additional per-VM counters include `copy_queue_wait_ns`, `max_queue_wait_ns` (largest per-frame ready-queue wait), `urgent_quanta` (due selections), `mixed_rounds`, `fallback`, `populate_bytes`, `reuse_bytes`, `populate_ns`, `punch_ns`, `populate_cpu_ns` and `punch_cpu_ns`. Populate bytes count successfully advised destination bytes. Reuse bytes count known writable memfd bytes skipped by --reuse-populated. The CPU counters include range sorting and the syscall.

Errors use `{"ok":false,"error":"EINVAL","message":"..."}`. Codes include EINVAL (malformed, missing field, range, invalid fd or backing), EEXIST (id/CID, overlapping backing or listener conflict), ENOENT (unknown VM), EBUSY (VM draining) and EIO (OS operation failed). A failed registration exposes no guest endpoint or region. Binary guest errors keep the original PVCP status (1 invalid, 2 operation failed).

The TCG harness can send `{"op":"tcg-drop-ptes","vm":"ID"}` after stopping that VM. The CPU engine releases its node 0 memfd PTEs with MADV_DONTNEED so unprivileged move_pages can migrate the shared backing. The VM's memory contents and registration survive. An unfinished request for this VM returns EBUSY.
