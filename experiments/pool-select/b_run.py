"""Produce the offline CXL VM-selection tables from read-only source files."""
import argparse
import csv
import os
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"

import numpy as np

from b_anchor import LIBRARY, cohort, hardware, library_features, native_waits
from b_fleet import choose, compare, remaining, replay_fleet, wait_sample
from b_input import read_recording, read_sources, split_keys
from b_rules import (admission_eval, admission_fit, economics_bins, next_step_eval,
                     next_step_fit, step_rows, vm_economics)

ROOT = Path(__file__).resolve().parents[2]
B1_AGE = 5  # Use the minimum reference wait as the fixed admission comparison.


def write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def measure(primary, extra, jobs):
    items = primary + extra
    if jobs == 1:
        return list(map(read_recording, items))
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(read_recording, items, chunksize=1))


def samples(inventory, inputs, raw, split):
    counts = Counter((r["run"], r["reason"] or "loader kept") for r in inventory)
    for (s, _, _), record in zip(inputs, raw):
        run = s.key["run"]
        counts[run, "usable scans" if record else "no measurable interval"] += 1
        if record and s.stop_before is not None:
            counts[run, "usable prefix before pressure"] += 1
    for group, records in split.items():
        for record in records:
            counts[record.meta["run"], f"in {group}"] += 1
    return [dict(run=run, status=status, vms=n) for (run, status), n in sorted(counts.items())]


def report(out, primary, extra, inventory, raw):
    measured = [r for r in raw[:len(primary)] if r is not None]
    if len(measured) != len(primary):
        raise ValueError("a primary recording has no measurable interval")
    training = split_keys([r.meta for r in measured])
    train = [r for r in measured if r.meta["group"] in training]
    hold = [r for r in measured if r.meta["group"] not in training]
    extension = [r for r in raw[len(primary):] if r is not None and r.meta["group"] not in training]
    split = {"train": train, "holdout": hold, "external5s": extension}
    write_csv(out / "sample-counts.csv", samples(inventory, primary+extra, raw, split))
    write_csv(out / "samples.csv", [r.meta | dict(split=name) for name, rows in split.items() for r in rows])

    econ_train = list(vm_economics(train, "train"))
    birth, runtime, admission_grid = admission_fit(econ_train, B1_AGE)
    econ = econ_train + [row for name in ("holdout", "external5s") for row in vm_economics(split[name], name)]
    write_csv(out / "vm-economics.csv", econ)
    bins, crossings = economics_bins(econ)
    write_csv(out / "economics-bins.csv", bins)
    write_csv(out / "break-even.csv", [r for r in crossings if r["split"] == "train"])
    write_csv(out / "admission-grid.csv", admission_grid)
    write_csv(out / "admission.csv", admission_eval(econ, B1_AGE, birth, runtime))

    step_train = step_rows(train, "train")
    predictor = next_step_fit(step_train)
    steps = step_train + [row for name in ("holdout", "external5s") for row in step_rows(split[name], name)]
    write_csv(out / "node0.csv", list(next_step_eval(steps)))
    # Keep step-level target and predictions so coverage can be recomputed.
    step_columns = ["split", "run", "vm", "trace", "step", "start_s", "step_duration_s",
                    "ws_gib", "waited_s", "busy_share",
                    "present_gib", "growth_gib", "last_ws_gib", "last_ws_node0_ratio",
                    "max_1", "mean_1", "max_3", "mean_3", "max_8", "mean_8", "max_all", "mean_all"]
    write_csv(out / "step-predictions.csv", [{k: r[k] for k in step_columns} for r in steps])

    train_wait = wait_sample(train)
    fleet_train = replay_fleet(train, 1)
    config, fleet_grid = choose(fleet_train, remaining(train_wait, fleet_train.idle), "present")
    write_csv(out / "fleet-grid.csv", fleet_grid)
    ages = list(range(0, 121)) + [150, 180, 240, 300, 600]
    predictions = remaining(train_wait, np.array(ages))
    write_csv(out / "wait-curve.csv", [dict(idle_s=a, residual_s=w, train_completed_waits_gt=(train_wait > a).sum())
                                       for a, w in zip(ages, predictions)])

    scores, traits, mixes = [], [], []
    combined_hold = hold + [r for r in extension if r.meta["material"] == "swe4x4"]
    for name, fleet in (("train", fleet_train), ("holdout", replay_fleet(hold, 2)),
                        ("holdout-mixed", replay_fleet(combined_hold, 3)),
                        ("external5s", replay_fleet(extension, 4))):
        wait = remaining(train_wait, fleet.idle)
        mixes.append(dict(split=name, slots=sum(fleet.mix.values()), **fleet.mix))
        for view in ("present", "seen"):
            points, buckets = compare(name, fleet, wait, view, config, all_ages=view == "present")
            scores.extend(points)
            traits.extend(buckets)
    write_csv(out / "fleet-mix.csv", mixes)
    write_csv(out / "fleet.csv", scores)
    write_csv(out / "fleet-bins.csv", traits)
    write_csv(out / "fit.csv", [
        dict(rule="birth", condition=birth[0], threshold=birth[1], cold_s=B1_AGE),
        dict(rule="after8", condition=runtime[0], threshold=runtime[1], cold_s=B1_AGE),
        dict(rule="yield", **{k: config[k] for k in ("cold_s", "min_idle_s", "weight_s", "view")}),
        dict(rule="node0", condition=predictor),
    ])

    write_csv(out / "hardware-anchor.csv", hardware())
    write_csv(out / "native-waits.csv", native_waits())
    with np.load(LIBRARY) as raw_lib:
        lib = {k: raw_lib[k] for k in ("wl", "offsets", "cpu", "rss", "trace")}
    write_csv(out / "core-library.csv", list(library_features(lib)))
    write_csv(out / "hardware-cohort.csv", cohort(measured, lib, config, train_wait, birth,
                                                  runtime, B1_AGE, training))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "docs/results/pool-select-20261130/b")
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=8)
    args = parser.parse_args()
    primary, p_counts = read_sources(False)
    extra, e_counts = read_sources(True)
    raw = measure(primary, extra, args.jobs)
    report(args.out, primary, extra, p_counts+e_counts, raw)


if __name__ == "__main__":
    main()
