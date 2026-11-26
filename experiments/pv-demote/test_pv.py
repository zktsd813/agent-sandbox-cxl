"""Observable protocol, map and multi-VM checks; no DSA or KVM access."""
import json
import ctypes
import errno
import fcntl
import mmap
import os
from pathlib import Path
import select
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
PAGE = 4096
BASE = 0x100000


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

    def memfd_ram(self, destinations, *, seed=True):
        self.ram.close()
        self.file.close()
        self.file = os.fdopen(os.memfd_create("pvcp-bulk"), "w+b")
        self.file.truncate((destinations + 2) * 4096)
        self.ram = mmap.mmap(self.file.fileno(), 0)
        if seed:
            self.ram[4096:8192] = self.pattern
        path = f"/proc/{os.getpid()}/fd/{self.file.fileno()}"
        self.map_arg = f"0x100000:{(destinations + 1) * 4096}:{path}:4096"

    def rows(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def save_evidence(self, suffix, data):
        evidence = os.environ.get("PVCP_TEST_EVIDENCE")
        if evidence:
            target = Path(evidence)
            target.mkdir(parents=True, exist_ok=True)
            (target / f"{self.__class__.__name__}.{self._testMethodName}.{suffix}").write_bytes(data)

    def start(self, extra=(), maps=None):
        command = [str(DAEMON), "--cid", "1939", "--map",
                   maps or getattr(self, "map_arg", f"0x100000:0x400000:{self.root / 'ram'}:4096"),
                   "--listen", f"unix:{self.socket_path}", "--engine", "cpu", "--log", str(self.log), *extra]
        self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        # The ready line follows listen() on every data and control socket.
        if not select.select([self.process.stderr], [], [], 5)[0]:
            raise TimeoutError("daemon readiness")
        line = self.process.stderr.readline()
        self.assertTrue(line.startswith(b"pvcopyd: ready "), line)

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

    def trace_byte_io(self, operation):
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
                operation(sock)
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
        return counts

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
        if self.process:
            _, stderr = self.process.communicate(timeout=5)
            self.assertEqual(self.process.returncode, 0, stderr)

    def tearDown(self):
        self.stop()
        if self.log.exists():
            self.save_evidence("jsonl", self.log.read_bytes())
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
        for fields in ({"magic": 0}, {"version": 2}, {"op": 4}, {"flags": 1}, {"n": 0}, {"n": 65537}):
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
        counts = self.trace_byte_io(lambda sock: self.pipeline(sock, bad=True))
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


class BalloonDaemonTest(DaemonHarness):
    def backend(self, name, pages):
        fd = os.memfd_create(name, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        self.addCleanup(os.close, fd)
        os.ftruncate(fd, pages * PAGE)
        ram = mmap.mmap(fd, 0)
        self.addCleanup(ram.close)
        return fd, ram

    @staticmethod
    def mapping(fd, gpa, pages, offset=0):
        return f"{gpa:#x}:{pages * PAGE}:/proc/{os.getpid()}/fd/{fd}:{offset}"

    @staticmethod
    def allocated(fd):
        return os.fstat(fd).st_blocks * 512

    def listen_control(self, extra=()):
        self.control_path = self.root / "control.sock"
        self.start(["--control", f"unix:{self.control_path}", "--populate", "none", *extra])

    def control_stream(self):
        stream = self.connect(self.control_path).makefile("rwb", buffering=0)
        self.addCleanup(stream.close)
        return stream

    def command(self, stream, command):
        stream.write(command.encode() + b"\n")
        rows = []
        while True:
            line = stream.readline()
            self.assertTrue(line.endswith(b"\n"), line)
            rows.append(line.decode().rstrip("\n"))
            if line == b"ok\n" or line.startswith(b"err "):
                return rows

    def sync(self, sock, nodes, seq=17):
        r = self.exchange(request(nodes, seq, op=3), sock)
        self.assertEqual(r[2:7], (0, seq, len(nodes), 0, 0))
        self.assertEqual(r[-1], 0)
        return list(ENTRY.iter_unpack(exact(sock, len(nodes) * ENTRY.size)))

    def test_default_eager_population(self):
        self.memfd_ram(15, seed=False)
        self.assertEqual(self.allocated(self.file.fileno()), 0)
        self.start()
        self.assertEqual(self.allocated(self.file.fileno()), 16 * PAGE)
        r = self.exchange(request())
        self.assertEqual((r[2], r[4], r[-1]), (0, 1, PAGE))
        self.stop()
        req, total = self.rows()
        self.assertEqual((req["kind"], req["populate_ns"], total["bytes"]), ("request", 0, PAGE))

    def test_sparse_population_and_shared_numa_policy(self):
        self.memfd_ram(3, seed=False)
        dst, ram = self.backend("pvcp-node0-dst", 16)
        # Model QEMU's mbind on its shared mapping. Query another VMA of the
        # same file before and after binding, with MPOL_F_ADDR (no page fault).
        peer = mmap.mmap(dst, 0)
        self.addCleanup(peer.close)
        mask = ctypes.c_ulong(1)
        bits = ctypes.sizeof(mask) * 8
        numa = ctypes.CDLL("libnuma.so.1", use_errno=True)
        def addr(mapping):
            return ctypes.c_void_p(ctypes.addressof(ctypes.c_char.from_buffer(mapping)))

        def peer_policy():
            mode, nodes = ctypes.c_int(), ctypes.c_ulong()
            rc = numa.get_mempolicy(ctypes.byref(mode), ctypes.byref(nodes), bits, addr(peer), 2)  # MPOL_F_ADDR
            self.assertEqual(rc, 0, os.strerror(ctypes.get_errno()))
            return mode.value, nodes.value

        self.assertEqual(peer_policy(), (0, 0))
        rc = numa.mbind(addr(ram), ctypes.c_ulong(len(ram)), 2, ctypes.byref(mask), bits, 0)  # MPOL_BIND
        self.assertEqual(rc, 0, os.strerror(ctypes.get_errno()))
        self.assertEqual(peer_policy(), (2, 1))
        dst_gpa = 0x500000
        self.start(["--map", self.mapping(dst, dst_gpa, 12, PAGE), "--populate", "none"])
        src = self.file.fileno()
        self.assertEqual((self.allocated(src), self.allocated(dst)), (0, 0))
        self.ram[PAGE:2 * PAGE] = self.pattern
        sock = self.connect()
        # Last invalid entry must reject before the first MADV_POPULATE_WRITE.
        bad = [(BASE, dst_gpa, PAGE), (BASE, dst_gpa + 12 * PAGE, PAGE)]
        self.assertEqual(self.exchange(request(bad, 8), sock)[2:5], (1, 8, 0))
        self.assertEqual(self.allocated(dst), 0)
        entries = [(BASE, dst_gpa + i * PAGE, PAGE) for i in (4, 1, 0)]
        r = self.exchange(request(entries, 9), sock)
        self.assertEqual((r[2], r[4], r[-1]), (0, 3, 3 * PAGE))
        self.assertEqual((self.allocated(src), self.allocated(dst)), (PAGE, 3 * PAGE))
        lines = [s for s in Path(f"/proc/{self.process.pid}/numa_maps").read_text().splitlines()
                 if "pvcp-node0-dst" in s]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("bind:0", lines[0].split())
        self.assertEqual([s for s in lines[0].split() if s.startswith("N")], ["N0=3"])
        self.save_evidence("numa.txt", (lines[0] + "\n").encode())
        for i in (0, 1, 4):
            self.assertEqual(os.pread(dst, PAGE, (1 + i) * PAGE), self.pattern)
        rows = self.rows()
        self.assertEqual([r["kind"] for r in rows], ["request", "populate", "request"])
        populate = rows[1]
        self.assertEqual((populate["ranges"], populate["n_done"], populate["bytes"]), (2, 3, 3 * PAGE))
        self.assertEqual(populate["populate_ns"], rows[2]["populate_ns"])
        self.assertGreater(populate["populate_ns"], 0)
        self.assertGreaterEqual(rows[2]["wall_ns"], populate["populate_ns"])

    def test_populate_failure_copies_nothing_then_retry(self):
        self.memfd_ram(8)
        self.ram[2 * PAGE:3 * PAGE] = b"u" * PAGE
        self.start(["--populate", "none"])
        # Both GPAs are in the registered VMA. Truncating its memfd makes the
        # second nonadjacent madvise fail in the real kernel before CPU copy.
        fd = self.file.fileno()
        size = os.fstat(fd).st_size
        os.ftruncate(fd, 4 * PAGE)
        sock = self.connect()
        wire = request([(BASE, BASE + PAGE, PAGE), (BASE, BASE + 4 * PAGE, PAGE)])
        r = self.exchange(wire, sock)
        self.assertEqual((r[2], r[4], r[-1]), (2, 0, 0))
        self.assertEqual(self.ram[2 * PAGE:3 * PAGE], b"u" * PAGE)
        p, failed = self.rows()
        self.assertEqual((p["ranges"], p["n_done"], failed["batches"]), (2, 1, 0))
        self.assertNotEqual(p["errno"], 0)
        os.ftruncate(fd, size)
        self.assertEqual(self.exchange(wire, sock)[2:5], (0, 17, 2))
        for offset in (2, 5):
            self.assertEqual(self.ram[offset * PAGE:(offset + 1) * PAGE], self.pattern)
        self.stop()
        self.assertEqual(self.rows()[-1]["errors"], 1)

    def test_discard_offsets_coalesce_refault_and_reallocate(self):
        self.memfd_ram(9, seed=False)
        fd = self.file.fileno()
        size = os.fstat(fd).st_size
        original = b"".join(bytes([i + 1]) * PAGE for i in range(size // PAGE))
        self.ram[:] = original
        other = 0x800000
        self.start(["--populate", "none", "--map", self.mapping(fd, other, 4, 5 * PAGE)],
                   maps=self.mapping(fd, BASE, 4, PAGE))
        # The GPA gap separates two FlatView slices; file pages 3..6 are contiguous.
        wire = request([(other, 0, PAGE), (BASE + 2 * PAGE, 0, 2 * PAGE), (other + PAGE, 0, PAGE)], op=2)
        sock = self.connect()
        for _ in range(2):
            r = self.exchange(wire, sock)
            self.assertEqual((r[2], r[4], r[-1]), (0, 3, 4 * PAGE))
            self.assertEqual(self.allocated(fd), size - 4 * PAGE)
            self.assertEqual(os.fstat(fd).st_size, size)
            self.assertEqual(self.rows()[-1]["ranges"], 1)
        self.assertEqual(self.ram[:3 * PAGE], original[:3 * PAGE])
        self.assertEqual(self.ram[7 * PAGE:], original[7 * PAGE:])
        self.assertEqual(os.pread(fd, 4 * PAGE, 3 * PAGE), bytes(4 * PAGE))
        self.assertEqual(self.allocated(fd), size - 4 * PAGE)
        self.ram[3 * PAGE:4 * PAGE] = self.pattern
        self.assertEqual(self.allocated(fd), size - 3 * PAGE)
        # Also refault through the pre-existing shared VMA (old PTEs were populated).
        self.assertEqual(self.ram[4 * PAGE:7 * PAGE], bytes(3 * PAGE))
        self.ram[4 * PAGE:7 * PAGE] = self.pattern * 3
        self.assertEqual(self.allocated(fd), size)
        self.assertEqual(os.pread(fd, 4 * PAGE, 3 * PAGE), self.pattern * 4)
        self.assertGreater(self.rows()[-1]["discard_ns"], 0)

    def test_discard_validation_is_atomic(self):
        self.memfd_ram(9, seed=False)
        fd = self.file.fileno()
        self.ram[:] = self.pattern * (len(self.ram) // PAGE)
        saved = self.ram[:]
        self.start(["--populate", "none", "--map", self.mapping(fd, BASE + 4 * PAGE, 4, 5 * PAGE)],
                   maps=self.mapping(fd, BASE, 4, PAGE))
        sock = self.connect()
        for invalid in [(BASE + 1, 0, PAGE), (BASE + PAGE, PAGE, PAGE), (BASE + PAGE, 0, 0),
                        (BASE + PAGE, 0, PAGE - 1), (BASE + 8 * PAGE, 0, PAGE),
                        (BASE + 3 * PAGE, 0, 2 * PAGE), (2**64 - PAGE, 0, PAGE),
                        (BASE + PAGE, 0, 2 * PAGE), (BASE, 0, PAGE)]:
            with self.subTest(invalid=invalid):
                r = self.exchange(request([(BASE, 0, 2 * PAGE), invalid], op=2), sock)
                self.assertEqual((r[2], r[4], r[-1]), (1, 0, 0))
                self.assertEqual(self.allocated(fd), len(saved))
                self.assertEqual(self.ram[:], saved)
        self.assertTrue(all((row["n_done"], row["ranges"]) == (0, 0) for row in self.rows()))
        self.assertEqual(self.exchange(request([(BASE, 0, PAGE)], op=2), sock)[2], 0)

    def test_discard_partial_failure_and_retry(self):
        self.memfd_ram(7, seed=False)
        self.ram[:] = self.pattern * (len(self.ram) // PAGE)
        self.start(["--populate", "none", "--test-discard-fail-after", "2"])
        sock = self.connect()
        wire = request([(BASE, 0, PAGE), (BASE + PAGE, 0, 2 * PAGE), (BASE + 3 * PAGE, 0, PAGE)], op=2)
        r = self.exchange(wire, sock)
        self.assertEqual((r[2], r[4], r[-1]), (2, 2, 3 * PAGE))
        self.assertEqual(self.allocated(self.file.fileno()), len(self.ram) - 3 * PAGE)
        self.assertEqual(os.pread(self.file.fileno(), 4 * PAGE, PAGE), bytes(3 * PAGE) + self.pattern)
        row = self.rows()[-1]
        self.assertEqual((row["errno"], row["ranges"], row["n_done"], row["bytes"]), (errno.EIO, 1, 2, 3 * PAGE))
        r = self.exchange(wire, sock)
        self.assertEqual((r[2], r[4], r[-1]), (0, 3, 4 * PAGE))
        self.assertEqual(self.allocated(self.file.fileno()), len(self.ram) - 4 * PAGE)
        self.assertEqual(self.ram[PAGE:5 * PAGE], bytes(4 * PAGE))

    def test_discard_real_kernel_failure_on_second_backend(self):
        self.memfd_ram(3)
        fd, second = self.backend("pvcp-sealed", 4)
        second[:PAGE] = self.pattern
        other = 0x800000
        self.start(["--populate", "none", "--map", self.mapping(fd, other, 4)])
        # Existing writable VMAs survive this seal, but shmem rejects a punch.
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, 0x10)  # F_SEAL_FUTURE_WRITE
        sock = self.connect()
        r = self.exchange(request([(BASE, 0, PAGE), (other, 0, PAGE)], op=2), sock)
        self.assertEqual((r[2], r[4], r[-1]), (2, 1, PAGE))
        self.assertEqual((self.allocated(self.file.fileno()), self.allocated(fd)), (0, PAGE))
        self.assertEqual(second[:PAGE], self.pattern)
        row = self.rows()[-1]
        self.assertEqual((row["ranges"], row["errno"], row["n_done"]), (2, errno.EPERM, 1))
        self.assertEqual(self.exchange(request([(other, BASE, PAGE)]), sock)[2], 0)
        self.assertEqual(self.ram[PAGE:2 * PAGE], self.pattern)

    def test_discard_large_entry_and_op_limits(self):
        self.memfd_ram(513, seed=False)
        self.start(["--populate", "none", "--max-entries", "1"])
        sock = self.connect()
        length = 513 * PAGE  # DISCARD has no DSA transfer-size cap
        r = self.exchange(request([(BASE, 0, length)], op=2), sock)
        self.assertEqual((r[2], r[4], r[-1]), (0, 1, length))
        self.assertEqual(self.sync(sock, [(3, 2, 6)] * 8), [(0, 0, 2)] * 8)
        for op, count in [(1, 0), (2, 0), (3, 0), (2, 2), (3, 9), (3, 0xffffffff)]:
            with self.subTest(op=op, count=count):
                fresh = self.connect()
                r = self.exchange(request(op=op, n=count)[:HEADER.size], fresh)
                self.assertEqual((r[2], r[4], r[-1]), (1, 0, 0))
                self.assertEqual(fresh.recv(1), b"")

    def test_sync_control_targets_and_last_sample(self):
        self.memfd_ram(4)
        self.listen_control()
        ctl, sock = self.control_stream(), self.connect()
        self.assertEqual(self.command(ctl, "get 1939"), ["ok"])
        self.assertEqual(self.command(ctl, "set 1939 0 30"), ["ok"])
        self.assertEqual(self.command(ctl, "headroom 1939 1 6"), ["ok"])
        nodes = [(6, 4, 80), (20, 3, 40), (1, 5, 10)]
        self.assertEqual(self.sync(sock, nodes), [(30, 1, 4), (17, 1, 3), (0, 0, 5)])
        self.assertEqual(self.command(ctl, "get 1939"),
                         ["0 6 4 80 30 set", "1 20 3 40 17 headroom", "2 1 5 10 0 none", "ok"])
        self.assertEqual(self.command(ctl, "clear 1939 0"), ["ok"])
        nodes = [(21, 8, 80), (5, 12, 40)]
        self.assertEqual(self.sync(sock, nodes), [(0, 0, 8), (12, 1, 12)])
        self.assertEqual(self.command(ctl, "get 1939"), ["0 21 8 80 0 none", "1 5 12 40 12 headroom", "ok"])
        self.assertEqual(self.command(ctl, "set 1939 1 0"), ["ok"])
        self.assertEqual(self.sync(sock, nodes), [(0, 0, 8), (0, 1, 12)])
        self.assertEqual(self.command(ctl, "clear 1939 1"), ["ok"])
        self.assertEqual(self.sync(sock, nodes), [(0, 0, 8), (0, 0, 12)])

    def test_sync_isolated_by_cid_across_reconnect(self):
        self.memfd_ram(3)
        fd, ram2 = self.backend("pvcp-vm2", 6)
        ram2[:PAGE] = b"z" * PAGE
        other = 0x800000
        vm2 = self.root / "vm2.sock"
        self.listen_control(["--vm", "1940", "--map", self.mapping(fd, BASE, 4),
                             "--map", self.mapping(fd, other, 2, 4 * PAGE), "--listen", f"unix:{vm2}"])
        ctl = self.control_stream()
        self.assertEqual(self.command(ctl, "headroom 1939 0 5"), ["ok"])
        self.assertEqual(self.command(ctl, "set 1940 0 99"), ["ok"])
        first, second = self.connect(), self.connect(vm2)
        # The valid prefix on VM1 must survive a suffix that belongs only to VM2.
        r = self.exchange(request([(BASE, 0, PAGE), (other, 0, PAGE)], op=2), first)
        self.assertEqual((r[2], r[4], r[-1]), (1, 0, 0))
        self.assertEqual(self.ram[PAGE:2 * PAGE], self.pattern)
        self.assertEqual(ram2[:PAGE], b"z" * PAGE)
        self.assertEqual(self.exchange(request([(BASE, 0, PAGE)], op=2), second)[2], 0)
        self.assertEqual(os.pread(fd, PAGE, 0), bytes(PAGE))
        self.assertEqual(self.ram[PAGE:2 * PAGE], self.pattern)
        self.assertEqual(self.sync(first, [(10, 20, 60)]), [(25, 1, 20)])
        self.assertEqual(self.sync(second, [(33, 10, 100), (8, 19, 50)]), [(99, 1, 10), (0, 0, 19)])
        first.close()
        bad = self.connect()
        self.assertEqual(self.exchange(request(op=3, n=9)[:HEADER.size], bad)[2], 1)
        self.assertEqual(bad.recv(1), b"")
        self.assertEqual(self.command(ctl, "get 1939"), ["0 10 20 60 25 headroom", "ok"])
        self.assertEqual(self.command(ctl, "get 1940"), ["0 33 10 100 99 set", "1 8 19 50 0 none", "ok"])
        self.assertEqual(self.command(ctl, "clear 1939 0"), ["ok"])
        self.assertEqual(self.sync(self.connect(), [(2, 7, 12)]), [(0, 0, 7)])
        self.assertEqual(self.sync(second, [(31, 14, 100)]), [(99, 1, 14)])

    def test_control_clients_errors_and_stream_framing(self):
        self.memfd_ram(4)
        self.listen_control()
        self.assertEqual(self.control_path.stat().st_mode & 0o777, 0o600)
        a, b = self.control_stream(), self.control_stream()
        sock = self.connect()
        a.write(b"set 1939 ")  # stalled client cannot stall data or another controller
        self.assertEqual(self.command(b, "headroom 1939 0 2"), ["ok"])
        self.assertEqual(self.sync(sock, [(4, 1, 10)]), [(3, 1, 1)])
        a.write(b"0 7\r\nget 1939\n")
        self.assertEqual([a.readline() for _ in range(3)], [b"ok\n", b"0 4 1 10 7 set\n", b"ok\n"])
        bad = ["bogus", "", "get", "get 1941", "set 1941 0 99", "get 4294969235",
               "set 1939 0", "set 1939 0 -1", "set 1939 0 4 extra", "clear 1939 0 extra",
               "get 1939 1", "headroom 1939 8 10", "set 1939 -1 4", "set 1939 0 3.5",
               "set 1939 0 18446744073709551616", "clear 1939 0\0suffix", "x" * 700 + "clear 1939 0"]
        # Each bad line receives exactly one error; the following buffered
        # command still runs after an overlong line has been drained.
        b.write(("\n".join(bad) + "\nget 1939\n").encode())
        for cmd in bad:
            self.assertTrue(b.readline().startswith(b"err "), cmd)
        self.assertEqual([b.readline(), b.readline()], [b"0 4 1 10 7 set\n", b"ok\n"])
        self.assertEqual(self.sync(sock, [(1, 3, 8)]), [(7, 1, 3)])
        self.assertEqual(self.command(a, f"set 1939 0 {2**64 - 1}"), ["ok"])
        self.assertEqual(self.sync(sock, [(0, 0, 3)]), [(2**64 - 1, 1, 0)])
        self.stop()
        self.assertFalse(self.control_path.exists())
        control = [r for r in self.rows() if r["kind"] == "control"]
        self.assertEqual(sum(r["status"] == "err" for r in control), len(bad))
        self.assertTrue(any(r["cid"] == 1941 and r["status"] == "err" for r in control))

    def test_control_bind_collision_and_invalid_options(self):
        self.memfd_ram(3)
        for option, value in [("--populate", "lazy"), ("--account-ms", "-1"), ("--account-ms", "5x"),
                              ("--control", "vsock:7"), ("--test-discard-fail-after", "-1")]:
            p = subprocess.run([str(DAEMON), option, value, "--help"], capture_output=True, timeout=5)
            self.assertNotEqual(p.returncode, 0, (option, value))
        path = self.root / "occupied.sock"
        with socket.socket(socket.AF_UNIX) as owner:
            owner.bind(str(path))
            owner.listen()
            owner.settimeout(3)
            p = subprocess.run([str(DAEMON), "--cid", "1939", "--map", self.map_arg, "--populate", "none",
                                "--listen", f"unix:{self.socket_path}", "--control", f"unix:{path}"],
                               capture_output=True, timeout=5)
            self.assertNotEqual(p.returncode, 0)
            self.assertFalse(self.socket_path.exists())
            with self.connect(path), owner.accept()[0]:
                pass

    def mixed_pipeline(self, sock):
        # COPY must see original A; the last COPY must see punched A. SYNC's
        # variable reply lies between two fixed replies on this single stream.
        self.ram[3 * PAGE:4 * PAGE] = b"x" * PAGE
        sock.sendall(request([(BASE, BASE + PAGE, PAGE)], 77) +
                     request([(BASE, 0, PAGE)], 6, op=2) +
                     request([(10, 3, 24), (4, 2, 18)], 99, op=3) +
                     request([(BASE, BASE + 2 * PAGE, PAGE)], 1))
        sock.shutdown(socket.SHUT_WR)
        for seq, count, length in [(77, 1, PAGE), (6, 1, PAGE), (99, 2, 0), (1, 1, PAGE)]:
            r = RESPONSE.unpack(exact(sock, RESPONSE.size))
            self.assertEqual(r[:7], (MAGIC, 1, 0, seq, count, 0, 0))
            self.assertEqual(r[-1], length)
            if seq == 99:
                targets = list(ENTRY.iter_unpack(exact(sock, 2 * ENTRY.size)))
                self.assertEqual(targets, [(8, 1, 3), (0, 0, 2)])
        self.assertEqual(sock.recv(1), b"")
        self.assertEqual(self.ram[PAGE:4 * PAGE], bytes(PAGE) + self.pattern + bytes(PAGE))

    def start_mixed(self):
        self.memfd_ram(4)
        self.listen_control()
        self.assertEqual(self.command(self.control_stream(), "headroom 1939 0 5"), ["ok"])

    def test_mixed_pipeline_and_copy_totals(self):
        self.start_mixed()
        self.mixed_pipeline(self.connect())
        self.stop()
        rows = self.rows()
        self.assertEqual([(r["kind"], r["seq"]) for r in rows if "seq" in r],
                         [("populate", 77), ("request", 77), ("discard", 6), ("sync", 99),
                          ("populate", 1), ("request", 1)])
        self.assertEqual((rows[-1]["requests"], rows[-1]["entries"], rows[-1]["bytes"]), (2, 2, 2 * PAGE))

    def test_one_byte_daemon_sync_tail_and_queued_copy(self):
        self.start_mixed()
        counts = self.trace_byte_io(self.mixed_pipeline)
        self.assertEqual(counts[44], 4 * RESPONSE.size + 2 * ENTRY.size)
        self.assertEqual(counts[45], 4 * HEADER.size + 5 * ENTRY.size)

    def test_account_idle_backend_bytes_and_split_maps(self):
        self.memfd_ram(7, seed=False)
        fd = self.file.fileno()
        dst, _ = self.backend("pvcp-account-dst", 8)
        dst_gpa = 0x500000
        self.start(["--map", self.mapping(fd, BASE + 4 * PAGE, 2, 4 * PAGE),
                    "--map", self.mapping(dst, dst_gpa, 8), "--populate", "none", "--account-ms", "10"],
                   maps=self.mapping(fd, BASE, 2, PAGE))

        def wait_sample(expected, after):
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                groups = {}
                for row in self.rows():
                    if row["kind"] == "account" and row["t_ns"] > after:
                        groups.setdefault(row["t_ns"], []).append(row)
                for t, group in groups.items():
                    if [r["bytes"] for r in group] == expected:
                        self.assertEqual([r["map"] for r in group], [0, 2])
                        self.assertEqual([r["backend"] for r in group], [0, 1])
                        for row, memfd in zip(group, (fd, dst)):
                            st = os.fstat(memfd)
                            self.assertEqual((row["cid"], row["dev"], row["inode"]), (1939, st.st_dev, st.st_ino))
                            self.assertEqual(row["bytes"], st.st_blocks * 512)
                        return t
                time.sleep(.005)
            self.fail(f"no account sample with {expected} after {after}")

        t = wait_sample([0, 0], 0)
        t = wait_sample([0, 0], t)  # still sampled with no socket traffic
        self.ram[PAGE:2 * PAGE] = self.pattern
        sock = self.connect()
        self.assertEqual(self.exchange(request([(BASE, dst_gpa, PAGE)]), sock)[2], 0)
        t = wait_sample([PAGE, PAGE], t)
        self.assertEqual(self.exchange(request([(dst_gpa, 0, PAGE)], op=2), sock)[2], 0)
        wait_sample([PAGE, 0], t)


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
