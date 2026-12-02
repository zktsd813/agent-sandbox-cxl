#!/usr/bin/env python3
"""Create and remove real Firecracker microVMs concurrently, timing every stage of one creation. Run as root.

--n microVMs are split over P worker processes, each pinned to one core. A worker creates its VMs one after another
(the next one starts when the previous guest is ready), so P VMs are being created at any time:
  disk    job disk (mkfs.ext4 -d), sparse 8 GiB writable disk (mkfs.ext4), VMM config
  tap     persistent TAP by ioctl, attached to a bridge and set up        (--net ondemand; `pre` makes them before
          the clock, `none` boots without a network device)
  boot    Firecracker start -> SWE_READY on the serial console (KVM VM, guest kernel, overlay mount, guest network,
          agent start); VMM CPU and runqueue wait from schedstat at READY
The guests then idle. After every VM is ready the workers remove theirs:
  kill    SIGTERM -> process exit (guest memory freed, KVM VM destroyed, TAP fd closed)
  tap     TAP removed by clearing persist
  files   job and writable disks deleted
--mixed creates a second set while the first is being removed (P workers each).
Same disks, kernel and VM config as `sandbox.py`; VMs run on cores 0..--cores-1 with memory on NUMA node 0.

  sudo python3 create_vm.py --candidates .local/reward-eval/candidates.json --entry NAME --n 192 \\
      --workers 1 4 16 32 --net ondemand --rounds 2 --out .local/create-vm/scale.json
"""
import argparse
import fcntl
import json
import multiprocessing
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import time
from pathlib import Path

import sandbox

TUNSETIFF, TUNSETPERSIST, IFF_TAP, IFF_NO_PI = 0x400454CA, 0x400454CB, 0x0002, 0x1000
SIOCGIFFLAGS, SIOCSIFFLAGS, SIOCBRADDIF, IFF_UP = 0x8913, 0x8914, 0x89A2, 0x1
BRIDGE = b"cvbr0"
WORK = sandbox.LOCAL / "create-vm" / "work"
READY_TIMEOUT_S = 120


def tap_name(i):
    return f"cvt{i}".encode()


def tap_add(i, sock):
    name = tap_name(i)
    fd = os.open("/dev/net/tun", os.O_RDWR)
    fcntl.ioctl(fd, TUNSETIFF, struct.pack("16sH22x", name, IFF_TAP | IFF_NO_PI))
    fcntl.ioctl(fd, TUNSETPERSIST, 1)
    os.close(fd)
    fcntl.ioctl(sock, SIOCBRADDIF, struct.pack("16si20x", BRIDGE, socket.if_nametoindex(name.decode())))
    flags = struct.unpack("16sH22x", fcntl.ioctl(sock, SIOCGIFFLAGS, struct.pack("16sH22x", name, 0)))[1]
    fcntl.ioctl(sock, SIOCSIFFLAGS, struct.pack("16sH22x", name, flags | IFF_UP))


def tap_del(i):
    fd = os.open("/dev/net/tun", os.O_RDWR)
    fcntl.ioctl(fd, TUNSETIFF, struct.pack("16sH22x", tap_name(i), IFF_TAP | IFF_NO_PI))
    fcntl.ioctl(fd, TUNSETPERSIST, 0)
    os.close(fd)


def vmm_stats(pid):
    run_ns = wait_ns = 0
    for task in Path(f"/proc/{pid}/task").iterdir():
        try:
            r, w, _ = (task / "schedstat").read_text().split()
            run_ns, wait_ns = run_ns + int(r), wait_ns + int(w)
        except (FileNotFoundError, ProcessLookupError, ValueError):
            pass
    rss = next(int(line.split()[1]) for line in Path(f"/proc/{pid}/status").read_text().splitlines()
               if line.startswith("VmRSS:"))
    return run_ns, wait_ns, rss


