#!/usr/bin/env python3
"""CPU, memory and cache of one replayed agent trace over time (docs/agent-workload-plan.md, section 4).

  sudo -n python3 wlchar.py run TRACE.traj.json --node 0 --out DIR     # node 2 = CXL (DCD must hold capacity)

One Docker sandbox per trace on NUMA 0 CPUs. Commands run at their recorded times, so the LLM waits stay in.
The image's files are evicted from the page cache first, so the sandbox's file pages are charged to it and land
on the bound node. Files in DIR:
  cpu.csv       cgroup cpu.stat every 20 ms
  mem.csv       memory.stat, memory.numa_stat, PSI, io.stat, pids, resctrl LLC occupancy and MBM every 100 ms
  perf.csv      cgroup-mode counters every 100 ms: topdown, instructions, cycles, L2/L3 load misses, L3-miss
                stalls, page-walk cycles (perf start time in events.jsonl)
  proc.csv      bpftrace: exec, fork, and every thread exit with its CPU time
  idle.npz      idle page tracking of the sandbox's LRU pages: pages touched between checkpoints (step start,
                step end, every 2 s while waiting); new and dropped pages from background scans every 3 s
  pages.csv     bpftrace: page-cache pages touched through read()/write(), first touch per page per checkpoint
                interval (MGLRU keeps these out of idle page tracking)
  events.jsonl  setup, steps (command, times, return codes), checkpoints
Controller work (this process, samplers, perf, bpftrace, page scans) stays on CPUs 0-1 and their siblings.
With --flush-llc a sweeper on CPU 1 evicts the LLC right before each command (events.jsonl: llc_flush).
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PERF = "/usr/lib/linux-tools-6.8.0-147/perf"
CONTROL_CPUS = "0,1,64,65"
BITMAP = "/sys/kernel/mm/page_idle/bitmap"
RESCTRL = Path("/sys/fs/resctrl")
PERF_EVENTS = ["{slots,topdown-retiring,topdown-bad-spec,topdown-fe-bound,topdown-be-bound,topdown-mem-bound}",
               "instructions,cycles,ref-cycles",
               "mem_load_retired.l3_miss,mem_load_retired.l2_miss,cycle_activity.stalls_l3_miss,"
               "dtlb_load_misses.walk_active"]
MEM_KEYS = ["anon", "file", "file_mapped", "file_dirty", "shmem", "slab", "pagetables", "sock", "kernel_stack",
            "anon_thp", "file_thp", "active_anon", "inactive_anon", "active_file", "inactive_file",
            "pgfault", "pgmajfault", "workingset_refault_file"]
KPF_LRU, KPF_ANON, KPF_HEAD, KPF_TAIL = 5, 12, 15, 16

spec = importlib.util.spec_from_file_location("replay", REPO / "harness/trace-replay/experiment.py")
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


def now():
    return time.monotonic_ns()


def node_pfn_ranges(nodes):
    """Online memory blocks of the given NUMA nodes as [start, end) PFN ranges."""
    block = int(Path("/sys/devices/system/memory/block_size_bytes").read_text(), 16) // 4096
    starts = sorted(int(p.name[6:]) * block for n in nodes for p in Path(f"/sys/devices/system/node/node{n}").glob("memory[0-9]*")
                    if (p / "online").read_text().strip() == "1")
    ranges = []
    for s in starts:
        if ranges and ranges[-1][1] == s:
            ranges[-1][1] = s + block
        else:
            ranges.append([s, s + block])
    return ranges


def pread_all(fd, size, offset):
    """sysfs files such as the idle bitmap return at most one page per call."""
    parts = []
    while size > 0:
        chunk = os.pread(fd, size, offset)
        if not chunk:
            break
        parts.append(chunk)
        size -= len(chunk)
        offset += len(chunk)
    return b"".join(parts)


def pwrite_all(fd, data, offset):
    view = memoryview(data)
    while len(view):
        done = os.pwrite(fd, view, offset)
        view = view[done:]
        offset += done


def word_runs(words, gap=8):
    """Split sorted unique bitmap word indices into runs, joining runs closer than gap words."""
    cut = np.flatnonzero(np.diff(words) > gap) + 1
    return [(int(r[0]), int(r[-1]) + 1) for r in np.split(words, cut) if len(r)]


class Scanner:
    """Idle page tracking over the pages a memory cgroup owns. Only head pages carry the idle bit; a tail page is
    judged by its head, so the state is kept per head with the folio's 4 KiB page count as its weight."""

    CHUNK = 1 << 22   # PFNs per kpagecgroup read; a multiple of 512 so no 2 MiB folio straddles two chunks

    def __init__(self, cgroup, nodes):
        self.ino = os.stat(cgroup).st_ino
        self.ranges = node_pfn_ranges(nodes)
        self.kcg = os.open("/proc/kpagecgroup", os.O_RDONLY)
        self.kfl = os.open("/proc/kpageflags", os.O_RDONLY)
        self.bm = os.open(BITMAP, os.O_RDWR)
        self.heads = np.empty(0, np.uint64)
        self.weight = np.empty(0, np.uint32)
        self.anon = np.empty(0, bool)
        self.log = {"accessed": [], "new": [], "dropped": []}
        self.cps, self.scans = [], []
        import threading
        self.lock = threading.Lock()

    def owned(self):
        heads, weight, anon = [], [], []
        for lo, hi in self.ranges:
            for s in range(lo, hi, self.CHUNK):
                e = min(hi, s + self.CHUNK)
                cg = np.frombuffer(pread_all(self.kcg, (e - s) * 8, s * 8), np.uint64)
                idx = np.flatnonzero(cg == self.ino)
                if not len(idx):
                    continue
                a, b = int(idx[0]), int(idx[-1]) + 1
                fl = np.frombuffer(pread_all(self.kfl, (b - a) * 8, (s + a) * 8), np.uint64)
                f = fl[idx - a]
                keep = ((f >> np.uint64(KPF_LRU)) & np.uint64(1)).astype(bool)
                tail = ((f >> np.uint64(KPF_TAIL)) & np.uint64(1)).astype(bool)
                is_head = ((fl >> np.uint64(KPF_HEAD)) & np.uint64(1)).astype(bool)
                last_head = np.maximum.accumulate(np.where(is_head, np.arange(b - a), -1))[idx - a]
                pfn = (s + idx).astype(np.uint64)
                head = np.where(tail & (last_head >= 0), (s + a + last_head).astype(np.uint64), pfn)
                heads.append(head[keep])
                anon.append(((f[keep] >> np.uint64(KPF_ANON)) & np.uint64(1)).astype(bool))
        if not heads:
            return np.empty(0, np.uint64), np.empty(0, np.uint32), np.empty(0, bool)
        head, anon = np.concatenate(heads), np.concatenate(anon)
        u, first, count = np.unique(head, return_index=True, return_counts=True)
        return u, count.astype(np.uint32), anon[first]

    def touch_bits(self, heads, write):
        """Read the idle bits of heads (True = idle, i.e. not accessed since marked); if write, mark them idle."""
        if not len(heads):
            return np.empty(0, bool)
        words = heads // np.uint64(64)
        bits = heads % np.uint64(64)
        uw, inv = np.unique(words, return_inverse=True)
        mask = np.zeros(len(uw), np.uint64)
        np.bitwise_or.at(mask, inv, np.uint64(1) << bits)
        current = np.zeros(len(uw), np.uint64)
        for a, b in word_runs(uw):
            lo, hi = np.searchsorted(uw, a), np.searchsorted(uw, b)
            span = np.frombuffer(pread_all(self.bm, (b - a) * 8, a * 8), np.uint64)
            current[lo:hi] = span[(uw[lo:hi] - np.uint64(a)).astype(np.int64)]
            if write:
                out = np.zeros(b - a, np.uint64)
                out[(uw[lo:hi] - np.uint64(a)).astype(np.int64)] = mask[lo:hi]
                pwrite_all(self.bm, out.tobytes(), a * 8)
        return ((current[inv] >> bits) & np.uint64(1)).astype(bool)

    def checkpoint(self, label):
        """Pages touched since the last checkpoint (or since a background scan found them), then mark all idle."""
        with self.lock:
            t0 = now()
            accessed = ~self.touch_bits(self.heads, write=True)
            rec = {"label": label, "t_ns": t0, "read_mark_s": (now() - t0) / 1e9, "heads": int(len(self.heads)),
                   "tracked_4k": int(self.weight.sum()), "tracked_anon_4k": int(self.weight[self.anon].sum()),
                   "accessed_anon_4k": int(self.weight[accessed & self.anon].sum()),
                   "accessed_file_4k": int(self.weight[accessed & ~self.anon].sum())}
            self.log["accessed"].append(np.stack([self.heads[accessed], self.weight[accessed], self.anon[accessed]])
                                        .astype(np.uint32))
            self.cps.append(rec)
        return rec

    def discover(self, stop, period):
        """Background loop: find the pages the cgroup owns now; new ones are marked idle at once (their first touch is
        the allocation, which the scan window [t_start, t_end] brackets), pages no longer owned are dropped."""
        while not stop.is_set():
            t0 = now()
            heads, weight, anon = self.owned()
            t1 = now()
            with self.lock:
                fresh = ~np.isin(heads, self.heads, assume_unique=True)
                gone = ~np.isin(self.heads, heads, assume_unique=True)
                self.touch_bits(heads[fresh], write=True)
                self.log["new"].append(np.stack([heads[fresh], weight[fresh], anon[fresh]]).astype(np.uint32))
                self.log["dropped"].append(np.stack([self.heads[gone], self.weight[gone], self.anon[gone]]).astype(np.uint32))
                self.scans.append((t0, t1))
                self.heads, self.weight, self.anon = heads, weight, anon
            stop.wait(max(0.0, period - (now() - t0) / 1e9))

    def save(self, path):
        arrays = {"cp_t_ns": np.array([r["t_ns"] for r in self.cps], np.int64),
                  "scan_t_ns": np.array(self.scans, np.int64).reshape(-1, 2)}
        for kind, items in self.log.items():
            arrays[f"{kind}_len"] = np.array([x.shape[1] for x in items], np.int64)
            arrays[kind] = np.concatenate(items, axis=1) if items else np.empty((3, 0), np.uint32)
        np.savez_compressed(path, **arrays)


