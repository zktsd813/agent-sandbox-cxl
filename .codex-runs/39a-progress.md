# 39a progress

- 2026-11-25 05:44 UTC: read all of `39-PLAN.md`; branch `codex39a-guest-kernel`, clean start at vm-cleanup. No applicable AGENTS.md.
- Read existing page_idle diff: only turn-end idle tracking/migration; preserved as baseline.
- Copied Linux 6.12.119 and `build-turnend` using `cp -a` into `.local/39a/`; relocated O= source links/Makefile. No tier-ratio writes.
- Implementing synchronous batch pre-copy after unmap/TLB flush, standard callback allowlist, exact protocol, vsock socket client and sysfs; synchronous demote-all scans LRU folios by PFN in bounded chunks.
- Kernel build started with `nice -n 19 taskset -c 24-31 numactl --membind=0 make ... -j4 bzImage`.
- `/dev/vhost-vsock` and AF_VSOCK are available to this user; will attempt TCG with vhost-vsock first. `/dev/kvm` untouched.

- 05:52 UTC: initial bzImage build succeeded, no compiler warnings/errors. Rebuilding worker wait refinement before TCG run. checkpatch: 0 errors; only new-file MAINTAINERS reminder. trx3 static build passes -Wall -Wextra -Werror; init shell parses.
- 05:54 UTC: TCG disabled run PASS. All 1,024 pages each of anon/shmem/ext4 moved 0→1 with full-byte pattern checks and move_pages query; drop_clean evicted 1,028 pages, ext4 readback passed. CPU-offload guest checks also PASS; corrected harness to treat expected vsock reset during guest shutdown as clean disconnect. Refining reverse-adjacent range merging and input parsing before final runs.
- 05:58 UTC: added destination quarantine for ambiguous transport failures; a host that closes then writes poison 30 ms later cannot corrupt the fallback destination. Base-page disconnect test PASS; 2 MiB THP success test PASS.
- 06:02 UTC: completed buffer_migrate_folio support (ordinary ext4 cache): all buffers are trylocked before pre-copy and retained through mapping transfer. Custom/norefs callbacks retain CPU path. Any failed move clears pre-copy state before retry. Config now changes only VSOCKETS, VIRTIO_VSOCKETS and selected COMMON; optional DIAG/LOOPBACK disabled. Final build and expanded base/THP matrix running.
- 06:04 UTC: final bzImage SHA256 111cfad859b72beb53cfad3650e3f4624da6c9db5d2e1108448d9ed8578307a0. All 9 final TCG runs PASS with matching image hash: disabled/cpu/status2/absent/reconnect/disconnect base pages, plus cpu/status2/disconnect 2 MiB THPs. Each run verified 3,072 workload pages on guest node 1 and byte equality; drop_clean consistently evicted 1,028 pages with readback intact. Final config only enables requested options and selected COMMON. Final patch application matches built source; checkpatch 0 errors, 1 MAINTAINERS reminder. Report/manifests written; regenerable initrd/disks/link intermediates removed, incremental source/build and small raw evidence retained.
