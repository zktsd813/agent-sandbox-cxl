# DRAM caps, capacity admission and uniform guest node 0

`--dram-budget-mib N` sets the same total cap independently on each participating host.
`--dram-budget-mib auto[:RESERVE_MIB]` samples the host DRAM NUMA node before any workers start
(`E2_HOST_NODE`, default 0). The total and the available estimate are rounded down to MiB.

```text
clean_inactive = max(0, Inactive(file) - Dirty - Writeback - Shmem)
available = MemFree + clean_inactive
non_vm_used = node_total - available
reserve = non_vm_used + estimated Firecracker and mapper overhead
budget = node_total - reserve
```

The overhead estimate is 64 MiB plus `ceil(guest_mib/1024) + ceil(n0_mib/512)` MiB
per pool worker, with the applicable receiver allowance. A DRAM-only worker costs 64 MiB
in this estimate. An explicit `auto:RESERVE_MIB` replaces the whole reserve. The
resolved cap goes to the daemon. The parts appear in `budget_plan` in `events.jsonl`
and `run.json`. The older per-VM cap multiplies its input by the host's slot count.

`--admission capacity` admits a one-host steady pool fleet together. Its planning charge
per VM is the manifest's material RSS p75 plus the existing boot allowance for that
material, with the image size as a floor. The planner packs those footprints in
manifest order into the available DRAM budget and the CXL grant after any pool reserve.
When a VM does not fit in memory, it accounts for a whole sparse image on the run
filesystem, including 8-byte offsets per page. It reserves space for any cold templates
on the same filesystem. The plan is logged as `capacity_plan`. Before boot the harness
also checks the populated template pages against actual startup DRAM and CXL.
The `tiers` boundary uses the disk capacity counted by this plan.

The new files in `/Serverless/agent-sandbox-cxl/wt48/step/v8h` are
`realmix-u2048.json`, `realmix-70.json` and `realmix-84.json`.
`realmix-u2048.json` keeps the workload of `realmix-wss100.json` and assigns
`min(2048, guest_mib - 128)` MiB to node 0. The P4 fleets use the same node-0
rule and a 16 GiB CXL share. They select 37 and 51 coding source slots respectively,
with all 24 RL and nine terminal slots from `fixed78.json`. Their command identities
all occur in the 56-VM reference manifest.

## KVM smoke on bud05

From the merged checkout, the B bundle can run the 56-VM cap and guest-memory smoke.
Run this in the lab execution scope with access to host CPUs 0–31.

```bash
S=/Serverless/agent-sandbox-cxl/wt48/step
E2_DURATION=60 bash .codex-runs/tiers/run-b.sh stepauto idleauto idle-u2048
```

For P4, use the merged Firecracker, daemon and host bundle. If using the T native
build, pack the merged host code and rebuilt initramfs for all five inputs first.
The native bundle must contain the guest kernel and the host modules for bud05.

```bash
S=/Serverless/agent-sandbox-cxl/wt48/step
D=$S/tiers-t-build
E2_BUILD_ROOT="$D" E2_PAYLOAD="$S/../63/payload" bash .codex-runs/51/build.sh pack \
    "$S/v8h/"realmix-{wss100,u2048,70,84,dram}.json
date -u +%Y%m%dT%H%M%SZ > "$D/bundle/template-release"
E2_BUILD_ROOT="$D" E2_P4_BOUNDARY=tiers bash .codex-runs/tiers/run-b.sh --describe idle70 idle84
E2_BUILD_ROOT="$D" E2_P4_BOUNDARY=tiers E2_DURATION=90 \
    E2_EXTRA='--boundary-t2 6 --tier-disk-s 12' bash .codex-runs/tiers/run-b.sh idle70 idle84
```

In the output, check `budget_plan`, `capacity_plan`, `guest_mem.data.boot_memory`,
and the VM failure count. The P4 smoke should also produce disk boundary events.
For the full P4 run, omit the smoke duration and timer overrides.

```bash
ref=$S/physical/20261201T085912Z/dram/20261201T085912Z-1521130-two-host
python3 -B experiments/step-tiering/wslow.py --trace-identity "$ref" idle70="$RUN70" idle84="$RUN84"
python3 -B experiments/step-tiering/measured.py "$ref" idleauto="$RUN56" uniform="$RUNU2048"
```

Trace matching uses the mean DRAM time for each `(source, source_index, index)`
and matching exit code. Coverage measures the share of reference time represented
by matched identities. The management table reports boot-time present and managed
pages per guest node, the kernel's reserved KiB from its boot log where available,
the 64-byte-per-page memmap estimate, and reserved host EPT and metadata extents.
