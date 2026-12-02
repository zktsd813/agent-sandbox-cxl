# Result analysis

Run these from the repository root. Use the run directory containing `events.jsonl` and `results.json` where a command takes a run directory.

| Tool | Input and output |
| --- | --- |
| `wslow.py DRAM_RUN LABEL=RUN ...` | Weighted slowdown and matched-command coverage against the DRAM baseline. |
| `tierreport.py LABEL=RUN ...` | Disk-tier activity, late starts, residency and I/O. |
| `snapreport.py LABEL=RUN ...` | Snapshot activity, page cache and charged DRAM over the steady window. |
| `fleetreport.py INPUT ... --out DIR` | Fleet, guest, hand-off and cohort tables. It uses `pvmem.py` and `pvreport.py`. |
| `policy_compare.py RUN [RUN]` | Placement and clock-adjusted hand-off timing. |
| `long_analyze.py LABEL=RUN ... [--manifest MANIFEST]` | Finite replay completion, queueing and resource demand. |
| `imbalance_compare.py FORM=A_RUN,B_RUN ...` and `wi_report.py RUN MANIFEST ...` | Paired host demand and per-phase imbalance. |
| `wide_analyze.py RUN [CORES]` and `wide_overflow.py RUN MANIFEST [CORES]` | Per-host CPU demand, overflow and command width. |
| `wss.py RUN OUT.json` | Per-VM working-set estimates for the WSS manifests. |

`measured.py` supplies the event and steady-window readers used by the slowdown and snapshot reports.
