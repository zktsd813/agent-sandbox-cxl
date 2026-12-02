#!/usr/bin/env python3
"""Demotion breakdown run (root, KVM).

Boots the pv-demote guest kernel, fills guest node 0 with one page type, runs
demote_all 0 1 under guest kprobes, and snapshots host KVM stats, vCPU thread
CPU and pvcopyd CPU at serial markers. Output goes to --out.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

HERE = Path(__file__).resolve().parent

BATCH = ["demote_all_store", "lru_add_drain_all", "migrate_pages", "migrate_pages_demote", "migrate_pages_batch",
         "migrate_pages_sync", "try_to_unmap_flush", "pv_copy_batch", "putback_movable_pages"]
FOLIO = ["isolate_folio_to_list", "alloc_migration_target", "migrate_folio_unmap", "try_to_migrate",
         "migrate_folio_move", "move_to_new_folio", "folio_mc_copy", "folio_copy",
         "__folio_migrate_mapping", "folio_migrate_mapping", "folio_migrate_flags",
         "remove_migration_ptes", "buffer_migrate_folio", "migrate_folio", "folio_add_lru",
         "mem_cgroup_migrate", "folio_putback_lru"]
RTT = ["pv_copy_request", "pv_copy_workfn", "pv_copy_request_sync", "pv_copy_connect", "pv_copy_io",
       "kernel_sendmsg", "kernel_recvmsg", "wait_for_completion", "flush_work"]


def cpuset(text):
    out = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def make_initrd(d, a):
    root = d / "initrd"
    for name in ("bin", "dev", "proc", "sys", "tmp", "disk"):
        (root / name).mkdir(parents=True, exist_ok=True)
    shutil.copy2(HERE / "busybox", root / "bin/busybox")
    (root / "bin/sh").symlink_to("busybox")
    shutil.copy2(HERE / "fill", root / "fill")
    probes = {"none": [], "batch": BATCH, "folio": BATCH + FOLIO, "rtt": BATCH + RTT}[a.probes]
    pv = 0 if a.engine == "off" else 1
    sync = "" if a.type == "dirty" else "$B sync"
    (root / "init").write_text(f"""#!/bin/sh
