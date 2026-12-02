"""Exercise host budgets and large DISCARDs on the fleet daemon's Firecracker socket."""
import contextlib
import json
import os
from pathlib import Path
import select
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

from daemon_client import HERE, control
from test_fleet import ENTRY, HEADER, MAGIC, PAGE, REPLY, frame, read_bytes

MIB = 1 << 20
PAGES = MIB // PAGE
PVCP_DISCARD = 2
PVCP_SYNC = 3
PVCP_SYNC_F_RETURN = 1


def wait_for(predicate):
    end = time.monotonic() + 4
    while time.monotonic() < end:
        if result := predicate():
            return result
        time.sleep(.01)
    raise AssertionError("timed out waiting for fleet daemon")


def open_guest(stack, root, vm):
    stream = stack.enter_context(socket.socket(socket.AF_UNIX))
    stream.settimeout(3)
    stream.connect(str(root / f"{vm}_9407"))
    return stream


def register(stack, root, vm):
    fd = os.memfd_create(f"guest-{vm}")
    try:
        os.ftruncate(fd, 13*MIB)
        regions = [dict(gpa=gpa, size=size, fd=0, fd_offset=gpa, node=node, backing="memfd")
                   for gpa, size, node in [(0, 12*MIB, 0), (12*MIB, MIB, 1)]]
        control(root / "ctl", dict(op="register", vm=vm, regions=regions,
                 guest=dict(transport="firecracker", uds_path=str(root / vm), port=9407)), [fd])
    finally:
        os.close(fd)
    return open_guest(stack, root, vm)


def sync(guest, seq, free, held, expected, flags=0):
    guest.sendall(HEADER.pack(MAGIC, 1, PVCP_SYNC, seq, 2, flags)
                  + ENTRY.pack(free*PAGES, held*PAGES, 12*PAGES) + ENTRY.pack(50, 7, PAGES))
    reply = REPLY.unpack(read_bytes(guest, REPLY.size))
    assert reply[:5] == (MAGIC, 1, 0, seq, 2), reply
    node0, node1 = ENTRY.iter_unpack(read_bytes(guest, 2*ENTRY.size))
    assert node0 == (expected*PAGES, 1, held*PAGES), (seq, node0)
    assert node1 == (23, 1, 7), (seq, node1)


@contextlib.contextmanager
def fleet(stack, binary, account=None, starve="0"):
    root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    ctl, log = root / "ctl", root / "fleet.log"
    daemon = subprocess.Popen([binary, "--control", ctl, "--log", log, "--account-ms", "50",
                               "--dram-budget-mib", "12", "--budget-low-mib", "2",
                               "--budget-chunk-mib", "2", "--budget-headroom-mib", "2"]
                              + ([] if starve is None else ["--budget-starve-mib", starve]),
                              stderr=subprocess.PIPE,
                              env=None if account is None else dict(os.environ, PVCP_BUDGET_ACCOUNT=account))
    stack.callback(daemon.stderr.close)

    def rows(kind):
        lines = log.read_text().splitlines(keepends=True)
        complete = (json.loads(line) for line in lines if line.endswith("\n"))
        return [row for row in complete if row["kind"] == kind]

    try:
        assert select.select([daemon.stderr], [], [], 4)[0], "timed out waiting for daemon readiness"
        ready = daemon.stderr.readline()
        assert ready == b"pvcopyd-fleet: ready\n", ready
        yield root, rows, daemon
    finally:
        daemon.terminate()
        try:
            daemon.wait(5)
        except subprocess.TimeoutExpired:
            daemon.kill()
            daemon.wait()
            raise
    assert daemon.returncode == 0, daemon.returncode


