#!/usr/bin/env python3
"""Time the commands that follow a Firecracker snapshot restore and compare them with the same commands in the VM
that was never taken down. One VM at a time. With --network the guest gets a TAP on the sandbox.py bridge (NAT egress,
set up with sudo); the restored VM reuses the same TAP and address. Without it no root is needed.

For each trace:
  live     boot the microVM and replay the recorded commands. Before each chosen command k (a "point") the guest
           idles for --gap s; the host pauses the VM there, writes a full snapshot (vCPU and device state, all guest
           memory) and copies the two writable disks, then resumes. The VM goes on, so commands k, k+1, ... of this
           run are the memory-resident reference.
  restore  for each point, --reps times per condition in random order: put the disk copies back, start a new
           Firecracker process, load the snapshot (guest memory = private file mapping, pages come in on first
           touch), resume, and time commands k .. k+--follow-1.
             warm   the memory file is in the host page cache (read through once before the load)
             (--dig-holes: the file's all-zero blocks, i.e. guest pages never used, are holes)
             cold   the memory file was evicted from the page cache (fsync + POSIX_FADV_DONTNEED on that file only;
                    no global cache drop). The base image stays cached in both conditions.
Points per trace: command 0 (fresh VM: what a generic post-boot snapshot gives), a heavy command (test, build, run,
install) that had an earlier heavy command before it, and a light command (explore, git, edit) after a heavy one.

Command time = host clock between the guest's SWE_CMD_START and SWE_CMD_END serial lines. At each marker the VMM's
page faults, resident memory, CPU time and disk bytes read are sampled.

  python3 restore_cmd.py --candidates candidates-rl.json --entries NAME ... --out .local/restore-cmd/run1
  python3 restore_cmd.py --report .local/restore-cmd/run1
"""
import argparse
import ctypes
import json
import os
import queue
import random
import shlex
import shutil
import socket
import statistics
import subprocess
import threading
import time
from pathlib import Path

import sandbox
import trace_kinds

WORK = sandbox.LOCAL / "restore-cmd" / "work"
SOCKETS = Path(f"/dev/shm/rcmd-{os.getpid()}")  # API sockets: a unix socket path must stay under 108 bytes
TAP, GUEST_IP, GUEST_MAC = "rct0", "10.200.250.2", "06:00:0a:c8:fa:02"
NETWORK = False
HEAVY, LIGHT = ("test", "build", "run", "install"), ("explore", "git", "edit")
PAGE = os.sysconf("SC_PAGE_SIZE")
TICK = os.sysconf("SC_CLK_TCK")
libc = ctypes.CDLL("libc.so.6", use_errno=True)
libc.mmap.restype = ctypes.c_void_p
libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]


