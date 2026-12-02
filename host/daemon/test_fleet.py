"""Exercise the real SCM_RIGHTS control and Firecracker ingress using private memfds."""
import contextlib
import json
import mmap
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import tempfile
import unittest

from daemon_client import HERE, control
import fleetreport

PAGE = 4096
SPAN = 16 << 20
HEADER = struct.Struct("<IHHIIQ")
ENTRY = struct.Struct("<QQQ")
REPLY = struct.Struct("<IHHIIIIQQQ")
MAGIC = 0x50564350


def frame(op, seq, entries):
    return HEADER.pack(MAGIC, 1, op, seq, len(entries), 0) + b"".join(ENTRY.pack(*e) for e in entries)


def read_bytes(sock, n):
    data = bytearray()
    while len(data) < n:
        part = sock.recv(n-len(data))
        if not part:
            raise EOFError("lost PVCP reply")
        data.extend(part)
    return data


class FleetTest(unittest.TestCase):
    def test_snapshot_drain_reports_dense_residency_after_copy_and_discard(self):
        with contextlib.ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            sock = root/'ctl'
            binary = Path(os.environ.get("PVCOPYD_FLEET", HERE/".local/pvcopyd-fleet")).resolve()
            daemon = subprocess.Popen([binary, '--control', sock, '--log', root/'pv.jsonl',
                                       '--dram-budget-mib', '1'], stderr=subprocess.PIPE)
            stack.callback(daemon.stderr.close)
            stack.callback(daemon.wait, 15)
            stack.callback(daemon.terminate)
            self.assertTrue(select.select([daemon.stderr], [], [], 4)[0])
            self.assertEqual(daemon.stderr.readline(), b'pvcopyd-fleet: ready\n')
            fd = os.memfd_create('snapshot-drain')
            stack.callback(os.close, fd)
            os.ftruncate(fd, 8*PAGE)
            os.pwrite(fd, bytes(PAGE), 0)
            os.pwrite(fd, b'x'*PAGE, 2*PAGE)
            uds = root/'vm'
            high = 1 << 32
            control(sock, dict(op='register', vm='vm', guest=dict(transport='firecracker', uds_path=str(uds), port=9407),
                               regions=[dict(gpa=gpa, size=4*PAGE, fd=0, fd_offset=node*4*PAGE,
                                             node=node, backing='memfd') for node, gpa in enumerate((0, high))]), [fd])
            stream = stack.enter_context(socket.socket(socket.AF_UNIX))
            stream.settimeout(5)
            stream.connect(str(uds)+'_9407')
            for op, seq, entry in [(1, 1, (2*PAGE, high+2*PAGE, PAGE)), (2, 2, (2*PAGE, 0, PAGE))]:
                stream.sendall(frame(op, seq, [entry]))
                self.assertEqual(REPLY.unpack(read_bytes(stream, REPLY.size))[2:5], (0, seq, 1))
            receipt = control(sock, dict(op='unregister', vm='vm', snapshot_residency=True))
            self.assertEqual(receipt['resident'], '14')
            self.assertGreater(receipt['control_cpu_ns'], 0)
            self.assertEqual(os.pread(fd, PAGE, 6*PAGE), b'x'*PAGE)
            self.assertFalse((root/'vm_9407').exists())
            self.assertEqual(control(sock, dict(op='stats'))['vms'], {})
            def book(vm, pages):
                return control(sock, dict(op='disk_restore_dram', vm=vm, pages=pages))['pages']
            self.assertEqual(book('vm', 200), 200)
            self.assertEqual(book('other', 100), 56)
            book('vm', 0)
            self.assertEqual(book('vm', 250), 200)
            book('other', 0)
            book('vm', 0)

    def test_copy_and_populate_have_independent_byte_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "pvcopyd.jsonl"
            records = [dict(kind="request", bytes=2*PAGE, cpu_ns=0, t0_ns=1, t1_ns=2),
                       dict(kind="populate", bytes=PAGE, reuse_bytes=PAGE),
                       dict(kind="total", requests=1, bytes=2*PAGE)]
            log.write_text("".join(json.dumps(r) + "\n" for r in records))
            stats = log.with_name("daemon-stats.json")
            stats.write_text(json.dumps(dict(populate_bytes=PAGE, reuse_bytes=PAGE)))
            work = fleetreport.daemon_work(log, [], "shared")
            self.assertEqual((work["copy_bytes"], work["populate_bytes"], work["reuse_bytes"]),
                             (2*PAGE, PAGE, PAGE))

    def test_final_vcpu_exit_keeps_in_window_steps_and_exposes_full_coverage(self):
        edges = [dict(idx=idx, phase=phase, marker_ns=t, vcpu_run_ns={"7": ns})
                 for idx, phase, t, ns in [(-1, "ready", 10, 100), (0, "end", 20, 200),
                                          (0, "post-demote", 30, 230), (1, "end", 40, 400),
                                          (1, "post-demote", 50, None), (-1, "complete", 60, None)]]
        run = dict(vcpus=1, commands=[{"idx": 0}, {"idx": 1}], demotions=[{"idx": 0}, {"idx": 1}],
                   host_memory={"boundaries": edges})
        bounds = {(b["idx"], b["phase"]): b for b in edges}
        self.assertAlmostEqual(fleetreport.replay_cpu(run, bounds)["vcpu_replay_core_s"], 300e-9)
        windows, cost = fleetreport.step_cpu(run, end_at_last_command=True)
        self.assertEqual(windows, [(20, 30), (40, 50)])
        self.assertAlmostEqual(cost["vcpu_step_core_s"], 30e-9)
        self.assertAlmostEqual(cost["vcpu_step_replay_core_s"], 30e-9)
        self.assertIsNone(cost["vcpu_step_all_core_s"])
        self.assertEqual((cost["vcpu_step_sampled_intervals"], cost["demote_steps"]), (1, 2))
        bounds[1, "post-demote"]["vcpu_run_ns"]["7"] = 480
        _, cost = fleetreport.step_cpu(run, end_at_last_command=True)
        self.assertAlmostEqual(cost["vcpu_step_core_s"], 110e-9)
        self.assertAlmostEqual(cost["vcpu_step_replay_core_s"], 30e-9)
        bounds[1, "post-demote"]["vcpu_run_ns"] = {}
        bounds[1, "end"]["vcpu_run_ns"] = {}
        self.assertIsNone(fleetreport.replay_cpu(run, bounds)["vcpu_replay_core_s"])

    def test_mixed_regions_and_drain(self):
        with contextlib.ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            log = root / "requests.jsonl"
            sock = root / "ctl"
            binary = Path(os.environ.get("PVCOPYD_FLEET", HERE/".local/pvcopyd-fleet")).resolve()
            daemon = subprocess.Popen([binary,"--control",sock,"--log",log,
                                       "--quantum-kib","4","--reuse-populated","--priority"], stderr=subprocess.PIPE)
            stack.callback(daemon.stderr.close)
            stack.callback(daemon.wait, 15)
            stack.callback(daemon.terminate)
            self.assertTrue(select.select([daemon.stderr], [], [], 4)[0], "daemon readiness")
            self.assertEqual(daemon.stderr.readline(), b"pvcopyd-fleet: ready\n")
            self.assertEqual(len(list(Path(f"/proc/{daemon.pid}/task").iterdir())), 2)
            fd = os.memfd_create("fleet-pool")
            stack.callback(os.close, fd)
            os.ftruncate(fd, 6*SPAN)
            pool = stack.enter_context(mmap.mmap(fd, 6*SPAN))
            guests = []
            for i in range(3):
                name = str(i)
                lo = i*2*SPAN
                source = bytes([19+i]) * SPAN
                pool[lo:lo+SPAN] = source
                uds = root / name
                req = dict(op="register", vm=name, guest=dict(transport="firecracker",uds_path=str(uds),port=9407),
                           regions=[dict(gpa=g, size=SPAN, fd=0, fd_offset=lo+g, node=n, backing="memfd")
                                    for n,g in enumerate((0,SPAN))])
                control(sock, req, [fd])
                stream = stack.enter_context(socket.socket(socket.AF_UNIX))
                stream.settimeout(10)
                stream.connect(str(uds)+"_9407")
                guests.append(stream)
            with self.assertRaisesRegex(ValueError, "EEXIST"):
                control(sock, {**req, "vm":"alias"}, [fd])
            for op, pages in (("set",37),("clear",0),("headroom",123)):
                control(sock, dict(op=op,vm="0",node=1,pages=pages))
                nodes = control(sock,dict(op="get",vm="0"))["nodes"]
                self.assertEqual(nodes[1]["pages"],pages)
            guests[0].sendall(frame(3,7,[(100,20,500),(200,25,500)]))
            reply = REPLY.unpack(read_bytes(guests[0],REPLY.size))
            self.assertEqual(reply[2:5],(0,7,2))
            sync = read_bytes(guests[0],2*ENTRY.size)
            self.assertEqual(ENTRY.unpack_from(sync,ENTRY.size),(102,1,25))
            # Valid first entry plus a tail aimed at the next VM's fd slice. Entire frame must be rejected.
            guests[0].sendall(frame(1,8,[(0,SPAN,PAGE),(0,2*SPAN,PAGE)]))
            self.assertEqual(REPLY.unpack(read_bytes(guests[0], REPLY.size))[2:5], (1,8,0))
            self.assertEqual(pool[SPAN:SPAN+PAGE], bytes(PAGE))
            control(sock, dict(op="deadline",vm="2",at_ns=1))
            request = frame(1,9,[(i,SPAN+i,PAGE) for i in range(0,SPAN,PAGE)])
            for guest in guests:
                guest.sendall(request)
            admission = control(sock,dict(op="stats"))
            self.assertEqual(admission["vms"]["0"]["pending"],1)
            # The VM is quiesced. Don't read its reply until AFTER the drain ack.
            drained = control(sock, dict(op="unregister",vm="0"))["stats"]
            self.assertEqual((drained["copy_bytes"],drained["pending"]),(SPAN,0))
            self.assertFalse((root/"0_9407").exists())
            with self.assertRaisesRegex(ValueError, "ENOENT"):
                control(sock,dict(op="stats",vm="0"))
            for i, guest in enumerate(guests):
                reply = REPLY.unpack(read_bytes(guest,REPLY.size))
                self.assertEqual(reply[2:5],(0,9,SPAN//PAGE))
                lo = i*2*SPAN
                self.assertEqual(pool[lo+SPAN:lo+2*SPAN], bytes([19+i])*SPAN)
            mixed = control(sock, dict(op="stats"))
            self.assertGreater(mixed["mixed_rounds"],0)
            self.assertGreater(mixed["vms"]["2"]["urgent_quanta"],0)
            # A reused destination incurs no new populate until DISCARD invalidates it.
            def one(op, entry):
                guests[1].sendall(frame(op,10,[entry]))
                self.assertEqual(REPLY.unpack(read_bytes(guests[1],REPLY.size))[2],0)
            one(1,(0,SPAN,PAGE))
            one(2,(SPAN,0,PAGE))
            self.assertEqual(pool[3*SPAN:3*SPAN+PAGE],bytes(PAGE))
            one(1,(0,SPAN,PAGE))
            self.assertEqual(pool[3*SPAN:3*SPAN+PAGE],bytes([20])*PAGE)
            one_stats = control(sock,dict(op="stats",vm="1"))["stats"]
            self.assertEqual((one_stats["reuse_bytes"],one_stats["populate_bytes"]),(PAGE,SPAN+PAGE))
            # A partial frame receives no admission credit at unregister.
            guests[1].sendall(request[:HEADER.size+8])
            for name in ("1","2"):
                self.assertEqual(control(sock,dict(op="unregister",vm=name))["stats"]["pending"],0)
            control(sock,req,[fd])
            control(sock,dict(op="unregister",vm=req["vm"]))
            print(json.dumps(dict(pending_at_unregister=admission["vms"]["0"]["pending"],
                                  drained_copy_bytes=drained["copy_bytes"], max_waiting_vms=mixed["max_waiting_vms"],
                                  mixed_cpu_rounds=mixed["mixed_rounds"], reused_bytes=one_stats["reuse_bytes"])))


if __name__ == "__main__":
    unittest.main()
