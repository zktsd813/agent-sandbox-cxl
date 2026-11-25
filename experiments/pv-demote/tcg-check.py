#!/usr/bin/env python3
"""Migration check with production pvcopyd or a tiny protocol failure server.

Run under: nice -n 19 taskset -c 24-31 numactl --membind=0 python3 ...
Defaults to TCG/CPU on host node 0; --accel kvm is for the root smoke script only.
"""
import argparse
import csv
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import struct
import subprocess
import threading
import time

MAGIC = 0x50564350
HEADER = struct.Struct("<IHHIIQ")
ENTRY = struct.Struct("<QQQ")
RESPONSE = struct.Struct("<IHHIIIIQQQ")


def receive(sock, length):
    data = bytearray()
    while len(data) < length:
        chunk = sock.recv(length - len(data))
        if not chunk:
            raise EOFError("short protocol record")
        data.extend(chunk)
    return data


def backing_maps(maps):
    """Use pvmap's checked GPA/backend offsets for the failure-test server too."""
    result = []
    for spec in maps:
        gpa, length, path, offset = spec.split(":")
        start, length, offset = int(gpa, 0), int(length, 0), int(offset, 0)
        with open(path, "r+b", buffering=0) as file:
            memory = mmap.mmap(file.fileno(), length, flags=mmap.MAP_SHARED, offset=offset)
        result.append((start, start + length, 0, memory))
    return result


def locate(maps, gpa, length):
    for start, end, offset, memory in maps:
        if start <= gpa and gpa + length <= end:
            return memory, offset + gpa - start
    raise ValueError(f"out of registered memory: {gpa:#x}+{length:#x}")


def serve(listener, ready, state, mode, directory):
    with (directory / "server.jsonl").open("w") as log:
        try:
            listener.settimeout(1)
            while not state["stop"]:
                try:
                    connection, _ = listener.accept()
                except socket.timeout:
                    continue
                with connection:
                    connection.settimeout(90)
                    while not state["stop"]:
                        try:
                            magic, version, op, seq, n, flags = HEADER.unpack(receive(connection, HEADER.size))
                        except (EOFError, ConnectionResetError):
                            break
                        if (magic, version, op, flags) != (MAGIC, 1, 1, 0) or not 1 <= n <= 1024:
                            raise ValueError("invalid request header")
                        entries = [ENTRY.unpack(receive(connection, ENTRY.size)) for _ in range(n)]
                        if not ready.wait(30):
                            raise TimeoutError("memory maps not ready")
                        start, cpu_start = time.monotonic_ns(), time.thread_time_ns()
                        operations = []
                        for src, dst, length in entries:
                            if not length or length > 2 << 20 or (src | dst | length) & 4095:
                                raise ValueError("entry alignment/length")
                            if src < dst + length and dst < src + length:
                                raise ValueError("overlapping entry")
                            sm, so = locate(state["maps"], src, length)
                            dm, do = locate(state["maps"], dst, length)
                            operations.append((sm, so, dm, do, length))
                        if mode == "disconnect":
                            # Model a crashed daemon whose outstanding writes outlive EOF.
                            # Poison after closing, so reuse of the submitted dst is observable.
                            connection.shutdown(socket.SHUT_RDWR)
                            connection.close()
                            time.sleep(.03)
                            for _, _, dm, do, length in operations:
                                dm[do:do + length] = b"\xa5" * length
                            log.write(json.dumps(dict(seq=seq, entries=n,
                                                      bytes=sum(e[2] for e in entries),
                                                      status="disconnect", late_write=True)) + "\n")
                            log.flush()
                            break
                        # status2 deliberately partially overwrites destination before failure.
                        selected = operations if mode in ("cpu", "reconnect") else operations[:1]
                        for sm, so, dm, do, length in selected:
                            dm[do:do + length] = sm[so:so + length]
                            if dm[do:do + length] != sm[so:so + length]:
                                raise RuntimeError("host copy mismatch")
                        wall, cpu = time.monotonic_ns() - start, time.thread_time_ns() - cpu_start
                        total = sum(entry[2] for entry in entries)
                        status = 0 if mode in ("cpu", "reconnect") else 2
                        # Split response exercises the client's short-read loop.
                        response = RESPONSE.pack(MAGIC, 1, status, seq, n if not status else 0,
                                                 0, 0, wall, cpu, total)
                        connection.sendall(response[:7])
                        connection.sendall(response[7:])
                        log.write(json.dumps(dict(seq=seq, entries=n, bytes=total, status=status,
                                                  wall_ns=wall, cpu_ns=cpu, copied=len(selected),
                                                  max_len=max(e[2] for e in entries))) + "\n")
                        log.flush()
                        if mode == "reconnect":
                            break
        except Exception as error:
            state["error"] = repr(error)


