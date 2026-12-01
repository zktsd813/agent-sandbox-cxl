"""Run a host-budget scenario over the real fleet daemon's Firecracker socket."""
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
from test_fleet import ENTRY, HEADER, MAGIC, PAGE, REPLY, read_bytes

MIB = 1 << 20
PAGES = MIB // PAGE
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


def run(binary):
    with contextlib.ExitStack() as stack:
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

        def snapshot(**vms):
            reported = {vm: mib*PAGES for vm, mib in vms.items()}
            row = wait_for(lambda: next((r for r in rows("budget") if r["vms"] == reported), None))
            assert row["budget_pages"] == 12*PAGES and row["granted_pages"] == sum(reported.values()), row
            print(json.dumps(row))
            return row["t_ns"]

        try:
            assert select.select([daemon.stderr], [], [], 4)[0], "timed out waiting for daemon readiness"
            ready = daemon.stderr.readline()
            assert ready == b"pvcopyd-fleet: ready\n", ready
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
        finally:
            daemon.terminate()
            try:
                daemon.wait(5)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait()
                raise

        assert daemon.returncode == 0, daemon.returncode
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


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else HERE / ".local/pvcopyd-fleet")
