#!/usr/bin/env python3
"""Migration check with production pvcopyd or a tiny protocol failure server.

Run under nice -n 19 taskset -c 24-27 numactl --membind=0 python3 ...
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
import select
import socket
import struct
import subprocess
import threading
import time
import traceback
from typing import BinaryIO, NamedTuple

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


class BackingMap(NamedTuple):
    start: int
    end: int
    offset: int
    file: BinaryIO
    memory: mmap.mmap


def backing_maps(maps):
    """Keep pvmap's QEMU fd and offset for both shared copies and hole punches."""
    result, files = [], {}
    try:
        for spec in maps:
            gpa, length, path, offset = spec.split(":")
            start, length, offset = int(gpa, 0), int(length, 0), int(offset, 0)
            if path not in files:
                files[path] = open(path, "r+b", buffering=0)
            file = files[path]
            memory = mmap.mmap(file.fileno(), length, flags=mmap.MAP_SHARED, offset=offset)
            result.append(BackingMap(start, start + length, offset, file, memory))
        return result
    except Exception:
        for m in result:
            m.memory.close()
        for file in files.values():
            file.close()
        raise


def locate(maps, gpa, length):
    for m in maps:
        if m.start <= gpa and gpa + length <= m.end:
            return m.memory, gpa - m.start
    raise ValueError(f"out of registered memory: {gpa:#x}+{length:#x}")


class TCGNotifier:
    """Notify TCG about external writes through its physical-memory debugger.

    QEMU 8.2 can retain translated instructions when shared RAM changes outside
    QEMU. Rewriting identical bytes through the GDB stub invalidates those TBs.
    This is a test-only option; it changes neither guest code nor PVCP records.
    """
    def __init__(self, path, qmp):
        self.qmp = qmp
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(30)
        self.sock.connect(str(path))
        if self.packet("Qqemu.PhyMemMode:1") != b"OK":
            raise RuntimeError("QEMU physical-memory debugger unavailable")

    def packet(self, command):
        payload = command.encode()
        self.sock.sendall(b"$" + payload + f"#{sum(payload) % 256:02x}".encode())
        while receive(self.sock, 1) != b"$":
            pass
        response = bytearray()
        while True:
            byte = receive(self.sock, 1)
            if byte == b"#":
                break
            response.extend(byte)
        receive(self.sock, 2)
        self.sock.sendall(b"+")
        return bytes(response)

    def notify(self, operations):
        # The caller holds the VM stopped for the entire burst; resume only
        # after all invalidations, then deliver replies without stop/cont races.
        for _, _, memory, offset, length, gpa in operations:
            for pos in range(0, length, 1024):
                data = memory[offset + pos:offset + min(pos + 1024, length)]
                if self.packet(f"M{gpa + pos:x},{len(data):x}:{data.hex()}") != b"OK":
                    raise RuntimeError("QEMU physical-memory write failed")

    def close(self):
        self.sock.close()


def serve_control(connection, fixture, op, seq, entries, connection_id, record):
    """Finish one DISCARD or SYNC, including a deliberately lost ACK."""
    start = time.monotonic_ns()
    tail = b""
    if op == 2:
        status, done, amount, detail = fixture.discard(entries)
    else:
        targets, detail = fixture.sync(entries)
        tail = b"".join(ENTRY.pack(*target) for target in targets)
        status, done, amount = 0, len(entries), 0
    wall = time.monotonic_ns() - start
    close_control = status == "disconnect"
    if close_control:
        connection.shutdown(socket.SHUT_RDWR)
        detail["late_punch"] = fixture.finish_disconnected()
    record(dict(op=op, seq=seq, entries=len(entries), done=done, status=status,
                bytes=sum(e[2] for e in entries) if op == 2 else 0,
                max_len=max(e[2] for e in entries), connection=connection_id,
                start_ns=start, wall_ns=wall, **detail))
    if not close_control:
        reply = RESPONSE.pack(MAGIC, 1, status, seq, done, 0, 0, wall, 0, amount)
        connection.sendall(reply[:7])
        connection.sendall(reply[7:] + tail[:5])
        if tail:
            connection.sendall(tail[5:])
    return close_control