def make_initrd(directory, binaries, enabled, huge, workload_mib, promote=False):
    root = directory / "initrd"
    for name in ("bin", "dev", "proc", "sys", "tmp", "disk"):
        (root / name).mkdir(parents=True, exist_ok=True)
    shutil.copy2("/bin/busybox", root / "bin/busybox")
    (root / "bin/sh").unlink(missing_ok=True)
    (root / "bin/sh").symlink_to("busybox")
    for name in ("guest-check", "trx3"):
        shutil.copy2(binaries / name, root / name)
    (root / "job/out").mkdir(parents=True)
    (root / "job/run").write_text('#!/bin/sh\nexec /bin/sh "$1"\n')
    (root / "job/run").chmod(0o755)
    (root / "job/check.sh").write_text(
        f'/guest-check {enabled} {"huge" if huge else "base"} {workload_mib} {"promote" if promote else ""}\n'
        'rc=$?\necho TEST_EXIT=$rc\nexit "$rc"\n')
    (root / "init").write_text(f"""#!/bin/sh
B=/bin/busybox
$B mount -t devtmpfs devtmpfs /dev
$B mount -t proc proc /proc
$B mount -t sysfs sysfs /sys
$B mount -t tmpfs tmpfs /tmp
$B mount -t ext4 /dev/vda /disk || exit 1
$B cat /sys/devices/system/node/online
for t in /sys/devices/virtual/memory_tiering/memory_tier*; do
    echo TIER $t
    $B cat $t/nodelist
done
/trx3 sample 500 /job/out/samples.tsv &
SAMPLER=$!
/trx3 run 0 600 /job/check.sh
$B kill $SAMPLER
$B cat /job/out/000.out
$B sed -n '1s/^/TRX_SAMPLE_HEADER /p' /job/out/samples.tsv
$B sed -n '1s/^/TRX_CMD_HEADER /p' /job/out/cmds.tsv
$B sed -n '2,$s/^/TRX_CMD_ROW /p' /job/out/cmds.tsv
$B dmesg | $B grep -E 'BUG:|WARNING:|pv_copy|migration|HMAT|NUMA|segfault|general protection'
$B poweroff -f
""")
    (root / "init").chmod(0o755)
    with (directory / "initrd.cpio").open("wb") as out:
        subprocess.run(["bash", "-c", "find . -print0 | cpio --null -o --format=newc"],
                       cwd=root, stdout=out, check=True, stderr=subprocess.PIPE)


