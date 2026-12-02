#!/usr/bin/env python3
"""File-page CXL tax and per-trace image working sets (docs/pagecache-tax.md).

Question: if the read-only image pages a sandbox reads (the page cache that a shared CXL copy would hold) live on
CXL instead of local DRAM, how much slower is the trace? Anonymous memory and every new allocation stay on DRAM.

Per trace (Docker replay through harness/trace-replay/experiment.py, CPU node 0, memory node 0):
  discover: evict the image's lower-layer files from the host page cache, replay cold, then record the resident
            lower pages (the working set) with their 4 KiB content hashes.
  measure:  REPS runs with the working set prewarmed on node 0 (dram) and REPS on node 2 (cxl), shuffled. Each run
            evicts the lower files, reads the working set with MPOL_PREFERRED to the target node, checks where the pages
            landed, replays, and checks again.

Root operations (lowers, evict, scan, prewarm) run through `sudo -n` as subcommands of this file.
Usage:
  pagecache_tax.py sample --n 40 --seed 20261103 --out OUT/sample.json
  pagecache_tax.py run OUT [--reps 3] [--limit K]
  pagecache_tax.py report OUT
  pagecache_tax.py discover OUT [--limit K]      cold working sets of all 264 traces (DRAM only)
  pagecache_tax.py dedup OUT                     working-set bytes per sharing key and placement
"""

import argparse
import csv
import ctypes
import hashlib
import json
import os
import random
import stat
import statistics
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

PAGE = 4096
ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "harness" / "trace-replay"
PAIRED = ROOT / "docs" / "results" / "numa-immediate-20261014" / "paired-traces.csv"
SYS_SET_MEMPOLICY, SYS_MOVE_PAGES, MPOL_PREFERRED = 238, 279, 1
POSIX_FADV_RANDOM, POSIX_FADV_DONTNEED, MADV_RANDOM = 1, 4, 1


def _libc():
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    libc.madvise.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    libc.syscall.restype = ctypes.c_long
    return libc


# ---- root operations --------------------------------------------------------------------------------------------