B=/bin/busybox
$B mount -t devtmpfs devtmpfs /dev
$B mount -t proc proc /proc
$B mount -t sysfs sysfs /sys
$B mount -t tracefs nodev /sys/kernel/tracing
$B mount -t tmpfs tmpfs /tmp
$B mount -t ext4 /dev/vda /disk || {{ echo MOUNT_FAIL; $B poweroff -f; }}
echo 0 > /proc/sys/kernel/numa_balancing
echo madvise > /sys/kernel/mm/transparent_hugepage/enabled
echo 0 > /proc/sys/vm/dirty_writeback_centisecs
echo 360000 > /proc/sys/vm/dirty_expire_centisecs
echo 90 > /proc/sys/vm/dirty_ratio
echo 80 > /proc/sys/vm/dirty_background_ratio
echo {pv} > /sys/kernel/mm/pv_copy/enabled
for kv in {a.knobs}; do
  k=${{kv%%=*}}; v=${{kv#*=}}
  if echo $v > /sys/kernel/mm/pv_copy/$k; then echo "KNOB_OK $k $($B cat /sys/kernel/mm/pv_copy/$k)"; else echo "KNOB_FAIL $k"; fi
done
echo "PV_ENABLED $($B cat /sys/kernel/mm/pv_copy/enabled) REASONS $($B cat /sys/kernel/mm/pv_copy/reasons)"
echo "CLOCKSOURCE $($B cat /sys/devices/system/clocksource/clocksource0/current_clocksource)"
$B dmesg | $B grep -iE 'tsc.*MHz|Detected .* MHz' | $B sed 's/^/TSC /'
T=/sys/kernel/tracing
echo 0 > $T/tracing_on
echo x86-tsc > $T/trace_clock
echo {65536 if a.probes == "rtt" else 64} > $T/buffer_size_kb
echo 196608 > $T/per_cpu/cpu0/buffer_size_kb
for f in {' '.join(probes)}; do
  if echo "p:p_$f $f" >> $T/kprobe_events 2>/dev/null && echo "r:r_$f $f" >> $T/kprobe_events 2>/dev/null; then
    echo PROBE_OK $f
  else
    echo PROBE_FAIL $f
  fi
done
[ -d $T/events/kprobes ] && echo 1 > $T/events/kprobes/enable
$B cat $T/kprobe_events | $B wc -l | $B sed 's/^/PROBE_EVENTS /'
echo IDLE_BEGIN
$B sleep 2
echo IDLE_END
r=1
while [ $r -le {a.rounds} ]; do
  $B rm -f /tmp/ready
  $B taskset -c 1 /fill {a.type} {a.mib} /disk/f$r /tmp/ready &
  FILL=$!
  while [ ! -f /tmp/ready ]; do $B sleep 0.1; done
  {sync}
  $B sleep 1
  echo "NODE0_BEFORE $r $($B grep -E 'MemUsed|FilePages|AnonPages|Dirty|Mapped|AnonHuge' /sys/devices/system/node/node0/meminfo | $B tr -s ' ' | $B tr '\\n' ' ')"
  $B grep -E '^(pgmigrate|pgdemote|thp_migration|nr_tlb|pgfault)' /proc/vmstat > /tmp/vm0
  echo > $T/trace
  echo 1 > $T/tracing_on
  echo "DEMOTE_BEGIN $r"
  $B sleep 0.3
  $B taskset -c 0 /bin/sh -c 'echo "0 1" > /sys/kernel/mm/page_idle/demote_all'
  echo "DEMOTE_END $r"
  echo 0 > $T/tracing_on
  echo "DEMOTE_RESULT $r $($B cat /sys/kernel/mm/page_idle/demote_all)"
  echo "PV_STATS $r $($B cat /sys/kernel/mm/pv_copy/stats)"
  [ -f /sys/kernel/mm/pv_copy/bulk_stats ] && echo "BULK_STATS $r $($B cat /sys/kernel/mm/pv_copy/bulk_stats | $B tr '\n' ' ')"
  $B grep -E '^(pgmigrate|pgdemote|thp_migration|nr_tlb|pgfault)' /proc/vmstat > /tmp/vm1
  $B paste /tmp/vm0 /tmp/vm1 | $B awk -v r=$r '{{ if ($4-$2) print "VMSTAT", r, $1, $4-$2 }}'
  echo "NODE0_AFTER $r $($B grep -E 'MemUsed|FilePages|AnonPages' /sys/devices/system/node/node0/meminfo | $B tr -s ' ' | $B tr '\\n' ' ')"
  echo "NODE1_AFTER $r $($B grep -E 'MemUsed|FilePages|AnonPages' /sys/devices/system/node/node1/meminfo | $B tr -s ' ' | $B tr '\\n' ' ')"
  $B grep -E 'overrun|dropped|entries' $T/per_cpu/cpu0/stats | $B tr '\\n' ' ' | $B sed "s/^/TRACE_STATS $r /"; echo
  $B cat $T/{"trace" if a.probes == "rtt" else "per_cpu/cpu0/trace"} > /disk/trace-$r.txt
  echo > $T/trace
  $B kill $FILL 2>/dev/null
  wait $FILL 2>/dev/null
  $B rm -f /disk/f$r
  $B sync
  $B sleep 1
  r=$((r+1))
done
$B dmesg | $B grep -E 'BUG:|WARNING:|pv_copy|segfault' | $B sed 's/^/DMESG /'
echo ALL_DONE
$B sync
$B umount /disk
$B poweroff -f
""")
    (root / "init").chmod(0o755)
    with (d / "initrd.cpio").open("wb") as out:
        subprocess.run(["bash", "-c", "find . -print0 | cpio --null -o --format=newc"],
                       cwd=root, stdout=out, check=True, stderr=subprocess.DEVNULL)


def kvm_dir(pid):
    for p in Path("/sys/kernel/debug/kvm").glob(f"{pid}-*"):
        return p
    return None


def kvm_stats(path):
    out = {}
    if path:
        for f in path.iterdir():
            if f.is_file():
                try:
                    out[f.name] = int(f.read_text().split()[0])
                except (OSError, ValueError, IndexError):
                    pass
    return out


def thread_cpu(pid):
    out = {}
    tick = os.sysconf("SC_CLK_TCK")
    for t in Path(f"/proc/{pid}/task").iterdir():
        try:
            name = (t / "comm").read_text().strip()
            # schedstat: run ns, wait ns, slices (ns resolution)
            run, wait, _ = (t / "schedstat").read_text().split()
            out[f"{t.name}:{name}"] = [int(run), int(wait)]
        except (OSError, ValueError):
            pass
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--type", required=True, choices=("cache", "dirty", "anon", "thp", "mapped"))
    p.add_argument("--mib", type=int, default=512)
    p.add_argument("--engine", required=True, choices=("dsa", "hostcpu", "off"))
    p.add_argument("--probes", default="batch", choices=("none", "batch", "folio", "rtt"))
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--host-node1", type=int, default=0)
    p.add_argument("--node0-mib", type=int, default=2048)
    p.add_argument("--node1-mib", type=int, default=2048)
    p.add_argument("--smp", type=int, default=8)
    p.add_argument("--vcpu-cpus", default="8-15")
    p.add_argument("--vmm-cpus", default="16-17")
    p.add_argument("--pv-cpu", default="18")
    p.add_argument("--kernel", type=Path, default=HERE / "bzImage")
    p.add_argument("--wq", default="/dev/dsa/wq0.0")
    p.add_argument("--cid", type=int, default=4951)
    p.add_argument("--port", type=int, default=9407)
    p.add_argument("--timeout", type=int, default=600)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--pvcopyd", type=Path, default=HERE / "pvcopyd")
    p.add_argument("--knobs", default="", help="space-separated pv_copy sysfs k=v, e.g. 'bulk_pages=65536 max_entries=65536 inflight=4'")
    a = p.parse_args()
    d = a.out.resolve()
    d.mkdir(parents=True)
    make_initrd(d, a)
    disk = d / "disk.ext4"
    with disk.open("wb") as f:
        f.truncate((a.mib * 2 + 768) << 20)
    subprocess.run(["mkfs.ext4", "-q", "-F", str(disk)], check=True)
    qmp_path = Path(f"/tmp/dbd-{os.getpid()}.qmp")
    cmd = ["qemu-system-x86_64", "-name", "dbd,debug-threads=on", "-accel", "kvm", "-machine", "q35",
           "-cpu", "host", "-smp", str(a.smp), "-m", f"{a.node0_mib + a.node1_mib}M",
           "-nodefaults", "-display", "none", "-no-reboot", "-serial", "stdio", "-monitor", "none", "-S",
           "-qmp", f"unix:{qmp_path},server=on,wait=off",
           "-kernel", str(a.kernel.resolve()), "-initrd", str(d / "initrd.cpio"),
           "-append", f"console=ttyS0 panic=-1 pv_copy.port={a.port}",
           "-device", f"vhost-vsock-pci,guest-cid={a.cid}",
           "-drive", f"file={disk},if=none,id=d0,format=raw,cache=writeback",
           "-device", "virtio-blk-pci,drive=d0"]
    for node, mib in enumerate((a.node0_mib, a.node1_mib)):
        host = a.host_node1 if node else 0
        cmd += ["-object", f"memory-backend-memfd,id=m{node},size={mib}M,share=on,host-nodes={host},policy=bind,prealloc=on,prealloc-threads=4",
                "-numa", f"node,nodeid={node},memdev=m{node}" + (f",cpus=0-{a.smp - 1}" if not node else "")]
    cmd += ["-numa", "dist,src=0,dst=1,val=14"]
    (d / "qemu.json").write_text(json.dumps(cmd, indent=2))
    result = dict(args={k: str(v) for k, v in vars(a).items()}, snaps=[], ok=False)
    vmm = cpuset(a.vmm_cpus)
    vcpus = cpuset(a.vcpu_cpus)
    serial = d / "serial.txt"
    proc = daemon = None
    stop = threading.Event()

    def snap(marker, kdir, qpid):
        s = dict(marker=marker, t_ns=time.monotonic_ns(), kvm=kvm_stats(kdir), threads=thread_cpu(qpid))
        if daemon:
            s["pvcopyd"] = thread_cpu(daemon.pid)
        result["snaps"].append(s)

    def watch(kdir, qpid):
        seen = 0
        while not stop.is_set():
            text = serial.read_text(errors="replace") if serial.exists() else ""
            lines = text.split("\n")
            complete = lines[:-1]
            for line in complete[seen:]:
                m = re.match(r"(IDLE_BEGIN|IDLE_END|DEMOTE_BEGIN \d+|DEMOTE_END \d+)\s*$", line.strip())
                if m:
                    snap(m.group(1), kdir, qpid)
            seen = len(complete)
            time.sleep(0.002)

    try:
        with serial.open("w") as out:
            proc = subprocess.Popen(["numactl", "--membind=0", *cmd], stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + 60
            while not qmp_path.exists():
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("qemu start failed")
                time.sleep(0.05)
            import sys
            sys.path.insert(0, str(HERE))
            from pvmap import QMP, discover
            qmp = QMP(qmp_path)
            cpus = qmp.call("query-cpus-fast")
            vtids = {c["thread-id"] for c in cpus}
            for i, c in enumerate(cpus):
                os.sched_setaffinity(c["thread-id"], {vcpus[i % len(vcpus)]})
            for t in Path(f"/proc/{proc.pid}/task").iterdir():
                if int(t.name) not in vtids:
                    os.sched_setaffinity(int(t.name), set(vmm))
            result["vcpu_pins"] = {c["thread-id"]: vcpus[i % len(vcpus)] for i, c in enumerate(cpus)}
            maps = discover(qmp, proc.pid)
            (d / "maps.json").write_text(json.dumps(maps, indent=2))
            (d / "host-numa-maps.txt").write_text(Path(f"/proc/{proc.pid}/numa_maps").read_text())
            if a.engine != "off":
                argv = ["taskset", "-c", a.pv_cpu, str(a.pvcopyd.resolve()), "--listen", f"vsock:{a.port}",
                        "--cid", str(a.cid), "--engine", "dsa" if a.engine == "dsa" else "cpu",
                        "--wait", "sleep", "--log", str(d / "pvcopyd.jsonl")]
                if a.engine == "dsa":
                    argv += ["--wq", a.wq]
                for m in maps:
                    argv += ["--map", m]
                (d / "daemon.json").write_text(json.dumps(argv, indent=2))
                err = d / "daemon.stderr"
                with err.open("w") as e:
                    daemon = subprocess.Popen(argv, stdout=e, stderr=e)
                deadline = time.monotonic() + 30
                while "pvcopyd: ready" not in err.read_text():
                    if daemon.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError("pvcopyd failed: " + err.read_text())
                    time.sleep(0.05)
            kdir = kvm_dir(proc.pid)
            result["kvm_dir"] = str(kdir)
            w = threading.Thread(target=watch, args=(kdir, proc.pid), daemon=True)
            w.start()
            qmp.call("cont")
            proc.wait(timeout=a.timeout)
            stop.set()
            w.join(timeout=2)
            qmp.close()
        if daemon:
            daemon.terminate()
            daemon.wait()
        text = serial.read_text(errors="replace")
        result["ok"] = proc.returncode == 0 and "ALL_DONE" in text
        for r in range(1, a.rounds + 1):
            subprocess.run(["debugfs", "-R", f"dump /trace-{r}.txt {d}/trace-{r}.txt", str(disk)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        result["error"] = repr(e)
    finally:
        stop.set()
        if daemon and daemon.poll() is None:
            daemon.terminate()
            daemon.wait()
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        (d / "result.json").write_text(json.dumps(result, indent=1))
        try:
            disk.unlink()
        except OSError:
            pass
    print(json.dumps(dict(out=str(d), ok=result["ok"], error=result.get("error"))))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
