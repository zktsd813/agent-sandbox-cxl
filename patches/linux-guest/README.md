# Linux guest kernel

The live kernel uses vanilla Linux **6.12.119**, the numbered patches below
in order, and `guest.config`. Firecracker exposes guest node 0 as DRAM with
vCPUs and node 1 as CPU-less CXL for pool VMs.

## Live patches

**0001 PV copy over vsock.** Guest init sets `/sys/kernel/mm/pv_copy/{enabled,reasons,bulk_pages,max_entries,inflight}` for demotion. The kernel sends PVCP v1 COPY batches to host CID 2 on port 9407, where `pvcopyd-fleet` offloads eligible copies to DSA. The guest owns migration and falls back to CPU copy when needed.

**0002 Page-idle demotion.** Guest init writes `/sys/kernel/mm/page_idle/demote_all` for step-budget, the long idle boundary, and cross-node hand-off. It writes `demote_idle` for short idle-budget and tiers boundaries. The runner reads the results through serial receipts. Init selects LRU or PFN scanning through `/sys/module/page_idle/parameters/demote_lru` using `e2_noscan=1` for the PFN path.

**0003 PV balloon and DRAM budget.** Under `/sys/kernel/mm/pv_balloon/`, init sets `enabled`, `mode_node0`, `mode_node1`, `target_node0`, and `node0_after_demote_floor`. With `e2_budget=1` it enables `budget` and queues a node-0 return through `return_now`. PVCP SYNC reports free, held, and total pages to the daemon, which replies with targets. The return flag requests a budget return and DISCARD releases backing, including batched CXL ranges. The reporting boundary enables `reporting` for free page reporting. Init reads `stats` and `report_stats`, and the guest memory logger samples `stats`.

**0004 Batched NUMA hint promotion.** The runner's `--batch-promotion` sets `e2_batch_promotion=1`, so init enables `/sys/kernel/mm/pv_promote/enabled`. The worker batches eligible mapped NUMA hint faults and can use PV COPY. The default is off.

**0005 Remote boot memmap.** The runner's `--remote-memmap` sets `pv_remote_memmap=1` in the kernel command line to place node 0's early vmemmap buffer on node 1 when available.

**0006 Node-0 hand-off bitmap.** The runner's serial `bitmap` command writes and reads `/sys/kernel/mm/pv_handoff/prepare`. Firecracker uses the descriptor to find the node-0 page bitmap in guest node 1 and prepare the memory for cross-node context switch.

## Configuration and users

- `NUMA`, `NUMA_BALANCING`, `ACPI_HMAT`, and `MIGRATION` support Linux tiering. The runner supplies HMAT with `--guest-hmat on`. Pool init sets `/proc/sys/kernel/numa_balancing` to 2 and `/sys/kernel/mm/numa/demotion_enabled` to 1. The pinned config has `SCHED_DEBUG` off, so `e2_numa_fast=1` cannot use the scheduler debugfs knobs.
- `IDLE_PAGE_TRACKING`, `PV_HANDOFF`, `PAGE_REPORTING`, and built-in `VSOCKETS` and `VIRTIO_VSOCKETS` enable the corresponding guest interfaces. `LRU_GEN` is off. Init uses the built-in serial console, initramfs, virtio block, ext4, and overlayfs.
- Init reads `/proc/cmdline`, checks node and CPU lists and ACPI SRAT, and mounts rootfs from `/dev/vda` when requested. The runner's `fc_dram=1` path is used by DRAM snapshot policies. `e2_template=1` waits for a serial mount command. Pool tiers use the same guest command loop on disk restore.
- With `e2_memlog` set, `guest-memlog` sends JSON to host vsock port 6000. It reads node `meminfo`, memory-tier node lists, `/proc/vmstat`, `/proc/zoneinfo`, and the boot memory line from the kernel log.

## Build

Run `E2_BUILD_ROOT=/path/to/build JOBS=8 scripts/build.sh guest-live` for
`bundle/vmlinux` and its config. Use a fresh build root when changing patch
inputs because the build reuses extracted source. Run `scripts/build.sh pack
MANIFEST` with the same root to assemble the live initramfs.

`scripts/build.sh guest` builds the round-56 reference with `guest-56.config`,
`reference/guest-56.patch`, and `reference/pool-fixtures.patch`. It writes to
`guest-56/` within the build root.