def run(binary):
    with contextlib.ExitStack() as stack:
        with fleet(stack, binary) as (root, rows, _):
            ctl = root / "ctl"

            def snapshot(**vms):
                reported = {vm: mib*PAGES for vm, mib in vms.items()}
                row = wait_for(lambda: next((r for r in rows("budget") if r["vms"] == reported), None))
                assert row["budget_pages"] == 12*PAGES and row["granted_pages"] == sum(reported.values()), row
                print(json.dumps(row))
                return row["t_ns"]

            a = register(stack, root, "a")
            control(ctl, dict(op="set", vm="a", node=0, pages=17))
            control(ctl, dict(op="set", vm="a", node=1, pages=23))
            sync(a, 1, 10, 0, 8)     # start return leaves 2 MiB free
            sync(a, 2, 2, 8, 8)      # at the low threshold, keep the target

            b = register(stack, root, "b")
            control(ctl, dict(op="set", vm="b", node=1, pages=23))
            sync(b, 3, 10, 0, 8)     # registration temporarily overshoots by 4 MiB
            sync(b, 4, 2, 8, 8)
            sync(a, 5, 1, 8, 6)      # two 2 MiB chunks on two syncs
            sync(a, 6, 1, 6, 4)
            sync(b, 7, 1, 8, 8)      # A's last chunk is still pending
            sync(a, 8, 1, 4, 4)      # the two VMs now report all 12 MiB in use
            sync(a, 9, 1, 4, 4)
            sync(a, 10, 6, 4, 8, flags=PVCP_SYNC_F_RETURN)
            sync(b, 11, 1, 8, 8)     # A has asked to return but still holds the grant
            sync(a, 12, 2, 8, 8)
            sync(b, 13, 1, 8, 6)     # A's reported return makes room for B
            sync(b, 14, 3, 6, 6)
            sync(a, 15, 1, 8, 6)
            sync(a, 16, 3, 6, 6)
            a.close()
            a = open_guest(stack, root, "a")
            sync(a, 17, 3, 6, 6)     # a new connection keeps the same VM life
            sync(b, 18, 1, 6, 6)
            first = snapshot(a=6, b=6)

            control(ctl, dict(op="unregister", vm="a"))
            sync(b, 19, 1, 6, 4)     # unregister releases A's remaining grant
            sync(b, 20, 3, 4, 4)
            assert snapshot(b=8) - first >= 900_000_000
            assert rows("account")
        returns = rows("budget_return")
        assert [(r["seq"], r.get("start"), r.get("overshoot_pages")) for r in returns] == [
            (1, True, 0), (3, True, 4*PAGES), (10, None, None)]
        grants = rows("budget_grant")
        assert [r["seq"] for r in grants] == [5, 6, 13, 15, 19]
        denies = rows("budget_deny")
        for vm in ("a", "b"):
            times = [row["t_ns"] for row in denies if row["vm"] == vm]
            assert times and all(t1-t0 >= 100_000_000 for t0, t1 in zip(times, times[1:])), denies
        total, = rows("daemon_total")
        counters = {k: v for k, v in total.items() if k.startswith("budget_")}
        assert counters == dict(budget_grants=5, budget_denies=5, budget_returns=3, budget_starved_grants=0,
                                budget_over_max_pages=4*PAGES), counters
        print(f"Start and explicit returns at syncs {[r['seq'] for r in returns]}")
        print(f"Chunk grants at syncs {[r['seq'] for r in grants]}")
        print(f"Rate-limited deny logs at syncs {[r['seq'] for r in denies]}")
        print(json.dumps(dict(kind="daemon_total", **counters)))


def sparse_sync(stack, root, rows):
    ctl = root / "ctl"
    a, b = (register(stack, root, vm) for vm in ("a", "b"))
    for vm in ("a", "b"):
        control(ctl, dict(op="set", vm=vm, node=1, pages=23))

    def account(granted, pending):
        info = control(ctl, dict(op="stats"))
        got = info["granted_pages"], info["pending_pages"]
        assert got == (granted*PAGES, pending*PAGES), (granted, pending, got)

    sync(b, 101, 10, 0, 8)
    sync(b, 102, 1, 8, 6)
    sync(b, 103, 3, 6, 6)
    sync(a, 104, 10, 0, 8)
    sync(a, 105, 1, 8, 6)
    account(10, 2)
    sync(b, 106, 1, 6, 6)  # A's unreported 2 MiB consume all remaining capacity.
    time.sleep(1)
    account(10, 2)
    assert any((row["granted_pages"], row["pending_pages"]) == (10*PAGES, 2*PAGES)
               for row in rows("budget"))

    sync(a, 107, 3, 7, 6)  # Heartbeat reports that A took 1 MiB of the grant.
    account(11, 1)
    sync(a, 108, 3, 7, 8, flags=PVCP_SYNC_F_RETURN)
    account(11, 0)         # A cancels unused capacity immediately.
    sync(b, 109, 1, 6, 6)  # A still holds the reported pages.
    sync(a, 110, 2, 8, 8)
    account(10, 0)
    sync(b, 111, 1, 6, 4)
    account(10, 2)
    control(ctl, dict(op="unregister", vm="b"))
    account(4, 0)          # Exit frees both reported and pending pages.
    control(ctl, dict(op="unregister", vm="a"))
    account(0, 0)
    print("Sparse SYNC (granted, pending) MiB: (10, 2) through silence, (11, 1) at heartbeat, "
          "(11, 0) on return request, (10, 0) after return report, (0, 0) after exit")


