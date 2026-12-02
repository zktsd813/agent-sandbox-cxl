"""Shared inputs and tabular output for the offline replay."""
import csv
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
LATEST = Path.home() / "agent-sandbox-cxl-latest"
SOURCE = LATEST / "experiments/core-trace"
STORE = Path("/Serverless/agent-sandbox-cxl")
RUNS = STORE / "core-trace/runs"
LIBRARY = SOURCE / ".local/bundle/lib4.npz"
OUT = Path(__file__).resolve().parents[2] / "docs/results/pool-select-20261130/a"
sys.path.insert(0, str(SOURCE))

import numpy as np
import bundle_sweep as sweep

CLASSES = dict(coding="long", rl="rlgrp", tb="term")
LABELS = {k: sweep.CLASSES[v][0] for k, v in CLASSES.items()}
BUNDLES = {
    "real-mix": dict(coding=45/73, rl=20/73, tb=8/73),
    "pool": dict(coding=.5, rl=.5),
    **{k: {k: 1.0} for k in CLASSES},
}
SIMPLEX = {
    f"{10*a:03d}-{10*b:03d}-{10*(10-a-b):03d}":
    {k: n/10 for k, n in zip(CLASSES, (a, b, 10-a-b)) if n}
    for a in range(11) for b in range(11-a)
}
MIXES = BUNDLES | SIMPLEX
NS = 10**9


def library():
    with np.load(LIBRARY) as source:
        return {k: source[k] for k in ("cpu", "rss", "offsets", "wl", "group", "trace")}


def series(z, i, field="cpu"):
    lo, hi = z["offsets"][i:i+2]
    return z[field][lo:hi]


def ratio(a, b):
    return float(a / b) if b else None


def read(path):
    return json.loads(path.read_text())


def records(path):
    with path.open() as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def write(name, rows):
    rows = list(rows)
    if not rows:
        raise ValueError(f"No rows for {name}")
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with (OUT / f"{name}.csv").open("w", newline="") as fh:
        csv_file = csv.DictWriter(fh, fields, lineterminator="\n")
        csv_file.writeheader()
        for row in rows:
            csv_file.writerow({k: format(v, ".9g") if isinstance(v, (float, np.floating)) else v
                               for k, v in row.items()})
