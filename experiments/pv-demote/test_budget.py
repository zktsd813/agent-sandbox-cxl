"""Exercise host budgets and large DISCARDs on the fleet daemon's Firecracker socket."""
import contextlib
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time

from fleetvm import HERE, control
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
def fleet(stack, binary):
    root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    ctl, log = root / "ctl", root / "fleet.log"
    daemon = subprocess.Popen([binary, "--control", ctl, "--log", log, "--account-ms", "50",
                               "--dram-budget-mib", "12", "--budget-low-mib", "2",
                               "--budget-chunk-mib", "2", "--budget-headroom-mib", "2"],
                              stderr=subprocess.PIPE)
    stack.callback(daemon.stderr.close)

    def rows(kind):
        lines = log.read_text().splitlines(keepends=True)
        complete = (json.loads(line) for line in lines if line.endswith("\n"))
        return [row for row in complete if row["kind"] == kind]

    try:
        assert select.select([daemon.stderr], [], [], 4)[0], "timed out waiting for daemon readiness"
        ready = daemon.stderr.readline()
        assert ready == b"pvcopyd-fleet: ready\n", ready
        yield root, rows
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
        with fleet(stack, binary) as (root, rows):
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
        assert counters == dict(budget_grants=5, budget_denies=5, budget_returns=3,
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


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else HERE / ".local/pvcopyd-fleet"
    run(binary)
    with contextlib.ExitStack() as stack, fleet(stack, binary) as (root, rows):
        sparse_sync(stack, root, rows)
        large_discard(stack, root, rows)