def large_discard(stack, root, rows):
    fd = os.memfd_create("large-discard")
    stack.callback(os.close, fd)
    chunk = 2*MIB
    first, end = chunk, chunk + 256*MIB
    split = 130*MIB
    size = end + PAGE
    os.ftruncate(fd, size)
    os.posix_fallocate(fd, first, end-first)
    guard = b"\xb7" * PAGE
    os.pwrite(fd, guard, first-PAGE)
    os.pwrite(fd, guard, end)
    os.pwrite(fd, guard, first)
    os.pwrite(fd, guard, end-PAGE)
    regions = [dict(gpa=offset, size=length, fd=0, fd_offset=offset, node=node, backing="memfd")
               for node, (offset, length) in enumerate([(0, split), (split, size-split)])]
    control(root / "ctl", dict(op="register", vm="discard", regions=regions,
            guest=dict(transport="firecracker", uds_path=str(root / "discard"), port=9407)), [fd])
    guest = open_guest(stack, root, "discard")

    def discard(seq, entries, runs):
        guest.sendall(frame(PVCP_DISCARD, seq, entries))
        reply = REPLY.unpack(read_bytes(guest, REPLY.size))
        bytes_punched = sum(length for _, _, length in entries)
        assert reply[:5] == (MAGIC, 1, 0, seq, len(entries)) and reply[-1] == bytes_punched, reply
        row, = (row for row in rows("discard") if row["seq"] == seq)
        assert (row["bytes"], row["ranges_before"], row["ranges_after"], row["ranges"]) == (
            bytes_punched, len(entries), runs, runs), row
        assert 0 < row["punch_cpu_ns"] <= row["cpu_ns"] and row["discard_ns"] <= row["wall_ns"], row
        print(json.dumps(row))

    assert os.fstat(fd).st_blocks*512 == 256*MIB + 2*PAGE
    guest.sendall(frame(PVCP_DISCARD, 3, [(first, 0, PAGE), (first, 0, PAGE)]))
    assert REPLY.unpack(read_bytes(guest, REPLY.size))[:5] == (MAGIC, 1, 1, 3, 0)
    assert os.pread(fd, PAGE, first) == guard
    discard(1, [(offset, 0, chunk) for offset in range(first, end, chunk)], 1)
    assert os.fstat(fd).st_blocks*512 == 2*PAGE and os.fstat(fd).st_size == size
    assert os.pread(fd, PAGE, first) == os.pread(fd, PAGE, end-PAGE) == bytes(PAGE)
    assert os.pread(fd, PAGE, first-PAGE) == os.pread(fd, PAGE, end) == guard

    # Unsorted ranges coalesce on their own side of a live page. The two
    # runs cross scheduler slices because the first exceeds the quantum.
    gap = first+chunk
    for offset in (first, first+PAGE, gap, gap+PAGE):
        os.pwrite(fd, guard, offset)
    discard(2, [(gap+PAGE, 0, PAGE), (first+PAGE, 0, chunk-PAGE), (first, 0, PAGE)], 2)
    assert os.pread(fd, 2*PAGE, first) == bytes(2*PAGE)
    assert os.pread(fd, 2*PAGE, gap) == guard + bytes(PAGE)


def register_memory(stack, root, vm, node0, node1):
    fd = os.memfd_create(vm)
    stack.callback(os.close, fd)
    os.ftruncate(fd, node0+node1)
    regions = [dict(gpa=gpa, size=size, fd=0, fd_offset=gpa, node=node, backing="memfd")
               for gpa, size, node in ((0, node0, 0), (node0, node1, 1))]
    control(root / "ctl", dict(op="register", vm=vm, regions=regions,
            guest=dict(transport="firecracker", uds_path=str(root / vm), port=9407)), [fd])
    return fd


@contextlib.contextmanager
def stopped(daemon):
    daemon.send_signal(signal.SIGSTOP)
    try:
        os.waitid(os.P_PID, daemon.pid, os.WSTOPPED)
        yield
    finally:
        daemon.send_signal(signal.SIGCONT)


