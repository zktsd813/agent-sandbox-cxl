#!/usr/bin/env python3
"""Boot a disposable two-node Linux guest with TCG and verify pvmap -> pvcopyd.

Both guest nodes are backed by HOST node 0. No KVM, DSA, dax, modules or host
sysfs writes. For the UNIX fallback, a raw virtio-serial stream bridges to UDS.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import threading
import time

from pvmap import QMP, discover

HERE = Path(__file__).resolve().parent
DEFAULT_KERNEL = Path("/home/ijkim/agent-sandbox-cxl-latest/experiments/tier-ratio/.local/kernel/build/arch/x86/boot/bzImage")


def exact(sock, count):
    data = b""
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise EOFError("transport disconnected")
        data += part
    return data


def initramfs(directory, transport):
    root = directory / "initramfs"
    root.mkdir()
    for name in ("bin", "proc", "sys", "dev", "tmp"):
        (root / name).mkdir()
    shutil.copy2("/usr/bin/busybox", root / "bin/busybox")
    shutil.copy2(HERE / ".local/guest-copy", root / "guest-copy")
    init = root / "init"
    init.write_text("""#!/bin/busybox sh
B=/bin/busybox
$B mount -t proc proc /proc
$B mount -t sysfs sysfs /sys
$B mount -t devtmpfs devtmpfs /dev
/guest-copy TRANSPORT
rc=$?
echo PVCP_GUEST_EXIT=$rc
$B poweroff -f
while true; do $B sleep 1; done
""".replace("TRANSPORT", transport))
    init.chmod(0o755)
    output = directory / "initramfs.cpio"
    # cpio's archive ownership is guest root; the host needs no privilege.
    names = b"\0".join(str(p.relative_to(root)).encode() for p in sorted(root.rglob("*"))) + b"\0"
    with output.open("wb") as stream:
        subprocess.run(["cpio", "--null", "-o", "-H", "newc", "--owner=0:0"], input=names, cwd=root,
                       stdout=stream, stderr=subprocess.PIPE, check=True)
    return output


def connect(path, process):
    deadline = time.monotonic() + 15
    while True:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(15)
        try:
            sock.connect(str(path))
            return sock
        except (FileNotFoundError, ConnectionRefusedError):
            sock.close()
            if process.poll() is not None:
                raise RuntimeError(f"process exited: {process.returncode}")
            if time.monotonic() > deadline:
                raise TimeoutError(path)
            time.sleep(.02)


def run(args):
    directory = args.out.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    qmp_path = directory / "qmp.sock"
    uds_path = directory / "copy.sock"
    port_path = directory / "port.sock"
    archive = initramfs(directory, "vsock" if args.transport == "vsock" else "serial")
    # Force a PCI hole with a small VM: node 0 below 256 MiB; node 1 above 4 GiB.
    command = ["qemu-system-x86_64", "-accel", "tcg", "-machine", "q35,hmat=on,max-ram-below-4g=256M",
               "-cpu", "max", "-smp", "1", "-m", "512M", "-display", "none", "-nodefaults", "-no-reboot",
               "-monitor", "none", "-serial", "stdio", "-S", "-qmp", f"unix:{qmp_path},server=on,wait=off",
               "-kernel", str(args.kernel.resolve()), "-initrd", str(archive),
               "-append", "console=ttyS0 panic=1 nokaslr random.trust_cpu=on"]
    for i in range(2):
        command += ["-object", f"memory-backend-memfd,id=m{i},size=256M,host-nodes=0,policy=bind,"
                               "prealloc=on,prealloc-threads=2,share=on"]
    command += ["-numa", "node,nodeid=0,cpus=0,memdev=m0,initiator=0",
                "-numa", "node,nodeid=1,memdev=m1,initiator=0", "-numa", "dist,src=0,dst=1,val=14"]
    for node, latency in ((0, 119), (1, 661)):
        command += ["-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,"
                              f"data-type=access-latency,latency={latency}",
                    "-numa", f"hmat-lb,initiator=0,target={node},hierarchy=memory,"
                              f"data-type=access-bandwidth,bandwidth={'116G' if node == 0 else '10G'}"]
    if args.transport == "vsock":
        command += ["-device", f"vhost-vsock-pci,guest-cid={args.cid}"]
    else:
        command += ["-device", "virtio-serial-pci", "-chardev", f"socket,id=copy,path={port_path},server=on,wait=off",
                    "-device", "virtserialport,chardev=copy,name=pvcp"]
    (directory / "qemu.argv.json").write_text(json.dumps(command, indent=2) + "\n")
    qemu = daemon = qmp = None
    bridge_sockets, bridge_error = [], []
    bridge = None
    result = {"transport": args.transport, "accel": "tcg", "host_nodes": [0], "passed": False}
    try:
        with (directory / "serial.log").open("w") as serial, (directory / "pvcopyd.stderr").open("w") as err:
            qemu = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=serial, stderr=subprocess.STDOUT)
            readiness = connect(qmp_path, qemu)
            readiness.close()
            qmp = QMP(qmp_path)
            maps = discover(qmp, qemu.pid)
            (directory / "maps.json").write_text(json.dumps(maps, indent=2) + "\n")
            argv = [str(HERE / ".local/pvcopyd"), "--cid", str(args.cid), "--engine", "cpu",
                    "--listen", "vsock:9407" if args.transport == "vsock" else f"unix:{uds_path}",
                    "--log", str(directory / "pvcopyd.jsonl")]
            for mapping in maps:
                argv += ["--map", mapping]
            (directory / "pvcopyd.argv.json").write_text(json.dumps(argv, indent=2) + "\n")
            daemon = subprocess.Popen(argv, stdout=err, stderr=err)
            if args.transport == "unix":
                guest_sock = connect(port_path, qemu)
                host_sock = connect(uds_path, daemon)
                bridge_sockets = [guest_sock, host_sock]

                def relay():
                    try:
                        for _ in range(3):
                            header = exact(guest_sock, 24)
                            n = struct.unpack("<IHHIIQ", header)[4]
                            if not 1 <= n <= 1024:
                                raise ValueError("invalid guest entry count")
                            host_sock.sendall(header + exact(guest_sock, 24 * n))
                            guest_sock.sendall(exact(host_sock, 48))
                    except Exception as error:
                        bridge_error.append(repr(error))
                bridge = threading.Thread(target=relay, daemon=True)
                bridge.start()
            else:
                # The stderr readiness line is written only after bind/listen.
                deadline = time.monotonic() + 10
                while "ready" not in (directory / "pvcopyd.stderr").read_text():
                    if daemon.poll() is not None:
                        raise RuntimeError((directory / "pvcopyd.stderr").read_text())
                    if time.monotonic() > deadline:
                        raise TimeoutError("vsock daemon readiness")
                    time.sleep(.02)
            qmp.call("cont")
            qemu.wait(timeout=args.timeout)
            if bridge:
                bridge.join(timeout=3)
            daemon.terminate()
            daemon.wait(timeout=10)
        serial_text = (directory / "serial.log").read_text()
        rows = [json.loads(line) for line in (directory / "pvcopyd.jsonl").read_text().splitlines()]
        result.update(qemu_rc=qemu.returncode, daemon_rc=daemon.returncode, bridge_errors=bridge_error,
                      guest_checks=[line.strip() for line in serial_text.splitlines() if line.startswith("PVCP_")],
                      daemon_total=rows[-1] if rows else None)
        result["passed"] = (qemu.returncode == 0 and daemon.returncode == 0 and not bridge_error and
                            serial_text.count("PVCP_OK seq=") == 3 and "PVCP_GUEST_EXIT=0" in serial_text and
                            rows[-1]["kind"] == "total" and rows[-1]["bytes"] == 12288 and
                            rows[-1]["requests"] == 3 and not rows[-1]["fallback"])
        if not result["passed"]:
            raise RuntimeError("guest/daemon checks failed; inspect serial.log and pvcopyd.jsonl")
    except Exception as error:
        result["error"] = repr(error)
    finally:
        for sock in bridge_sockets:
            sock.close()
        if qmp:
            qmp.close()
        for process in (daemon, qemu):
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait()
        (directory / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, default=DEFAULT_KERNEL)
    parser.add_argument("--transport", choices=("vsock", "unix"), default="vsock")
    parser.add_argument("--cid", type=int, default=1939)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    cpus = os.sched_getaffinity(0)
    if not (cpus <= set(range(24, 32)) or cpus <= {13, 14, 15, 77, 78, 79}) or os.getpriority(os.PRIO_PROCESS, 0) < 19:
        parser.error("run with nice -n 19 taskset -c 24-31 (47e: 13-15,77-79) numactl --membind=0")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
