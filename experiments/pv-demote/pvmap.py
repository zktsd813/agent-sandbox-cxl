#!/usr/bin/env python3
"""Resolve QEMU's flattened guest RAM to shared memfd ranges (no GPA arithmetic guesses)."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import socket


class QMP:
    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(10)
        self.socket.connect(str(path))
        self.stream = self.socket.makefile("rwb", buffering=0)
        if "QMP" not in json.loads(self.stream.readline()):
            raise ValueError("not a QMP greeting")
        self.serial = 0
        self.call("qmp_capabilities")

    def call(self, command, **arguments):
        self.serial += 1
        request = {"execute": command, "id": self.serial}
        if arguments:
            request["arguments"] = arguments
        self.stream.write(json.dumps(request).encode() + b"\n")
        while True:
            line = self.stream.readline()
            if not line:
                raise EOFError("QMP disconnected")
            response = json.loads(line)
            if response.get("id") != self.serial:
                continue  # asynchronous QMP event
            if "error" in response:
                raise ValueError(f"{command}: {response['error']}")
            return response["return"]

    def close(self):
        self.stream.close()
        self.socket.close()


def flat_ram(text):
    """Only the system address space, never SMM or device bus-master aliases."""
    selected = []
    for view in re.split(r"(?m)^FlatView #\d+\s*\r?$", text):
        if re.search(r'(?m)^ AS "memory", root: system\s*$', view):
            selected.append(view)
    if len(selected) != 1:
        raise ValueError("expected one system-memory FlatView in info mtree -f")
    rows = []
    for line in selected[0].splitlines():
        match = re.fullmatch(r"\s*([0-9a-f]+)-([0-9a-f]+) \(prio -?\d+, ram\): "
                             r"(\S+?)(?: @([0-9a-f]+))?(?: KVM)?\s*", line)  # KVM rows end in " KVM"
        if match:
            lo, hi, name, offset = match.groups()
            lo, hi, offset = int(lo, 16), int(hi, 16), int(offset or "0", 16)
            length = hi + 1 - lo
            if length <= 0 or (lo | length | offset) & 4095:
                raise ValueError(f"unaligned/invalid RAM region: {line}")
            rows.append((lo, length, name, offset))
        elif ", ram)" in line:
            raise ValueError(f"unsupported RAM row: {line}")
    if not rows:
        raise ValueError("no guest RAM")
    rows.sort()
    for a, b in zip(rows, rows[1:]):
        if a[0] + a[1] > b[0]:
            raise ValueError("overlapping flattened RAM")
    return rows


def ramblocks(text):
    result = {}
    for line in text.splitlines():
        # QEMU 8.2: name, PSize, Offset, Used, Total, HVA, RO.
        fields = line.split()
        if len(fields) == 8 and fields[2] in ("KiB", "MiB", "GiB") and fields[-1] in ("rw", "ro"):
            name = fields[0]
            if name in result:
                raise ValueError(f"duplicate RAMBlock {name}")
            result[name] = {"used": int(fields[4], 16), "hva": int(fields[6], 16)}
    if not result:
        raise ValueError("unsupported info ramblock format")
    return result


def process_maps(text):
    result = []
    for line in text.splitlines():
        fields = line.split(maxsplit=5)
        start, end = (int(x, 16) for x in fields[0].split("-"))
        major, minor = (int(x, 16) for x in fields[3].split(":"))
        result.append({"start": start, "end": end, "perms": fields[1], "offset": int(fields[2], 16),
                       "dev": os.makedev(major, minor), "inode": int(fields[4]),
                       "name": fields[5] if len(fields) == 6 else ""})
    return result


def backend_fd(pid, block, size, maps):
    """RAMBlock HVA -> VMA device/inode -> fd, even for equal-size, equal-name memfds."""
    matches = [m for m in maps if m["start"] <= block["hva"] < m["end"]]
    if len(matches) != 1:
        raise ValueError("RAMBlock HVA does not identify one VMA")
    m = matches[0]
    if m["perms"] != "rw-s" or "memfd:" not in m["name"]:
        raise ValueError("backend VMA is not a shared writable memfd (share=on required)")
    base_offset = m["offset"] + block["hva"] - m["start"]
    if block["used"] != size or block["hva"] + size > m["end"]:
        raise ValueError("RAMBlock/VMA size mismatch (split VMAs unsupported)")
    candidates = []
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            st = fd.stat()
            if (st.st_dev, st.st_ino) == (m["dev"], m["inode"]):
                if st.st_size < base_offset + size:
                    raise ValueError("memfd too small")
                candidates.append(fd)
        except FileNotFoundError:
            continue
    if not candidates:
        raise ValueError("no fd for backend inode")
    return str(min(candidates, key=lambda p: int(p.name))), base_offset


def discover(qmp, pid, *, backend_names=None):
    # Bind the supplied QMP socket to the PID: a live vCPU thread ID must belong
    # to this process. Prevents quietly mapping another VM with similar IDs.
    threads = qmp.call("query-cpus-fast")
    if not threads or any(not Path(f"/proc/{pid}/task/{c['thread-id']}").is_dir() for c in threads):
        raise ValueError("QMP and --pid do not identify the same QEMU")
    devices = qmp.call("query-memdev")
    blocks = ramblocks(qmp.call("human-monitor-command", **{"command-line": "info ramblock"}))
    rows = flat_ram(qmp.call("human-monitor-command", **{"command-line": "info mtree -f"}))
    maps = process_maps(Path(f"/proc/{pid}/maps").read_text())
    backends = {}
    for device in devices:
        name, size = device["id"], device["size"]
        path = f"/objects/{name}"
        if qmp.call("qom-get", path=path, property="type") != "memory-backend-memfd":
            raise ValueError(f"{name}: only memory-backend-memfd supported")
        if qmp.call("qom-get", path=path, property="share") is not True:
            raise ValueError(f"{name}: share=off; set share=on explicitly")
        aliases = [alias for alias in (name, path) if alias in blocks]
        if len(aliases) != 1:
            raise ValueError(f"{name}: cannot identify RAMBlock")
        fd, offset = backend_fd(pid, blocks[aliases[0]], size, maps)
        if backend_names is not None:
            backend_names[fd] = name
        for alias in (name, path):
            backends[alias] = (fd, offset, size)
    result = []
    for gpa, length, name, offset in rows:
        if name not in backends:
            raise ValueError(f"unknown guest RAM backend {name}")
        fd, base_offset, size = backends[name]
        if offset + length > size:
            raise ValueError(f"{name}: flattened range exceeds backend")
        result.append(f"{gpa:#x}:{length:#x}:{fd}:{base_offset + offset:#x}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qmp", required=True, type=Path)
    parser.add_argument("--pid", required=True, type=int)
    parser.add_argument("--json", action="store_true", help="JSON argv array instead of shell arguments")
    args = parser.parse_args()
    qmp = None
    try:
        qmp = QMP(args.qmp)
        argv = [arg for mapping in discover(qmp, args.pid) for arg in ("--map", mapping)]
        print(json.dumps(argv) if args.json else shlex.join(argv))
    except (OSError, ValueError, EOFError, KeyError) as error:
        parser.exit(1, f"pvmap: {error}\n")
    finally:
        if qmp:
            qmp.close()


if __name__ == "__main__":
    main()
