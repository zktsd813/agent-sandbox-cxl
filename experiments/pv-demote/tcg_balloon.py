"""Host side of tcg-check's two-node balloon fixture (real QEMU memfds)."""
import ctypes
import errno
import hashlib
import json
import os
import socket
import struct
import threading
import time


class BalloonFixture:
    def __init__(self, maps, directory):
        self.maps = maps
        # pvmap resolved the GPA intervals to open QEMU backend fds. The fixture
        # lays m0 and m1 in increasing GPA order; m0 also has a low-memory hole.
        self.backends = list({m.file.name: m.file for m in maps}.values())
        if len(self.backends) != 2:
            raise ValueError("expected two distinct QEMU memory backends")
        self.directory = directory
        self.punch = ctypes.CDLL(None, use_errno=True).fallocate
        self.punch.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int64, ctypes.c_int64]
        self.punch.restype = ctypes.c_int
        self.phase = "boot"
        self.rule = ("clear", 0)
        self.fault = None
        self.first_digest = None
        self.retry_seen = threading.Event()
        self.zero_seen = threading.Event()
        self.abandoned = []
        self.initial_spans = []
        self.release = threading.Event()
        self.markers = {}
        self.error = None
        self.channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.channel.connect(str(directory / "phase.sock"))
        self.thread = threading.Thread(target=self.control, daemon=True)
        self.thread.start()

    def blocks(self):
        return [os.fstat(f.fileno()).st_blocks for f in self.backends]

    def control(self):
        # The guest waits for each reply. st_blocks snapshots therefore fall
        # strictly between guest operations, independent of serial log latency.
        try:
            with self.channel.makefile("rwb", buffering=0) as stream:
                for line in stream:
                    name, *args = line.decode().split()
                    if name in self.markers:
                        raise ValueError(f"duplicate guest checkpoint {name}")
                    if name.startswith("inject-"):
                        self.fault = name.removeprefix("inject-")
                        self.first_digest = None
                        self.retry_seen.clear()
                        self.release.clear()
                    elif name.endswith("-held"):
                        if not self.retry_seen.wait(30):
                            raise TimeoutError("retry missing while pages pending")
                    elif name == "compacted":
                        self.check_held_holes()
                    elif name == "host-fixed":
                        self.rule = ("fixed", 3072)
                    elif name == "host-clear":
                        self.rule = ("clear", 0)
                    elif name == "host-headroom":
                        self.rule = ("headroom", int(args[0]))
                    elif name == "host-full":
                        self.rule = ("full", 0)
                    elif name == "demote-start":
                        self.rule = ("headroom", 8192)
                    self.phase = name
                    self.markers[name] = dict(st_blocks=self.blocks(), args=list(map(int, args)),
                                              time_ns=time.monotonic_ns())
                    (self.directory / "checkpoints.json").write_text(json.dumps(self.markers, indent=2))
                    # Publish the checkpoint before waking the old writer.
                    # Its timestamp must precede the deliberately late punch.
                    if name == "drop-zero":
                        self.zero_seen.set()
                    elif name.startswith("resume-"):
                        self.release.set()
                    stream.write(b"ok\n")
        except Exception as error:
            self.error = repr(error)
            self.release.set()
            self.channel.close()

    def close(self):
        self.release.set()
        self.retry_seen.set()
        self.zero_seen.set()
        try:
            self.channel.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.channel.close()
        self.thread.join(2)

    def finish_disconnected(self):
        # The stream has been shut down. Let the guest lower its target before
        # finishing the old punch. Serialize this before accepting a new stream.
        if not self.zero_seen.wait(30):
            raise TimeoutError("guest did not lower target after EOF")
        start = time.monotonic_ns()
        amount = sum(size for _, _, size in self.abandoned)
        for fd, offset, size in self.abandoned:
            if self.punch(fd, 0x02 | 0x01, offset, size):
                raise OSError(ctypes.get_errno(), "late hole punch")
        self.abandoned.clear()
        return dict(start_ns=start, end_ns=time.monotonic_ns(), bytes=amount)

    def check_held_holes(self):
        # The guest has not begun deflation. Each initially ACKed page must
        # occur once and still be a real shmem hole after guest compaction.
        spans = sorted(self.initial_spans)
        for (fd, off, size), (nfd, noff, _) in zip(spans, spans[1:]):
            if fd == nfd and off + size > noff:
                raise ValueError("a held page was reported twice")
        for f in self.backends:
            if sum(size for fd, _, size in spans if fd == f.fileno()) != 16384 * 4096:
                raise ValueError("guest held count differs from punched pages")
        for fd, off, size in spans:
            try:
                next_data = os.lseek(fd, off, os.SEEK_DATA)
            except OSError as error:
                if error.errno != errno.ENXIO:
                    raise
            else:
                if next_data < off + size:
                    raise ValueError("compaction populated a still-held balloon hole")

    def sync(self, entries):
        if not 1 <= len(entries) <= 8:
            raise ValueError("invalid SYNC node count")
        rule, value = self.rule
        reply = []
        for nid, (free, held, total) in enumerate(entries):
            if total == 0 or max(free, held) > total:
                raise ValueError("invalid guest memory counters")
            # A fixed target on guest-mode node 0 must always be ignored.
            if nid == 0:
                target, flags = 777, 1
            elif rule == "headroom":
                target, flags = held + max(0, free - value), 1
            elif rule == "full":
                target, flags = total + 1, 1  # force a short inflate at the guest limit
            elif rule == "fixed":
                target, flags = value, 1
            else:
                target, flags = 98765, 0  # ignored even when nonzero
            reply.append((target, flags, held))
        return reply, dict(rule=rule, value=value, guest=entries, reply=reply, phase=self.phase)

    def discard(self, entries):
        spans = []
        try:
            for start, dst, size in entries:
                if dst or not size or (start | size) & 4095:
                    raise ValueError("invalid discard entry")
                m = next(m for m in self.maps if m.start <= start and start + size <= m.end)
                spans.append((m.file.fileno(), m.offset + start - m.start, size))
            by_offset = sorted(spans)
            for (fd, off, length), (next_fd, next_off, _) in zip(by_offset, by_offset[1:]):
                if fd == next_fd and off + length > next_off:
                    raise ValueError("overlapping discard entries")
        except (ValueError, StopIteration):
            return 1, 0, 0, dict(invalid=True, phase=self.phase)

        digest = hashlib.sha256()
        for start, _, size in sorted(entries):
            for page in range(start, start + size, 4096):
                digest.update(struct.pack("<Q", page))
        digest = digest.hexdigest()
        phase, fault = self.phase, self.fault
        status, limit = 0, len(spans)
        if fault and self.first_digest is None:
            self.first_digest = digest
            if fault == "reject":
                status, limit = 1, 0
            elif fault == "partial":
                if len(spans) < 2:
                    raise ValueError("partial injection requires multiple entries")
                status, limit = 2, 1
            elif fault == "drop":
                status, limit = "disconnect", 0
                self.abandoned = spans
            else:
                raise ValueError(f"unknown injection {fault}")
        elif fault:
            if digest != self.first_digest:
                raise ValueError("retry changed the set of held PFNs")
            self.retry_seen.set()
            if not self.release.wait(45):
                raise TimeoutError("guest did not observe pending retry")
            self.fault = None
        done = size_done = 0
        blocks_before = self.blocks()
        for fd, offset, size in spans[:limit]:
            if self.punch(fd, 0x02 | 0x01, offset, size):  # PUNCH_HOLE | KEEP_SIZE
                status = 2
                break
            done += 1
            size_done += size
        if not status and phase == "warm":
            self.initial_spans.extend(spans)
        return status, done, size_done, dict(digest=digest, fault=fault, phase=phase,
                                             blocks_before=blocks_before, blocks_after=self.blocks())

    def verify(self, rows, output, demotions, copy_stats):
        if self.error:
            raise RuntimeError(self.error)
        copies = [r for r in rows if r.get("op") == 1]
        discards = [r for r in rows if r.get("op") == 2]
        syncs = [r for r in rows if r.get("op") == 3]
        if not copies or not syncs or not discards:
            raise ValueError("missing PVCP operation")
        if any(r["seq"] != p["seq"] + 1 for p, r in zip(rows, rows[1:])):
            raise ValueError("stream sequence gap or out-of-order reply")
        if not any({r["op"] for r in rows if r["connection"] == c} == {1, 2, 3}
                   for c in {r["connection"] for r in rows}):
            raise ValueError("expected COPY/DISCARD/SYNC on one connection")
        if any(r.get("invalid") for r in discards) or not any(r["max_len"] > 4096 for r in discards):
            raise ValueError("bad coalescing or DISCARD geometry")
        for fault, status in (("reject", 1), ("partial", 2), ("drop", "disconnect")):
            failed, retry = [r for r in discards if r.get("fault") == fault]
            if (failed["status"] != status or retry["status"] != 0 or
                    failed["digest"] != retry["digest"] or failed["bytes"] != retry["bytes"] or
                    (fault == "drop") != (failed["connection"] != retry["connection"])):
                raise ValueError(f"bad retry after {fault}")
            if fault == "drop":
                late = failed["late_punch"]
                if (late["bytes"] != failed["bytes"] or
                        not self.markers["drop-zero"]["time_ns"] <= late["start_ns"] <= late["end_ns"] <= retry["start_ns"]):
                    raise ValueError("abandoned punch was not fenced across reconnect")
            if status == 2 and not 0 < failed["done"] < failed["entries"]:
                raise ValueError("partial failure did not punch a strict prefix")
            if self.markers[f"{fault}-held"]["args"] != [1024, 0, 1024, 0]:
                raise ValueError("unacknowledged page escaped target-zero deflate")
        blocks = {k: self.markers[k]["st_blocks"] for k in ("warm", "inflated", "released", "rewritten")}
        for nid in (0, 1):
            if not (blocks["warm"][nid] - blocks["inflated"][nid] >= 8192 and
                    blocks["rewritten"][nid] - blocks["released"][nid] >= 8192):
                raise ValueError(f"missing memfd release/refault on node {nid}: {blocks}")
        clear = [s["start_ns"] for s in syncs if s["phase"] == "host-clear"]
        periods = [(b - a) / 1e6 for a, b in zip(clear, clear[1:])]
        if not periods or not all(40 <= ms <= 1000 for ms in periods):
            raise ValueError(f"unexpected idle 100 ms SYNC intervals: {periods}")
        if len(copy_stats) != 1 or len(copy_stats[0]) != 8 or len(demotions) != 1 or len(demotions[0]) != 11:
            raise ValueError("migration stats ABI changed")
        expected = [len(copies), sum(r["entries"] for r in copies), sum(r["bytes"] for r in copies),
                    sum(r["wall_ns"] for r in copies), sum(r["cpu_ns"] for r in copies)]
        d = demotions[0]
        during_demote = [r for r in copies if r["phase"] == "demote-start"]
        demote_pv = [len(during_demote)] + [sum(r[k] for r in during_demote)
                                            for k in ("bytes", "wall_ns", "cpu_ns")]
        if (copy_stats[0][:5] != expected or copy_stats[0][6:] != [0, 0] or
                d[6:10] != demote_pv or d[10] or not d[2]):
            raise ValueError("COPY accounting includes other PVCP operations")
        phase_sync = [s for s in syncs if s["phase"] == "demote-start"]
        if len(phase_sync) != 1 or phase_sync[0]["rule"] != "headroom":
            raise ValueError("expected immediate post-demote SYNC during a 60 s interval")
        checked = self.markers["headroom-applied"]["args"][0]
        if not any(s["rule"] == "headroom" and s["reply"][1][0] == checked and
                   s["guest"][1][0] > s["value"] for s in syncs):
            raise ValueError("guest did not apply the computed host headroom target")
        stat_rows = [list(map(int, line.split()[1:])) for line in output.splitlines()
                     if line.startswith("BAL_STAT_ROW ")]
        set_rows = [list(map(int, line.split()[1:])) for line in output.splitlines()
                    if line.startswith("BAL_SET_ROW ")]
        final = stat_rows[-1][1:-1]
        globals_count = len(final) - 2 * 5
        if (globals_count not in (18, 21) or any(len(r) != len(final) + 2 for r in stat_rows) or
                any(len(r) != len(final) + 4 for r in set_rows) or len(set_rows) < 10):
            raise ValueError("incorrect trx3 balloon TSV schema")
        if not (final[7] == len(discards) and final[8] == sum(r["bytes"] for r in discards)
                and final[9:12] == [1, 1, 1] and final[12] == sum(
                    r["wall_ns"] for r in discards if r["status"] != "disconnect")
                and final[13] == len(syncs) and final[14] == 0 and min(final[15:17]) > 0):
            raise ValueError(f"guest and host balloon counters differ: {final}")
        if globals_count == 21:
            pages, elapsed_ms = self.markers["pressure-resume"]["args"]
            if pages != 3072 or elapsed_ms < 990 or final[18] < pages or final[19] or not final[20]:
                raise ValueError("incorrect shrinker release, hold or watermark accounting")
        elif not final[17]:
            raise ValueError("expected a node-0 promotion failure on the pre-watermark kernel")
        post0, post1 = phase_sync[0]["guest"]
        before_free, before_held, *shrink_start = self.markers["demote-start"]["args"]
        shrink_during = 0
        if globals_count == 21:
            shrink_during = self.markers["demote-done"]["args"][3] - shrink_start[0]
        # The SYNC snapshot precedes demote-done. Reclaim can release pages
        # on either node before SYNC, and can continue until the guest reads stats.
        shrink0 = final[16] - post0[1]
        shrink1 = before_held - final[15] - post1[1]
        if (min(shrink0, shrink1) < 0 or shrink0 + shrink1 > shrink_during or
                post0[0] + 64 < 8192 or (not shrink0 and post0[0] > 8192 + 64) or
                before_free >= d[2]):
            raise ValueError("pre/post demote held, free or floor mismatch at the kernel boundary")
        node0 = final[globals_count:globals_count+5]
        node1 = final[globals_count+5:]
        if any(node0[:3] + node1[:3]) or final[1] != final[5]:
            raise ValueError("held pages survived final drain")
        return dict(st_blocks=blocks, counters=final, syncs=len(syncs), discards=len(discards),
                    copies=len(copies), idle_sync_ms=periods, after_demote_sync=phase_sync[0]["guest"],
                    headroom_target=checked, stat_rows=len(stat_rows), set_rows=len(set_rows))
