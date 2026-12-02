# Firecracker runner

The replay harness sends VM commands and placement decisions to one `e2_host.py`
agent on each host. The agent owns Firecracker workers and their memory fds. Pool
VMs use guest NUMA node 0 as the fast tier and node 1 as a CPU-less CXL tier.
HMAT describes node 1 as slower memory when enabled. The sparse RAM mapper
allocates 4 KiB CXL homes on demand. A 2 MiB node-0 chunk can use local DRAM.
Firecracker and the copy daemon share the same RAM fd and use dense file offsets
across the guest MMIO hole. Guest method 1 puts node 0 at the low end.
Method 2 puts boot memory in node 1 below the movable node 0.

Both hosts map the pool at the same physical addresses. A 64 GiB pool has one
2 GiB metadata lane and 31 data lanes of the same size. VM metadata contains the
EPT allocation, ownership marker, slot table, change bits and hand-off mailbox.
The slot table maps dense guest page offsets to CXL homes. VMM objects, VMCS,
PML buffers and vCPU threads live in local host DRAM.

## Modules

| Module | Role |
|---|---|
| `e2_host.py` | Runs host stdio RPC, Firecracker, guest commands, the fleet daemon and the CXL pressure guard. Manages suspend, restore and hand-off endpoints. |
| `e2_start.py` | Builds pre-mount templates, launches and binds workers, fills snapshot RAM, and manages warm and receiver pools. |
| `e2_cpus.py` | Selects online CPUs on the requested host NUMA node within the caller's affinity and binds memory to that node. |
| `e2_lanes.py` | Checks lane geometry and prepares or restores the selected DAX devices for the operator. |
| `e2_memlog.py` | Collects guest memory records and writes replay samples. |
| `metal.py` | Runs direct-mapped bare-metal EPT trials. Provides planning, dry runs, host setup, physical trials, suites and peer agents. |
| `handoff_bench.py` | Provides the common controller and sandbox records for bare-metal hand-off trials. |
| `ept_adopt.py` | Selects 2 MiB chunks for bare-metal promotion and demotion trials. |
| `metal_report.py` | Summarizes bare-metal trial results and checks reported transitions. |
| `experiment_sources.py` | Records the repository revision and source paths used by a run. |

The fleet entry point is `harness/experiment.py fc-e2`. Use `scripts/root-run.sh`
for local physical runs and `scripts/root-run-two-host.sh` for two-host replay.
The bare-metal entry point is `runner/metal.py`. Build and prepare the
corresponding bundle before running an experiment. [Build and run guide](../scripts/README.md)

## Replay modes

- `--one-host` runs a local fleet. A two-host run supports static, forced and
  load-based placement at command boundaries. Choose `--handoff-link direct`
  for peer transfer or `controller` to relay the packet through the harness.
- `--start boot` boots a new worker. `--start restore` uses a pre-mount template
  keyed by guest shape and boot settings. Steady replay replaces finished
  sessions from the session library. `--receiver standby` prepares VM-specific
  receivers, `lazy` starts a receiver on demand, and `pool:K` keeps prepared
  receivers by shape. A receiver has local KVM and device state before import.
- `--boundary kernel` lets the guest kernel manage memory during replay.
  `step` acts at command boundaries. `step-budget` adds a shared DRAM budget.
  `idle-budget` delays demotion and `tiers` also suspends longer-idle pool
  VMs. The two demotion stages select colder pages first and remaining movable
  pages later. The window ends when the next command starts.
- `--tier-restore cxl` places restored pages in CXL. `dram` books available
  node-0 backing from the daemon and fills the rest from CXL capacity. With the
  pool guard enabled, startup and restore wait for CXL headroom, and pressure
  can suspend the longest-idle VM. Disk tiering uses static placement.
- `--memory dram` uses local memfd RAM. `snapshot-cache` and `snapshot-direct`
  are DRAM keep-alive comparisons with buffered and direct snapshot I/O.
- `metal.py` exercises EPT reuse with a direct DAX mapping, and `--baseline`
  uses the same worker path with a rebuilt local EPT. It can preclean dirty
  ranges, move selected chunks and measure CPU or DSA operations.

## Snapshot and control protocols

Host control uses newline-delimited JSON over stdio. Firecracker API requests
use a Unix socket. Guest commands and readiness use the guest console, and the
guest's paravirtual memory operations use PVCP over Firecracker vsock. Firecracker
registers the RAM fd and region bounds with the local daemon over a Unix control
socket using `SCM_RIGHTS`. [Daemon control and drain API](../host/daemon/README.md)

Pool disk suspend pauses vCPUs and drains PVCP and device I/O. Firecracker writes
device and vCPU state plus the union of resident VMM and daemon RAM ranges.
`image.json` maps the packed `memory.bin` to guest RAM offsets, including resident
zero pages. Holes remain unallocated. The runner starts asynchronous writeback
and releases the old process, backing and metadata. Restore creates a new
backing and reserves homes only for image extents. The mapper skips first-use
scrub for these full-page overwrites and still scrubs homes when they are
returned. Firecracker reads packed batches into DRAM and uses non-temporal
stores to populate RAM. It fences completed batches before publishing ownership
or starting guest and daemon work. The runner removes the image after the
restored guest answers. Capacity admission estimates simultaneous spill from
material RSS and available DRAM, CXL and disk space.

## Cross-host hand-off

1. The source prepares a dirty tracking boundary and can copy selected node-0
   pages ahead of the stop. The destination can prepare a worker, stage a slot
   table and invalidate homes from an earlier copy while the source runs.
2. The source pauses the guest, drains device work and gets the daemon's
   unregister acknowledgment. It combines KVM/PML, device and daemon writes
   with mapper changes. It revokes local DRAM aliases, copies remaining DRAM
   pages to the shared homes and completes any DMA before cache maintenance.
3. The source writes back changed CXL RAM lines and fences before publishing
   the slot table or delta. It releases the EPT after the vCPUs are stopped and
   writes back the used EPT range, including hardware A/D updates. After revoking
   mappings it publishes the release marker and hands over the semantic vCPU
   and device packet. The packet and shared metadata agree on VM identity, run,
   owner and epoch.
4. The destination checks those fields, claims the slots and invalidates its
   stale CXL cache lines before it can fault or run against those mappings.
   It invalidates the used EPT range before adoption. It installs local VMCS
   and device state and registers PVCP before resuming. Node-0 pages can be
   promoted on the destination after import.

CPU caches on the two hosts are non-coherent. Cached source data needs `clwb`
followed by a fence before a peer observes publication. The destination uses
`clflushopt` and waits for completion before reading shared data. The rule also
covers the ownership marker, metadata and mailbox. Each parallel cache worker
fences its own instructions before the parent proceeds. DMA completion must
precede write-back and publication. A slot copied while the guest runs can
change again, so the stopped dirty harvest and slot changes are applied before
the final release. A receiver may use full invalidation when history is
insufficient. The direct-mapped bare-metal mode can also invalidate after
retirement and use that local completion on its next import. The ownership
protocol relies on each agent accessing RAM only while its mappings are valid.

The restore benchmark uses anonymous memory and a warm buffered image. After
`scripts/build.sh test`, run the VMM test executable from
`$E2_BUILD_ROOT/fc/build/cargo_target/x86_64-unknown-linux-musl/release/deps`:

```sh
numactl --cpunodebind=0 --membind=0 ./vmm-TEST_ID pool_disk_restore_benchmark --ignored --nocapture
```

It reports medians for the old cached copy, the old copy with a model of CPU
first-use scrubbing, and the new staged non-temporal copy.
