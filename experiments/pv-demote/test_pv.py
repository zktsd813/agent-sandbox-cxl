"""Observable protocol, map and multi-VM checks; no DSA or KVM access."""
import json
import ctypes
import errno
import mmap
import os
from pathlib import Path
import socket
import signal
import struct
import subprocess
import tempfile
import threading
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


class DaemonHarness(unittest.TestCase):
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
                   maps or getattr(self, "map_arg", f"0x100000:0x400000:{self.root / 'ram'}:4096"),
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
            _, stderr = self.process.communicate(timeout=5)
            self.assertEqual(self.process.returncode, 0, stderr)

    def tearDown(self):
        self.stop()
        evidence = os.environ.get("PVCP_TEST_EVIDENCE")
        if evidence and self.log.exists():
            target = Path(evidence)
            target.mkdir(parents=True, exist_ok=True)
            (target / f"{self.__class__.__name__}.{self._testMethodName}.jsonl").write_bytes(self.log.read_bytes())
        self.ram.close()
        self.file.close()
        self.temp.cleanup()


class DaemonTest(DaemonHarness):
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
        for fields in ({"magic": 0}, {"version": 2}, {"op": 2}, {"flags": 1}, {"n": 0}, {"n": 65537}):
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


class BulkDaemonTest(DaemonHarness):
    """Execute the unchanged production binary against shared memfd RAM."""
    def memfd_ram(self, destinations):
        self.ram.close()
        self.file.close()
        self.file = os.fdopen(os.memfd_create("pvcp-bulk"), "w+b")
        self.file.truncate((destinations + 2) * 4096)
        self.ram = mmap.mmap(self.file.fileno(), 0)
        self.ram[4096:8192] = self.pattern
        path = f"/proc/{os.getpid()}/fd/{self.file.fileno()}"
        self.map_arg = f"0x100000:{(destinations + 1) * 4096}:{path}:4096"

    def rows(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_65536_entries_byte_comparison(self):
        n = 65536
        self.memfd_ram(2 * n - 1)
        # Different data at every adjacent source and reversed destinations
        # catch skipped, duplicated or misindexed entries across batch edges.
        for i in range(n):
            self.ram[4096 + i * 4096:8192 + i * 4096] = bytes([i % 251]) * 4096
        self.start()
        sock = self.connect()
        sock.settimeout(20)
        entries = [(0x100000 + i * 4096, 0x100000 + (2 * n - 1 - i) * 4096, 4096) for i in range(n)]
        # Queue a smaller request behind the full buffer before reading replies.
        sock.sendall(request(entries, seq=n) + request(seq=7))
        r = RESPONSE.unpack(exact(sock, RESPONSE.size))
        self.assertEqual(r[2:7], (0, 65536, 65536, 0, 0))
        self.assertEqual(r[-1], 65536 * 4096)
        self.assertEqual(RESPONSE.unpack(exact(sock, RESPONSE.size))[2:5], (0, 7, 1))
        # The second request intentionally overwrote source page 1 afterwards.
        for i in range(n):
            offset = 4096 + (2 * n - 1 - i) * 4096
            self.assertEqual(self.ram[offset:offset + 4096], bytes([i % 251]) * 4096)
        self.stop()
        row, _, total = self.rows()
        self.assertEqual((row["batches"], row["max_inflight_batches"]), (0, 0))
        self.assertEqual((total["entries"], total["bytes"]), (65537, 65537 * 4096))

    def test_1024_boundaries(self):
        self.memfd_ram(1025)
        self.start()
        sock = self.connect()
        for n in (1023, 1024, 1025):
            with self.subTest(n=n):
                self.ram[8192:] = b"\x53" * (1025 * 4096)
                # Reverse destinations to exercise unsorted interval validation.
                entries = [(0x100000, 0x101000 + i * 4096, 4096) for i in reversed(range(n))]
                r = self.exchange(request(entries, seq=n), sock)
                self.assertEqual((r[2], r[3], r[4], r[-1]), (0, n, n, n * 4096))
                self.assertEqual(self.ram[8192:8192 + n * 4096], self.pattern * n)
                self.assertEqual(self.ram[8192 + n * 4096:], b"\x53" * ((1025 - n) * 4096))

    def test_runtime_limit_and_65537_rejection(self):
        self.memfd_ram(1025)
        self.start(["--max-entries", "1024"])
        entries = [(0x100000, 0x101000 + i * 4096, 4096) for i in range(1024)]
        self.assertEqual(self.exchange(request(entries))[4], 1024)
        for n in (1025, 65537):
            sock = self.connect()
            r = self.exchange(request(n=n)[:HEADER.size], sock)
            self.assertEqual((r[2], r[4], r[-1]), (1, 0, 0))
            self.assertEqual(sock.recv(1), b"")
        for value in ("0", "65537", "-1", "4294967297", "x"):
            p = subprocess.run([str(DAEMON), "--max-entries", value, "--help"], capture_output=True, timeout=5)
            self.assertNotEqual(p.returncode, 0, value)
        for value in ("1", "65536"):
            p = subprocess.run([str(DAEMON), "--max-entries", value, "--help"], capture_output=True, timeout=5)
            self.assertEqual(p.returncode, 0, p.stderr)

    def test_default_65537_rejection(self):
        self.memfd_ram(1)
        self.start()
        sock = self.connect()
        r = self.exchange(request(n=65537)[:HEADER.size], sock)
        self.assertEqual((r[2], r[4], r[-1]), (1, 0, 0))
        self.assertEqual(sock.recv(1), b"")
        self.assertEqual(self.ram[8192:12288], bytes(4096))

    def test_minimum_runtime_limit(self):
        self.memfd_ram(2)
        self.start(["--max-entries", "1"])
        sock = self.connect()
        self.assertEqual(self.exchange(request(), sock)[2:5], (0, 17, 1))
        r = self.exchange(request(n=2)[:HEADER.size], sock)
        self.assertEqual((r[2], r[4], r[-1]), (1, 0, 0))
        self.assertEqual(sock.recv(1), b"")

    def test_bad_header_discards_queued_successor(self):
        self.memfd_ram(1)
        self.start()
        sock = self.connect()
        r = self.exchange(request(n=65537)[:HEADER.size] + request(seq=99), sock)
        self.assertEqual((r[2], r[4], r[-1]), (1, 0, 0))
        try:
            tail = sock.recv(1)
        except ConnectionResetError:  # unread successor may cause a stream reset
            tail = b""
        self.assertEqual(tail, b"")
        self.assertEqual(self.ram[8192:12288], bytes(4096))
        self.stop()
        self.assertEqual((self.rows()[-1]["requests"], self.rows()[-1]["rejected"]), (1, 1))

    def pipeline(self, sock, bad=False, fragments=False):
        seqs = [91, 3, 0xffffffff, 17, 0, 18, 7, 42]
        wires = []
        last = 0x100000
        for i, seq in enumerate(seqs):
            dst = 0x101000 + i * 4096
            entries = ((last, dst, 4096),)
            if bad and i == 3:
                # One valid entry before an invalid one: neither may copy.
                entries += ((0x400000, dst + 4096, 4096),)
            else:
                last = dst
            wires.append(request(entries, seq=seq))
        # Send all eight before reading any reply. Cross-request dependencies
        # make out-of-order execution observable in the destination bytes.
        wire = b"".join(wires)
        if fragments:
            for byte in wire:
                sock.sendall(bytes([byte]))
        else:
            sock.sendall(wire)
        sock.shutdown(socket.SHUT_WR)
        for i, seq in enumerate(seqs):
            response = b"".join(exact(sock, 1) for _ in range(RESPONSE.size)) if fragments else exact(sock, RESPONSE.size)
            r = RESPONSE.unpack(response)
            rejected = bad and i == 3
            self.assertEqual(r[2:7], (int(rejected), seq, 0 if rejected else 1, 0, 0))
            self.assertEqual(r[-1], 0 if rejected else 4096)
            self.assertEqual(self.ram[8192 + i * 4096:12288 + i * 4096], bytes(4096) if rejected else self.pattern)
        self.assertEqual(sock.recv(1), b"")
        return seqs

    def test_eight_pipelined_requests(self):
        self.memfd_ram(8)
        self.start()
        seqs = self.pipeline(self.connect())
        self.stop()
        self.assertEqual([r["seq"] for r in self.rows()[:-1]], seqs)

    def test_pipeline_entry_rejection_keeps_connection(self):
        self.memfd_ram(8)
        self.start()
        seqs = self.pipeline(self.connect(), bad=True)
        self.stop()
        rows = self.rows()
        self.assertEqual([r["seq"] for r in rows[:-1]], seqs)
        self.assertEqual((rows[-1]["requests"], rows[-1]["rejected"], rows[-1]["entries"]), (8, 1, 7))

    def test_pipeline_one_byte_sends_and_receives(self):
        self.memfd_ram(8)
        self.start()
        self.pipeline(self.connect(), fragments=True)

    def test_partial_daemon_send_and_recv(self):
        self.memfd_ram(8)
        self.start()
        # Trace our own actual (including static) daemon. Cap the kernel's real
        # sendto/recvfrom lengths, with no replacement send/recv or test daemon.
        # This deterministically holds sent < 48 while later requests are queued.
        fields = "r15 r14 r13 r12 rbp rbx r11 r10 r9 r8 rax rcx rdx rsi rdi orig_rax rip cs eflags rsp ss fs_base gs_base ds es fs gs"
        class Registers(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in fields.split()]
        libc = ctypes.CDLL(None, use_errno=True)
        libc.ptrace.restype = ctypes.c_long
        pid = self.process.pid
        def ptrace(op, addr=0, data=0):
            result = libc.ptrace(ctypes.c_uint(op), ctypes.c_uint(pid), ctypes.c_void_p(addr), data)
            if result == -1:
                code = ctypes.get_errno()
                raise OSError(code, os.strerror(code))
            return result
        ptrace(16)  # PTRACE_ATTACH
        os.waitpid(pid, 0)
        ptrace(0x4200, data=ctypes.c_void_p(1))  # PTRACE_O_TRACESYSGOOD
        errors = []
        def client():
            try:
                sock = self.connect()
                sock.settimeout(20)
                self.pipeline(sock, bad=True)
            except BaseException as exc:
                errors.append(exc)
            finally:
                os.kill(pid, signal.SIGTERM)
        worker = threading.Thread(target=client)
        worker.start()
        counts = {44: 0, 45: 0}  # x86-64 sendto, recvfrom
        deliver = 0
        while True:
            ptrace(24, data=ctypes.c_void_p(deliver))  # PTRACE_SYSCALL
            _, status = os.waitpid(pid, 0)
            if os.WIFEXITED(status) or os.WIFSIGNALED(status):
                self.process.returncode = os.waitstatus_to_exitcode(status)
                break
            sig = os.WSTOPSIG(status)
            deliver = 0 if sig == signal.SIGTRAP | 0x80 else sig
            if deliver:
                continue
            regs = Registers()
            ptrace(12, data=ctypes.byref(regs))  # PTRACE_GETREGS
            if regs.orig_rax in counts:
                if regs.rax == (1 << 64) - errno.ENOSYS:  # syscall entry
                    if regs.rdx > 1:
                        regs.rdx = 1
                        ptrace(13, data=ctypes.byref(regs))  # PTRACE_SETREGS
                elif regs.rax == 1:
                    counts[regs.orig_rax] += 1
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        if errors:
            raise AssertionError(f"traced I/O {counts}") from errors[0]
        self.assertEqual(self.process.returncode, 0)
        self.assertEqual(counts[44], 8 * RESPONSE.size)
        self.assertGreaterEqual(counts[45], 8 * (HEADER.size + ENTRY.size))

    def test_incomplete_request_at_eof_is_not_executed(self):
        self.memfd_ram(2)
        self.start()
        sock = self.connect()
        sock.sendall(request(seq=1) + request(((0x100000, 0x102000, 4096),), seq=2)[:-1])
        sock.shutdown(socket.SHUT_WR)
        self.assertEqual(RESPONSE.unpack(exact(sock, RESPONSE.size))[3], 1)
        self.assertEqual(sock.recv(1), b"")
        self.assertEqual(self.ram[8192:12288], self.pattern)
        self.assertEqual(self.ram[12288:16384], bytes(4096))
        self.stop()
        self.assertEqual(self.rows()[-1]["requests"], 1)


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
