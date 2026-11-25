"""Observable protocol, map and multi-VM checks; no DSA or KVM access."""
import json
import mmap
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
import unittest

import pvmap

HERE = Path(__file__).resolve().parent
DAEMON = Path(os.environ.get("PVCP_DAEMON", HERE / ".local/pvcopyd"))
MAGIC = 0x50564350
HEADER = struct.Struct("<IHHIIQ")
ENTRY = struct.Struct("<QQQ")
RESPONSE = struct.Struct("<IHHIIIIQQQ")


def exact(sock, count):
    data = b""
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise EOFError("short response")
        data += part
    return data


def request(entries=((0x100000, 0x101000, 4096),), seq=17, **fields):
    args = dict(magic=MAGIC, version=1, op=1, seq=seq, n=len(entries), flags=0)
    args.update(fields)
    return HEADER.pack(*args.values()) + b"".join(ENTRY.pack(*e) for e in entries)


class DaemonTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pvcp-", dir=HERE / ".local")
        self.root = Path(self.temp.name)
        self.file = (self.root / "ram").open("w+b")
        self.file.truncate(5 * 1024 * 1024)
        self.ram = mmap.mmap(self.file.fileno(), 0)
        self.pattern = bytes((i * 17 + (i >> 8)) & 255 for i in range(4096))
        self.ram[4096:8192] = self.pattern
        self.socket_path = self.root / "copy.sock"
        self.log = self.root / "copy.jsonl"
        self.process = None

    def start(self, extra=(), maps=None):
        command = [str(DAEMON), "--cid", "1939", "--map",
                   maps or f"0x100000:0x400000:{self.root / 'ram'}:4096",
                   "--listen", f"unix:{self.socket_path}", "--engine", "cpu", "--log", str(self.log), *extra]
        self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.monotonic() + 5
        while not self.socket_path.exists():
            if self.process.poll() is not None:
                raise AssertionError(self.process.communicate())
            if time.monotonic() > deadline:
                raise TimeoutError("daemon readiness")
            time.sleep(.005)

    def connect(self, path=None):
        sock = socket.socket(socket.AF_UNIX)
        sock.settimeout(3)
        sock.connect(str(path or self.socket_path))
        self.addCleanup(sock.close)
        return sock

    def exchange(self, wire, sock=None):
        sock = sock or self.connect()
        sock.sendall(wire)
        r = RESPONSE.unpack(exact(sock, RESPONSE.size))
        self.assertEqual(r[:2], (MAGIC, 1))
        return r

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
        if self.process:
            self.process.communicate(timeout=5)

    def tearDown(self):
        self.stop()
        self.ram.close()
        self.file.close()
        self.temp.cleanup()

    def test_copy_fragmentation_pipeline_and_totals(self):
        self.start()
        sock = self.connect()
        wire = request()
        for byte in wire:
            sock.sendall(bytes([byte]))
        r = RESPONSE.unpack(exact(sock, 48))
        self.assertEqual(r[2:7], (0, 17, 1, 0, 0))
        self.assertEqual(r[-1], 4096)
        self.assertGreater(r[-2], 0)  # thread CPU time
        self.assertEqual(self.ram[8192:12288], self.pattern)
        sock.sendall(request(seq=18) + request(seq=19))
        self.assertEqual(RESPONSE.unpack(exact(sock, 48))[3], 18)
        self.assertEqual(RESPONSE.unpack(exact(sock, 48))[3], 19)
        self.stop()
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(rows[-1]["kind"], "total")
        self.assertEqual(rows[-1]["requests"], 3)
        self.assertEqual(rows[-1]["bytes"], 12288)
        self.assertEqual(rows[-1]["cpu_ns"], sum(row["cpu_ns"] for row in rows[:-1]))

    def test_bad_headers(self):
        self.start()
        for fields in ({"magic": 0}, {"version": 2}, {"op": 2}, {"flags": 1}, {"n": 0}, {"n": 1025}):
            with self.subTest(fields=fields):
                sock = self.connect()
                r = self.exchange(request(**fields)[:24], sock)
                self.assertEqual(r[2], 1)
                self.assertEqual(r[4], 0)
                self.assertEqual(r[-1], 0)
                self.assertEqual(sock.recv(1), b"")  # framing cannot safely continue

    def test_ranges_and_overlap_reject_before_any_copy(self):
        self.start()
        entries = [
            ((0x100001, 0x101000, 4096),),
            ((0x100000, 0x101000, 0),),
            ((0x100000, 0x101000, 4097),),
            ((0x100000, 0x101000, 2 * 1024 * 1024 + 4096),),
            ((0x500000, 0x101000, 4096),),
            ((0x100000, 0x500000, 4096),),
            ((0xfffffffffffff000, 0x101000, 4096),),
            ((0x100000, 0x100000, 4096),),
            ((0x100000, 0x101000, 8192),),
            ((0x100000, 0x101000, 4096), (0x101000, 0x102000, 4096)),
            ((0x100000, 0x102000, 4096), (0x100000, 0x102000, 4096)),
            ((0x100000, 0x101000, 4096), (0x500000, 0x102000, 4096)),
        ]
        sock = self.connect()
        for batch in entries:
            with self.subTest(entries=batch):
                self.ram[8192:16384] = b"\x53" * 8192
                r = self.exchange(request(entries=batch), sock)
                self.assertEqual(r[2], 1)
                self.assertEqual(self.ram[8192:16384], b"\x53" * 8192)
        self.assertEqual(self.exchange(request(), sock)[2], 0)  # stream survives entry rejection

    def test_max_entries_and_incomplete_peer(self):
        self.start()
        stalled = self.connect()
        stalled.sendall(request()[:5])
        entries = [(0x100000, 0x101000 + i * 4096, 4096) for i in range(1023)]
        # Exactly 1024 entries fit if the final one uses a fresh destination in
        # an additional range; use a smaller source GPA and a 5 MiB map instead.
        self.assertEqual(self.exchange(request(entries=entries))[4], 1023)
        stalled.close()
        self.assertEqual(self.exchange(request())[2], 0)

    def test_1024_entries(self):
        self.start(maps=f"0x100000:0x401000:{self.root / 'ram'}:4096")
        entries = [(0x100000, 0x101000 + i * 4096, 4096) for i in range(1024)]
        r = self.exchange(request(entries=entries))
        self.assertEqual((r[2], r[4], r[-1]), (0, 1024, 1024 * 4096))
        self.assertEqual(self.ram[4096 * 1025:4096 * 1026], self.pattern)

    def test_multivm_maps_are_separate(self):
        second = self.root / "vm2"
        second.write_bytes(b"\xab" * (3 * 4096))
        second_sock = self.root / "vm2.sock"
        self.start(["--vm", "1940", "--map", f"0x100000:12288:{second}:0", "--listen", f"unix:{second_sock}"])
        self.assertEqual(self.exchange(request())[2], 0)
        self.assertEqual(self.exchange(request(), self.connect(second_sock))[2], 0)
        self.assertEqual(self.ram[8192:12288], self.pattern)
        self.assertEqual(second.read_bytes()[4096:8192], b"\xab" * 4096)
        self.assertEqual(self.exchange(request(entries=((0x103000, 0x101000, 4096),)), self.connect(second_sock))[2], 1)

    def test_proc_fd_and_share_off_rejection(self):
        path = f"/proc/{os.getpid()}/fd/{self.file.fileno()}"
        self.start(maps=f"0x100000:0x400000:{path}:4096")
        self.assertEqual(self.exchange(request())[2], 0)
        self.stop()
        self.ram.close()
        self.ram = mmap.mmap(self.file.fileno(), 0, access=mmap.ACCESS_COPY)
        p = subprocess.run([str(DAEMON), "--cid", "1939", "--map", f"0:8192:{path}:0"],
                           capture_output=True, timeout=5)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"share=on", p.stderr)

    def test_alias_map_refused(self):
        p = subprocess.run([str(DAEMON), "--cid", "1939", "--map",
                            f"0:8192:{self.root / 'ram'}:0", "--map", f"16384:4096:{self.root / 'ram'}:4096"],
                           capture_output=True, timeout=5)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"aliased", p.stderr)