def discard_burst(binary, measure_only=False):
    with contextlib.ExitStack() as stack, fleet(stack, binary, account="guest") as (root, rows, daemon):
        trials, depth, size = 12, 6, 4*MIB
        guests = []
        for i in range(5):
            vm = f"burst{i}"
            fd = register_memory(stack, root, vm, 12*MIB, depth*size)
            guests.append((fd, open_guest(stack, root, vm)))
        fd = register_memory(stack, root, "fast", 12*MIB, MIB)
        copy = open_guest(stack, root, "fast")
        report = open_guest(stack, root, "fast")
        source = b"\xa4" * PAGE
        populated = b"\xa5" * (depth*size)
        os.pwrite(fd, source, 0)
        control(root / "ctl", dict(op="set", vm="fast", node=1, pages=23))
        sync(report, 1, 2, 8, 8)
        resumed = []
        for trial in range(1, trials+1):
            extent = PAGE if trial % 2 else size
            burst = b"".join(frame(PVCP_DISCARD, trial*depth+i,
                                   [(12*MIB+i*size+j, 0, extent) for j in range(0, size, extent)])
                             for i in range(depth))
            for backing, _ in guests:
                assert os.pwrite(backing, populated, 12*MIB) == len(populated)
            # Put the full burst on the real sockets before the first epoll round.
            with stopped(daemon):
                for _, guest in guests:
                    guest.sendall(burst)
                copy.sendall(frame(1, trial, [(0, 12*MIB, PAGE)]))
                report.sendall(frame(PVCP_SYNC, trial+1, [(2*PAGES, 8*PAGES, 12*PAGES), (50, 7, PAGES)]))
                resumed.append(time.monotonic_ns())
            for seq, guest, count in [(trial, copy, 1), (trial+1, report, 2)]:
                reply = REPLY.unpack(read_bytes(guest, REPLY.size))
                if guest is report:
                    assert ENTRY.unpack(read_bytes(guest, ENTRY.size)) == (8*PAGES, 1, 8*PAGES)
                    assert ENTRY.unpack(read_bytes(guest, ENTRY.size)) == (23, 1, 7)
                assert reply[:5] == (MAGIC, 1, 0, seq, count), reply
            assert os.pread(fd, PAGE, 12*MIB) == source
            for _, guest in guests:
                for i in range(depth):
                    reply = REPLY.unpack(read_bytes(guest, REPLY.size))
                    assert reply[:5] == (MAGIC, 1, 0, trial*depth+i, size//extent) and reply[-1] == size, reply

        discards = rows("discard")
        for kind in ("request", "sync"):
            fast = [r for r in rows(kind) if kind == "request" or r["seq"] != 1]
            waits = [row["queue_wait_ns"] for row in fast]
            done = [row["t1_ns"]-start for row, start in zip(fast, resumed)]
            ahead = sum(row["t1_ns"] < min(d["t1_ns"] for d in discards if d["seq"] == trial*depth)
                        for trial, row in enumerate(fast, 1))
            assert len(waits) == trials
            print(f"{kind}: queue median {statistics.median(waits)/1e6:.3f} ms, max {max(waits)/1e6:.3f} ms; "
                  f"host completion from burst median {statistics.median(done)/1e6:.3f} ms, "
                  f"max {max(done)/1e6:.3f} ms; ahead of first DISCARD in {ahead}/{trials} bursts")
            if not measure_only:
                assert statistics.median(waits) < 5_000_000 and ahead >= trials-1


def backed_budget(binary, account):
    with contextlib.ExitStack() as stack, fleet(stack, binary, account=account) as (root, rows, daemon):
        a_fd = register_memory(stack, root, "a", 12*MIB, 2*MIB)
        b_fd = register_memory(stack, root, "b", 12*MIB, 2*MIB)
        a, b = (open_guest(stack, root, vm) for vm in ("a", "b"))
        for vm in ("a", "b"):
            control(root / "ctl", dict(op="set", vm=vm, node=1, pages=23))
        for fd, offset, length in [(a_fd, 0, 2*MIB), (a_fd, 8*MIB, 3*MIB), (b_fd, 0, 3*MIB),
                                   (a_fd, 12*MIB, 2*MIB), (b_fd, 12*MIB, 2*MIB)]:
            assert os.pwrite(fd, b"\xa5" * length, offset) == length
        os.lseek(a_fd, PAGE, os.SEEK_SET)

        def snapshot(granted, backed, charge):
            expected = (granted*PAGES, backed*PAGES, charge*PAGES, 12*PAGES)
            fields = ("granted_pages", "backed_pages", "charge_pages", "budget_pages")
            row = wait_for(lambda: next((r for r in rows("budget") if tuple(r[k] for k in fields) == expected), None))
            assert row["overshoot_pages"] == max(0, charge-12)*PAGES, row
            assert row["backed_overshoot_pages"] == max(0, backed-12)*PAGES, row
            print(json.dumps(row))

        sync(a, 1, 3, 4, 5)
        sync(b, 2, 1, 6, 6)
        snapshot(14, 8, 12 if account == "backed" else 14)
        assert os.lseek(a_fd, 0, os.SEEK_CUR) == PAGE
        sync(a, 3, 1, 4, 2 if account == "backed" else 5)
        # A's pending chunk occupies the 2 MiB left by the 10 MiB charge.
        sync(b, 4, 1, 6, 6)
        denied, = (row for row in rows("budget_deny") if row["seq"] == 4)
        if account == "guest":
            return
        assert (denied["backed_pages"], denied["charge_pages"]) == (8*PAGES, 10*PAGES), denied
        assert control(root / "ctl", dict(op="stats"))["pending_pages"] == 2*PAGES

        # A deflates to its target. The chunk moves from pending to reported free.
        sync(a, 5, 3, 2, 2)
        assert control(root / "ctl", dict(op="stats"))["pending_pages"] == 0
        sync(b, 6, 1, 6, 6)  # The charge is now 12 MiB, leaving no room for growth.

        discard = open_guest(stack, root, "a")
        with stopped(daemon):
            discard.sendall(frame(PVCP_DISCARD, 7, [(0, 0, 4*MIB)]))
            a.sendall(HEADER.pack(MAGIC, 1, PVCP_SYNC, 8, 2, PVCP_SYNC_F_RETURN)
                      + ENTRY.pack(3*PAGES, 2*PAGES, 12*PAGES) + ENTRY.pack(50, 7, PAGES))
        assert REPLY.unpack(read_bytes(a, REPLY.size))[:5] == (MAGIC, 1, 0, 8, 2)
        assert ENTRY.unpack(read_bytes(a, ENTRY.size)) == (3*PAGES, 1, 2*PAGES)
        read_bytes(a, ENTRY.size)
        assert REPLY.unpack(read_bytes(discard, REPLY.size))[:5] == (MAGIC, 1, 0, 7, 1)
        report, = (row for row in rows("sync") if row["seq"] == 8)
        returned, = (row for row in rows("budget_return") if row["seq"] == 8)
        punched, = rows("discard")
        assert report["t1_ns"] < punched["t1_ns"]
        assert (returned["backed_pages"], returned["charge_pages"]) == (8*PAGES, 12*PAGES), returned

        # The 4 MiB punch removed 2 MiB of backing, leaving room for exactly one chunk.
        sync(b, 9, 1, 6, 4)
        grant, = (row for row in rows("budget_grant") if row["seq"] == 9)
        assert (grant["backed_pages"], grant["charge_pages"]) == (6*PAGES, 10*PAGES), grant
        assert os.pwrite(a_fd, b"\xa5" * (12*MIB), 0) == 12*MIB
        snapshot(16, 15, 19)


def starved(binary):
    """Over budget, a VM whose CXL node is nearly full still gets a DRAM chunk (default threshold)."""
    with contextlib.ExitStack() as stack:
        with fleet(stack, binary, starve=None) as (root, rows, _):
            ctl = root / "ctl"
            a = register(stack, root, "a")
            control(ctl, dict(op="set", vm="a", node=0, pages=17))
            control(ctl, dict(op="set", vm="a", node=1, pages=23))
            sync(a, 1, 10, 0, 8)
            b = register(stack, root, "b")
            control(ctl, dict(op="set", vm="b", node=1, pages=23))
            sync(b, 2, 10, 0, 8)
            sync(b, 3, 2, 8, 8)      # B's start return is reported; the budget is back under 12 MiB
            sync(a, 4, 1, 8, 6)
            sync(a, 5, 1, 6, 4)      # A now holds the rest of the budget
            sync(b, 6, 1, 8, 6)      # B is over budget, but its CXL node has 57 pages of room
        starved_rows = rows("budget_starved_grant")
        assert [(r["seq"], r["node1_room_pages"]) for r in starved_rows] == [(6, 57)], starved_rows
        assert not rows("budget_deny"), rows("budget_deny")
        total, = rows("daemon_total")
        assert total["budget_starved_grants"] == 1, total
        print(f"Starved grant at sync 6 with {starved_rows[0]['node1_room_pages']} CXL pages of room")


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else HERE / ".local/pvcopyd-fleet"
    if "--measure-burst" in sys.argv:
        discard_burst(binary, measure_only=True)
    else:
        run(binary)
        starved(binary)
        with contextlib.ExitStack() as stack, fleet(stack, binary) as (root, rows, _):
            sparse_sync(stack, root, rows)
            large_discard(stack, root, rows)
        discard_burst(binary)
        for account in ("guest", "backed"):
            backed_budget(binary, account)