def serve(listener, ready, state, mode, directory):
    """Read ordered bursts on one stream, including all targets before EOF.

    gate_requests delays replies until a burst is received (or the final short
    burst stalls). It proves the guest sent several requests before any reply.
    Disconnect poisons every unacknowledged target after closing the stream.
    """
    request_index = connection_id = 0
    with (directory / "server.jsonl").open("w") as log, (directory / "server.trace").open("w", buffering=1) as trace:
        def record(row):
            log.write(json.dumps(row) + "\n")
            log.flush()

        try:
            listener.settimeout(1)
            while not state["stop"]:
                try:
                    connection, peer = listener.accept()
                except socket.timeout:
                    continue
                with connection:
                    if peer[0] != state["cid"]:
                        continue
                    connection_id += 1
                    connection.settimeout(90)
                    while not state["stop"]:
                        burst = []
                        close_control = None
                        for index in range(state["gate_requests"]):
                            if index and not select.select([connection], [], [], .05)[0]:
                                break  # final burst may contain fewer requests
                            try:
                                magic, version, op, seq, n, flags = HEADER.unpack(receive(connection, HEADER.size))
                            except (EOFError, ConnectionResetError):
                                break
                            if ((magic, version, flags) != (MAGIC, 1, 0) or not 1 <= n <= 65536 or
                                    op != 1 and (mode != "balloon" or op not in (2, 3) or burst)):
                                raise ValueError("invalid request header")
                            trace.write(f"header seq={seq} n={n}\n")
                            entries = [ENTRY.unpack(receive(connection, ENTRY.size)) for _ in range(n)]
                            trace.write(f"body seq={seq}\n")
                            if not ready.wait(30):
                                raise TimeoutError("memory maps not ready")
                            if op != 1:
                                close_control = serve_control(connection, state["balloon"], op, seq, entries,
                                                              connection_id, record)
                                break
                            operations = []
                            for src, dst, length in entries:
                                if not length or length > 2 << 20 or (src | dst | length) & 4095:
                                    raise ValueError("entry alignment/length")
                                if src < dst + length and dst < src + length:
                                    raise ValueError("overlapping entry")
                                sm, so = locate(state["maps"], src, length)
                                dm, do = locate(state["maps"], dst, length)
                                operations.append((sm, so, dm, do, length, dst))
                            request_index += 1
                            burst.append(dict(op=1, connection=connection_id, seq=seq, entries=n, bytes=sum(e[2] for e in entries),
                                              index=request_index, operations=operations,
                                              max_len=max(e[2] for e in entries)))
                            if mode == "balloon":
                                burst[-1]["phase"] = state["balloon"].phase
                        if close_control is not None:
                            if close_control:
                                break
                            continue
                        if not burst:
                            break
                        state["max_received_burst"] = max(state["max_received_burst"], len(burst))
                        close_after = (state["close_after"] if mode == "reconnect" else
                                       state["reply_before_disconnect"] if mode == "disconnect" else len(burst))
                        if mode == "disconnect" or mode == "reconnect" and state["gate_requests"] > 1:
                            # Always leave an outstanding request so the client
                            # observes EOF in this burst, including a short tail.
                            close_after = min(close_after, len(burst) - 1)
                        replies = []
                        notifier = state.get("notifier")
                        if notifier:
                            notifier.qmp.call("stop")
                        try:
                            for row in burst[:close_after]:
                                operations = row.pop("operations")
                                start, cpu_start = time.monotonic_ns(), time.thread_time_ns()
                                status = (2 if mode == "status2" and
                                          (not state["status_request"] or row["index"] == state["status_request"]) else
                                          1 if mode == "reject" and row["entries"] > 1024 else 0)
                                # status2 partially overwrites before the guest recopy.
                                selected = operations[:1] if status == 2 else [] if status else operations
                                for sm, so, dm, do, length, _ in selected:
                                    dm[do:do + length] = sm[so:so + length]
                                    if dm[do:do + length] != sm[so:so + length]:
                                        raise RuntimeError("host copy mismatch")
                                if selected and state.get("notifier"):
                                    trace.write(f"notify seq={row['seq']}\n")
                                    state["notifier"].notify(selected)
                                    trace.write(f"notified seq={row['seq']}\n")
                                wall, cpu = time.monotonic_ns() - start, time.thread_time_ns() - cpu_start
                                response = RESPONSE.pack(MAGIC, 1, status, row["seq"], row["entries"] if not status else 0,
                                                         0, 0, wall, cpu, row["bytes"])
                                replies.append((response, dict(row, status=status, wall_ns=wall, cpu_ns=cpu,
                                                               copied=len(selected), burst=len(burst))))
                        finally:
                            if notifier:
                                notifier.qmp.call("cont")
                        for response, row in replies:
                            connection.sendall(response[:7])
                            connection.sendall(response[7:])
                            record(row)
                        if mode in ("disconnect", "reconnect"):
                            abandoned = burst[close_after:]
                            connection.shutdown(socket.SHUT_RDWR)
                            connection.close()
                            # Include *all* sent requests lacking replies in the late write.
                            time.sleep(.03)
                            for row in abandoned:
                                for _, _, dm, do, length, _ in row.pop("operations"):
                                    dm[do:do + length] = b"\xa5" * length
                                state["quarantine_expected_pages"] += row["bytes"] // 4096
                                record(dict(row, status="disconnect", late_write=True, burst=len(burst)))
                            break
        except Exception as error:
            state["error"] = traceback.format_exc()