def cmd_scan(args):
    """Scanner process: one JSON request per stdin line, one JSON reply per stdout line; scans run in a thread."""
    import threading
    scanner = Scanner(args.cgroup, [int(n) for n in args.nodes.split(",")])
    stop = threading.Event()
    thread = threading.Thread(target=scanner.discover, args=(stop, args.period), daemon=True)
    thread.start()
    while not scanner.scans:
        time.sleep(.05)
    print(json.dumps({"ready": True, "ranges": scanner.ranges}), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        if request["op"] == "close":
            stop.set()
            thread.join()
            scanner.save(args.out)
            print(json.dumps({"checkpoints": len(scanner.cps), "scans": len(scanner.scans)}), flush=True)
            return
        print(json.dumps(scanner.checkpoint(request["label"])), flush=True)


def read_kv(path):
    return dict(line.split()[:2] for line in path.read_text().splitlines())


def cmd_sweep(args):
    """LLC sweeper on a controller CPU: on each stdin line, read every 64 B line of a buffer a little larger than the
    LLC (60 MB) eight times, so the sandbox's lines are evicted (what a sandbox finds after it moves to another node).
    The LLC lets much larger sweeps stream through: on a process holding 50 MB of LLC, reading a 256 MB or 1 GB buffer
    that was already touched left 28-52 MB, while 72 MB x 8 left 0 MB for DRAM and CXL memory alike, in 30 ms."""
    buf = np.ones(args.mb * 2**20 // 8, np.uint64)
    print("ready", flush=True)
    for _ in sys.stdin:
        t = now()
        total = sum(int(buf[::8].sum()) for _ in range(args.passes))
        print(json.dumps({"sweep_s": (now() - t) / 1e9, "check": total & 1}), flush=True)


def cmd_sample(args):
    """Sampler process: cpu.stat every 20 ms; memory, pressure, io and resctrl every 5th tick. Stops on SIGTERM."""
    cg, mon = Path(args.cgroup), Path(args.mon)
    out_cpu, out_mem = open(Path(args.out) / "cpu.csv", "w"), open(Path(args.out) / "mem.csv", "w")
    out_cpu.write("t_ns,usage_usec,user_usec,system_usec,nr_throttled\n")
    numa_cols = [f"{k}_N{n}" for k in ("anon", "file") for n in (0, 2)]
    pressure_cols = [f"{k}_{w}_usec" for k in ("cpu", "memory", "io") for w in ("some", "full")]
    out_mem.write(",".join(["t_ns", "memory_current", "pids_current", *MEM_KEYS, *numa_cols, *pressure_cols,
                            "io_rbytes", "io_wbytes", "llc_occupancy", "mbm_total_bytes", "mbm_local_bytes"]) + "\n")
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    tick, period = 0, 20_000_000
    start = now()
    while not stop:
        t = now()
        try:
            c = read_kv(cg / "cpu.stat")
            out_cpu.write(f"{t},{c['usage_usec']},{c['user_usec']},{c['system_usec']},{c.get('nr_throttled', 0)}\n")
            if tick % 5 == 0:
                m = read_kv(cg / "memory.stat")
                numa = {}
                for line in (cg / "memory.numa_stat").read_text().splitlines():
                    kind, *nodes = line.split()
                    if kind in ("anon", "file"):
                        for item in nodes:
                            numa[f"{kind}_{item.split('=')[0]}"] = item.split("=")[1]
                pressure = []
                for kind in ("cpu", "memory", "io"):
                    lines = (cg / f"{kind}.pressure").read_text().splitlines()
                    total = {l.split()[0]: l.split("total=")[1] for l in lines}
                    pressure += [total.get("some", ""), total.get("full", "")]
                rb = wb = 0
                for line in (cg / "io.stat").read_text().splitlines():
                    for item in line.split()[1:]:
                        key, value = item.split("=")
                        rb += int(value) if key == "rbytes" else 0
                        wb += int(value) if key == "wbytes" else 0
                rdt = [(mon / "mon_data/mon_L3_00" / f).read_text().strip() for f in
                       ("llc_occupancy", "mbm_total_bytes", "mbm_local_bytes")]
                out_mem.write(",".join(str(v) for v in [
                    t, (cg / "memory.current").read_text().strip(), (cg / "pids.current").read_text().strip(),
                    *[m.get(k, "") for k in MEM_KEYS], *[numa.get(k, "") for k in numa_cols], *pressure,
                    rb, wb, *rdt]) + "\n")
        except (OSError, KeyError):
            pass   # the cgroup goes away at the end
        tick += 1
        delay = start + tick * period - now()
        if delay > 0:
            time.sleep(delay / 1e9)
    out_cpu.close()
    out_mem.close()


def evict_image(root):
    """Drop the page cache of every regular file in the container's root (overlayfs passes fadvise down)."""
    files = size = 0
    for top, dirs, names in os.walk(root):
        if top == root:
            dirs[:] = [d for d in dirs if d not in ("proc", "sys", "dev")]
        for name in names:
            path = os.path.join(top, name)
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | os.O_NONBLOCK)
            except OSError:
                continue
            try:
                st = os.fstat(fd)
                if (st.st_mode & 0o170000) == 0o100000:
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                    files += 1
                    size += st.st_size
            except OSError:
                pass
            finally:
                os.close(fd)
    return files, size


def cmd_run(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    log = open(out / "events.jsonl", "w")

    def record(event, **values):
        log.write(json.dumps({"event": event, "t_ns": now(), **values}) + "\n")
        log.flush()

    os.sched_setaffinity(0, {int(c) for c in CONTROL_CPUS.split(",")})
    trace = replay.load_trace(args.trace)
    env = trace["environment"]
    node = args.node
    mems = "0" if node == 0 else f"0,{node}"
    name = f"wl-{trace['name']}-n{node}"[:63]
    helper = replay.build_numa_helper(out)
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    replay.docker("run", "-d", "--name", name, "--cpuset-cpus", args.cpus, "--cpuset-mems", mems,
                  "--memory", "32g", "--memory-swap", "32g", "--pids-limit", "16384", "-w", env["cwd"],
                  "--mount", f"type=bind,src={helper},dst=/opt/mini-numa-bind,readonly", "--cap-add", "SYS_NICE",
                  env["image"], "/opt/mini-numa-bind", str(node), "sleep", "infinity")
    cgroup = replay.container_group(name)
    pid = replay.docker("inspect", "--format", "{{.State.Pid}}", name)
    procs, mon = [], RESCTRL / "mon_groups" / f"wl_{os.getpid()}"
    try:
        t = now()
        files, size = evict_image(f"/proc/{pid}/root")
        record("setup", trace=args.trace, name=trace["name"], image=env["image"], node=node, cpus=args.cpus,
               cgroup=str(cgroup), commands=trace["command_count"], recorded_s=trace["last"] - trace["first"],
               evicted_files=files, evicted_bytes=size, evict_s=(now() - t) / 1e9,
               kernel=os.uname().release, git=subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                                                             capture_output=True, text=True).stdout.strip())
        mon.mkdir()
        (mon / "cpus_list").write_text(args.cpus)
        me = [sys.executable, str(Path(__file__).resolve())]
        procs.append(subprocess.Popen([*me, "sample", "--cgroup", str(cgroup), "--mon", str(mon), "--out", str(out)]))
        sweeper = None
        if args.flush_llc:
            sweeper = subprocess.Popen(["taskset", "-c", "1", *me, "sweep", "--mb", "72", "--passes", "8"], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, text=True, bufsize=1)
            procs.append(sweeper)
            assert sweeper.stdout.readline().strip() == "ready"
        record("perf_start")
        procs.append(subprocess.Popen([PERF, "stat", "-a", "-C", args.cpus, "-I", "100", "-x", ",", "--for-each-cgroup",
                                       str(cgroup.relative_to("/sys/fs/cgroup")), *[x for e in PERF_EVENTS for x in ("-e", e)],
                                       "-o", str(out / "perf.csv")]))
        headers = REPO / "experiments/contention/.local/bpftrace-ksrc"
        (headers / "include/linux").mkdir(parents=True, exist_ok=True)
        (headers / "include/linux/kconfig.h").touch()
        bt_env = {**os.environ, "BPFTRACE_KERNEL_SOURCE": str(headers), "BPFTRACE_KERNEL_BUILD": str(headers),
                  "BPFTRACE_MAX_MAP_KEYS": str(1 << 22), "BPFTRACE_PERF_RB_PAGES": "256"}
        for script, output, extra in (("proc.bt", "proc.csv", []), ("pages.bt", "pages.csv", [str(os.getpid())])):
            procs.append(subprocess.Popen(["bpftrace", "-o", str(out / output), str(HERE / script), str(cgroup), *extra],
                                          env=bt_env, stdout=subprocess.DEVNULL))
        scanner = subprocess.Popen([*me, "scan", "--cgroup", str(cgroup), "--nodes", mems, "--period", str(args.scan_s),
                                    "--out", str(out / "idle.npz")],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        record("scanner", **json.loads(scanner.stdout.readline()))
        deadline = time.monotonic() + 60
        for output in ("proc.csv", "pages.csv"):
            while not (out / output).exists() or "Attaching" not in (out / output).read_text(errors="ignore")[:200]:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"bpftrace did not attach ({output})")
                time.sleep(.2)

        last = {"cp": 0}

        def checkpoint(label, **values):
            os.kill(os.getpid(), 0)   # pages.bt starts a new generation
            last["cp"] = now()
            scanner.stdin.write(json.dumps({"op": "cp", "label": label}) + "\n")
            record("checkpoint", **json.loads(scanner.stdout.readline()), **values)

        def wait_until(t_end):
            while True:
                t = now()
                if t >= t_end:
                    return
                if t - last["cp"] >= args.cp_s * 1e9 and t_end - t > .3e9:
                    checkpoint("wait")
                    continue
                time.sleep(min(.05, (t_end - t) / 1e9))

        checkpoint("setup")
        wait_until(now() + int(3e9))
        clock = now()
        prefix = ["docker", "exec", "-w", env["cwd"], *[x for k, v in env.get("env", {}).items() for x in ("-e", f"{k}={v}")],
                  name, "/opt/mini-numa-bind", str(node), *env["interpreter"]]
        with open(out / "commands.log", "w") as clog:
            for index, batch in enumerate(trace["batches"]):
                planned = clock + int((batch["at"] - trace["first"]) * 1e9)
                wait_until(planned)
                for action_index, action in enumerate(batch["actions"]):
                    checkpoint("start", batch=index)
                    if sweeper:
                        before = int((mon / "mon_data/mon_L3_00/llc_occupancy").read_text())
                        sweeper.stdin.write("\n")
                        swept = json.loads(sweeper.stdout.readline())
                        record("llc_flush", batch=index, sweep_s=swept["sweep_s"], llc_before=before,
                               llc_after=int((mon / "mon_data/mon_L3_00/llc_occupancy").read_text()))
                    clog.write(f"\n--- batch {index} ---\n{action['command']}\n")
                    clog.flush()
                    started = now()
                    record("command_start", batch=index, action=action_index, lateness_s=max(0, started - planned) / 1e9,
                           command=action["command"])
                    code, timed_out = replay.run_action([*prefix, action["command"]], clog, env.get("timeout", 60),
                                                        {"failure": None}, _NeverSet())
                    ended = now()
                    expected = batch["observations"][action_index]["returncode"] if batch["observations"] else None
                    record("command_end", batch=index, action=action_index, started_ns=started, duration_s=(ended - started) / 1e9,
                           returncode=code, expected_returncode=expected, timed_out=timed_out)
                    checkpoint("end", batch=index)
        wait_until(now() + int(args.tail_s * 1e9))
        scanner.stdin.write(json.dumps({"op": "close"}) + "\n")
        record("scanner_closed", **json.loads(scanner.stdout.readline()))
        scanner.wait(timeout=60)
    finally:
        for p in procs:
            if p.poll() is None:
                p.send_signal(signal.SIGINT if p.args[0] in (PERF, "bpftrace") else signal.SIGTERM)
        for p in procs:
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                p.kill()
        record("final_memory", peak=(cgroup / "memory.peak").read_text().strip() if (cgroup / "memory.peak").exists() else None,
               events=read_kv(cgroup / "memory.events") if cgroup.exists() else None)
        replay.docker("rm", "-f", name)
        if mon.exists():
            mon.rmdir()
        log.close()
        owner = os.environ.get("SUDO_UID")
        if owner:
            for path in [out, *out.rglob("*")]:
                os.chown(path, int(owner), int(os.environ.get("SUDO_GID", owner)))


class _NeverSet:
    def is_set(self):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("trace")
    p.add_argument("--node", type=int, default=0, help="memory node the sandbox is bound to (0 DRAM, 2 CXL)")
    p.add_argument("--cpus", default="2-31")
    p.add_argument("--out", required=True)
    p.add_argument("--cp-s", type=float, default=2.0, help="checkpoint period while waiting")
    p.add_argument("--scan-s", type=float, default=3.0, help="period of the background scans for the cgroup's pages")
    p.add_argument("--tail-s", type=float, default=20.0, help="idle time kept after the last command")
    p.add_argument("--flush-llc", action="store_true",
                   help="evict the LLC from a controller CPU right before each command (a sandbox that just moved)")
    p = sub.add_parser("sweep")
    p.add_argument("--mb", type=int, default=72)
    p.add_argument("--passes", type=int, default=8)
    p = sub.add_parser("scan")
    p.add_argument("--cgroup", required=True)
    p.add_argument("--nodes", required=True)
    p.add_argument("--period", type=float, default=3.0)
    p.add_argument("--out", required=True)
    p = sub.add_parser("sample")
    p.add_argument("--cgroup", required=True)
    p.add_argument("--mon", required=True)
    p.add_argument("--out", required=True)
    args = parser.parse_args()
    {"run": cmd_run, "scan": cmd_scan, "sample": cmd_sample, "sweep": cmd_sweep}[args.cmd](args)


if __name__ == "__main__":
    main()