def lowers(image_id, out):
    """Lower dirs of a container from the image (overlay mountinfo) and their regular files, saved as JSON."""
    name = f"pcx-probe-{os.getpid()}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--entrypoint", "sleep", image_id, "60"],
                   check=True, stdout=subprocess.DEVNULL)
    try:
        pid = subprocess.run(["docker", "inspect", "-f", "{{.State.Pid}}", name], check=True, text=True,
                             stdout=subprocess.PIPE).stdout.strip()
        root = next(line for line in Path(f"/proc/{pid}/mountinfo").read_text().splitlines() if line.split()[4] == "/")
    finally:
        subprocess.run(["docker", "kill", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    options = root.split(" - ", 1)[1].split()[2].split(",")
    dirs = next(o for o in options if o.startswith("lowerdir="))[len("lowerdir="):].split(":")
    if os.path.exists(os.path.join(dirs[0], ".dockerenv")):
        dirs = dirs[1:]  # Docker's per-container init layer (hosts, resolv.conf); it goes away with the probe
    files = []
    for layer, base in enumerate(dirs):
        for directory, _, names in os.walk(base):
            for n in names:
                path = os.path.join(directory, n)
                st = os.lstat(path)
                if stat.S_ISREG(st.st_mode) and st.st_size:
                    files.append([layer, os.path.relpath(path, base), st.st_size])
    layers = json.loads(subprocess.run(["docker", "image", "inspect", "--format", "{{json .RootFS.Layers}}", image_id],
                                       check=True, text=True, stdout=subprocess.PIPE).stdout)
    if len(layers) != len(dirs):
        raise RuntimeError(f"{len(dirs)} lower dirs but {len(layers)} image layers")
    # lowerdir lists the top layer first; RootFS.Layers lists the base first
    out.write_text(json.dumps({"image_id": image_id, "lowers": dirs, "diff_ids": layers[::-1], "files": files}))
    print(json.dumps({"layers": len(dirs), "files": len(files), "bytes": sum(f[2] for f in files)}))


def _paths(listing):
    data = json.loads(Path(listing).read_text())
    return [(os.path.join(data["lowers"][layer], rel), size) for layer, rel, size in data["files"]]


def evict(listing):
    for path, _ in _paths(listing):
        fd = os.open(path, os.O_RDONLY)
        os.posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED)
        os.close(fd)


def scan(listing, out, hashes):
    """Resident pages of every lower file: (file index `fidx`, page index, NUMA node[, blake2b-64 of the page
    `hash` and of the whole file `fdig`]).

    Resident pages are touched through a MADV_RANDOM mapping (no readahead) so move_pages() can report their node.
    The whole-file digest reads the rest of that file after its residency is recorded.
    """
    libc = _libc()
    cols = {"fidx": [], "page": [], "node": [], "hash": [], "fdig": []}
    for index, (path, size) in enumerate(_paths(listing)):
        fd = os.open(path, os.O_RDONLY)
        addr = libc.mmap(None, size, 1, 1, fd, 0)  # PROT_READ, MAP_SHARED
        if addr in (None, ctypes.c_void_p(-1).value):
            os.close(fd)
            raise OSError(ctypes.get_errno(), f"mmap {path}")
        n = (size + PAGE - 1) // PAGE
        libc.madvise(addr, n * PAGE, MADV_RANDOM)
        vec = (ctypes.c_ubyte * n)()
        libc.mincore(addr, n * PAGE, vec)
        pages = np.flatnonzero(np.frombuffer(vec, np.uint8) & 1)
        if len(pages):
            view = np.ctypeslib.as_array((ctypes.c_ubyte * size).from_address(addr))
            int(view[pages * PAGE].sum())  # map the resident pages
            where = (addr + pages.astype(np.uint64) * PAGE).astype(np.uint64)
            status = np.full(len(pages), -1, np.int32)
            if libc.syscall(SYS_MOVE_PAGES, 0, ctypes.c_ulong(len(pages)), where.ctypes.data_as(ctypes.c_void_p),
                            None, status.ctypes.data_as(ctypes.c_void_p), 0) < 0:
                raise OSError(ctypes.get_errno(), f"move_pages {path}")
            cols["fidx"].append(np.full(len(pages), index, np.int32))
            cols["page"].append(pages.astype(np.int64))
            cols["node"].append(status.astype(np.int16))
            if hashes:
                cols["hash"].append(np.array([int.from_bytes(hashlib.blake2b(
                    view[p * PAGE:min(size, (p + 1) * PAGE)].tobytes(), digest_size=8).digest(), "little")
                    for p in pages], np.uint64))
                digest = hashlib.blake2b(digest_size=8)
                for start in range(0, size, 1 << 24):
                    digest.update(os.pread(fd, 1 << 24, start))
                cols["fdig"].append(np.full(len(pages), int.from_bytes(digest.digest(), "little"), np.uint64))
        libc.munmap(addr, size)
        os.close(fd)
    arrays = {k: np.concatenate(v) if v else np.array([], {"fidx": np.int32, "page": np.int64, "node": np.int16,
                                                           "hash": np.uint64, "fdig": np.uint64}[k])
              for k, v in cols.items()}
    np.savez_compressed(out, **arrays)
    nodes = {str(k): int(v) for k, v in zip(*np.unique(arrays["node"], return_counts=True))}
    print(json.dumps({"pages": int(len(arrays["page"])), "nodes": nodes}))


def prewarm(listing, pages, node):
    """Read the given pages into the page cache with this process preferring `node` (no readahead).

    MPOL_PREFERRED, not MPOL_BIND: node 2 has only ZONE_MOVABLE, so unmovable allocations (page tables) must fall
    back to node 0. Page cache is movable and lands on `node` while it has free memory; scan checks where it went.
    """
    libc = _libc()
    mask = ctypes.c_ulong(1 << node)
    if libc.syscall(SYS_SET_MEMPOLICY, MPOL_PREFERRED, ctypes.byref(mask), 64) < 0:
        raise OSError(ctypes.get_errno(), "set_mempolicy")
    paths = _paths(listing)
    with np.load(pages) as data:
        files, offsets = data["fidx"], data["page"]
    order = np.lexsort((offsets, files))
    files, offsets = files[order], offsets[order]
    bounds = np.flatnonzero(np.diff(files)) + 1
    for chunk_files, chunk_pages in zip(np.split(files, bounds), np.split(offsets, bounds)):
        if not len(chunk_files):
            continue
        fd = os.open(paths[int(chunk_files[0])][0], os.O_RDONLY)
        os.posix_fadvise(fd, 0, 0, POSIX_FADV_RANDOM)
        runs = np.split(chunk_pages, np.flatnonzero(np.diff(chunk_pages) != 1) + 1)
        for run in runs:
            for start in range(0, len(run), 256):  # 1 MiB reads
                part = run[start:start + 256]
                os.pread(fd, len(part) * PAGE, int(part[0]) * PAGE)
        os.close(fd)


# ---- driver -----------------------------------------------------------------------------------------------------

def sudo(*arguments):
    result = subprocess.run(["sudo", "-n", sys.executable, __file__, *map(str, arguments)], check=True, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
    return json.loads(result.stdout.strip().splitlines()[-1]) if result.stdout.strip() else None


def sample(n, seed, out):
    """Eligible pairs of the 10-14 DRAM/CXL run with 5-240 s DRAM duration; random n with a fixed seed."""
    rows = [r for r in csv.DictReader(PAIRED.open())
            if r["eligible"] == "True" and 5 <= float(r["duration_s_node0"]) <= 240]
    chosen = sorted(random.Random(seed).sample(rows, n), key=lambda r: int(r["index"]))
    traces = [{"trace": r["trace"], "source": str(HARNESS / "data" / "native" / f"{r['trace']}.traj.json"),
               "duration_s_20261014": float(r["duration_s_node0"])} for r in chosen]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"seed": seed, "n": n, "eligible": len(rows), "traces": traces}, indent=2) + "\n")
    print(f"{n} of {len(rows)} traces, recorded DRAM time {sum(t['duration_s_20261014'] for t in traces) / 60:.0f} min")