def make_replay_initrd(directory, binaries, enabled, policy):
    """Boot the actual 40 init/trx pair, with a tiny persistent job disk."""
    root, job = directory / "initrd", directory / "job-source"
    for name in ("bin", "dev", "proc", "sys", "tmp", "etc", "microvm", "job"):
        (root / name).mkdir(parents=True)
    shutil.copy2("/bin/busybox", root / "bin/busybox")
    (root / "bin/sh").symlink_to("busybox")
    (root / "microvm/busybox").symlink_to("/bin/busybox")
    for name in ("cmd", "out", "data"):
        (job / name).mkdir(parents=True)
    shutil.copy2(Path(__file__).with_name("tier-init3.sh"), job / "init")
    shutil.copy2(binaries / "trx3", job / "trx")
    files = {"numa": "2 1\n", "meta": "2 0\n", "cwd": "/job/data\n",
             "demote-all": "0 1 0\n", "pv-copy": f"{enabled} 0x500\n",
             "promote-back": f"{policy} 1 0 0\n", "run": '#!/bin/sh\nexec /bin/sh "$1"\n',
             "cmd/000.sh": "/bin/busybox dd if=/dev/zero of=/job/data/pattern bs=1M count=8\n/bin/busybox sync\n",
             "cmd/001.sh": "/bin/busybox dd if=/job/data/pattern of=/dev/null bs=1M\n/bin/busybox sleep 1\n",
             "cmd/000.gap": "0\n", "cmd/001.gap": "0.001\n", "cmd/000.timeout": "30\n", "cmd/001.timeout": "30\n"}
    for name, value in files.items():
        (job / name).write_text(value)
    for name in ("init", "run"):
        (job / name).chmod(0o755)
    (root / "init").write_text("#!/bin/sh\n/bin/busybox mount -t devtmpfs devtmpfs /dev\n"
                               "/bin/busybox mount -t ext4 /dev/vda /job || exit 1\n"
                               "exec /bin/sh /job/init\n")
    (root / "init").chmod(0o755)
    with (directory / "initrd.cpio").open("wb") as output:
        subprocess.run(["bash", "-c", "find . -print0 | cpio --null -o --format=newc"],
                       cwd=root, stdout=output, check=True, stderr=subprocess.PIPE)


def read_tsv(path):
    with path.open() as file:
        reader = csv.DictReader(file, delimiter="\t")
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"invalid TSV row: {path}")
            rows.append({k: int(v) if v.lstrip("-").isdigit() else v for k, v in row.items()})
        return rows