def create(i, entry, image, net, memory_mib, vm_cpus, sock):
    """One creation; returns (row, process)."""
    directory = WORK / f"vm{i}"
    row = {"id": i, "t0": time.monotonic()}
    directory.mkdir(parents=True)
    guest_net = (f"10.201.{1 + i // 250}.{2 + i % 250}/16", "10.201.0.1", "10.201.0.1") if net != "none" else None
    sandbox.make_job(entry, image, directory, 0.0, guest_net)
    upper = directory / "upper.ext4"
    sandbox.run(["truncate", "-s", "8G", upper])
    sandbox.run(["mkfs.ext4", "-q", "-F", "-L", "swe-upper", upper])
    config = {"boot-source": {"kernel_image_path": str(sandbox.KERNEL), "initrd_path": str(sandbox.overlay_initrd()),
                              "boot_args": "console=ttyS0 reboot=k panic=1 pci=off"},
              "drives": [{"drive_id": "base", "path_on_host": str(sandbox.image_dir(entry) / "rootfs.ext4"),
                          "is_root_device": False, "is_read_only": True},
                         {"drive_id": "job", "path_on_host": str(directory / "job.ext4"), "is_root_device": False,
                          "is_read_only": False},
                         {"drive_id": "upper", "path_on_host": str(upper), "is_root_device": False, "is_read_only": False}],
              "machine-config": {"vcpu_count": 1, "mem_size_mib": memory_mib},
              "balloon": sandbox.balloon_config()}
    if net != "none":
        config["network-interfaces"] = [{"iface_id": "eth0", "host_dev_name": tap_name(i).decode(),
                                         "guest_mac": f"06:00:0a:c9:{1 + i // 250:02x}:{2 + i % 250:02x}"}]
    sandbox.save_json(directory / "config.json", config)
    t1 = time.monotonic()
    if net == "ondemand":
        tap_add(i, sock)
    t2 = time.monotonic()
    proc = subprocess.Popen(["numactl", "--membind=0", "taskset", "-c", vm_cpus, str(sandbox.FIRECRACKER), "--no-api",
                             "--config-file", str(directory / "config.json")],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    fd, seen, deadline = proc.stdout.fileno(), b"", t2 + READY_TIMEOUT_S
    while b"SWE_READY" not in seen:
        if not select.select([fd], [], [], max(0.0, deadline - time.monotonic()))[0]:
            row["error"] = "ready timeout"
            break
        chunk = os.read(fd, 65536)
        if not chunk:
            row["error"] = "exited before ready: " + seen[-300:].decode(errors="replace")
            break
        seen = (seen + chunk)[-4096:]
    t3 = time.monotonic()
    if "error" not in row:
        run_ns, wait_ns, rss = vmm_stats(proc.pid)
        row.update({"boot_cpu_s": run_ns / 1e9, "boot_wait_s": wait_ns / 1e9, "rss_ready_mib": rss / 1024})
    row.update({"disk_s": t1 - row["t0"], "tap_s": t2 - t1, "boot_s": t3 - t2, "create_s": t3 - row["t0"], "t_ready": t3})
    return row, proc


def remove(i, proc, net):
    row = {"id": i, "r0": time.monotonic(), "alive": proc.poll() is None}
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        row["killed"] = True
    proc.stdout.close()
    t1 = time.monotonic()
    if net != "none":
        tap_del(i)
    t2 = time.monotonic()
    shutil.rmtree(WORK / f"vm{i}")
    t3 = time.monotonic()
    row.update({"kill_s": t1 - row["r0"], "rm_tap_s": t2 - t1, "files_s": t3 - t2, "remove_s": t3 - row["r0"], "r_end": t3})
    return row


def worker(cpu, ids, entry, image, args, vm_cpus, create_gate, remove_gate, pipe):
    os.sched_setaffinity(0, {cpu})
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    create_gate.wait()
    rows, procs = [], {}
    for i in ids:
        try:
            row, procs[i] = create(i, entry, image, args.net, args.memory_mib, vm_cpus, sock)
        except Exception as error:  # report, keep the cell going
            row = {"id": i, "error": repr(error)}
        rows.append(row)
    pipe.send(rows)
    remove_gate.wait()
    removed = []
    for i in ids:
        if i in procs:
            try:
                removed.append(remove(i, procs[i], args.net))
            except Exception as error:
                removed.append({"id": i, "error": repr(error)})
    pipe.send(removed)
    pipe.close()


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))] if values else None


