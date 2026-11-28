#!/usr/bin/env python3
"""TCG-only migration check and tiny protocol server (CPU/status-2/no listener).

Run under: nice -n 19 taskset -c 24-31 numactl --membind=0 python3 ...
Artifacts default to .local/39a/tcg-MODE. Never opens KVM, DAX, DSA or host sysfs.
"""
import argparse
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shutil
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


def qmp_command(stream, command, arguments=None):
    request = {"execute": command}
    if arguments:
        request["arguments"] = arguments
    stream.write(json.dumps(request).encode() + b"\n")
    stream.flush()
    while True:
        reply = json.loads(stream.readline())
        if "error" in reply:
            raise RuntimeError(reply)
        if "return" in reply:
            return reply["return"]


def backing_maps(pid, directory, mtree):
    """Distinct backend sizes identify memfds; flatview supplies GPA and offset."""
    views = [view for view in mtree.split("FlatView #") if 'AS "memory", root: system' in view]
    if len(views) != 1:
        raise RuntimeError("expected one system-memory flatview")
    mtree = views[0]
    result = []
    for index, mib in enumerate((384, 256)):
        candidates = []
        for fd in Path(f"/proc/{pid}/fd").iterdir():
            try:
                if "memfd:" in os.readlink(fd) and fd.stat().st_size == mib << 20:
                    candidates.append(fd)
            except FileNotFoundError:
                continue
        if len(candidates) != 1:
            raise RuntimeError(f"ambiguous m{index} memfd: {candidates}")
        fd = os.open(candidates[0], os.O_RDWR)
        memory = mmap.mmap(fd, mib << 20, flags=mmap.MAP_SHARED)
        os.close(fd)
        # Flatview RAM slices, not PCI/ROM aliases. @ is the backing offset.
        pattern = (r"^\s*([0-9a-f]{16})-([0-9a-f]{16}) "
                   r"\(prio [-0-9]+, ram\): (?:/objects/)?m" + str(index) +
                   r"(?: @([0-9a-f]{16}))?\s*$")
        for match in re.finditer(pattern, mtree, re.M):
            start, end = int(match[1], 16), int(match[2], 16) + 1
            offset = int(match[3] or "0", 16)
            if offset + end - start > len(memory):
                raise RuntimeError("flatview exceeds memfd")
            result.append((start, end, offset, memory))
    if not result:
        raise RuntimeError("no RAM flatview ranges: inspect mtree.txt")
    (directory / "maps.json").write_text(json.dumps(
        [{"gpa": s, "length": e - s, "offset": o} for s, e, o, _ in result], indent=2))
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


