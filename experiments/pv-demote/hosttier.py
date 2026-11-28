"""Step-boundary migration of a QEMU memfd on stock Linux (4 KiB pages)."""
from concurrent.futures import ThreadPoolExecutor
import ctypes
import errno
import hashlib
import mmap
import os
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

PAGE = 4096
BATCH = 8192
MPOL_MF_MOVE = 2
MPOL_MF_MOVE_ALL = 4
libnuma = ctypes.CDLL("libnuma.so.1", use_errno=True)
libnuma.move_pages.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p,
                               ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
libnuma.move_pages.restype = ctypes.c_long
libc = ctypes.CDLL(None, use_errno=True)


def residency(pid, starts):
    """Count each RAMBlock's VMA once. PCI aliases can share the same inode."""
    result = {}
    try:
        with open(f"/proc/{pid}/numa_maps") as lines:
            for line in lines:
                start, _, fields = line.partition(" ")
                if start not in starts:
                    continue
                fields = dict(f.split("=", 1) for f in fields.split() if "=" in f)
                nodes = {"0": 0, "2": 0}
                # An untouched sparse VMA has neither N<n>= nor kernelpagesize_kB.
                for k, v in fields.items():
                    if k.startswith("N") and k[1:].isdigit():
                        nodes[k[1:]] = int(v) * int(fields["kernelpagesize_kB"]) * 1024
                result[starts[start]] = nodes
    except (FileNotFoundError, ProcessLookupError):
        return None  # sampler can outlive QEMU after SWE_COMPLETE
    return result if len(result) == len(starts) else None


def kvm_counters(pid):
    if os.geteuid() == 0:
        try:
            path, = Path("/sys/kernel/debug/kvm").glob(f"{pid}-*")
            return {k: int((path / k).read_text()) for k in ("pf_fixed", "exits")}
        except (OSError, ValueError) as exc:
            return {"error": str(exc)}
    # Expansion needs debugfs permissions too. The only parameter is the QEMU PID.
    script = ('set -- /sys/kernel/debug/kvm/"$1"-*; [ "$#" = 1 ] && '
              'cat "$1/pf_fixed" "$1/exits"')
    try:
        p = subprocess.run(["sudo", "-n", "sh", "-c", script, "kvm-stats", str(pid)],
                           capture_output=True, text=True, timeout=5, check=True)
        fixed, exits = map(int, p.stdout.split())
        return dict(pf_fixed=fixed, exits=exits)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"error": str(getattr(exc, "stderr", "") or exc).strip()}


def move_pages(pid, addresses, target=None, flags=0):
    nodes = None if target is None else np.full(len(addresses), target, dtype=np.intc)
    status = np.empty(len(addresses), dtype=np.intc)
    rc = libnuma.move_pages(pid, len(addresses), addresses.ctypes.data,
                            nodes.ctypes.data if nodes is not None else None, status.ctypes.data, flags)
    if rc < 0:
        code = ctypes.get_errno()
        raise OSError(code, f"move_pages(pid={pid}, flags={flags}): {os.strerror(code)}")
    if rc > 0 and target is not None:
        # Linux may stop a batch early and leave status entries unwritten.
        return move_pages(pid, addresses)
    return status


class MemfdPages:
    def __init__(self, qemu, sampler, single):
        if mmap.PAGESIZE != PAGE:
            raise ValueError("host tiering requires 4 KiB base pages")
        self.qemu, self.sampler = qemu, sampler
        self.flags = MPOL_MF_MOVE if single else MPOL_MF_MOVE_ALL
        self.backend = backend = next(b for b in sampler.backends if b["node"] == 0)
        self.hva, self.pages = backend["hva"], backend["ram_bytes"] // PAGE

    def fault_hva(self, needed):
        if needed.size:
            with open(f"/proc/{self.qemu.pid}/mem", "rb", buffering=0) as mem:
                for run in np.split(needed, np.flatnonzero(np.diff(needed) != 1) + 1):
                    for i in range(0, len(run), 256):
                        length = min(len(run) - i, 256) * PAGE
                        if len(os.pread(mem.fileno(), length, self.hva + int(run[i]) * PAGE)) != length:
                            raise OSError("short read of resident QEMU RAM")

    def locations(self, indices):
        status = np.empty(len(indices), dtype=np.intc)
        for i in range(0, len(indices), BATCH):
            batch = indices[i:i+BATCH]
            status[i:i+BATCH] = move_pages(self.qemu.pid, self.hva + batch * PAGE)
        return status

    def move_batch(self, indices, target):
        return move_pages(self.qemu.pid, self.hva + indices * PAGE, target, self.flags)


