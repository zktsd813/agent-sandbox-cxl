# 39c progress

- 2026-11-25 06:07 UTC: Read the complete 11-25 design and both reports; started actual merge of 728c49a into a9fae81. Only README add/add conflict.
- Constraints: no KVM/device access, host sysfs writes, sudo, modules, host NUMA 1 or push. Builds/tests inherit nice 19, CPUs 24–31, membind 0. Reference 39a out/bzImage directly; no kernel copy.
- Canonical guest interface is trx3/tier-init3; kernel demote_all 11 fields, trx3 TSV 16 fields including header. Found pgpgin absent from trx3 and will add alongside command disk read counters.
- E source audit: existing page_idle turn uses MIGRATE_ASYNC + MR_DEMOTION; pv_copy default reasons BIT(MR_DEMOTION)=0x100 covers it.
- 06:11 UTC: Production daemon CPU + pvmap + trx3 TCG integration PASS, exact guest/host counters and content; no fallback. make static/check C core + 11 Python tests PASS.
- 06:13–06:15 UTC: Added E to patch and exercised legacy turn offload in the real guest (requests 16→23, all anon/shmem pages node1 and content PASS). Added root-only KVM/DSA script with full lock/setup/drain/reset/JSON traps and private stub mode.
- 06:15–06:19 UTC: Final patch applied only to private tier-ratio copies; 6 handoff tests PASS including 7 smoke scenarios (normal/setup/dsa/cpu/off/reset/TERM), actual lock reacquisition, malformed rows, mincore no-fault and A–E job generation. Node2 readonly check: 8 online + 24 offline blocks, 16 GiB online kmem; script accepts sufficient existing online capacity without changing it.
- 06:20 UTC: Wrapped final guest workload in trx3 run/sample to validate real command IO counters: pgpgin 4112 KiB, 8224 read sectors, 35 reads. Production CPU 23 requests / 10192 entries / 44429312 bytes, exact wall/CPU match, zero fallback/errors/rejected; disabled control also PASS. Actual serial TSV parsed by patched tier.py.
- Unified README and report completed. Original tier-ratio hashes still match; no kernel tree copy, prohibited device access, host sysfs changes or push. Local merge commit completed; verified parents a9fae81 and 728c49a and both ancestor checks. Working tree clean after commit.