def summarize(rows, keys, start_key, end_key):
    ok = [r for r in rows if "error" not in r]
    out = {"n": len(rows), "errors": [r["error"] for r in rows if "error" in r][:3],
           "error_count": sum("error" in r for r in rows)}
    if ok:
        out["wall_s"] = max(r[end_key] for r in ok) - min(r[start_key] for r in ok)
        for key in keys:
            v = [r[key] for r in ok if key in r]
            if v:
                out[key] = {"mean": sum(v) / len(v), "p50": pct(v, 50), "p90": pct(v, 90), "p99": pct(v, 99), "max": max(v)}
    return out


CREATE_KEYS = ("disk_s", "tap_s", "boot_s", "boot_cpu_s", "boot_wait_s", "create_s", "rss_ready_mib")
REMOVE_KEYS = ("kill_s", "rm_tap_s", "files_s", "remove_s")


def spawn(context, cpus, ids, entry, image, args, vm_cpus, create_gate, remove_gate):
    group = []
    for w, cpu in enumerate(cpus):
        parent, child = context.Pipe(duplex=False)
        p = context.Process(target=worker, args=(cpu, ids[w::len(cpus)], entry, image, args, vm_cpus, create_gate,
                                                 remove_gate, child))
        p.start()
        child.close()
        group.append((p, parent))
    return group


def collect(group):
    return [row for _, pipe in group for row in pipe.recv()]


def pre_taps(ids, args):
    if args.net == "pre":
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for i in ids:
            tap_add(i, sock)
        subprocess.run(["udevadm", "settle"], check=False)


def run_cell(context, entry, image, args, workers):
    vm_cpus = f"0-{args.cores - 1}"
    ids = list(range(args.n))
    pre_taps(ids, args)
    g1, g2 = context.Barrier(workers + 1), context.Barrier(workers + 1)
    group = spawn(context, range(workers), ids, entry, image, args, vm_cpus, g1, g2)
    g1.wait()
    created = collect(group)
    time.sleep(args.idle_s)
    g2.wait()
    removed = collect(group)
    for p, _ in group:
        p.join()
    return {"create": summarize(created, CREATE_KEYS, "t0", "t_ready"),
            "remove": summarize(removed, REMOVE_KEYS, "r0", "r_end"),
            "alive_at_remove": sum(r.get("alive", False) for r in removed)}


def run_mixed(context, entry, image, args, workers):
    """Set A is created alone, then removed while set B is created; B's creation is the result."""
    vm_cpus = f"0-{args.cores - 1}"
    a_ids, b_ids = list(range(args.n)), list(range(args.n, 2 * args.n))
    pre_taps(a_ids + b_ids, args)
    g1, g2, g3 = context.Barrier(workers + 1), context.Barrier(2 * workers + 1), context.Barrier(workers + 1)
    a = spawn(context, range(workers), a_ids, entry, image, args, vm_cpus, g1, g2)
    b = spawn(context, range(workers, 2 * workers), b_ids, entry, image, args, vm_cpus, g2, g3)
    g1.wait()
    a_created = collect(a)
    time.sleep(args.idle_s)
    g2.wait()
    a_removed, b_created = collect(a), collect(b)
    g3.wait()
    b_removed = collect(b)
    for p, _ in a + b:
        p.join()
    return {"create_alone": summarize(a_created, CREATE_KEYS, "t0", "t_ready"),
            "remove_during_create": summarize(a_removed, REMOVE_KEYS, "r0", "r_end"),
            "create_during_remove": summarize(b_created, CREATE_KEYS, "t0", "t_ready"),
            "remove_alone": summarize(b_removed, REMOVE_KEYS, "r0", "r_end")}


