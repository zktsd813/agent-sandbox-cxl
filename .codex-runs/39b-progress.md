# 39b progress

- 2026-11-25 05:44 UTC: read the entire shared 39-PLAN.md; verified branch codex39b-host-daemon at base 0ee1fa9, clean worktree. Read 31e DSA implementation and tier-ratio harness (read only).
- 05:48: static pvcopyd and guest-copy build passed with -Wall -Wextra -Werror. CPU path uses streaming SSE2 stores and sfence, one event-loop thread. Fixed protocol header used verbatim.
- QMP inspection using only TCG: two equal-size backend memfds have identical names. pvmap resolves RAMBlock HVA -> /proc/PID/maps inode -> fd, and verifies QMP share=true. Forced 256 MiB PCI hole shows node 1 above 4 GiB.
- TCG accepts vhost-vsock-pci on this host. The existing tier-ratio guest kernel has CONFIG_VSOCKETS unset. Preparing a local O= kernel build with vsock enabled; source and tier-ratio build directories remain read only. No KVM/DSA/dax opens, module operations or sysfs writes.
- 05:51: separate local 6.12.119 O= kernel with VSOCKETS/VIRTIO_VSOCKETS built successfully under CPU 24–31, nice 19, membind 0. Kernel output is only in this worktree.
- 05:53: real TCG AF_VSOCK test PASS, not merely device creation: root guest allocated/touched/mlocked pages on the two guest nodes, obtained GPA using pagemap, sent three requests to CID 2:9407, and verified all contents. The destination GPA is above 4 GiB. UNIX + raw virtio-serial bridge also PASS.
- 05:57: final static daemon: core tests + 11 Python tests PASS; same core and 11 Python tests with UBSan PASS. Final TCG runs for both transports PASS (3 requests, 12288 bytes each, no fallback/rejection/error, both processes exit 0).
- Patch dry-run and application to a private local copy PASS; patched tier.py compiles, trx2.c static build passes -Wall -Wextra -Werror, init shell syntax passes, parsers verified with fixtures (including rejection of short result rows). The three tier-ratio source hashes remain unchanged.
- README includes 39a kernel path, standalone/automatic daemon startup, A–D/drop_clean commands, measurements and limitations, same-port/CID constraints, and root-only lab.lock → quiet.lock ownership spanning dsa0 setup, run, daemon drain and reset. Real DSA and KVM tests remain with the measuring sessions as requested.
- Final delivery includes code/tests/patch/README and 39b.report.md in a local commit on codex39b-host-daemon. No push.