def cached_fraction(path):
    size = path.stat().st_size
    fd = os.open(path, os.O_RDONLY)
    try:
        address = libc.mmap(None, size, 1, 1, fd, 0)  # PROT_READ, MAP_SHARED
        if address in (None, ctypes.c_void_p(-1).value):
            raise OSError(ctypes.get_errno(), "mmap")
        pages = -(-size // PAGE)
        vector = (ctypes.c_ubyte * pages)()
        if libc.mincore(address, size, vector):
            raise OSError(ctypes.get_errno(), "mincore")
        libc.munmap(address, size)
        return sum(1 for b in bytes(vector) if b & 1) / pages
    finally:
        os.close(fd)


def evict(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def read_through(path):
    with open(path, "rb", buffering=0) as stream:
        while stream.read(8 << 20):
            pass


def sample(pid):
    """VMM counters: minor and major faults, CPU s, resident MiB, bytes read from disk."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        rss = int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * PAGE / 2 ** 20
    except (FileNotFoundError, ProcessLookupError, IndexError):
        return None
    try:  # refused at times (the VMM is not always dumpable); major faults still show disk reads
        read_bytes = next(int(line.split()[1]) for line in Path(f"/proc/{pid}/io").read_text().splitlines()
                          if line.startswith("read_bytes:"))
    except (OSError, StopIteration):
        read_bytes = None
    net = 0
    if NETWORK:  # bytes through the guest's TAP, both directions
        net = sum(int(Path(f"/sys/class/net/{TAP}/statistics/{k}_bytes").read_text()) for k in ("rx", "tx"))
    return {"minflt": int(stat[7]), "majflt": int(stat[9]), "cpu_s": (int(stat[11]) + int(stat[12])) / TICK,
            "rss_mib": rss, "read_bytes": read_bytes, "net_bytes": net}


def smaps(pid):
    """VMM memory in MiB: Rss, Pss, Anonymous (private copies), and file pages mapped clean (still the page cache's)."""
    keys = {"Rss", "Pss", "Anonymous", "Private_Clean", "Shared_Clean", "Private_Dirty"}
    out = {}
    for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in keys:
            out[key.lower() + "_mib"] = int(value.split()[0]) / 1024
    return out


def api(sock, method, path, body, timeout=300):
    data = json.dumps(body).encode()
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        s.connect(str(sock))
        s.sendall(f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                  f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
        reply = b""
        while b"\r\n\r\n" not in reply:  # the server keeps the connection open, so read exactly one response
            chunk = s.recv(65536)
            if not chunk:
                break
            reply += chunk
        head, _, body = reply.partition(b"\r\n\r\n")
        length = next((int(line.split(b":")[1]) for line in head.split(b"\r\n")[1:]
                       if line.lower().startswith(b"content-length:")), 0)
        while len(body) < length:
            chunk = s.recv(65536)
            if not chunk:
                break
            body += chunk
    status = int(head.split()[1])
    if status >= 300:
        raise RuntimeError(f"{method} {path}: {status} {body.decode(errors='replace')[-400:]}")


class VM:
    """A Firecracker process whose serial lines starting with SWE_ are stamped and queued."""

    def __init__(self, argv, cpus, log):
        self.process = subprocess.Popen(["numactl", "--membind=0", "taskset", "-c", cpus, str(sandbox.FIRECRACKER), *argv],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.pid, self.events, self.log = self.process.pid, queue.Queue(), log.open("wb")
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for raw in self.process.stdout:
            now = time.monotonic()
            self.log.write(raw)
            line = raw.decode(errors="replace").strip()
            at = line.find("SWE_")
            if at >= 0:
                line = line[at:]
                self.events.put((now, line, sample(self.pid) if line.startswith(("SWE_CMD", "SWE_READY")) else None))
        self.events.put((time.monotonic(), "EOF", None))

    def wait(self, prefix, timeout):
        deadline = time.monotonic() + timeout
        while True:
            try:
                event = self.events.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                raise TimeoutError(f"no {prefix!r} in {timeout:.0f} s") from None
            if event[1].startswith(prefix):
                return event
            if event[1] == "EOF" or event[1].startswith(("SWE_COMPLETE", "SWE_JOB", "SWE_CWD", "SWE_NET")):
                raise RuntimeError(f"guest ended ({event[1]}) before {prefix!r}")

    def stop(self):
        self.process.kill()
        self.process.wait()
        self.process.stdout.close()
        self.log.close()


def command_rows(vm, first, count, timeout):
    """Time commands first .. first+count-1 from the serial markers."""
    rows = []
    for index in range(first, first + count):
        t0, _, s0 = vm.wait(f"SWE_CMD_START {index} ", timeout)
        t1, line, s1 = vm.wait(f"SWE_CMD_END {index} ", timeout)
        row = {"index": index, "s": t1 - t0, "rc": int(line.split()[2]), "start": t0}
        if s0 and s1:
            row.update({k: s1[k] - s0[k] for k in ("minflt", "majflt", "cpu_s", "net_bytes")})
            if s0["read_bytes"] is not None and s1["read_bytes"] is not None:
                row["read_bytes"] = s1["read_bytes"] - s0["read_bytes"]
            row["rss_end_mib"] = s1["rss_mib"]
        rows.append(row)
    return rows


def make_job(entry, image, directory, gaps, count, timeout):
    """sandbox.make_job with the first `count` commands, a wait before the commands in `gaps`, and one timeout."""
    trace = sandbox.replay.load_trace(str(sandbox.REPO / entry["trace"]))
    environment = trace["environment"]
    env = dict(item.split("=", 1) for item in image["env"])
    env.update({"HOME": "/root", "HOSTNAME": "swe-microvm"})
    env.update(environment.get("env", {}))
    job = directory / "job"
    (job / "cmd").mkdir(parents=True)
    shutil.copy2(sandbox.HERE / "guest-init.sh", job / "init")
    if NETWORK:
        (job / "net").write_text(f"{GUEST_IP}/16 {sandbox.GATEWAY} {','.join(sandbox.host_dns())}\n")
    commands = [a["command"] for b in trace["batches"] for a in b["actions"]][:count]
    for index, command in enumerate(commands):
        (job / "cmd" / f"{index:03d}.sh").write_text(command)
        (job / "cmd" / f"{index:03d}.gap").write_text(f"{gaps.get(index, 0.0):.3f}\n")
    argv = ["/microvm/busybox", "env", "-i", *[f"{k}={v}" for k, v in env.items()], *environment["interpreter"]]
    (job / "run").write_text("#!/microvm/busybox sh\nexec " + " ".join(map(shlex.quote, argv))
                             + ' "$(/microvm/busybox cat "$1")"\n')
    (job / "run").chmod(0o755)
    (job / "meta").write_text(f"{len(commands)} {timeout} 1\n")
    (job / "cwd").write_text(entry.get("cwd") or environment["cwd"])
    disk = directory / "job.ext4"
    sandbox.run(["truncate", "-s", "1G", disk])
    sandbox.run(["mkfs.ext4", "-q", "-F", "-L", "swe-job", "-d", job, disk])
    shutil.rmtree(job)


def choose_points(kinds, follow):
    """Command 0, a heavy command with an earlier heavy one before it, a light command after a heavy one."""
    points = {0: "fresh"}
    heavy = [i for i, k in enumerate(kinds) if k in HEAVY]
    repeat = [i for i in heavy if any(kinds[j] == kinds[i] for j in heavy if j < i)]
    pick = (repeat or [i for i in heavy if i >= 1] or [None])[0]
    if pick is not None:
        points[pick] = "heavy"
    after = [i for i, k in enumerate(kinds) if k in LIGHT and heavy and i > heavy[0] and i >= follow
             and all(abs(i - p) >= follow for p in points)]
    if after:
        points[after[len(after) // 2]] = "light"
    return dict(sorted(points.items()))


def copy_sparse(source, destination):
    sandbox.run(["cp", "--sparse=always", str(source), str(destination)])


def run_entry(entry, args, out):
    name = entry["name"]
    image = json.loads((sandbox.image_dir(entry) / "image.json").read_text())
    base = sandbox.image_dir(entry) / "rootfs.ext4"
    trace = sandbox.replay.load_trace(str(sandbox.REPO / entry["trace"]))
    texts = [a["command"] for b in trace["batches"] for a in b["actions"]]
    kinds = [trace_kinds.kind(c) for c in texts]
    points = choose_points(kinds, args.follow)
    count = min(len(texts), max(points) + args.follow)
    memory_mib = args.memory_mib or entry.get("memory_mib", 2048)
    directory = WORK / name
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    result = {"name": name, "image": entry.get("image"), "memory_mib": memory_mib, "vcpus": args.vcpus, "network": NETWORK, "dig_holes": args.dig_holes,
              "points": {str(k): v for k, v in points.items()}, "follow": args.follow,
              "commands": [{"index": i, "kind": kinds[i], "text": texts[i][:200]} for i in range(count)],
              "snapshots": {}, "restores": []}
    make_job(entry, image, directory, {k: args.gap for k in points}, count, args.timeout)
    upper = directory / "upper.ext4"
    sandbox.run(["truncate", "-s", "8G", upper])
    sandbox.run(["mkfs.ext4", "-q", "-F", "-L", "swe-upper", upper])
    config = {"boot-source": {"kernel_image_path": str(sandbox.KERNEL), "initrd_path": str(sandbox.overlay_initrd()),
                              "boot_args": "console=ttyS0 reboot=k panic=1 pci=off"},
              "drives": [{"drive_id": "base", "path_on_host": str(base), "is_root_device": False, "is_read_only": True},
                         {"drive_id": "job", "path_on_host": str(directory / "job.ext4"), "is_root_device": False,
                          "is_read_only": False},
                         {"drive_id": "upper", "path_on_host": str(upper), "is_root_device": False, "is_read_only": False}],
              "machine-config": {"vcpu_count": args.vcpus, "mem_size_mib": memory_mib},
              "balloon": sandbox.balloon_config()}
    if NETWORK:
        config["network-interfaces"] = [{"iface_id": "eth0", "host_dev_name": TAP, "guest_mac": GUEST_MAC}]
    sandbox.save_json(directory / "config.json", config)
    read_through(base)  # the base image is in the host page cache in every condition
    result["base_gib"] = base.stat().st_blocks * 512 / 2 ** 30

    # live run: snapshot at each point, keep going
    sock = SOCKETS / "live.sock"
    sock.unlink(missing_ok=True)
    t_launch = time.monotonic()
    vm = VM(["--api-sock", str(sock), "--config-file", str(directory / "config.json")], args.vm_cpus, directory / "live.log")
    live = []
    try:
        t_ready, _, s_ready = vm.wait("SWE_READY", 120)
        result["boot_s"], result["rss_ready_mib"] = t_ready - t_launch, s_ready["rss_mib"] if s_ready else None
        position = 0
        for point in points:
            live += command_rows(vm, position, point - position, args.timeout + 30)
            position = point
            api(sock, "PATCH", "/vm", {"state": "Paused"})
            snap = directory / f"snap{point}"
            snap.mkdir()
            before, before_smaps = sample(vm.pid), smaps(vm.pid)
            t0 = time.monotonic()
            api(sock, "PUT", "/snapshot/create", {"snapshot_type": "Full", "snapshot_path": str(snap / "state"),
                                                  "mem_file_path": str(snap / "mem")})
            t1 = time.monotonic()
            copy_sparse(directory / "job.ext4", snap / "job.ext4")
            copy_sparse(upper, snap / "upper.ext4")
            if args.dig_holes:  # all-zero blocks of the memory file become holes: reading them needs no disk I/O
                sandbox.run(["fallocate", "--dig-holes", str(snap / "mem")])
            for f in ("mem", "state"):
                fd = os.open(snap / f, os.O_RDONLY)
                os.fsync(fd)
                os.close(fd)
            t2 = time.monotonic()
            result["snapshots"][str(point)] = {
                "create_s": t1 - t0, "copy_sync_s": t2 - t1, "rss_mib": before["rss_mib"] if before else None, "smaps": before_smaps,
                "mem_file_gib": (snap / "mem").stat().st_blocks * 512 / 2 ** 30,
                "state_kib": (snap / "state").stat().st_size / 1024,
                "upper_gib": (snap / "upper.ext4").stat().st_blocks * 512 / 2 ** 30}
            api(sock, "PATCH", "/vm", {"state": "Resumed"})
        live += command_rows(vm, position, count - position, args.timeout + 30)
    finally:
        vm.stop()
    result["live"] = live
    # second live pass on fresh disks, no pause or snapshot: run-to-run spread of the reference
    (directory / "job.ext4").unlink()
    make_job(entry, image, directory, {k: args.gap for k in points}, count, args.timeout)
    sandbox.run(["mkfs.ext4", "-q", "-F", "-L", "swe-upper", upper])
    vm = VM(["--no-api", "--config-file", str(directory / "config.json")], args.vm_cpus, directory / "live2.log")
    try:
        vm.wait("SWE_READY", 120)
        result["live2"] = command_rows(vm, 0, count, args.timeout + 30)
    finally:
        vm.stop()
    sandbox.save_json(out / f"{name}.json", result)

    # restores
    rng = random.Random(args.seed)
    for point in points:
        snap = directory / f"snap{point}"
        order = [c for c in args.conditions for _ in range(args.reps)]
        rng.shuffle(order)
        n = min(args.follow, count - point)
        for rep, condition in enumerate(order):
            copy_sparse(snap / "job.ext4", directory / "job.ext4")
            copy_sparse(snap / "upper.ext4", upper)
            if condition == "cold":
                evict(snap / "mem")
                evict(snap / "state")
            else:
                read_through(snap / "mem")
            row = {"point": point, "condition": condition, "order": rep, "mem_cached": cached_fraction(snap / "mem")}
            sock = SOCKETS / "restore.sock"
            sock.unlink(missing_ok=True)
            t0 = time.monotonic()
            vm = VM(["--api-sock", str(sock)], args.vm_cpus, directory / "restore.log")
            try:
                while not sock.exists():
                    time.sleep(0.0005)
                t1 = time.monotonic()
                api(sock, "PUT", "/snapshot/load", {"snapshot_path": str(snap / "state"),
                                                    "mem_backend": {"backend_type": "File", "backend_path": str(snap / "mem")},
                                                    "resume_vm": True})
                t2 = time.monotonic()
                row.update({"spawn_s": t1 - t0, "load_s": t2 - t1, "after_load": sample(vm.pid)})
                row["commands"] = command_rows(vm, point, n, args.timeout + 30)
                row["resume_to_first_s"] = row["commands"][0]["start"] - t2
                row["smaps_after"] = smaps(vm.pid)
                row["mem_cached_after"] = cached_fraction(snap / "mem")
            except (RuntimeError, TimeoutError) as error:
                row["error"] = str(error)
            finally:
                vm.stop()
            result["restores"].append(row)
            sandbox.save_json(out / f"{name}.json", result)
            status = row.get("error") or " ".join(f"{c['s']:.3f}" for c in row["commands"])
            print(f"  {name} point {point} ({points[point]}) {condition}: load {row.get('load_s', 0) * 1e3:.0f} ms, cmds {status}",
                  flush=True)
    shutil.rmtree(directory)
    return result


def median(values):
    return statistics.median(values) if values else float("nan")


def report(directory):
    files = sorted(directory.glob("*.json"))
    rows = []  # one per (trace, point, command): live time and per-condition medians
    print("| trace | point | cmd | kind | live s | warm s | cold s | warm/live | cold/live | cold MiB read | live net MiB |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for f in files:
        r = json.loads(f.read_text())
        live = {c["index"]: dict(c) for c in r.get("live", [])}
        for c in r.get("live2", []):
            if c["index"] in live:
                live[c["index"]]["s2"] = c["s"]
                live[c["index"]]["s"] = (live[c["index"]]["s"] + c["s"]) / 2
        kinds = {c["index"]: c["kind"] for c in r["commands"]}
        for point, label in r["points"].items():
            point = int(point)
            runs = [x for x in r["restores"] if x["point"] == point and "error" not in x]
            for offset in range(r["follow"]):
                index = point + offset
                if index not in live:
                    continue
                item = {"trace": r["name"], "label": label, "offset": offset, "kind": kinds[index], "live": live[index]["s"],
                        "live_rc": live[index]["rc"], "net_mib": live[index].get("net_bytes", 0) / 2 ** 20, "live_spread": abs(live[index].get("s2", live[index]["s"]) - live[index]["s"]) * 2}
                for condition in ("warm", "cold"):
                    got = [c for x in runs if x["condition"] == condition for c in x["commands"] if c["index"] == index]
                    item[condition] = median([c["s"] for c in got])
                    item[condition + "_n"] = len(got)
                    item[condition + "_read_mib"] = median([c.get("read_bytes", 0) / 2 ** 20 for c in got])
                    item[condition + "_minflt"] = median([c.get("minflt", 0) for c in got])
                    item[condition + "_rc_ok"] = all(c["rc"] == live[index]["rc"] for c in got)
                rows.append(item)
                print(f"| {r['name'][:28]} | {label} | +{offset} | {item['kind']} | {item['live']:.3f} | {item['warm']:.3f} | "
                      f"{item['cold']:.3f} | {item['warm'] / item['live']:.2f} | {item['cold'] / item['live']:.2f} | "
                      f"{item['cold_read_mib']:.0f} | {item['net_mib']:.1f} |")
    print()
    print("| group | n | live s (median) | warm extra ms (median, p90) | cold extra ms (median, p90) | warm ratio | cold ratio |")
    print("|---|---|---|---|---|---|---|")

    def line(title, items):
        items = [i for i in items if i["warm_n"] and i["cold_n"]]
        if not items:
            return
        we = sorted((i["warm"] - i["live"]) * 1e3 for i in items)
        ce = sorted((i["cold"] - i["live"]) * 1e3 for i in items)
        p90 = lambda v: v[min(len(v) - 1, int(0.9 * len(v)))]
        print(f"| {title} | {len(items)} | {median([i['live'] for i in items]):.3f} | {median(we):.0f}, {p90(we):.0f} | "
              f"{median(ce):.0f}, {p90(ce):.0f} | {median([i['warm'] / i['live'] for i in items]):.2f} | "
              f"{median([i['cold'] / i['live'] for i in items]):.2f} |")

    for label in ("fresh", "heavy", "light"):
        for first in (True, False):
            line(f"{label}, {'first command' if first else 'later commands'}",
                 [i for i in rows if i["label"] == label and (i["offset"] == 0) == first])
    for kind in trace_kinds.KINDS:
        line(f"kind {kind}, first command", [i for i in rows if i["kind"] == kind and i["offset"] == 0])
        line(f"kind {kind}, later commands", [i for i in rows if i["kind"] == kind and i["offset"] > 0])
    print()
    print("| trace | boot s | point | resident MiB at snapshot | snapshot s | load ms warm | load ms cold |")
    print("|---|---|---|---|---|---|---|")
    for f in files:
        r = json.loads(f.read_text())
        for point, s in r["snapshots"].items():
            loads = {c: median([x["load_s"] * 1e3 for x in r["restores"]
                                if x["point"] == int(point) and x["condition"] == c and "load_s" in x]) for c in ("warm", "cold")}
            print(f"| {r['name'][:28]} | {r['boot_s']:.2f} | {r['points'][point]} | {s['rss_mib']:.0f} | {s['create_s']:.2f} | "
                  f"{loads['warm']:.0f} | {loads['cold']:.0f} |")
    bad = [(i["trace"], i["label"], i["offset"]) for i in rows if not (i["warm_rc_ok"] and i["cold_rc_ok"])]
    print(f"\nreturn code differs from live in {len(bad)} of {len(rows)} commands: {bad[:10]}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--candidates", type=Path)
    p.add_argument("--entries", nargs="+")
    p.add_argument("--out", type=Path)
    p.add_argument("--report", type=Path)
    p.add_argument("--follow", type=int, default=4, help="commands timed after each point")
    p.add_argument("--reps", type=int, default=3, help="restores per condition and point")
    p.add_argument("--conditions", nargs="+", default=["warm", "cold"], choices=["warm", "cold"])
    p.add_argument("--gap", type=float, default=1.0, help="guest idle time before a point command, s")
    p.add_argument("--timeout", type=int, default=600, help="per-command limit in the guest, s")
    p.add_argument("--vcpus", type=int, default=1)
    p.add_argument("--memory-mib", type=int)
    p.add_argument("--vm-cpus", default="24-27", help="cores for the Firecracker threads")
    p.add_argument("--control-cpus", default="30,31", help="cores for this script")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--dig-holes", action="store_true",
                   help="deallocate the all-zero blocks of each memory file (Firecracker writes every guest page)")
    p.add_argument("--network", action="store_true", help="give the guest a TAP with NAT egress (needs sudo)")
    args = p.parse_args()
    if args.report:
        return report(args.report)
    os.sched_setaffinity(0, {int(c) for c in args.control_cpus.split(",")})
    global NETWORK
    NETWORK = args.network
    if NETWORK:
        sandbox.network_up()
        sandbox.tap_up(TAP)
    entries = {e["name"]: e for e in json.loads(args.candidates.read_text())["traces"]}
    args.out.mkdir(parents=True, exist_ok=True)
    SOCKETS.mkdir(exist_ok=True)
    for name in args.entries:
        started = time.monotonic()
        try:
            result = run_entry(entries[name], args, args.out)
            print(f"{name}: points {result['points']}, {len(result['restores'])} restores, {time.monotonic() - started:.0f} s",
                  flush=True)
        except Exception as error:  # keep going with the next trace
            print(f"{name}: FAILED {type(error).__name__}: {error}", flush=True)
            subprocess.run(["pkill", "-KILL", "-f", str(SOCKETS)], check=False)
    shutil.rmtree(SOCKETS, ignore_errors=True)
    if NETWORK:  # the bridge and its NAT rules stay: other sandbox.py runs share them
        sandbox.sudo("ip", "link", "del", TAP, check=False)


if __name__ == "__main__":
    main()