def qemu_command(args, directory, disk, initrd=None, qmp_name="qmp.sock"):
    qmp_path = directory / qmp_name
    command = ["qemu-system-x86_64", "-name", "pv-check,debug-threads=on", "-accel", args.accel, "-machine", "q35,hmat=on",
               "-cpu", "max" if args.accel == "tcg" else "host", "-smp", "2", "-m",
               f"{args.node0_mib + args.node1_mib}M", "-nodefaults", "-display", "none",
               "-no-reboot", "-serial", "stdio", "-monitor", "none", "-S",
               "-qmp", f"unix:{qmp_path},server=on,wait=off",
               "-kernel", str(args.kernel.resolve()), "-initrd", str(initrd or directory / "initrd.cpio"),
               "-append", f"console=ttyS0 panic=-1 pv_copy.port={getattr(args, 'port', 9407)}",
               "-device", f"vhost-vsock-pci,guest-cid={args.cid}",
               "-drive", f"file={disk},if=none,id=d0,format=raw,cache=writeback",
               "-device", "virtio-blk-pci,drive=d0"]
    for node, mib in enumerate((args.node0_mib, args.node1_mib)):
        host_node = args.host_node1 if node else 0
        command += ["-object", f"memory-backend-memfd,id=m{node},size={mib}M,share=on,host-nodes={host_node},policy=bind,prealloc=on,prealloc-threads=4",
                    "-numa", f"node,nodeid={node},memdev=m{node},initiator=0" + (",cpus=0-1" if not node else ""),
                    "-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,data-type=access-latency,latency={119 if not node else 661}",
                    "-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,data-type=access-bandwidth,bandwidth={('116G' if not node else '10G')}"]
    command += ["-numa", "dist,src=0,dst=1,val=14"]
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("daemon", "disabled", "cpu", "status2", "absent", "reconnect", "disconnect"))
    parser.add_argument("--engine", choices=("cpu", "dsa"), default="cpu")
    parser.add_argument("--accel", choices=("tcg", "kvm"), default="tcg", help="kvm is root-operator only")
    parser.add_argument("--host-node1", type=int, choices=(0, 2), default=0)
    parser.add_argument("--node0-mib", type=int, default=384)
    parser.add_argument("--node1-mib", type=int, default=256)
    parser.add_argument("--workload-mib", type=int, default=4, help="MiB each of anon, shmem and ext4 patterns")
    parser.add_argument("--kernel", type=Path, default=Path("/home/ijkim/agent-sandbox-cxl-wt/39a/.local/39a/out/bzImage"))
    parser.add_argument("--binaries", type=Path, default=Path(__file__).resolve().parent / ".local")
    parser.add_argument("--wq", default="/dev/dsa/wq0.0")
    parser.add_argument("--cid", type=int, default=4939)
    parser.add_argument("--port", type=int, default=9407, help="isolated host vsock listener port")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--huge", action="store_true")
    parser.add_argument("--promote", action="store_true", help="40 return-set, PFN reuse, space, background tests")
    parser.add_argument("--replay-policy", choices=("sync", "bg"), help="40 actual tier-init3 replay integration")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--local", type=Path, default=Path(".local/39c"))
    args = parser.parse_args()
    if not 1 <= args.port < 0xffffffff:
        parser.error("vsock port must be in 1..4294967294")
    if (not set(os.sched_getaffinity(0)) <= set(range(24, 32)) or
            os.getpriority(os.PRIO_PROCESS, 0) < 19):
        parser.error("run with nice -n 19 taskset -c 24-31 numactl --membind=0")
    if args.accel == "tcg" and (args.host_node1 != 0 or args.engine != "cpu"):
        parser.error("TCG checks use only host node 0 and CPU engine")
    if args.accel == "kvm" and os.geteuid() != 0:
        parser.error("KVM smoke is for the root operator")
    if not 1 <= args.workload_mib <= 1024:
        parser.error("workload MiB must be 1..1024")
    directory = (args.out or args.local / (f"tcg-{args.mode}" + ("-huge" if args.huge else ""))).resolve()
    directory.mkdir(parents=True, exist_ok=False)
    if args.replay_policy:
        if args.mode not in ("daemon", "disabled") or args.promote or args.huge:
            parser.error("replay-policy requires daemon/disabled without promote/huge")
        make_replay_initrd(directory, args.binaries.resolve(), int(args.mode != "disabled"), args.replay_policy)
    else:
        make_initrd(directory, args.binaries.resolve(), 0 if args.mode == "disabled" else 1,
                    args.huge, args.workload_mib, args.promote)
    disk = directory / "disk.ext4"
    with disk.open("wb") as file:
        file.truncate(max(64, args.workload_mib + 128) << 20)
    subprocess.run(["mkfs.ext4", "-q", "-F", *(["-d", str(directory / "job-source")] if args.replay_policy else []), str(disk)], check=True)
    qmp_path = directory / "qmp.sock"
    command = qemu_command(args, directory, disk)
    (directory / "qemu.json").write_text(json.dumps(command, indent=2))
    listener, server, process, daemon, qmp = None, None, None, None, None
    ready = threading.Event()
    state = dict(stop=False, maps=[], error=None)
    result = dict(mode=args.mode, engine=args.engine, accel=args.accel, passed=False,
                  workload_mib_each=args.workload_mib, host_node1=args.host_node1,
                  kernel_sha256=hashlib.sha256(args.kernel.read_bytes()).hexdigest())

    def interrupted(signum, frame):
        raise InterruptedError(f"signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        if args.mode in ("cpu", "status2", "reconnect", "disconnect"):
            listener = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
            listener.bind((socket.VMADDR_CID_HOST, args.port))
            listener.listen(1)
            server = threading.Thread(target=serve, args=(listener, ready, state, args.mode, directory), daemon=True)
            server.start()
        with (directory / "serial.txt").open("w") as output:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + 30
            while not qmp_path.exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("QEMU startup failed; inspect serial.txt")
                time.sleep(.05)
            from pvmap import QMP, discover
            qmp = QMP(qmp_path)
            mtree = qmp.call("human-monitor-command", **{"command-line": "info mtree -f"})
            (directory / "mtree.txt").write_text(mtree)
            maps = discover(qmp, process.pid)
            (directory / "maps.json").write_text(json.dumps(maps, indent=2))
            if server:
                state["maps"] = backing_maps(maps)
                ready.set()
            (directory / "host-numa-maps.txt").write_text(Path(f"/proc/{process.pid}/numa_maps").read_text())
            (directory / "host-status.txt").write_text(Path(f"/proc/{process.pid}/status").read_text())
            if args.mode == "daemon":
                argv = [str(args.binaries.resolve() / "pvcopyd"), "--listen", f"vsock:{args.port}",
                        "--cid", str(args.cid), "--engine", args.engine, "--wait", "sleep",
                        "--log", str(directory / "pvcopyd.jsonl")]
                if args.engine == "dsa":
                    argv += ["--wq", args.wq]
                for mapping in maps:
                    argv += ["--map", mapping]
                (directory / "daemon.json").write_text(json.dumps(argv, indent=2))
                stderr_path = directory / "daemon.stderr"
                with stderr_path.open("w") as stderr:
                    daemon = subprocess.Popen(argv, stdout=stderr, stderr=stderr)
                deadline = time.monotonic() + 30
                while "pvcopyd: ready" not in stderr_path.read_text():
                    if daemon.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError("daemon startup failed: " + stderr_path.read_text())
                    time.sleep(.05)
            qmp.call("cont")
            process.wait(timeout=args.timeout)
        if daemon:
            daemon.terminate()
            daemon.wait()  # never SIGKILL a potentially active DSA writer
        output = (directory / "serial.txt").read_text()
        log_path = directory / ("pvcopyd.jsonl" if daemon else "server.jsonl")
        rows = [json.loads(line) for line in log_path.read_text().splitlines()] if log_path.exists() else []
        if state["error"]:
            raise RuntimeError(state["error"])
        if args.replay_policy:
            subprocess.run(["debugfs", "-R", f"rdump /out {directory}", str(disk)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            out = directory / "out"
            command_rows = read_tsv(out / "cmds.tsv")
            promotions = read_tsv(out / "promote-back.tsv")
            demotions = read_tsv(out / "demote-all.tsv")
            overlap = read_tsv(out / "bg-overlap.tsv") if (out / "bg-overlap.tsv").exists() else []
            schedule = read_tsv(out / "schedule.tsv")
            boundaries = read_tsv(out / "boundaries.tsv")
            samples = read_tsv(out / "samples.tsv")
            keys = "scanned isolated migrated failed dropped kernel_ns pv_requests pv_bytes pv_host_wall_ns pv_host_cpu_ns fallback_pages".split()
            records = [[row[key] for key in keys] for row in demotions]
            stats = [list(map(int, (out / "pv-copy-stats.txt").read_text().split()))]
            for row in command_rows:
                row.update(command="TCG fixture", expected_rc=0, vmstat={key: value for key, value in row.items() if key.startswith(("pg", "numa_"))})
            success = (process.returncode == 0 and "SWE_COMPLETE" in output and
                       "BUG:" not in (out / "dmesg.txt").read_text() and "WARNING:" not in (out / "dmesg.txt").read_text() and
                       len(command_rows) == 2 and all(row["rc"] == 0 for row in command_rows) and
                       len(demotions) == 2 and len(promotions) == (2 if args.replay_policy == "sync" else 1) and
                       all(row["migrated"] > 0 for row in promotions) and
                       "numa_balancing 2" in (out / "layout.txt").read_text() and
                       "promote_back_track 1" in (out / "layout.txt").read_text() and
                       "pagecache_promotion 0" in (out / "layout.txt").read_text() and
                       all(key in samples[0] for key in ("n0_Used", "n1_Used", "n0_FilePages", "n1_AnonPages")))
            if args.replay_policy == "sync":
                success = success and schedule[0]["late_ns"] > 0
            else:
                success = success and len(overlap) == 1 and overlap[0]["overlap_ns"] > 0
            result.update(name="tcg-functional", condition="P-" + args.replay_policy + ("-test-host-cpu" if daemon else "-cpu"),
                          pv_condition="P-" + args.replay_policy, vm_mib=args.node0_mib+args.node1_mib,
                          node0_mib=args.node0_mib, rep=0, completed="SWE_COMPLETE" in output,
                          guest_clock_hz=int((out / "clock-ticks.txt").read_text()), commands=command_rows,
                          demotions=demotions, promotions=promotions, boundaries=boundaries,
                          bg_overlap=overlap, schedule=schedule, operations=read_tsv(out / "operations.tsv"))
        else:
            records = [list(map(int, line.split(": ", 1)[1].split())) for line in output.splitlines()
                       if line.startswith("/sys/kernel/mm/page_idle/demote_all: ")]
            stats = [list(map(int, line.split(": ", 1)[1].split())) for line in output.splitlines()
                     if line.startswith("/sys/kernel/mm/pv_copy/stats: ")]
            success = (process.returncode == 0 and "GUEST_RESULT PASS" in output and "TEST_EXIT=0" in output
                       and "BUG:" not in output and "WARNING:" not in output and
                       ("PROMOTE_RESULT PASS" in output if args.promote else len(records) == 2))
            success = success and "TRACK_OFF PASS bitmap_bytes=0 bitmap_nodes=0" in output
            if args.promote:
                success = success and "NODE0_FREE PASS" in output and "NODE1_FREE PASS" in output
            cmd_header = next(line.split()[1:] for line in output.splitlines() if line.startswith("TRX_CMD_HEADER "))
            command_rows = [dict(zip(cmd_header, map(int, line.split()[1:]))) for line in output.splitlines()
                            if line.startswith("TRX_CMD_ROW ")]
            command = next(row for row in command_rows if row["idx"] == 0)
            counters = {key: command[key] for key in ("disk_read_sectors", "pgpgin")}
            success = success and command["rc"] == 0 and counters["disk_read_sectors"] > 0 and counters["pgpgin"] > 0
            result["command_vmstat"] = counters
        if daemon:
            total = next((row for row in reversed(rows) if row.get("kind") == "total"), {})
            guest = dict(zip(("requests", "entries", "bytes", "host_wall_ns", "host_cpu_ns", "guest_wait_ns",
                              "fallback_batches", "fallback_pages"), stats[-1] if stats else []))
            requests = [row for row in rows if row.get("kind") != "total"]
            matched = bool(total.get("requests") and all(guest.get(key) == total.get(key) for key in
                           ("requests", "entries", "bytes")) and
                           guest.get("host_wall_ns") == total.get("wall_ns") and
                           guest.get("host_cpu_ns") == total.get("cpu_ns"))
            success = (success and matched and daemon.returncode == 0 and
                       not any(total.get(key, 0) for key in ("fallback", "errors", "rejected")) and
                       not guest.get("fallback_pages") and not guest.get("fallback_batches") and
                       all(row.get("engine") == args.engine for row in requests))
            result.update(daemon_total=total, pv_stats=guest, counters_match=matched,
                          daemon_rc=daemon.returncode)
        elif args.mode in ("cpu", "reconnect"):
            success = success and bool(rows) and all(row["status"] == 0 for row in rows)
        if args.mode == "cpu":
            success = success and all(row[10] == 0 for row in records)
        if args.mode in ("status2", "absent"):
            success = success and all(row[6] > 0 and row[10] > 0 for row in records)
        if args.mode == "disabled":
            success = success and all(row[6] == 0 for row in records)
        if args.mode == "reconnect":
            success = success and len(rows) > 1 and sum(row[10] for row in records) > 0
        if args.mode == "disconnect":
            success = success and bool(rows) and all(row[10] > 0 for row in records) and "quarantined" in output
        if args.mode == "status2":
            success = success and bool(rows) and all(row["status"] == 2 for row in rows)
        if args.huge:
            success = success and bool(re.search(r"AnonHugePages:\s+4096 kB", output))
        result.update(passed=success, qemu_returncode=process.returncode, demote_all=records)
    except Exception as error:
        result["error"] = repr(error)
    finally:
        state["stop"] = True
        if daemon and daemon.poll() is None:
            daemon.terminate()
            daemon.wait()
        if qmp:
            qmp.close()
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if server:
            server.join(timeout=2)
        if listener:
            listener.close()
        for _, _, _, memory in state["maps"]:
            if not memory.closed:
                memory.close()
        (directory / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
