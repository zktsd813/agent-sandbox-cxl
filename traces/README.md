# Trace manifests

Run these commands from the repository root on NUMA 0. Set `I` to the input directory and `OUT` to a writable experiment directory.

```bash
I=${E2_INPUTS:-${E2_STORE:-/Serverless/agent-sandbox-cxl}/inputs}
: "${E2_BUILD_ROOT:?set a writable build root}"
OUT="$E2_BUILD_ROOT/traces"
F="$I/manifests/fixed78.json"
mkdir -p "$OUT"
```

## Recorded sessions

- `python3 harness/trace2fc.py gohugoio__hugo-12579 --out "$OUT/swe.json"` builds a SWE-only two-host manifest from the SWE catalog. Pass `--vms-per-host` to set the size. Trace names and staged trajectory paths can both select entries.
- `python3 harness/bundle2fc.py --smoke --out "$OUT/smoke.json" --payload "$OUT/payload"` builds an eight-VM mixed replay. For a steady library, use `--vms N --sessions steady --duration S` in place of `--smoke`. Use `--memory dram` for the DRAM-only version or `--pool-select fixed:0.78` for a fixed-ratio pool mix. The generator uses the core catalog, recorded library, CPU pilots and TB2 inputs from `I`.

## Budget and tiering manifests

Stock manifests are in `$I/manifests/v8e` (32 VMs) and `$I/manifests/v8h` (56, 70 and 84 VMs). They use `$I/payload`. Legacy manifests that exceed the one-metadata-lane limit are kept for analysis and packing.

```bash
mkdir -p "$OUT/realmix"
python3 traces/realmix.py "$F" "$OUT/realmix" \
    --one-host --vcpus 8 --data-mib 61440 --diverse coding=14,rl=12,terminal=6 --node0-mib 512
python3 analysis/wss.py "$DRAM_RUN" "$OUT/wss.json"
python3 traces/realmix.py "$F" "$OUT/realmix" \
    --one-host --vcpus 8 --data-mib 61440 --diverse coding=14,rl=12,terminal=6 \
    --wss "$OUT/wss.json" --wss-frac 1
python3 traces/realmix.py "$OUT/realmix/realmix-wss100.json" "$OUT/realmix" --node0-uniform-mib 2048
```

`realmix.py` writes `realmix-pool.json` and `realmix-dram.json`. `--node0-mib` adds the fixed-cap CXL arms, `--wss-frac` adds the WSS arms and `--node0-uniform-mib` writes a uniform node-0 variant from an existing manifest. For the 56-VM family use `coding=23,rl=24,terminal=9`, fixed caps of 576 and 736 MiB, and WSS fractions 1 and 0.46. For the 70- and 84-VM capacity shapes use 37 and 51 coding slots with 24 RL and 9 terminal slots, then apply the 2048 MiB uniform cap. The compact variants use 16384 MiB of data, and the corresponding `f` variants use 61440 and 59392 MiB.

## Wide, long and imbalance manifests

`WIDTH_RUN` and `MEM_RUN` point to measured runs with `events.jsonl`. Pass the corresponding manifests in `WIDTH_MANIFEST` and `MEM_MANIFEST`. `AZURE` contains the GitHub Copilot session `shard-*.jsonl.gz` files. `EXEC_RUNS` is a comma-separated list of measured command-time run directories.

```bash
WIDTH_RUN="$I/traces/calibration/width"
WIDTH_MANIFEST="$WIDTH_RUN/manifest.json"
MEM_RUN="$I/traces/calibration/memory"
MEM_MANIFEST="$MEM_RUN/manifest.json"
AZURE="$I/traces/azure-copilot"
EXEC_RUNS="$WIDTH_RUN,$MEM_RUN"

python3 traces/wide_mix.py --fixed78 "$F" \
    --width-run "$WIDTH_RUN" --width-manifest "$WIDTH_MANIFEST" \
    --mem-run "$MEM_RUN" --mem-manifest "$MEM_MANIFEST" --out "$OUT/wide" --name wide-dram

calibration=(--fixed78 "$F" --azure "$AZURE" --width-run "$WIDTH_RUN" --width-manifest "$WIDTH_MANIFEST")
python3 traces/long_trace.py "${calibration[@]}" --out "$OUT/long" --payload "$OUT/long/payload"
python3 traces/mix_trace.py "${calibration[@]}" --exec-runs "$EXEC_RUNS" \
    --out "$OUT/mix" --payload "$OUT/mix/payload"
python3 traces/imbalance_trace.py "${calibration[@]}" --exec-runs "$EXEC_RUNS" \
    --tag wi --out "$OUT/wi" --payload "$OUT/wi/payload"
```

- `wide_mix.py` writes the manifest named by `--name`. Use `--pool-cap-scale` for the matching CXL arm and `--coding`, `--rl-groups` and `--terminal` to size the fleet.
- `long_trace.py` writes `long-dram.json` and `long-pool.json`. Set `--slots` and the arrival and duration flags to size a finite replay.
- `mix_trace.py` writes `mix-dram.json` and `mix-pool.json`. Use `--shares`, `--load` and `--hosts` to set the workload mix and size. `--plan` prints sizing.
- `imbalance_trace.py` writes `TAG-A-dram.json` and `TAG-B-dram.json`. Use `--load`, `--mem-skew`, `--hot-human`, `--cool-human` and `--flip-minutes` to define the two host phases.

For packing these generated manifests, combine the referenced files from `$I/payload`, the generated shell blobs and the generated `payload-tb/` into a writable payload directory. Pass it as `E2_PAYLOAD` to `scripts/build.sh pack MANIFEST...`. The copied 373-slot manifests are in `$I/manifests/long` with their payload in `$I/long-payload`.

[Tiering and replay reports](../analysis/README.md)