class HostTier(MemfdPages):
    def __init__(self, qemu, qmp, sampler, maps, condition, single, cpus, commands):
        super().__init__(qemu, sampler, single)
        self.condition, self.qmp = condition, qmp
        backend = self.backend
        self.alias = mmap.mmap(sampler.files[0].fileno(), self.pages * PAGE, flags=mmap.MAP_PRIVATE,
                               prot=mmap.PROT_READ | mmap.PROT_WRITE, offset=backend["offset"])
        # Send the actual flattened GPA ranges to trx3 for its free-PFN bitmap.
        ranges = [self.pages]
        for index in backend["maps"]:
            gpa, size, _, offset = maps[index].split(":")
            ranges.extend((int(gpa, 0) // PAGE, int(size, 0) // PAGE,
                           (int(offset, 0) - backend["offset"]) // PAGE))
        self.geometry = " ".join(map(str, ranges))
        self.gaps = [round(c["gap_s"] * 1e9) for c in commands]
        self.schedule = []
        self.events = []
        self.bitmaps = {}
        self.previous = np.empty(0, dtype=np.intp)
        self.pool = ThreadPoolExecutor(1, initializer=os.sched_setaffinity, initargs=(0, cpus))
        self.pending = None
        self.last_end = None

    def fault_resident(self, indices):
        """Install missing QEMU PTEs only for pages already resident in the shmem inode."""
        incore = np.empty(self.pages, dtype=np.uint8)
        where = ctypes.c_char.from_buffer(self.alias)
        if libc.mincore(ctypes.byref(where), ctypes.c_size_t(len(self.alias)), incore.ctypes.data_as(ctypes.c_void_p)):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        needed = indices[(incore[indices] & 1) != 0]
        self.fault_hva(needed)
        return needed

    def migrate(self, idx, target):
        pid = self.qemu.pid
        start, cpu = time.monotonic_ns(), time.thread_time_ns()
        indices = np.arange(self.pages, dtype=np.intp) if target == 2 else self.previous
        locations = self.locations(indices)
        holes = (locations == -errno.ENOENT) | (locations == -errno.EFAULT)
        inode_pages = os.fstat(self.sampler.files[0].fileno()).st_blocks * 512 // PAGE
        refault = 0
        unresolved = 0
        if holes.any() and (target == 0 or np.count_nonzero(locations >= 0) < inode_pages):
            needed = self.fault_resident(indices[holes])
            checked = self.locations(needed)
            locations[np.searchsorted(indices, needed)] = checked
            unresolved = int(np.count_nonzero((checked == -errno.ENOENT) | (checked == -errno.EFAULT)))
            refault = len(needed)
        resident = locations >= 0
        # The selection is independent of all guest information.
        source = 0 if target == 2 else 2
        candidates = indices[locations == source]
        moved = np.zeros(self.pages, dtype=np.bool_)
        for i in range(0, len(candidates), BATCH):
            batch = candidates[i:i+BATCH]
            status = self.move_batch(batch, target)
            moved[batch[status == target]] = True
        count = int(moved.sum())
        if target == 2:
            self.previous = np.flatnonzero(moved)
            self.bitmaps[idx] = tuple(np.packbits(a, bitorder="little").tobytes() for a in (resident, moved))
        missing = int(np.count_nonzero((locations == -errno.ENOENT) | (locations == -errno.EFAULT)))
        unknown = int(np.count_nonzero(~np.isin(locations, [0, 2, -errno.EFAULT, -errno.ENOENT])))
        failed = len(candidates) - count + unknown
        # Every member of the previous demotion was resident. On demotion, only
        # charge missing PTEs if mincore actually identified a resident page.
        failed += missing if target == 0 else unresolved
        end = time.monotonic_ns()
        row = dict(idx=idx, op="demote" if target == 2 else "promote", flags=self.flags,
                   source_node=source, target_node=target,
                   start_ns=start, end_ns=end, wall_ns=end-start, cpu_ns=time.thread_time_ns()-cpu,
                   selected_pages=len(indices), resident_pages=int(resident.sum()), inode_pages=inode_pages,
                   already_target_pages=int(np.count_nonzero(locations == target)), absent_pages=missing,
                   pte_refault_pages=refault, attempted_pages=len(candidates), moved_pages=count,
                   failed_pages=failed, unknown_pages=unknown, unresolved_resident_pages=unresolved)
        observer_cpu = time.thread_time_ns()
        row["after"] = residency(pid, self.sampler.starts)
        row["after_ns"] = time.monotonic_ns()
        row["residency_cpu_ns"] = time.thread_time_ns() - observer_cpu
        nodes = (row["after"] or {}).get("m0", {})
        row["placement_verified"] = (nodes.get(str(target), -1) >= (count + row["already_target_pages"]) * PAGE
                                     and (target == 0 or nodes.get("0") == 0))
        self.events.append(row)
        return row

    def paused_move(self, idx, target):
        start = time.monotonic_ns()
        self.qmp.call("stop")
        try:
            if self.qmp.call("query-status")["running"]:
                raise RuntimeError("QEMU still running at synchronous move")
            row = self.pool.submit(self.migrate, idx, target).result()
        finally:
            self.qmp.call("cont")
        row["pause_wall_ns"] = time.monotonic_ns() - start

    def boundary(self, idx, phase, now):
        if phase == "end":
            self.last_end = now
            self.schedule[-1]["end_marker_ns"] = now
        elif phase == "post-demote":
            if self.pending is not None:
                self.pending.result()
                self.pending = None
            self.paused_move(idx, 2)
        elif phase == "start":
            # QMP stop can freeze the guest clock. Count the move in the real LLM gap.
            planned = self.last_end + self.gaps[idx] if idx else now
            remaining = planned - time.monotonic_ns()
            if remaining > 0:
                time.sleep(remaining / 1e9)
            if idx and self.condition == "H-bulk":
                self.paused_move(idx, 0)
            self.schedule.append(dict(idx=idx, marker_ns=now, planned_start_ns=planned))

    def release(self, idx, phase):
        if phase not in ("ready", "start", "post-demote"):
            return
        reply = self.geometry if phase == "ready" else f"go {idx} {phase}"
        if phase == "start":
            now = time.monotonic_ns()
            row = self.schedule[-1]
            row.update(release_ns=now, late_ns=max(0, now - row["planned_start_ns"]))
        self.qemu.stdin.write(reply + "\n")
        self.qemu.stdin.flush()
        if phase == "start" and idx and self.condition == "H-bulk-bg":
            self.pending = self.pool.submit(self.migrate, idx, 0)

    def finish(self, out):
        for row in self.events:
            idx = row["idx"]
            if row["op"] != "demote":
                if self.condition == "H-bulk-bg":
                    cmd = self.schedule[idx]
                    if "end_marker_ns" in cmd:
                        lo = max(cmd["release_ns"], row["start_ns"])
                        hi = min(cmd["end_marker_ns"], row["end_ns"])
                        row["overlap_ns"] = max(0, hi - lo)
                continue
            free = (out / f"free-{idx}.bin").read_bytes()
            resident, moved = self.bitmaps[idx]
            if len(free) != len(resident):
                raise ValueError(f"step {idx}: incomplete guest free bitmap")
            bits = int.from_bytes(free, "little")
            row.update(guest_free_pages=bits.bit_count(),
                       free_resident_pages=(bits & int.from_bytes(resident, "little")).bit_count(),
                       free_moved_pages=(bits & int.from_bytes(moved, "little")).bit_count())
            (out / f"resident-{idx}.bin").write_bytes(resident)
            (out / f"moved-{idx}.bin").write_bytes(moved)

    def close(self):
        self.pool.shutdown(wait=True)
        self.alias.close()
        self.qmp.close()


class Handoff(MemfdPages):
    """One frozen move and one transient return thread per selected boundary."""
    def __init__(self, qemu, qmp, sampler, maps, single, cpus, out, verify_data, drop_ptes, align=None, reserve=None):
        super().__init__(qemu, sampler, single)
        self.qmp, self.cpus, self.out = qmp, cpus, out
        self.verify_data, self.drop_ptes = verify_data, drop_ptes
        self.align = align
        self.reserve = reserve
        shmem = Path("/sys/kernel/mm/transparent_hugepage/shmem_enabled")
        if shmem.exists() and "[never]" not in shmem.read_text():
            raise ValueError("4 KiB hand-off requires shmem THP disabled on this host")
        self.regions = {}
        for backend in sampler.backends:
            regions = []
            for i in backend["maps"]:
                gpa, size, _, offset = maps[i].split(":")
                regions.append(tuple(int(x, 0) for x in (gpa, size, offset)))
            self.regions[backend["node"]] = sorted(regions)
        self.rows = {}
        self.worker = self.error = None

    def announce(self, line):
        _, index, fields = line.split(maxsplit=2)
        idx = int(index)
        meta = {k: int(v, 0) for k, v in (word.split("=") for word in fields.split())}
        if idx in self.rows or meta["version"] != 1 or meta["gen"] != len(self.rows) + 1:
            raise ValueError(f"unexpected hand-off descriptor at {idx}")
        self.rows[idx] = dict(idx=idx, guest=meta)

    def bitmap(self, row):
        m = row["guest"]
        gpa, size, nbits = m["bitmap_gpa"], m["bytes"], m["nbits"]
        limit = max(g + n for g, n, _ in self.regions[0]) // PAGE
        if not 0 < nbits <= limit - m["base_pfn"] or size != (nbits + 7) // 8 or gpa % PAGE:
            raise ValueError("invalid hand-off bitmap geometry")
        # The guest buffer is contiguous in GPA space on node 1.
        parts = []
        pos = gpa
        for start, length, offset in self.regions[1]:
            if start <= pos < start + length and pos < gpa + size:
                n = min(start + length, gpa + size) - pos
                parts.append(os.pread(self.sampler.files[1].fileno(), n, offset + pos - start))
                pos += n
        data = b"".join(parts)
        if len(data) != size:
            raise ValueError("incomplete node 1 bitmap")
        pfns = np.flatnonzero(np.unpackbits(np.frombuffer(data, np.uint8), bitorder="little")) + m["base_pfn"]
        categories = sum(m[k] for k in ("slab", "pgtable", "stack", "reserved", "other"))
        if (len(pfns) != m["pages"] or categories != len(pfns)
                or (pfns.size and pfns[-1] >= m["base_pfn"] + nbits)
                or len(np.unique(pfns // 512)) != m["chunks"]):
            raise ValueError("guest counts disagree with the published bits")
        pieces = []
        for start, length, offset in self.regions[0]:
            lo = start // PAGE
            part = pfns[np.searchsorted(pfns, lo):np.searchsorted(pfns, lo + length // PAGE)]
            pieces.append(part - lo + (offset - self.backend["offset"]) // PAGE)
        indices = np.unique(np.concatenate(pieces))
        if len(indices) != len(pfns) or (indices.size and (indices[0] < 0 or indices[-1] >= self.pages)):
            raise ValueError("selected PFNs outside the node 0 RAMBlock or aliased")
        return data, indices

    def backed(self, indices):
        """SEEK_DATA sees shmem swap entries too. Never fault a sparse hole."""
        fd = self.sampler.files[0].fileno()
        offset = self.backend["offset"]
        pieces = []
        i = 0
        while i < len(indices):
            try:
                start = os.lseek(fd, offset + int(indices[i]) * PAGE, os.SEEK_DATA)
            except OSError as exc:
                if exc.errno == errno.ENXIO:
                    break
                raise
            end = os.lseek(fd, start, os.SEEK_HOLE)
            lo, hi = np.searchsorted(indices, [(start - offset) // PAGE, (end - offset) // PAGE])
            pieces.append(indices[lo:hi])
            i = hi
        return np.concatenate(pieces) if pieces else indices[:0]

    def digest(self, indices):
        digest = hashlib.sha256()
        fd = self.sampler.files[0].fileno()
        for run in np.split(indices, np.flatnonzero(np.diff(indices) != 1) + 1):
            for i in range(0, len(run), 256):
                length = min(len(run) - i, 256) * PAGE
                data = os.pread(fd, length, self.backend["offset"] + int(run[i]) * PAGE)
                if len(data) != length:
                    raise EOFError("short shmem data read")
                digest.update(data)
        return digest.hexdigest()

    def transfer(self, indices, target):
        start, cpu = time.monotonic_ns(), time.thread_time_ns()
        locations = self.locations(indices)
        missing = np.isin(locations, [-errno.ENOENT, -errno.EFAULT])
        refault = self.backed(indices[missing])
        self.fault_hva(refault)
        locations[np.searchsorted(indices, refault)] = self.locations(refault)
        holes = int(missing.sum()) - len(refault)
        before = residency(self.qemu.pid, self.sampler.starts) if target == 2 else None
        source = 0 if target == 2 else 2
        candidates = indices[locations == source]
        for i in range(0, len(candidates), BATCH):
            self.move_batch(candidates[i:i+BATCH], target)
        # Re-query exactly the selected backing. A VMA total alone cannot
        # tell whether these particular guest PFNs reached their homes.
        present = (locations == source) | (locations == target)
        placed = self.locations(indices[present]) == target
        at_target = indices[present][placed]
        moved = int(np.count_nonzero(placed & (locations[present] == source)))
        already = int(np.count_nonzero(locations == target))
        end = time.monotonic_ns()
        row = dict(start_ns=start, end_ns=end, wall_ns=end-start, cpu_ns=time.thread_time_ns()-cpu,
                   selected_pages=len(indices), sparse_pages=holes, refault_pages=len(refault),
                   attempted_pages=len(candidates), already_target_pages=already,
                   at_target_pages=len(at_target), moved_pages=moved,
                   failed_pages=len(indices)-holes-len(at_target))
        row["after"] = residency(self.qemu.pid, self.sampler.starts)
        row["after_ns"] = time.monotonic_ns()
        nodes = (row["after"] or {}).get("m0", {})
        row["verified"] = (not row["failed_pages"] and (target == 2 or not holes)
                           and nodes.get(str(target), -1) >= len(at_target) * PAGE)
        if target == 2:
            row["before"] = before
            row["verified"] &= bool(before and nodes.get("2", -1) - before["m0"]["2"] == moved * PAGE)
        return row, at_target

    def fixed(self):
        if self.sampler.kvm_stats:
            counters = kvm_counters(self.qemu.pid)
            if "error" in counters:
                raise RuntimeError(f"pf_fixed for VM {self.qemu.pid}: {counters['error']}")
            return counters["pf_fixed"]

    def depart(self, row):
        start, cpu = time.monotonic_ns(), time.thread_time_ns()
        self.qmp.call("stop")
        try:
            if self.qmp.call("query-status")["running"]:
                raise RuntimeError("VM still running at departure")
            if self.drop_ptes:
                self.drop_ptes()
            data, indices = self.bitmap(row)
            digest_ns = 0
            if self.verify_data:
                t = time.monotonic_ns()
                before = self.digest(indices)
                ro_gpa = row["guest"]["check_ro_gpa"]
                for gpa, size, offset in self.regions[0]:
                    if ro_gpa and gpa <= ro_gpa < gpa + size:
                        index = (offset - self.backend["offset"] + ro_gpa - gpa) // PAGE
                        if index not in indices:
                            raise ValueError("kernel rodata PFN missing from bitmap")
                        row["ro_index"] = index
                        row["ro_sha256"] = self.digest(np.array([index]))
                digest_ns = time.monotonic_ns() - t
            if self.align:
                self.align()
                self.align = None
            move, returned = self.transfer(indices, 2)
            if self.verify_data:
                t = time.monotonic_ns()
                move["sha256"] = self.digest(indices)
                move["digest_wall_ns"] = digest_ns + time.monotonic_ns() - t
                move["data_equal"] = move["sha256"] == before
            row["resume_pf_fixed"] = self.fixed()
        finally:
            self.qmp.call("cont")
        row.update(depart=move, pause_ns=time.monotonic_ns()-start, pause_cpu_ns=time.thread_time_ns()-cpu)
        (self.out / f"handoff-{row['idx']}.bin").write_bytes(data)
        return returned

    def promote(self, row, indices):
        try:
            cpu = time.thread_time_ns()
            os.sched_setaffinity(0, self.cpus)
            start = self.fixed()
            move, _ = self.transfer(indices, 0)
            end = self.fixed()
            if start is not None:
                row.update(return_pf_fixed=end - start, resume_to_return_pf_fixed=end - row["resume_pf_fixed"])
            row["return_done_ns"] = time.monotonic_ns()
            if "ro_index" in row:
                ro = row["ro_index"]
                move["ro_data_equal"] = (ro in indices and
                                         row["ro_sha256"] == self.digest(np.array([ro])))
            row["return"] = move
            if self.reserve:
                self.reserve(0)
            row["return_cpu_ns"] = time.thread_time_ns() - cpu
        except Exception as exc:
            self.error = exc

    def join(self):
        if self.worker is not None:
            self.worker.join()
            self.worker = None
            if self.error:
                raise self.error

    def boundary(self, idx, phase, now):
        if phase == "end" and idx in self.rows:
            self.rows[idx]["command_end_ns"] = now
        elif phase == "complete" or (phase == "start" and idx in self.rows):
            self.join()

    def release(self, idx, phase):
        if phase == "complete":
            self.qemu.stdin.write("go -1 complete\n")
            self.qemu.stdin.flush()
        elif phase == "start" and idx in self.rows:
            row = self.rows[idx]
            cpu = time.thread_time_ns()
            if self.reserve:
                self.reserve(row["guest"]["pages"])
            indices = self.depart(row)
            row["release_ns"] = time.monotonic_ns()
            self.qemu.stdin.write(f"go {idx} start\n")
            self.qemu.stdin.flush()
            self.worker = threading.Thread(target=self.promote, args=(row, indices), name="handoff-return")
            self.worker.start()
            row["depart_total_cpu_ns"] = time.thread_time_ns() - cpu

    def close(self):
        try:
            self.join()
        finally:
            self.qmp.close()

    def result(self, expected, demotions, out, policy):
        valid = list(self.rows) == expected == [d["idx"] for d in demotions]
        for idx, row in self.rows.items():
            down, up = row["depart"], row["return"]
            row["overlap_ns"] = max(0, min(row["command_end_ns"], up["end_ns"])
                                    - max(row["release_ns"], up["start_ns"]))
            valid &= (down["verified"] and up["verified"]
                      and up["at_target_pages"] == down["at_target_pages"])
            if self.verify_data:
                # The independent procfs reads follow the live snapshot. Report
                # their signed differences and allow 32 pages of sampling skew.
                zone = dict(present=0, managed=0, free=0)
                node = None
                for line in (out / f"zoneinfo-{idx}").read_text().splitlines():
                    words = line.split()
                    if words[:1] == ["Node"]:
                        node = int(words[1].rstrip(","))
                    elif node == 0 and words[:1] in (["present"], ["managed"]):
                        zone[words[0]] += int(words[1])
                    elif node == 0 and words[:2] == ["pages", "free"]:
                        zone["free"] += int(words[2])
                mem = {w[2]: int(w[3]) for line in (out / f"node0-{idx}").read_text().splitlines()
                       if (w := line.split()) and w[2] in ("MemTotal:", "MemFree:")}
                pages = row["guest"]["pages"]
                unmanaged = zone["present"] - zone["managed"]
                zone_delta = pages - (zone["present"] - zone["free"])
                mem_delta = pages - (unmanaged + (mem["MemTotal:"] - mem["MemFree:"]) // 4)
                row["accounting"] = dict(zone=zone, meminfo_kib=mem, zone_delta_pages=zone_delta,
                                         mem_delta_pages=mem_delta)
                valid &= (down["data_equal"] and ("ro_index" not in row or up["ro_data_equal"])
                          and zone["present"] == row["guest"]["ram_pages"]
                          and zone["managed"] * 4 == mem["MemTotal:"]
                          and max(abs(zone_delta), abs(mem_delta)) <= 32)
        return dict(policy=policy, flags=self.flags, events=list(self.rows.values()), valid=bool(valid))