def image_of(source):
    trace = json.loads(Path(source).read_text())
    image = trace["info"]["config"]["environment"]["image"]
    config = json.loads((HARNESS / "configs" / "node0.json").read_text())
    if image == config["sample"]["image_reference_from_trace"]:
        image = config["sample"]["currently_observed_image"]
    return subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image], check=True, text=True,
                          stdout=subprocess.PIPE).stdout.strip()


def replay(source, out):
    started = time.monotonic()
    proc = subprocess.run([sys.executable, str(HARNESS / "experiment.py"), "--schedule", "immediate",
                           "--memory-node", "0", "--output", str(out), source],
                          cwd=HARNESS, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3600)
    (out / "runner.log").write_text(proc.stdout)
    if (out / "events.jsonl").exists():
        subprocess.run([sys.executable, str(HARNESS / "analyze.py"), str(out)], cwd=HARNESS,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    summary = json.loads((out / "summary.json").read_text()) if (out / "summary.json").exists() else {}
    commands = list(csv.DictReader((out / "commands.csv").open())) if (out / "commands.csv").exists() else []
    return {"exit": proc.returncode, "wall_s": time.monotonic() - started,
            "span_s": summary.get("actual_span_s"),
            "command_sum_s": sum(float(c["duration_s"]) for c in commands),
            "commands": len(commands), "timeouts": summary.get("timeouts"),
            "returncode_mismatches": len(summary.get("returncode_mismatches", [None])),
            "infrastructure_passed": summary.get("infrastructure_passed")}


def run(out, reps, limit):
    plan = json.loads((out / "sample.json").read_text())
    log = out / "runs.jsonl"
    done = {(r["trace"], r["condition"], r["rep"]) for r in map(json.loads, log.open())} if log.exists() else set()
    rng = random.Random(plan["seed"])
    for t in plan["traces"][:limit]:
        name, work = t["trace"], out / t["trace"]
        work.mkdir(exist_ok=True)
        conditions = [(c, i) for c in ("dram", "cxl") for i in range(reps)]
        rng.shuffle(conditions)  # consume the RNG for every trace so resumed runs keep the same order
        listing = work / "lowers.json"
        if not listing.exists():
            sudo("lowers", image_of(t["source"]), listing)
        steps = [("discover", 0)] + conditions
        for condition, rep in steps:
            if (name, condition, rep) in done:
                continue
            tag = f"{condition}-{rep}"
            sudo("evict", listing)
            residual = sudo("scan", listing, work / f"{tag}-evicted.npz", "--no-hash")
            record = {"trace": name, "condition": condition, "rep": rep, "residual_after_evict": residual,
                      "started_unix": time.time()}
            if condition != "discover":
                node = 0 if condition == "dram" else 2
                t0 = time.monotonic()
                sudo("prewarm", listing, work / "discover-0-after.npz", node)
                record["prewarm_s"] = time.monotonic() - t0
                record["before"] = sudo("scan", listing, work / f"{tag}-before.npz", "--no-hash")
            record["replay"] = replay(t["source"], work / tag)
            record["after"] = sudo("scan", listing, work / f"{tag}-after.npz",
                                   "--hash" if condition == "discover" else "--no-hash")
            with log.open("a") as stream:
                stream.write(json.dumps(record) + "\n")
            r = record["replay"]
            print(f"{name} {tag}: span {r['span_s']} s, exit {r['exit']}, after {record['after']}", flush=True)
    sudo("evict", listing)


def report(out):
    rows = [json.loads(line) for line in (out / "runs.jsonl").open()]
    by = {}
    for r in rows:
        by.setdefault(r["trace"], []).append(r)
    table, ratios = [], []
    for name, rs in by.items():
        disc = next((r for r in rs if r["condition"] == "discover"), None)
        ok = all(r["replay"]["exit"] == 0 and r["replay"]["infrastructure_passed"] and not r["replay"]["timeouts"]
                 and not r["replay"]["returncode_mismatches"] for r in rs)
        span = {c: [r["replay"]["span_s"] for r in rs if r["condition"] == c] for c in ("dram", "cxl")}
        frac = [r["before"]["nodes"].get("2", 0) / max(1, r["before"]["pages"]) for r in rs if r["condition"] == "cxl"]
        after = [r["after"]["nodes"].get("2", 0) / max(1, r["after"]["pages"]) for r in rs if r["condition"] == "cxl"]
        row = {"trace": name, "ok": ok, "working_set_mib": disc["after"]["pages"] * PAGE / 2**20 if disc else None,
               "dram_s": statistics.median(span["dram"]) if span["dram"] else None,
               "cxl_s": statistics.median(span["cxl"]) if span["cxl"] else None,
               "cxl_prewarm_on_node2": min(frac) if frac else None,
               "cxl_after_on_node2": min(after) if after else None,
               "dram_spread": (max(span["dram"]) / min(span["dram"]) - 1) if len(span["dram"]) > 1 else None}
        if ok and row["dram_s"] and row["cxl_s"]:
            row["ratio"] = row["cxl_s"] / row["dram_s"]
            ratios.append(row["ratio"])
        table.append(row)
    summary = {"traces": len(table), "compared": len(ratios)}
    if ratios:
        q = np.quantile(ratios, [0.1, 0.5, 0.9, 1.0])
        summary.update({"ratio_geomean": float(np.exp(np.mean(np.log(ratios)))), "ratio_p10": float(q[0]),
                        "ratio_median": float(q[1]), "ratio_p90": float(q[2]), "ratio_max": float(q[3])})
    (out / "summary.json").write_text(json.dumps({"summary": summary, "traces": table}, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


def discover(out, limit):
    """Cold working set of every trace (all 264, DRAM only): evict the image's lower files, replay, scan with hashes."""
    sources = sorted((HARNESS / "data" / "native").glob("*.traj.json"))[:limit]
    out.mkdir(parents=True, exist_ok=True)
    log = out / "discover.jsonl"
    done = {json.loads(line)["trace"] for line in log.open()} if log.exists() else set()
    for source in sources:
        name = source.name[:-len(".traj.json")]
        if name in done:
            continue
        work = out / name
        work.mkdir(exist_ok=True)
        listing = work / "lowers.json"
        if not listing.exists():
            sudo("lowers", image_of(str(source)), listing)
        sudo("evict", listing)
        record = {"trace": name, "residual_after_evict": sudo("scan", listing, work / "evicted.npz", "--no-hash"),
                  "started_unix": time.time()}
        record["replay"] = replay(str(source), work / "replay")
        record["after"] = sudo("scan", listing, work / "working-set.npz", "--hash")
        sudo("evict", listing)
        with log.open("a") as stream:
            stream.write(json.dumps(record) + "\n")
        print(f"{name}: {record['after']['pages'] * PAGE / 2**20:.1f} MiB, span {record['replay']['span_s']} s", flush=True)


def _key64(*parts):
    return int.from_bytes(hashlib.blake2b("\0".join(parts).encode(), digest_size=8).digest(), "little")


def dedup(out, seeds):
    """Working-set bytes under four sharing keys, and per-host page cache for random placement on N hosts.

    image:   (image, file, page)        every sandbox of a different image has its own copy (264 traces = 264 images)
    layer:   (layer diff_id, path, page) what a page cache keyed by OCI layer identity shares
    file:    (whole-file digest, page)  needs a content-addressed image format (composefs, Nydus)
    content: page blake2b               KSM-like upper bound; not something a page cache does
    """
    sets = {}
    for line in (out / "discover.jsonl").open():
        r = json.loads(line)
        npz = out / r["trace"] / "working-set.npz"
        if not npz.exists() or not r["after"]["pages"]:
            continue
        listing = json.loads((out / r["trace"] / "lowers.json").read_text())
        with np.load(npz) as data:
            fidx, page, h, fd = data["fidx"], data["page"], data["hash"], data["fdig"]
        files = listing["files"]
        fkey = np.array([_key64(listing["diff_ids"][files[i][0]], files[i][1]) for i in fidx], np.uint64)
        sets[r["trace"]] = {"image": np.arange(len(page)),
                            "layer": np.unique(np.stack([fkey, page.astype(np.uint64)], 1), axis=0),
                            "file": np.unique(np.stack([fd, page.astype(np.uint64)], 1), axis=0),
                            "content": np.unique(h)}
    gib = PAGE / 2**30
    names = sorted(sets)
    sizes = np.array([len(sets[n]["image"]) for n in names]) * PAGE / 2**20
    result = {"traces": len(names), "working_set_mib": {q: float(np.percentile(sizes, q)) for q in (10, 50, 90, 99)}
              | {"mean": float(sizes.mean())}, "keys": {}}
    zero = int.from_bytes(hashlib.blake2b(bytes(PAGE), digest_size=8).digest(), "little")
    for key in ("image", "layer", "file", "content"):
        if key == "image":
            unique = sum(len(sets[n]["image"]) for n in names)
        else:
            unique = len(np.unique(np.concatenate([sets[n][key] for n in names]), axis=0))
        result["keys"][key] = {"unique_gib": unique * gib}
    result["sum_gib"] = result["keys"]["image"]["unique_gib"]
    result["zero_pages_in_content_key"] = int(sum(zero in sets[n]["content"] for n in names))
    hosts = {}
    for n_hosts in (1, 2, 4, 8, 16, 32):
        per = []
        for seed in range(seeds):
            assign = np.random.default_rng(seed).integers(0, n_hosts, len(names))
            per.append(sum(len(np.unique(np.concatenate([sets[names[i]]["layer"] for i in np.flatnonzero(assign == h)]),
                                         axis=0)) for h in range(n_hosts) if (assign == h).any()) * gib)
        hosts[n_hosts] = {"per_host_cache_total_gib": float(np.mean(per)),
                          "over_shared_single_copy": float(np.mean(per)) / result["keys"]["layer"]["unique_gib"]}
    result["random_placement_layer_key"] = hosts
    (out / "dedup.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="op", required=True)
    p = sub.add_parser("lowers"); p.add_argument("image"); p.add_argument("out", type=Path)
    p = sub.add_parser("evict"); p.add_argument("listing")
    p = sub.add_parser("scan"); p.add_argument("listing"); p.add_argument("out")
    p.add_argument("--hash", dest="hashes", action="store_true"); p.add_argument("--no-hash", dest="hashes", action="store_false")
    p = sub.add_parser("prewarm"); p.add_argument("listing"); p.add_argument("pages"); p.add_argument("node", type=int)
    p = sub.add_parser("sample"); p.add_argument("--n", type=int, default=40); p.add_argument("--seed", type=int, default=20261103)
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("run"); p.add_argument("out", type=Path); p.add_argument("--reps", type=int, default=3)
    p.add_argument("--limit", type=int)
    p = sub.add_parser("report"); p.add_argument("out", type=Path)
    p = sub.add_parser("discover"); p.add_argument("out", type=Path); p.add_argument("--limit", type=int)
    p = sub.add_parser("dedup"); p.add_argument("out", type=Path); p.add_argument("--seeds", type=int, default=20)
    a = parser.parse_args()
    if a.op == "lowers":
        lowers(a.image, a.out)
    elif a.op == "evict":
        evict(a.listing)
    elif a.op == "scan":
        scan(a.listing, a.out, a.hashes)
    elif a.op == "prewarm":
        prewarm(a.listing, a.pages, a.node)
    elif a.op == "sample":
        sample(a.n, a.seed, a.out)
    elif a.op == "run":
        run(a.out, a.reps, a.limit)
    elif a.op == "discover":
        discover(a.out, a.limit)
    elif a.op == "dedup":
        dedup(a.out, a.seeds)
    else:
        report(a.out)


if __name__ == "__main__":
    main()
