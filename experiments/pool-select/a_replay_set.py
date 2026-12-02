"""Specify and score a short real-image replay for a later hardware check."""
from pathlib import Path

from a_common import STORE, series, read, write
import numpy as np

CATALOG = STORE / "wt48/policy-20261128/catalog.json"
PLAN = (("A", "gohugoio__hugo-12579", 32), ("B", "jekyll__jekyll-8167", 16))
SECONDS = 300


def manifest_rows(z, catalog, seed):
    rng = np.random.default_rng(seed)
    for host, trace, count in PLAN:
        entry = catalog[trace]
        assert Path(entry["image"]).is_file() and Path(entry["trace"]).is_file()
        ids = np.flatnonzero((z["wl"] == "swe4x4") & (z["trace"] == trace))
        for j, delay in enumerate(rng.integers(121, size=count)):
            sibling = j % 8
            yield dict(seed=seed, host=host, spread_host="A" if sibling < 4 else "B",
                       group=f"{host}-{j//8}", sibling=sibling, kind="rl",
                       trace=trace, record_id=int(ids[sibling]), start_s=delay, gap_scale=4, vcpus=4,
                       guest_mib=entry["vm_mib"], trace_path=entry["trace"], rootfs=entry["image"])


def replay(z, selected, placement):
    cpu, ram = np.zeros((2, SECONDS)), np.zeros((2, SECONDS))
    for vm in selected:
        h = "AB".index(vm["host" if placement == "together" else "spread_host"])
        delay, record = vm["start_s"], vm["record_id"]
        c, m = series(z, record), series(z, record, "rss") / 1024
        assert len(c) >= SECONDS - delay
        cpu[h, delay:] += c[:SECONDS-delay]
        ram[h, delay:] += m[:SECONDS-delay]
    over = np.maximum(cpu - 32, 0)
    one = (over > 0) & (cpu[::-1] <= 28)
    hits = np.flatnonzero(one.any(0))
    return dict(seed=selected[0]["seed"], placement=placement, seconds=SECONDS,
                first_one_host_s=int(hits[0]) if len(hits) else None,
                one_host_s=len(hits), one_host_share=len(hits)/SECONDS,
                overflow_core_s=over.sum(), one_host_core_s=(over*one).sum(),
                peak_a_logical=cpu[0].max(), peak_b_logical=cpu[1].max(),
                peak_a_gib=ram[0].max(), peak_b_gib=ram[1].max())


def short_replay(z):
    catalog = read(CATALOG)
    plans = [list(manifest_rows(z, catalog, seed)) for seed in (1, 2, 3)]
    write("hardware_check_set", (vm for plan in plans for vm in plan))
    write("hardware_check_prediction", (replay(z, plan, placement) for plan in plans
                                        for placement in ("together", "spread")))


if __name__ == "__main__":
    from a_common import library
    short_replay(library())
