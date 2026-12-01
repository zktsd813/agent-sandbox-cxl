# Fix round (2026-12-01): rerun of traditional, step and idle on bud05

Branch `steptier-fix` contains two fixes:
- **Host daemon (`steptier-fixq`):**
  - SYNC is served on arrival.
  - DISCARD punching runs on a lower-priority thread.
  - `PVCP_BUDGET_ACCOUNT=backed` counts host-backed node-0 DRAM + reported free pages, and still reserves other VMs' pending grants.
- **Guest patch 0018 (`steptier-fixk`):** the node-1 (CXL) balloon uses 2 MiB inflation and DISCARDs coalesced up to 256 MiB, and holds re-inflation for 1 s after a deflate.

Nothing here has been measured yet. Do not run this while another session is measuring on bud05: both need NUMA 0 and lab.lock.

## Already prepared
`/Serverless/agent-sandbox-cxl/wt48/step/fix-build/bundle` is a copy of the 56-VM bundle with:
- `pvcopyd-fleet` from this branch
- `vmlinux` built with patch 0018 (the build is at `/home/ijkim/fixk/out`, on sda)

## Still to do before a run (small writes on /Serverless)
1. **Manifests:** copy `v8g` to `v8h`, and add the traditional manifest with node 0 = 736 MiB.
   - At VM start, the traditional run's guest used 164 MiB of node 0 (median, p10–p90 152–186) that the host never backed. 576 + 164 ≈ 736 MiB, so the real DRAM is about 572 MiB per VM, about 31.3 GiB over 56 VMs. This matches the budget arms' 31.5 GiB of backed DRAM.

   ```bash
   S=/Serverless/agent-sandbox-cxl/wt48/step
   cp -a $S/v8g $S/v8h
   t=$(mktemp -d)
   python3 -B /home/ijkim/agent-sandbox-cxl-wt/step-a/experiments/step-tiering/realmix.py \
       /Serverless/agent-sandbox-cxl/wt48/63/fixed78.json "$t" --vcpus 8 --node0-mib 736 \
       --data-mib 61440 --one-host --diverse coding=23,rl=24,terminal=9
   cp "$t/realmix-cxl736.json" $S/v8h/
   ```

   Check that the VM list in `realmix-cxl736.json` matches `v8g/realmix-cxl576.json` (same traces, only `n0` differs).
2. **Pack** (initramfs and Python files into `fix-build/bundle`, no VM boot):

   ```bash
   cd /home/ijkim/agent-sandbox-cxl-wt/fix
   E2_BUILD_ROOT=$S/fix-build E2_PAYLOAD=/Serverless/agent-sandbox-cxl/wt48/63/payload \
       nice -n 19 numactl --cpunodebind=1 --membind=1 bash .codex-runs/51/build.sh pack \
       $S/v8h/realmix-dram.json $S/v8h/realmix-cxl736.json $S/v8h/realmix-wss100.json
   date -u +%Y%m%dT%H%M%SZ > $S/fix-build/bundle/template-release
   ```

   A fresh template release makes the first run build new templates with the patched kernel.
3. **Check:** `bash .codex-runs/fix/run-fix.sh --describe trad-736 step-576 idle-576`

## Run (about 40 minutes)

```bash
bash .codex-runs/fix/run-fix.sh trad-736 step-576 idle-576
```

The DRAM-only reference is the earlier run `physical/20261201T085912Z/dram/20261201T085912Z-1521130-two-host`. It had zero DISCARDs, so patch 0018 does not affect it.

To compare, use `wslow.py` and `measured.py` from `step-a/experiments/step-tiering`. Also compare the daemon's per-kind `queue_wait_ns` and the `budget` rows (`backed_pages`, `charge_pages`, `backed_overshoot_pages`) with the 12-01 09:10 runs.