def make_initrd(directory, binaries, enabled, huge, workload_mib, promote=False,
                bulk_pages=0, max_entries=1024, inflight=1, kswapd=False, balloon=False, scan=None, hint_promote=False):
    root = directory / "initrd"
    for name in ("bin", "dev", "proc", "sys", "tmp", "disk"):
        (root / name).mkdir(parents=True, exist_ok=True)
    shutil.copy2("/bin/busybox", root / "bin/busybox")
    (root / "bin/sh").unlink(missing_ok=True)
    (root / "bin/sh").symlink_to("busybox")
    for name in ("guest-check", "trx3"):
        shutil.copy2(binaries / name, root / name)
    if kswapd:
        shutil.copy2(binaries / "guest-kswapd", root / "guest-kswapd")
    (root / "job/out").mkdir(parents=True)
    (root / "job/run").write_text('#!/bin/sh\nexec /bin/sh "$1"\n')
    (root / "job/run").chmod(0o755)
    if scan:
        (root / "job/demote-scan").write_text(scan)
    if hint_promote:
        (root / "job/hint-promote").write_text(hint_promote)
    (root / "job/check.sh").write_text(
        ('echo $$ > /tmp/cg/workload/cgroup.procs || exit 1\n' if scan else '') +
        f'/guest-check {enabled} {"huge" if huge else "base"} {workload_mib} {"promote" if promote else "balloon" if balloon else ""}\n'
        'rc=$?\n' + ('if [ "$rc" = 0 ]; then /guest-kswapd; rc=$?; fi\n' if kswapd else '') +
        'echo TEST_EXIT=$rc\nexit "$rc"\n')
    (root / "init").write_text(f"""#!/bin/sh
B=/bin/busybox
$B mount -t devtmpfs devtmpfs /dev
$B mount -t proc proc /proc
$B mount -t sysfs sysfs /sys
$B mount -t tmpfs tmpfs /tmp
if [ -f /job/demote-scan ]; then
    $B mkdir /tmp/cg && $B mount -t cgroup2 none /tmp/cg &&
        echo +memory > /tmp/cg/cgroup.subtree_control && $B mkdir /tmp/cg/workload || exit 1
fi
for port in /sys/class/virtio-ports/*; do
    [ -r "$port/name" ] && [ "$($B cat "$port/name")" = pv-phase ] && $B ln -s "/dev/${{port##*/}}" /tmp/pv-phase
done
$B mount -t ext4 /dev/vda /disk || exit 1
$B cat /sys/devices/system/node/online
for t in /sys/devices/virtual/memory_tiering/memory_tier*; do
    echo TIER $t
    $B cat $t/nodelist
done
if [ -e /sys/kernel/mm/pv_copy/bulk_pages ]; then
    echo {bulk_pages} > /sys/kernel/mm/pv_copy/bulk_pages
    echo {max_entries} > /sys/kernel/mm/pv_copy/max_entries
    echo {inflight} > /sys/kernel/mm/pv_copy/inflight
fi
if [ -e /sys/kernel/mm/pv_balloon/enabled ]; then
    echo BALLOON_BOOT $($B cat /sys/kernel/mm/pv_balloon/enabled)
fi
/trx3 sample 500 /job/out/samples.tsv &
SAMPLER=$!
/trx3 run 0 600 /job/check.sh
$B kill $SAMPLER
$B cat /job/out/000.out
if [ -e /sys/kernel/mm/pv_balloon/stats ]; then
    echo BALLOON_END $($B cat /sys/kernel/mm/pv_balloon/stats)
fi
[ ! -e /tmp/balloon-stat.tsv ] || $B sed 's/^/BAL_STAT_ROW /' /tmp/balloon-stat.tsv
[ ! -e /tmp/balloon-set.tsv ] || $B sed 's/^/BAL_SET_ROW /' /tmp/balloon-set.tsv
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
    balloon = getattr(args, "mode", None) == "balloon"
    if balloon:
        command += ["-chardev", f"socket,id=phase,path={directory / 'phase.sock'},server=on,wait=off",
                    "-device", "virtio-serial-pci", "-device", "virtserialport,chardev=phase,nr=1,name=pv-phase"]
    prealloc = "off" if balloon else "on,prealloc-threads=4"
    for node, mib in enumerate((args.node0_mib, args.node1_mib)):
        host_node = args.host_node1 if node else 0
        command += ["-object", f"memory-backend-memfd,id=m{node},size={mib}M,share=on,host-nodes={host_node},policy=bind,prealloc={prealloc}",
                    "-numa", f"node,nodeid={node},memdev=m{node},initiator=0" + (",cpus=0-1" if not node else ""),
                    "-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,data-type=access-latency,latency={119 if not node else 661}",
                    "-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,data-type=access-bandwidth,bandwidth={('116G' if not node else '10G')}"]
    command += ["-numa", "dist,src=0,dst=1,val=14"]
    if getattr(args, "tcg_notify", False):
        command += ["-gdb", f"unix:{directory / 'gdb.sock'},server=on,wait=off"]
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("balloon", "daemon", "disabled", "cpu", "status2", "absent", "reconnect", "disconnect", "reject"))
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
    parser.add_argument("--bulk-pages", type=int, default=0)
    parser.add_argument("--max-entries", type=int, default=1024)
    parser.add_argument("--inflight", type=int, default=1)
    parser.add_argument("--gate-requests", type=int, default=1,
                        help="failure server receives this many requests before replying")
    parser.add_argument("--status-request", type=int, default=0,
                        help="only this global request returns status 2; 0 means every request")
    parser.add_argument("--close-after", type=int, default=1,
                        help="reconnect: replies per received burst before close")
    parser.add_argument("--reply-before-disconnect", type=int, default=0)
    parser.add_argument("--tcg-notify", action="store_true",
                        help="invalidate TCG code after Python shared-RAM writes via QEMU GDB")
    parser.add_argument("--scan", choices=("pfn", "lru"), help="compare node-0 PFN sets and check scan counters")
    parser.add_argument("--hint-promote", nargs="?", choices=("batch", "sync", "retry"), const="batch",
                        help="exercise batched or synchronous hint promotion, or retry with a held page")
    parser.add_argument("--shared-control", type=Path, help="47c CPU daemon control socket beside pvcopyd.jsonl")
    parser.add_argument("--kswapd", action="store_true", help="run the actual guest-kswapd pressure binary")
    parser.add_argument("--promote", action="store_true", help="40 return-set, PFN reuse, space, background tests")
    parser.add_argument("--replay-policy", choices=("sync", "bg"), help="40 actual tier-init3 replay integration")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--local", type=Path, default=Path(".local/39c"))
    args = parser.parse_args()
    pressure_fixture = (args.mode == "balloon" and 6400 <= args.cid <= 6499
                        and 9900 <= args.port <= 9999)
    cpus = os.sched_getaffinity(0)
    merge_fixture = (args.scan or args.hint_promote) and cpus <= (set(range(9)) | set(range(64, 73)))
    guest_opt_cpus = args.accel == "tcg" and (cpus <= {13, 14, 15, 77, 78, 79} or merge_fixture)
    if args.hint_promote and (args.accel != "tcg" or args.mode not in ("cpu", "daemon") or args.promote or args.replay_policy):
        parser.error("--hint-promote needs the TCG CPU copy fixture")
    if args.hint_promote == "retry" and args.huge:
        parser.error("the retry fixture holds one 4 KiB page")
    if args.scan and args.replay_policy:
        parser.error("--scan needs the guest-check workload")
    if args.shared_control and (args.accel != "tcg" or args.mode != "daemon"):
        parser.error("--shared-control needs the TCG daemon fixture")
    if args.mode == "balloon":
        if args.accel != "tcg" or args.gate_requests != 1 or args.replay_policy or args.huge or args.promote:
            parser.error("balloon uses its own TCG workload and synchronous control records")
        legacy_range = 6100 <= args.cid <= 6199 and 9600 <= args.port <= 9699
        if not (legacy_range or pressure_fixture):
            parser.error("use the 42a (6100..6199/9600..9699) or 42e (6400..6499/9900..9999) CID/port range")
        if legacy_range and not set(os.sched_getaffinity(0)) <= set(range(24, 28)):
            parser.error("the 42a balloon fixture requires CPU24-27")
        args.tcg_notify = True
    if (args.bulk_pages != 0 and not 512 <= args.bulk_pages <= 262144 or
            not 1 <= args.max_entries <= 65536 or not 1 <= args.inflight <= 64):
        parser.error("bulk-pages=0|512..262144, max-entries=1..65536, inflight=1..64")
    if (not 1 <= args.gate_requests <= args.inflight or args.status_request < 0 or
            not 0 <= args.reply_before_disconnect < args.gate_requests or
            not 1 <= args.close_after <= args.gate_requests):
        parser.error("failure server gate/close settings must fit inflight")
    if args.replay_policy and (args.bulk_pages or args.max_entries != 1024 or args.inflight != 1):
        parser.error("bulk fixture uses guest-check; replay-policy tests default switches")
    if args.tcg_notify and (args.accel != "tcg" or args.mode in ("daemon", "disabled", "absent")):
        parser.error("tcg-notify requires the Python copy/failure server under TCG")
    if args.kswapd and (args.mode != "cpu" or args.promote or args.huge or args.replay_policy):
        parser.error("kswapd requires cpu without promote/huge/replay-policy")
    if not 1 <= args.port < 0xffffffff:
        parser.error("vsock port must be in 1..4294967294")
    if (not (cpus <= set(range(24, 32)) or guest_opt_cpus) or
            os.getpriority(os.PRIO_PROCESS, 0) < 19):
        parser.error("use nice 19, host node 0 and the allocated fixture CPUs")
    if args.accel == "tcg" and (args.host_node1 != 0 or args.engine != "cpu"):
        parser.error("TCG checks use only host node 0 and CPU engine")
    if args.accel == "kvm" and os.geteuid() != 0:
        parser.error("KVM smoke is for the root operator")
    if not 1 <= args.workload_mib <= 1024:
        parser.error("workload MiB must be 1..1024")
    directory = (args.out or args.local / (f"tcg-{args.mode}" + ("-huge" if args.huge else ""))).resolve()
    directory.mkdir(parents=True, exist_ok=False)
    # 42e stages and runs on the invoking TCG CPUs. Earlier fixtures stage
    # on their build CPUs and then restore the TCG affinity.
    tcg_cpus = os.sched_getaffinity(0)
    if not (pressure_fixture or guest_opt_cpus):
        os.sched_setaffinity(0, range(8, 16))
    try:
        (directory / "preparation-status.json").write_text(json.dumps(dict(
            cpus=sorted(os.sched_getaffinity(0)), nice=os.getpriority(os.PRIO_PROCESS, 0))))
        if args.replay_policy:
            if args.mode not in ("daemon", "disabled") or args.promote or args.huge:
                parser.error("replay-policy requires daemon/disabled without promote/huge")
            make_replay_initrd(directory, args.binaries.resolve(), int(args.mode != "disabled"), args.replay_policy)
        else:
            make_initrd(directory, args.binaries.resolve(), 0 if args.mode == "disabled" else 1,
                        args.huge, args.workload_mib, args.promote, args.bulk_pages, args.max_entries, args.inflight,
                        args.kswapd, args.mode == "balloon", args.scan, args.hint_promote)
        disk = directory / "disk.ext4"
        with disk.open("wb") as file:
            file.truncate(max(64, args.workload_mib + 128) << 20)
        subprocess.run(["mkfs.ext4", "-q", "-F", *(["-d", str(directory / "job-source")] if args.replay_policy else []), str(disk)], check=True)
    finally:
        os.sched_setaffinity(0, tcg_cpus)
    qmp_path = directory / "qmp.sock"
    command = qemu_command(args, directory, disk)
    (directory / "qemu.json").write_text(json.dumps(command, indent=2))
    listener, server, process, daemon, qmp = None, None, None, None, None
    shared = None
    ready = threading.Event()
    state = dict(cid=args.cid, stop=False, maps=[], error=None, gate_requests=args.gate_requests,
                 status_request=args.status_request, close_after=args.close_after,
                 reply_before_disconnect=args.reply_before_disconnect,
                 max_received_burst=0, quarantine_expected_pages=0)
    result = dict(mode=args.mode, engine=args.engine, accel=args.accel, passed=False,
                  workload_mib_each=args.workload_mib, host_node1=args.host_node1,
                  switches=dict(bulk_pages=args.bulk_pages, max_entries=args.max_entries, inflight=args.inflight),
                  tcg_notify=args.tcg_notify,
                  kernel_sha256=hashlib.sha256(args.kernel.read_bytes()).hexdigest())

    def interrupted(signum, frame):
        raise InterruptedError(f"signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        if args.mode in ("balloon", "cpu", "status2", "reconnect", "disconnect", "reject"):
            listener = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
            listener.bind((socket.VMADDR_CID_ANY, args.port))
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
            if args.tcg_notify:
                state["notifier"] = TCGNotifier(directory / "gdb.sock", qmp)
            mtree = qmp.call("human-monitor-command", **{"command-line": "info mtree -f"})
            (directory / "mtree.txt").write_text(mtree)
            maps = discover(qmp, process.pid)
            (directory / "maps.json").write_text(json.dumps(maps, indent=2))
            if server:
                state["maps"] = backing_maps(maps)
                if args.mode == "balloon":
                    from tcg_balloon import BalloonFixture
                    state["balloon"] = BalloonFixture(state["maps"], directory)
                ready.set()
            (directory / "host-numa-maps.txt").write_text(Path(f"/proc/{process.pid}/numa_maps").read_text())
            (directory / "host-status.txt").write_text(Path(f"/proc/{process.pid}/status").read_text())
            threads = {t.name: dict(cpus=sorted(os.sched_getaffinity(int(t.name))),
                                    nice=os.getpriority(os.PRIO_PROCESS, int(t.name)))
                       for t in Path(f"/proc/{process.pid}/task").iterdir()}
            (directory / "host-affinity.json").write_text(json.dumps(threads, indent=2))
            if args.shared_control:
                from fleetvm import SharedRegistration
                from pvmap import flat_ram
                backends = {mapping.split(":")[2]: name.removeprefix("/objects/")
                            for mapping, (_, _, name, _) in zip(maps, flat_ram(mtree), strict=True)}
                registration = argparse.Namespace(shared_control=args.shared_control.resolve(), shared_log=None,
                                                  guest_cid=args.cid, pv_port=args.port, headroom_mib=32)
                shared = SharedRegistration(registration, directory, maps, backends)
            elif args.mode == "daemon":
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
        if shared:
            shared.unregister()
        elif daemon:
            daemon.terminate()
            daemon.wait()  # never SIGKILL a potentially active DSA writer
        output = (directory / "serial.txt").read_text()
        log_path = directory / ("pvcopyd.jsonl" if args.mode == "daemon" else "server.jsonl")
        rows = [json.loads(line) for line in log_path.read_text().splitlines()] if log_path.exists() else []
        if state["error"]:
            raise RuntimeError(state["error"])
        bulk_records = [list(map(int, line.split(": ", 1)[1].split())) for line in output.splitlines()
                        if line.startswith("/sys/kernel/mm/pv_copy/bulk_stats: ")]
        result.update(bulk_stats=bulk_records, max_received_burst=state["max_received_burst"],
                      quarantine_expected_pages=state["quarantine_expected_pages"])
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
                       ("PROMOTE_RESULT PASS" in output if args.promote else
                        len(records) == (1 if args.mode == "balloon" else 2)))
            if args.mode == "balloon":
                if "BALLOON_RESULT PASS" not in output or "GUEST_RESULT PASS" not in output:
                    raise ValueError("balloon workload failed; inspect serial.txt")
                result["balloon"] = state["balloon"].verify(rows, output, records, stats)
                success = success and "BALLOON_RESULT PASS" in output and len(records[0]) == 11
            else:
                success = success and "TRACK_OFF PASS bitmap_bytes=0 bitmap_nodes=0" in output
                if "BALLOON_BOOT" in output:
                    end = next(line for line in output.splitlines() if line.startswith("BALLOON_END "))
                    result["balloon_default_idle"] = "BALLOON_BOOT 0" in output and not any(map(int, end.split()[1:]))
                    success = success and result["balloon_default_idle"]
            if args.promote:
                success = success and "NODE0_FREE PASS" in output and "NODE1_FREE PASS" in output
            cmd_header = next((line.split()[1:] for line in output.splitlines() if line.startswith("TRX_CMD_HEADER ")), None)
            if not cmd_header:
                raise RuntimeError("guest command trace missing; inspect serial.txt")
            command_rows = [dict(zip(cmd_header, map(int, line.split()[1:]))) for line in output.splitlines()
                            if line.startswith("TRX_CMD_ROW ")]
            command = next(row for row in command_rows if row["idx"] == 0)
            counters = {key: command[key] for key in ("disk_read_sectors", "pgpgin")}
            success = success and command["rc"] == 0 and counters["disk_read_sectors"] > 0 and counters["pgpgin"] > 0
            result["command_vmstat"] = counters
        if daemon or shared:
            rc = (daemon or shared).returncode
            total = next((row for row in reversed(rows) if row.get("kind") == "total"), {})
            guest = dict(zip(("requests", "entries", "bytes", "host_wall_ns", "host_cpu_ns", "guest_wait_ns",
                              "fallback_batches", "fallback_pages"), stats[-1] if stats else []))
            requests = [row for row in rows if row.get("kind") == "request"]
            matched = bool(total.get("requests") and all(guest.get(key) == total.get(key) for key in
                           ("requests", "entries", "bytes")) and
                           guest.get("host_wall_ns") == total.get("wall_ns") and
                           guest.get("host_cpu_ns") == total.get("cpu_ns"))
            success = (success and matched and rc == 0 and
                       not any(total.get(key, 0) for key in ("fallback", "errors", "rejected")) and
                       not guest.get("fallback_pages") and not guest.get("fallback_batches") and
                       all(row.get("engine") == args.engine for row in requests))
            result.update(daemon_total=total, pv_stats=guest, counters_match=matched,
                          daemon_rc=rc)
        elif args.mode in ("cpu", "reconnect"):
            success = success and bool(rows) and all(row["status"] in (0, "disconnect") for row in rows)
        if args.mode == "cpu":
            success = success and all(row[10] == 0 for row in records)
        if args.mode == "absent" or args.mode == "status2" and not args.status_request:
            success = success and all(row[6] > 0 and row[10] > 0 for row in records)
        if args.mode == "disabled":
            success = success and all(row[6] == 0 for row in records)
        if args.mode == "reconnect":
            success = success and len(rows) > 1 and sum(row[10] for row in records) > 0
        if args.mode == "disconnect":
            success = success and bool(rows) and any(row[10] > 0 for row in records) and "quarantined" in output
        if args.mode in ("disconnect", "reconnect") and bulk_records:
            success = success and bulk_records[-1][9] == state["quarantine_expected_pages"]
            result["quarantine_matches"] = bulk_records[-1][9] == state["quarantine_expected_pages"]
        if args.mode == "status2":
            success = success and bool(rows) and any(row["status"] == 2 for row in rows)
            if args.status_request:
                success = success and sum(row["status"] == 2 for row in rows) == 1
            else:
                success = success and all(row["status"] == 2 for row in rows)
        if args.mode == "reject":
            success = success and any(row["status"] == 1 for row in rows) and bulk_records[-1][4] > 0
        if args.mode in ("status2", "reject"):
            expected_fallback = sum(row["bytes"] // 4096 for row in rows if row["status"] in (1, 2))
            result["status_fallback_expected_pages"] = expected_fallback
            success = success and stats[-1][7] == expected_fallback
            if bulk_records:
                success = success and bulk_records[-1][9] == 0
        if args.mode == "cpu":
            matched = (stats[-1][0] == len(rows) and
                       stats[-1][1] == sum(row["entries"] for row in rows) and
                       stats[-1][2] == sum(row["bytes"] for row in rows) and
                       stats[-1][3] == sum(row["wall_ns"] for row in rows) and
                       stats[-1][4] == sum(row["cpu_ns"] for row in rows))
            result["counters_match"] = matched
            success = success and matched
        if args.gate_requests > 1:
            success = success and state["max_received_burst"] == args.gate_requests
        if args.scan:
            compared = re.search(r"SCAN_SET common=(\d+) pfn_only=(\d+) lru_only=(\d+)", output)
            work = re.search(r"/demote_scan_work: (\d+) (\d+)", output)
            if compared and work:
                common, pfn_only, lru_only = map(int, compared.groups())
                probes, visits = map(int, work.groups())
                result["scan"] = dict(mode=args.scan, common=common, pfn_only=pfn_only, lru_only=lru_only,
                                      probes=probes, lru_visits=visits)
                success = success and common > 0 and not (pfn_only or lru_only) and probes > 0
                success = success and (visits > 0) == (args.scan == "lru")
            else:
                success = False
        if args.hint_promote == "sync":
            sync = re.search(r"HINT_SYNC requests=(\d+) vmstat=(\d+) hot=(\d+)", output)
            if sync:
                requests, moved, hot = map(int, sync.groups())
                result["hint_sync"] = dict(requests=requests, pages=moved, hot=hot)
                success = success and requests == 0 and moved >= hot > 0
            else:
                success = False
        elif args.hint_promote:
            hint = re.search(r"HINT_COPY start=(\d+) end=(\d+) requests=(\d+) moved=(\d+)", output)
            if hint:
                first, last, requests, moved = map(int, hint.groups())
                copy = [row for row in rows if row.get("kind", "request") == "request" and first < row["seq"] <= last]
                copied = sum(r["bytes"] for r in copy)
                result["hint_copy"] = dict(requests=requests, pages=moved, bytes=copied,
                                           largest_bytes=max((r["bytes"] for r in copy), default=0))
                success = (success and len(copy) == requests > 0 and copied == moved * 4096 and
                           any(r["bytes"] > 4096 for r in copy))
            else:
                success = False
        if args.kswapd:
            match = re.search(r"KSWAPD_OFFLOAD requests_before=(\d+) requests_after=(\d+) demoted_pages=(\d+).*content=PASS", output)
            if match:
                before, after, pages = map(int, match.groups())
                pressure = [row for row in rows if before < row["seq"] <= after]
                result["kswapd_batch_512"] = bool(pressure) and all(row["bytes"] <= 512 * 4096 for row in pressure)
                result["kswapd_demoted_pages"] = pages
                success = success and result["kswapd_batch_512"] and pages > 0
            else:
                success = False
        if bulk_records:
            success = success and all(len(row) == 14 for row in bulk_records)
            success = success and bulk_records[-1][3] == 0
            if args.mode in ("cpu", "daemon", "disabled"):
                success = success and bulk_records[-1][9] == 0
            # Legacy turn is another MR_DEMOTION caller and must still use 512.
            turn = re.search(r"TURN_OFFLOAD requests_before=(\d+) requests_after=(\d+)", output)
            if turn and args.mode == "cpu":
                before, after = map(int, turn.groups())
                legacy = [row for row in rows if before < row["seq"] <= after]
                # Upstream cuts after adding the last indivisible folio, so a
                # 512-page THP may overshoot the 512-page target by 511 pages.
                limit = (512 + 511 if args.huge else 512) * 4096
                result["legacy_batch_512"] = bool(legacy) and all(
                    row["bytes"] <= limit and (row["bytes"] <= 512 * 4096 or row["max_len"] == 2 << 20)
                    for row in legacy)
                success = success and result["legacy_batch_512"]
        if args.bulk_pages or args.max_entries != 1024 or args.inflight != 1:
            configured = bool(bulk_records) and all(
                f"/sys/kernel/mm/pv_copy/{name}: {value}" in output
                for name, value in result["switches"].items())
            result["switches_match"] = configured
            success = success and configured
        if args.huge:
            success = success and bool(re.search(rf"AnonHugePages:\s+{args.workload_mib * 1024} kB", output))
        result.update(passed=success, qemu_returncode=process.returncode, demote_all=records)
    except Exception as error:
        result["error"] = repr(error)
    finally:
        state["stop"] = True
        if shared and shared.returncode is None:
            try:
                shared.unregister()
            except (OSError, ValueError, RuntimeError) as error:
                result.update(passed=False, unregister_error=str(error))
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
        if state.get("notifier"):
            state["notifier"].close()
        if state.get("balloon"):
            state["balloon"].close()
        for m in state["maps"]:
            m.memory.close()
            m.file.close()
        (directory / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
