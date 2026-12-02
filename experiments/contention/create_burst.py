#!/usr/bin/env python3
"""Concurrent creation and removal of the host kernel objects a sandbox needs (no guest is booted).

N objects are split over P worker processes, one per physical core. All workers start at a barrier, create their
share, wait, then remove it at a second barrier. If a kind is serialized on a global kernel lock, the wall time
for N objects does not shrink as P grows and the per-object latency grows with P.

Kinds
  tap        persistent TAP by ioctl (TUNSETIFF + TUNSETPERSIST); removed by clearing persist
  tap-br     tap + attach to a bridge + link up, all by ioctl (what our harness needs per microVM)
  tap-ip     the same three steps with the `ip` command, as experiments/contention/sandbox.py does
  netns      network namespace + veth pair into it + host end on the bridge (`ip`), the container/CNI shape
  cgroup     cgroup v2 directory with cpu/memory/io/pids enabled + one process attached
  kvm        KVM_CREATE_VM + one vCPU; removed by closing the descriptors
  microvm    tap-br + cgroup + kvm for each object (minimum for a jailed microVM)
  container  netns + cgroup for each object

Run as root (TAP persist, bridge, netns, cgroup):
  sudo -n python3 -I create_burst.py --out FILE [--kinds ...] [--workers 1 4 16 32] [--n 384] [--rounds 3]
  sudo -n python3 -I create_burst.py --out FILE --trace          # one traced round per kind at the largest P
Everything it creates is named cb*: bridge cbbr0, links cbt*/cbv*, namespaces cbn*, cgroup /sys/fs/cgroup/cbench.
"""
import argparse
import fcntl
import json
import multiprocessing
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

BRIDGE = b"cbbr0"
CGROUP = Path("/sys/fs/cgroup/cbench")
TUNSETIFF, TUNSETPERSIST, IFF_TAP, IFF_NO_PI = 0x400454CA, 0x400454CB, 0x0002, 0x1000
SIOCGIFFLAGS, SIOCSIFFLAGS, SIOCBRADDIF, IFF_UP = 0x8913, 0x8914, 0x89A2, 0x1
KVM_CREATE_VM, KVM_CREATE_VCPU = 0xAE01, 0xAE41
BT = r"""
tracepoint:lock:contention_begin { @t[tid, args->lock_addr] = nsecs; @s[tid, args->lock_addr] = kstack(7); }
tracepoint:lock:contention_end /@t[tid, args->lock_addr]/ {
	$d = nsecs - @t[tid, args->lock_addr];
	@site[@s[tid, args->lock_addr]] = sum($d); @total = sum($d); @n = count();
	delete(@t[tid, args->lock_addr]); delete(@s[tid, args->lock_addr]);
}
END { print(@site, 8); print(@total); print(@n); clear(@site); clear(@t); clear(@s); clear(@total); clear(@n); }
"""


def ip(*args, check=True):
    return subprocess.run(["/usr/sbin/ip", *args], check=check, capture_output=True, text=True)