def links():
    return [line.split(":")[1].strip().split("@")[0]
            for line in subprocess.run(["ip", "-o", "link"], capture_output=True, text=True).stdout.splitlines()]


def cleanup():
    subprocess.run(["pkill", "-f", str(WORK)], check=False)
    for name in links():
        if name.startswith("cvt") or name == BRIDGE.decode():
            subprocess.run(["ip", "link", "del", name], check=False)
    shutil.rmtree(WORK, ignore_errors=True)


def drain():
    """Wait until no cvt* link is left, so one cell's removals do not leak into the next."""
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and any(n.startswith("cvt") for n in links()):
        time.sleep(0.2)
    subprocess.run(["udevadm", "settle"], check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--entry", required=True)
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--n", type=int, default=192)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 4, 16, 32])
    parser.add_argument("--net", choices=["none", "pre", "ondemand"], nargs="+", default=["ondemand"])
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--cores", type=int, default=32, help="VMs run on cores 0..cores-1")
    parser.add_argument("--control-cpu", type=int, default=95)
    parser.add_argument("--memory-mib", type=int, default=2048)
    parser.add_argument("--idle-s", type=float, default=2.0)
    parser.add_argument("--mixed", action="store_true")
    args = parser.parse_args()
    if os.geteuid():
        raise SystemExit("run as root")
    os.sched_setaffinity(0, {args.control_cpu})
    entry = next(e for e in json.loads(args.candidates.read_text())["traces"] if e["name"] == args.entry)
    image = json.loads((sandbox.image_dir(entry) / "image.json").read_text())
    cleanup()
    WORK.mkdir(parents=True)
    # One long `sleep` with a long command timeout: the guests stay up until they are removed.
    config = json.loads((sandbox.REPO / entry["trace"]).read_text())["info"]["config"]
    config["environment"]["timeout"] = 86400
    trace = WORK / "idle.traj.json"
    trace.write_text(json.dumps({"instance_id": "idle", "trajectory_format": "create-vm",
                                 "info": {"config": config, "exit_status": "Idle", "submission": ""},
                                 "messages": [{"role": "assistant", "content": "",
                                               "extra": {"actions": [{"command": "sleep 86400"}], "timestamp": 0.0}},
                                              {"role": "tool", "content": "", "extra": {"returncode": 0, "timestamp": 1.0}}]}))
    entry = {**entry, "trace": str(trace)}
    sandbox.overlay_initrd()
    subprocess.run(["ip", "link", "add", BRIDGE.decode(), "type", "bridge"], check=True)
    subprocess.run(["ip", "link", "set", BRIDGE.decode(), "up"], check=True)
    context = multiprocessing.get_context("fork")
    report = {"entry": args.entry, "n": args.n, "cores": args.cores, "memory_mib": args.memory_mib,
              "kernel": os.uname().release, "mixed": args.mixed, "cells": []}
    try:
        for net in args.net:
            args.net = net
            for workers in args.workers:
                for r in range(args.rounds):
                    cell = (run_mixed if report["mixed"] else run_cell)(context, entry, image, args, workers)
                    drain()
                    cell.update({"net": net, "workers": workers, "round": r})
                    report["cells"].append(cell)
                    brief = {k: ({s: (round(v[s]["p50"], 4) if isinstance(v.get(s), dict) else v.get(s))
                                  for s in ("wall_s", "create_s", "disk_s", "tap_s", "boot_s", "remove_s", "kill_s",
                                            "rm_tap_s", "error_count") if s in v} if isinstance(v, dict) else v)
                             for k, v in cell.items()}
                    print(json.dumps(brief), flush=True)
                    args.out.write_text(json.dumps(report, indent=1))
    finally:
        cleanup()
        owner = os.environ.get("SUDO_UID")
        if owner and args.out.exists():
            os.chown(args.out, int(owner), int(os.environ["SUDO_GID"]))


if __name__ == "__main__":
    main()