MTREE = '''FlatView #0
 AS "cpu-smm-0", root: memory
  0000000000000000-000000000fffffff (prio 0, ram): wrong
FlatView #1
 AS "memory", root: system
 AS "cpu-memory-0", root: system
 Root memory region: system
  0000000000000000-00000000000bffff (prio 0, ram): m0
  00000000000c0000-00000000000fffff (prio 1, rom): bios
  0000000000100000-000000000fffffff (prio 0, ram): m0 @0000000000100000
  0000000100000000-000000010fffffff (prio 0, ram): m1
FlatView #2
 AS "I/O", root: io
'''
RAMBLOCK = '''              Block Name    PSize              Offset               Used              Total                HVA  RO
 m0    4 KiB  0x0000000000000000 0x0000000010000000 0x0000000010000000 0x0000700000000000  rw
 m1    4 KiB  0x0000000010000000 0x0000000010000000 0x0000000010000000 0x0000710000000000  rw
'''


class MapTest(unittest.TestCase):
    def test_flatview_holes_and_offsets(self):
        self.assertEqual(pvmap.flat_ram(MTREE), [(0, 0xc0000, "m0", 0),
                         (0x100000, 0xff00000, "m0", 0x100000), (1 << 32, 0x10000000, "m1", 0)])
        self.assertEqual(pvmap.flat_ram(MTREE.replace("\n", "\r\n")), pvmap.flat_ram(MTREE))
        with self.assertRaises(ValueError):
            pvmap.flat_ram(MTREE.replace('AS "memory"', 'AS "wrong"'))
        with self.assertRaises(ValueError):
            pvmap.flat_ram(MTREE.replace("0000000100000000-", "0000000100000001-"))
        self.assertEqual(pvmap.ramblocks(RAMBLOCK)["m1"]["hva"], 0x710000000000)

    def test_equal_memfd_names_and_sizes_resolved_by_inode(self):
        fds = [os.memfd_create("memory-backend-memfd") for _ in range(2)]
        try:
            for fd in fds:
                os.ftruncate(fd, 8192)
            mappings = []
            for i, fd in enumerate(fds):
                st = os.fstat(fd)
                mappings.append(dict(start=0x100000 + i * 0x10000, end=0x102000 + i * 0x10000,
                                     perms="rw-s", offset=0, dev=st.st_dev, inode=st.st_ino,
                                     name="/memfd:memory-backend-memfd (deleted)"))
            for i, fd in enumerate(fds):
                path, offset = pvmap.backend_fd(os.getpid(), {"hva": mappings[i]["start"], "used": 8192}, 8192, mappings)
                self.assertEqual(os.stat(path).st_ino, os.fstat(fd).st_ino)
                self.assertEqual(offset, 0)
            mappings[0]["perms"] = "rw-p"
            with self.assertRaisesRegex(ValueError, "share=on"):
                pvmap.backend_fd(os.getpid(), {"hva": 0x100000, "used": 8192}, 8192, mappings)
        finally:
            for fd in fds:
                os.close(fd)

    def test_qmp_share_off_rejected(self):
        class FakeQMP:
            def call(self, command, **args):
                if command == "query-cpus-fast":
                    return [{"thread-id": os.getpid()}]
                if command == "query-memdev":
                    return [{"id": "m0", "size": 0x10000000}]
                if command == "human-monitor-command":
                    return RAMBLOCK if args["command-line"] == "info ramblock" else MTREE
                if command == "qom-get":
                    return "memory-backend-memfd" if args["property"] == "type" else False
                raise AssertionError(command)
        with self.assertRaisesRegex(ValueError, "share=off"):
            pvmap.discover(FakeQMP(), os.getpid())


if __name__ == "__main__":
    unittest.main()