# ---- per-object operations; each worker owns one Ops ----
class Ops:
    def __init__(self, ids, kind):
        self.kind, self.sock, self.kvm, self.vms, self.children = kind, socket.socket(socket.AF_INET, socket.SOCK_DGRAM), None, {}, {}
        if kind in ("kvm", "microvm"):
            self.kvm = os.open("/dev/kvm", os.O_RDWR)
        if kind in ("cgroup", "microvm", "container"):  # the process to attach exists before the clock starts
            for i in ids:
                pid = os.fork()
                if pid == 0:
                    while True:
                        signal.pause()
                self.children[i] = pid

    def tap(self, i):
        fd = os.open("/dev/net/tun", os.O_RDWR)
        fcntl.ioctl(fd, TUNSETIFF, struct.pack("16sH22x", f"cbt{i}".encode(), IFF_TAP | IFF_NO_PI))
        fcntl.ioctl(fd, TUNSETPERSIST, 1)
        os.close(fd)

    def tap_del(self, i):
        fd = os.open("/dev/net/tun", os.O_RDWR)
        fcntl.ioctl(fd, TUNSETIFF, struct.pack("16sH22x", f"cbt{i}".encode(), IFF_TAP | IFF_NO_PI))
        fcntl.ioctl(fd, TUNSETPERSIST, 0)
        os.close(fd)

    def bridge_up(self, i):
        name = f"cbt{i}".encode()
        fcntl.ioctl(self.sock, SIOCBRADDIF, struct.pack("16si20x", BRIDGE, socket.if_nametoindex(name.decode())))
        flags = struct.unpack("16sH22x", fcntl.ioctl(self.sock, SIOCGIFFLAGS, struct.pack("16sH22x", name, 0)))[1]
        fcntl.ioctl(self.sock, SIOCSIFFLAGS, struct.pack("16sH22x", name, flags | IFF_UP))

    def tap_ip(self, i):
        ip("tuntap", "add", "dev", f"cbt{i}", "mode", "tap")
        ip("link", "set", f"cbt{i}", "master", BRIDGE.decode(), "up")

    def netns(self, i):
        ip("netns", "add", f"cbn{i}")
        ip("link", "add", f"cbv{i}", "type", "veth", "peer", "name", "eth0", "netns", f"cbn{i}")
        ip("link", "set", f"cbv{i}", "master", BRIDGE.decode(), "up")

    def cgroup(self, i):
        (CGROUP / f"c{i}").mkdir()
        (CGROUP / f"c{i}" / "cgroup.procs").write_text(str(self.children[i]))

    def cgroup_del(self, i):
        os.kill(self.children[i], signal.SIGKILL)
        os.waitpid(self.children[i], 0)
        for _ in range(2000):
            try:
                (CGROUP / f"c{i}").rmdir()
                return
            except OSError:
                time.sleep(0.0005)
        raise RuntimeError(f"cgroup c{i} stayed busy")

    def kvm_vm(self, i):
        vm = fcntl.ioctl(self.kvm, KVM_CREATE_VM, 0)
        self.vms[i] = (vm, fcntl.ioctl(vm, KVM_CREATE_VCPU, 0))

    def kvm_del(self, i):
        vm, vcpu = self.vms.pop(i)
        os.close(vcpu)
        os.close(vm)

    def create(self, i):
        k = self.kind
        if k == "tap":
            self.tap(i)
        elif k == "tap-br":
            self.tap(i), self.bridge_up(i)
        elif k == "tap-ip":
            self.tap_ip(i)
        elif k == "netns":
            self.netns(i)
        elif k == "cgroup":
            self.cgroup(i)
        elif k == "kvm":
            self.kvm_vm(i)
        elif k == "microvm":
            self.tap(i), self.bridge_up(i), self.cgroup(i), self.kvm_vm(i)
        elif k == "container":
            self.netns(i), self.cgroup(i)

    def remove(self, i):
        k = self.kind
        if k in ("tap", "tap-br"):
            self.tap_del(i)
        elif k == "tap-ip":
            ip("link", "del", f"cbt{i}")
        elif k == "netns":
            ip("netns", "del", f"cbn{i}")
        elif k == "cgroup":
            self.cgroup_del(i)
        elif k == "kvm":
            self.kvm_del(i)
        elif k == "microvm":
            self.kvm_del(i), self.cgroup_del(i), self.tap_del(i)
        elif k == "container":
            self.cgroup_del(i), ip("netns", "del", f"cbn{i}")


def cpu_s():
    t = os.times()
    return t.user + t.system + t.children_user + t.children_system