def make_initrd(directory, binaries, enabled, huge, pagecache=False):
    root = directory / "initrd"
    for name in ("bin", "dev", "proc", "sys", "tmp", "disk"):
        (root / name).mkdir(parents=True, exist_ok=True)
    shutil.copy2("/bin/busybox", root / "bin/busybox")
    (root / "bin/sh").unlink(missing_ok=True)
    (root / "bin/sh").symlink_to("busybox")
    for name in (("guest-pagecache-check",) if pagecache else ("guest-check", "trx3")):
        shutil.copy2(binaries / name, root / name)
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
/{"guest-pagecache-check" if pagecache else "guest-check"} {enabled} {"huge" if huge else "base"}
echo TEST_EXIT=$?
$B dmesg | $B grep -E 'BUG:|WARNING:|pv_copy|migration|HMAT|NUMA'
$B poweroff -f
""")
    (root / "init").chmod(0o755)
    with (directory / "initrd.cpio").open("wb") as out:
        subprocess.run(["bash", "-c", "find . -print0 | cpio --null -o --format=newc"],
                       cwd=root, stdout=out, check=True, stderr=subprocess.PIPE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("disabled", "cpu", "status2", "absent", "reconnect", "disconnect",
                                         "pagecache-on", "pagecache-off"))
    parser.add_argument("--huge", action="store_true", help="also exercise 2 MiB anonymous THPs")
    parser.add_argument("--local", type=Path, default=Path(".local/39a"))
    args = parser.parse_args()
    pagecache = args.mode.startswith("pagecache-")
    cpus = os.sched_getaffinity(0)
    if not (cpus <= set(range(24, 32)) or cpus <= {13, 14, 15, 77, 78, 79}):
        raise RuntimeError("run on CPUs 24-31 or 47e CPUs 13-15,77-79")
    directory = (args.local / (f"tcg-{args.mode}" + ("-huge" if args.huge else ""))).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    make_initrd(directory, (args.local / "out").resolve(),
                0 if args.mode in ("disabled", "pagecache-off") else 1, args.huge, pagecache)
    disk = directory / "disk.ext4"
    with disk.open("wb") as file:
        file.truncate(64 << 20)
    subprocess.run(["mkfs.ext4", "-q", "-F", str(disk)], check=True)
    qmp_path = directory / "qmp.sock"
    qmp_path.unlink(missing_ok=True)
    command = ["qemu-system-x86_64", "-accel", "tcg", "-machine", "q35,hmat=on",
               "-cpu", "max", "-smp", "2", "-m", "640M", "-nodefaults", "-display", "none",
               "-no-reboot", "-serial", "stdio", "-monitor", "none",
               "-qmp", f"unix:{qmp_path},server=on,wait=off",
               "-kernel", str((args.local / "out/bzImage").resolve()),
               "-initrd", str(directory / "initrd.cpio"),
               "-append", "console=ttyS0 panic=-1 pv_copy.port=9407",
               "-drive", f"file={disk},if=none,id=d0,format=raw",
               "-device", "virtio-blk-pci,drive=d0"]
    if not pagecache:
        command += ["-device", "vhost-vsock-pci,guest-cid=4939"]
    for node, mib in enumerate((384, 256)):
        command += ["-object", f"memory-backend-memfd,id=m{node},size={mib}M,share=on,host-nodes=0,policy=bind",
                    "-numa", f"node,nodeid={node},memdev=m{node},initiator=0" + (",cpus=0-1" if not node else ""),
                    "-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,data-type=access-latency,latency={119 if not node else 661}",
                    "-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,data-type=access-bandwidth,bandwidth={('116G' if not node else '10G')}"]
    command += ["-numa", "dist,src=0,dst=1,val=14"]
    (directory / "qemu.json").write_text(json.dumps(command, indent=2))
    listener = None
    ready = threading.Event()
    state = dict(stop=False, maps=[], error=None)
    server = None
    process = None
    try:
        if args.mode in ("cpu", "status2", "reconnect", "disconnect"):
            listener = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
            listener.bind((socket.VMADDR_CID_HOST, 9407))
            listener.listen(1)
            server = threading.Thread(target=serve, args=(listener, ready, state, args.mode, directory), daemon=True)
            server.start()
        with (directory / "serial.txt").open("w") as output:
            process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + 20
            while not qmp_path.exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("QEMU startup failed; inspect serial.txt")
                time.sleep(.05)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as qmp:
                qmp.connect(str(qmp_path))
                with qmp.makefile("rwb") as stream:
                    json.loads(stream.readline())
                    qmp_command(stream, "qmp_capabilities")
                    mtree = qmp_command(stream, "human-monitor-command", {"command-line": "info mtree -f"})
                    (directory / "mtree.txt").write_text(mtree)
                    state["maps"] = backing_maps(process.pid, directory, mtree)
                    (directory / "host-numa-maps.txt").write_text(Path(f"/proc/{process.pid}/numa_maps").read_text())
                    (directory / "host-status.txt").write_text(Path(f"/proc/{process.pid}/status").read_text())
                    ready.set()
            process.wait(timeout=240)
        output = (directory / "serial.txt").read_text()
        rows = [json.loads(line) for line in (directory / "server.jsonl").read_text().splitlines()] if server else []
        if state["error"]:
            raise RuntimeError(state["error"])
        records = [list(map(int, line.split(": ", 1)[1].split())) for line in output.splitlines()
                   if line.startswith("/sys/kernel/mm/page_idle/demote_all: ")]
        success = (process.returncode == 0 and "GUEST_RESULT PASS" in output and "TEST_EXIT=0" in output
                   and "BUG:" not in output and "WARNING:" not in output and len(records) == 2)
        if pagecache:
            success = (process.returncode == 0 and "PAGECACHE_RESULT PASS" in output
                       and "TEST_EXIT=0" in output and "BUG:" not in output and "WARNING:" not in output)
        if args.mode in ("cpu", "reconnect"):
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
            success = (success and bool(rows) and all(row[10] > 0 for row in records)
                       and "quarantined" in output)
        if args.mode == "status2":
            success = success and bool(rows) and all(row["status"] == 2 for row in rows)
        if args.huge:
            success = success and bool(re.search(r"AnonHugePages:\s+4096 kB", output))
            if args.mode == "cpu":
                success = success and any(row.get("max_len", 0) == 2 << 20 for row in rows)
        result = dict(mode=args.mode, huge=args.huge, passed=success, qemu_returncode=process.returncode,
                      requests=len(rows), bytes=sum(row["bytes"] for row in rows),
                      max_entries=max((row["entries"] for row in rows), default=0),
                      demote_all=records,
                      kernel_sha256=hashlib.sha256((args.local / "out/bzImage").read_bytes()).hexdigest())
        if pagecache:
            result["checks"] = [line for line in output.splitlines()
                                if line.startswith(("NODES ", "COUNTERS ", "DEMOTE ", "FAIL "))]
        (directory / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result))
        if not success:
            raise SystemExit(1)
    finally:
        state["stop"] = True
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


if __name__ == "__main__":
    main()
