"""Recompute the 47p method-1 node 0 bitmap per hand-off, in MiB."""
import csv
from collections import Counter
from pathlib import Path
from statistics import mean, median
import sys

source, output = map(Path, sys.argv[1:])
with (source / "boot-reservations.csv").open() as f:
    boots = {(r["vm"], r["rep"]): r for r in csv.DictReader(f) if r["condition"] == "E2-hm1"}
rows = []
with (source / "handoffs.csv").open() as f:
    for event in csv.DictReader(f):
        if event["condition"] != "E2-hm1":
            continue
        key = event["vm"], event["rep"]
        boot = boots[key]
        assert event["trace"] == boot["trace"] and int(event["depart_failed"]) == int(event["return_failed"]) == 0
        assert event["reserved_pages"] == boot["node0_reserved_pages"]
        original = int(event["used_pages"]) / 256
        pool = float(boot["node0_swiotlb_mib"])
        memmap = float(boot["node0_memmap_mib_est"])
        rows.append(dict(vm=key[0], rep=key[1], trace=event["trace"], idx=event["idx"],
                         command_rc_matched=event["valid"], n0_mib=int(boot["node0_mib"]), original=original, swiotlb=pool, memmap=memmap,
                         noforce=original-pool, noforce_remote=original-pool-memmap))
counts = Counter((r["vm"], r["rep"]) for r in rows)
assert len(rows) == 32 and all(counts[k] == int(b["handoffs"]) for k, b in boots.items())
with output.open("w") as f:
    writer = csv.DictWriter(f, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
for n0 in (None, 2048, 1536):
    group = [r for r in rows if n0 is None or r["n0_mib"] == n0]
    for field in ("original", "noforce", "noforce_remote"):
        values = [r[field] for r in group]
        print(f"{n0 or 'all'} {len(values)} {field} min={min(values):.2f} median={median(values):.2f}"
              f" mean={mean(values):.2f} max={max(values):.2f}")