def worker(cpu, ids, kind, create_gate, remove_gate, pipe):
    os.sched_setaffinity(0, {cpu})
    ops = Ops(ids, kind)
    for gate, action in ((create_gate, ops.create), (remove_gate, ops.remove)):
        gate.wait()
        lat, errors, c0, t0 = [], 0, cpu_s(), time.monotonic_ns()
        for i in ids:
            a = time.monotonic_ns()
            try:
                action(i)
            except Exception as exc:  # a failed object is counted, not fatal
                errors += 1
                last = repr(exc)[:200]
            lat.append(time.monotonic_ns() - a)
        pipe.send({"start": t0, "end": time.monotonic_ns(), "lat": lat, "cpu_s": cpu_s() - c0, "errors": errors,
                   "error": last if errors else None})
    pipe.close()
    for pid in ops.children.values():  # only alive if a removal failed
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    os._exit(0)


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(p / 100 * len(values)))]


def summarize(parts, n):
    lat = [x / 1e6 for part in parts for x in part["lat"]]
    wall = (max(p["end"] for p in parts) - min(p["start"] for p in parts)) / 1e9
    return {"wall_s": round(wall, 4), "per_s": round(n / wall, 1), "lat_ms_mean": round(sum(lat) / len(lat), 3),
            "lat_ms_p50": round(pct(lat, 50), 3), "lat_ms_p90": round(pct(lat, 90), 3), "lat_ms_p99": round(pct(lat, 99), 3),
            "lat_ms_max": round(max(lat), 3), "cpu_s": round(sum(p["cpu_s"] for p in parts), 3),
            "errors": sum(p["errors"] for p in parts), "error": next((p["error"] for p in parts if p["error"]), None)}


def leftovers():
    return [name for name in os.listdir("/sys/class/net") if re.match(r"cb[tv]\d", name)]


def settle():
    """Seconds until udev has handled the events and asynchronous namespace teardown has removed its links."""
    t0 = time.monotonic()
    subprocess.run(["udevadm", "settle", "--timeout=120"], check=False)
    return round(time.monotonic() - t0, 3)


def drain():
    t0 = time.monotonic()
    while leftovers() and time.monotonic() - t0 < 180:
        time.sleep(0.01)
    return round(time.monotonic() - t0, 3)


class Trace:
    """bpftrace around one phase: total wait on contended kernel locks and the top call sites."""

    def __init__(self, enabled, cpu, script):
        self.enabled, self.cpu, self.script = enabled, cpu, script

    def start(self, out):
        if not self.enabled:
            return
        self.out = out
        headers = Path("/Serverless/agent-sandbox-cxl/contention-local/bpftrace-ksrc")
        env = dict(os.environ, BPFTRACE_KERNEL_SOURCE=str(headers), BPFTRACE_KERNEL_BUILD=str(headers), BPFTRACE_MAX_MAP_KEYS="65536")
        self.process = subprocess.Popen(["taskset", "-c", str(self.cpu), "bpftrace", str(self.script), "-o", str(out)],
                                        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 60
        while not (out.exists() and "Attaching" in out.read_text()) and time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("bpftrace exited: " + self.process.stderr.read()[:500])
            time.sleep(0.1)
        time.sleep(1.0)

    def stop(self):
        if not self.enabled:
            return None
        self.process.send_signal(signal.SIGINT)
        self.process.wait(timeout=120)
        text = self.out.read_text(errors="replace")
        sites = []
        for m in re.finditer(r"@site\[\s*(.*?)\]: (\d+)", text, re.S):
            frames = [f.strip().split("+")[0] for f in m.group(1).strip().split("\n")]
            sites.append({"wait_s": round(int(m.group(2)) / 1e9, 4), "stack": frames})
        total = re.search(r"@total: (\d+)", text)
        count = re.search(r"@n: (\d+)", text)
        return {"wait_s": round(int(total.group(1)) / 1e9, 4) if total else 0.0, "waits": int(count.group(1)) if count else 0,
                "sites": sorted(sites, key=lambda s: -s["wait_s"])[:8]}


def run_cell(kind, workers, n, cores, trace, trace_dir, tag):
    context = multiprocessing.get_context("fork")
    create_gate, remove_gate = context.Barrier(workers + 1), context.Barrier(workers + 1)
    shares = [list(range(w, n, workers)) for w in range(workers)]
    pipes, processes = [], []
    for w in range(workers):
        parent, child = context.Pipe(duplex=False)
        process = context.Process(target=worker, args=(cores[w], shares[w], kind, create_gate, remove_gate, child))
        process.start()
        child.close()
        pipes.append(parent), processes.append(process)
    cell = {"kind": kind, "workers": workers, "n": n}
    for phase, gate in (("create", create_gate), ("remove", remove_gate)):
        while gate.n_waiting < workers:  # children forked and pinned, every worker parked at the gate
            time.sleep(0.005)
        trace.start(trace_dir / f"{tag}-{phase}.txt")
        gate.wait()
        cell[phase] = summarize([p.recv() for p in pipes], n)
        locks = trace.stop()
        if locks:
            cell[phase]["locks"] = locks
        cell[phase]["udev_settle_s"] = settle()
        if phase == "remove":
            cell[phase]["links_gone_s"] = drain()
    for process in processes:
        process.join()
    return cell


def run_mixed(kind, workers, n, cores):
    """Creation while removal is in progress: set A creates n objects alone, then removes them while set B creates
    another n, then B removes alone. Each set has `workers` workers on its own cores."""
    context = multiprocessing.get_context("fork")
    g1, g2, g3 = context.Barrier(workers + 1), context.Barrier(2 * workers + 1), context.Barrier(workers + 1)
    sets = {}
    for label, base, gates, cpus in (("a", 0, (g1, g2), cores[:workers]), ("b", n, (g2, g3), cores[workers:2 * workers])):
        pipes = []
        for w in range(workers):
            parent, child = context.Pipe(duplex=False)
            ids = list(range(base + w, base + n, workers))
            context.Process(target=worker, args=(cpus[w], ids, kind, *gates, child)).start()
            child.close()
            pipes.append(parent)
        sets[label] = pipes

    def release(gate, parked):
        while gate.n_waiting < parked:
            time.sleep(0.005)
        gate.wait()

    cell = {"kind": kind, "workers": workers, "n": n}
    release(g1, workers)
    cell["create_alone"] = summarize([p.recv() for p in sets["a"]], n)
    settle()
    release(g2, 2 * workers)
    cell["remove_mixed"] = summarize([p.recv() for p in sets["a"]], n)
    cell["create_mixed"] = summarize([p.recv() for p in sets["b"]], n)
    settle(), drain_except(n)
    release(g3, workers)
    cell["remove_alone"] = summarize([p.recv() for p in sets["b"]], n)
    settle(), drain()
    multiprocessing.active_children()  # reap
    return cell


def drain_except(expected):
    """Wait until set A's asynchronously removed links are gone and only set B's `expected` links remain."""
    t0 = time.monotonic()
    while len(leftovers()) > expected and time.monotonic() - t0 < 180:
        time.sleep(0.01)


def setup():
    cleanup()
    ip("link", "add", BRIDGE.decode(), "type", "bridge")
    ip("link", "set", BRIDGE.decode(), "up")
    CGROUP.mkdir()
    (CGROUP / "cgroup.subtree_control").write_text("+cpu +memory +io +pids")


def cleanup():
    for name in subprocess.run(["/usr/sbin/ip", "netns", "list"], capture_output=True, text=True).stdout.split("\n"):
        if name.startswith("cbn"):
            ip("netns", "del", name.split()[0], check=False)
    for name in leftovers():
        ip("link", "del", name, check=False)
    ip("link", "del", BRIDGE.decode(), check=False)
    if CGROUP.exists():
        for child in CGROUP.iterdir():
            if child.is_dir():
                for pid in (child / "cgroup.procs").read_text().split():
                    os.kill(int(pid), signal.SIGKILL)
                for _ in range(2000):
                    try:
                        child.rmdir()
                        break
                    except OSError:
                        time.sleep(0.001)
        CGROUP.rmdir()


def main():
    kinds = ["tap", "tap-br", "tap-ip", "netns", "cgroup", "kvm", "microvm", "container"]
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--kinds", nargs="+", default=kinds, choices=kinds)
    parser.add_argument("--workers", nargs="+", type=int, default=[1, 4, 16, 32])
    parser.add_argument("--n", nargs="+", type=int, default=[384], help="Objects per cell; more than one value sweeps the burst size")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--cores", default="0-31", help="Physical cores for the workers (NUMA 0)")
    parser.add_argument("--control-cpu", type=int, default=95, help="CPU for this process, udev waits and bpftrace")
    parser.add_argument("--trace", action="store_true", help="One round per kind at the largest worker count under bpftrace")
    parser.add_argument("--mixed", action="store_true",
                        help="Create n objects while another n are being removed (largest worker count for each side)")
    args = parser.parse_args()
    if os.geteuid():
        sys.exit("run as root")
    lo, hi = (int(x) for x in args.cores.split("-"))
    cores = list(range(lo, hi + 1))
    os.sched_setaffinity(0, {args.control_cpu})
    trace_dir = args.out.with_suffix("")
    script = trace_dir / "locks.bt"
    if args.trace:
        trace_dir.mkdir(parents=True, exist_ok=True)
        script.write_text(BT)
    trace = Trace(args.trace, args.control_cpu, script)
    worker_counts = [max(args.workers)] if args.trace else args.workers
    rounds = 1 if args.trace else args.rounds
    cells = []
    setup()
    try:
        for kind in args.kinds if args.mixed else []:
            for r in range(args.rounds):
                cell = run_mixed(kind, max(args.workers), args.n[0], cores)
                cell["round"] = r
                cells.append(cell)
                a, m, x = cell["create_alone"], cell["create_mixed"], cell["remove_mixed"]
                print(f"{kind:9s} n={cell['n']} P={cell['workers']}+{cell['workers']} r{r}  create alone {a['wall_s']:.3f}s p50 {a['lat_ms_p50']:.2f} "
                      f"p99 {a['lat_ms_p99']:.2f} ms | create during removal {m['wall_s']:.3f}s p50 {m['lat_ms_p50']:.2f} p99 {m['lat_ms_p99']:.2f} ms "
                      f"err {m['errors']} | that removal {x['wall_s']:.3f}s | removal alone {cell['remove_alone']['wall_s']:.3f}s",
                      file=sys.stderr, flush=True)
                args.out.write_text(json.dumps({"kernel": os.uname().release, "cores": args.cores, "mixed": True, "cells": cells}, indent=1))
        for kind in [] if args.mixed else args.kinds:
            for n in args.n:
                for workers in worker_counts:
                    for r in range(rounds):
                        cell = run_cell(kind, workers, n, cores, trace, trace_dir, f"{kind}-n{n}-p{workers}")
                        cell["round"] = r
                        cells.append(cell)
                        c, d = cell["create"], cell["remove"]
                        print(f"{kind:9s} n={n:4d} P={workers:2d} r{r}  create {c['wall_s']:7.3f}s {c['per_s']:8.1f}/s p50 {c['lat_ms_p50']:7.2f} "
                              f"p99 {c['lat_ms_p99']:8.2f} ms cpu {c['cpu_s']:6.2f}s err {c['errors']} | remove {d['wall_s']:7.3f}s "
                              f"p50 {d['lat_ms_p50']:7.2f} ms gone {d['links_gone_s']:.2f}s err {d['errors']}"
                              + (f" | lock wait {c['locks']['wait_s']:.2f}/{d['locks']['wait_s']:.2f}s" if args.trace else ""),
                              file=sys.stderr, flush=True)
                        args.out.write_text(json.dumps({"kernel": os.uname().release, "cores": args.cores, "trace": args.trace,
                                                        "cells": cells}, indent=1))
    finally:
        cleanup()
        owner = os.environ.get("SUDO_UID")
        if owner and args.out.exists():
            for path in [args.out, *( [trace_dir, *trace_dir.iterdir()] if trace_dir.exists() else [])]:
                os.chown(path, int(owner), int(os.environ["SUDO_GID"]))


if __name__ == "__main__":
    main()
