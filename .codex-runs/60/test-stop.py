"""Run the production two-host controller and host-agent wire paths with socket-backed VMMs."""
from contextlib import ExitStack, nullcontext
import io
import json
import os
from pathlib import Path
import shlex
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'implementation/virtual_machine'), str(ROOT / 'harness/trace-replay'),
                str(ROOT / 'experiments/pv-demote')]
import e2_host
import experiment
import fleetvm
import policy_compare

PAYLOAD = bytes(range(256)) * 1024


class SocketWorker(e2_host.Worker):
    def __init__(self, vm, role, standby):
        self.vm, self.role = vm, role
        self.resident, self.endpoint = socket.socketpair()
        self.listener = None
        self.phases = []
        self.schedstat = {}
        self.proc = SimpleNamespace(pid=os.getpid())
        self.epoch = 1 if not standby else 0
        self.running = not standby
        self.thread = threading.Thread(target=self.vmm_loop)
        self.thread.start()

    def vmm_loop(self):
        while code := self.endpoint.recv(1):
            if code == b'\x09':
                assert self.running
                self.epoch += 1
                self.running = False
                now = time.monotonic_ns()
                self.phases.append(dict(event='E2_EXPORT', data=dict(epoch=self.epoch, paused_ns=now,
                                                                     pause_request_ns=now, packet_ready_ns=now)))
                packet = bytes([self.vm, self.epoch]) + PAYLOAD
                self.endpoint.sendall(struct.pack('<QQ', 0, len(packet)) + packet)
            elif code == b'\x0a':
                size, = struct.unpack('<I', e2_host.exact(self.endpoint, 4))
                packet = e2_host.exact(self.endpoint, size)
                assert not self.running and packet[0] == self.vm and packet[1] > self.epoch
                assert packet[2:] == PAYLOAD
                self.running, self.epoch = True, packet[1]
                now = time.monotonic_ns()
                self.phases.append(dict(event='E2_IMPORT', data=dict(epoch=self.epoch, resume_request_ns=now,
                                                                     resumed_ns=now, import_start_ns=now)))
                self.endpoint.sendall(struct.pack('<QQ', 0, 1))
            else:
                raise ValueError(code)

    def action(self, name):
        assert name == 'EptAdoptRetire'

    def close(self):
        self.resident.close()
        self.thread.join(2)
        self.endpoint.close()


class SocketHost(e2_host.Host):
    def __init__(self, args, short):
        self.workers = {}
        self.tuned = False

    def call(self, op, vm=0, role='A', **args):
        if op == 'boot':
            self.workers[vm, role] = SocketWorker(vm, role, args['standby'])
            return 'E2_READY 6.12.119 0-1'
        if op == 'evidence':
            return {f'{vm}-{role}': w.phases for (vm, role), w in self.workers.items()}
        if op in ('listen', 'send_to_peer', 'receive_from_peer', 'send', 'receive'):
            return super().call(op, vm, role, **args)
        if op == 'serial':
            assert self.workers[vm, role].running
            if args['name'] == 'demote':
                return dict(rc=0, demote=dict(host_cpu_ns=0))
            return dict(result=0, cpu_ns=1)
        if op in ('dram', 'free', 'finish'): return 1 << 22
        if op == 'reserve': return True
        if op in ('pause', 'resume', 'action', 'bitmap', 'seal'): return {}
        if op == 'stats':
            return dict.fromkeys(('fc_cpu_s', 'daemon_cpu_s', 'host_runner_cpu_s', 'allocated_core_busy_s'), 0)
        raise ValueError(op)

    def close(self):
        for w in self.workers.values():
            w.close()


class LocalAgent(experiment.FCHost):
    def __init__(self, argv, log):
        args = shlex.split(argv[-1]) if 'ssh' in argv else list(argv)
        start = next(i for i,arg in enumerate(args) if arg.endswith('/e2_host.py'))
        super().__init__([sys.executable, '-B', __file__, '--agent', *args[start+1:]], log)


class StopTest(unittest.TestCase):
    def test_round_trip(self):
        for link in ('direct', 'controller'):
            with self.subTest(link=link), tempfile.TemporaryDirectory() as tmp, patch.object(experiment, 'FCHost', LocalAgent), patch.object(os, 'setpriority'):
                root = Path(tmp)
                trace = root / 'trace'
                trace.write_text(json.dumps([dict(vm=0, at_s=0, heavy=True, command='true')] * 2))
                experiment.fc_experiment(['--stage', 'two-host', '--vms', '2', '--bundle', tmp, '--out', tmp,
                    '--peer-bundle', tmp, '--peer-out', tmp, '--idle-seconds', '0', '--engine', 'cpu',
                    '--policy', 'alternate', '--trace', str(trace), '--handoff-link', link,
                    '--handoff-address-a', '127.0.0.1', '--handoff-address-b', '127.0.0.1'])
                run = policy_compare.load(root)
                self.assertEqual([(h['source'],h['dest']) for h in run['hand']], [('A','B'),('B','A')])
                self.assertEqual(run['res']['owners']['0'], 'A')
                if link == 'direct':
                    from contextlib import redirect_stdout
                    out = io.StringIO()
                    with redirect_stdout(out):
                        policy_compare.phase_table(run)
                    for field in ('2 direct hops', 'export_tail_to_send', 'packet_to_fc_import', 'clock_probe_rtt'):
                        self.assertIn(field, out.getvalue())
                    for h in run['hand']:
                        edge = h['direct_link']
                        self.assertLessEqual(edge['offset_low_ns'], 0)
                        self.assertGreaterEqual(edge['offset_high_ns'], 0)

    def test_parked_daemon(self):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            ctl, uds = root/'ctl', root/'vsock'
            daemon = subprocess.Popen([os.environ['E2_FLEET_BIN'], '--control', ctl, '--engine', 'cpu'],
                                      stdout=subprocess.DEVNULL)
            stack.callback(daemon.wait, 10)
            stack.callback(daemon.terminate)
            e2_host.wait_socket(daemon, ctl)
            fd = os.memfd_create('stop-test')
            gate = os.eventfd(0, os.EFD_NONBLOCK)
            stack.callback(os.close,fd)
            stack.callback(os.close,gate)
            os.ftruncate(fd, 4096)
            fleetvm.control(ctl, dict(op='register', vm='test', parked=True, e2pool=True,
                guest=dict(transport='firecracker',uds_path=str(uds),port=9407),
                regions=[dict(fd=0,fd_offset=0,gpa=0,size=4096,backing='memfd',node=0)]), [fd,gate])
            with socket.socket(socket.AF_UNIX) as early:
                early.settimeout(3)
                early.connect(str(uds)+'_9407')
                self.assertEqual(early.recv(1),b'')
            os.eventfd_write(gate, 1)
            with socket.socket(socket.AF_UNIX) as guest:
                guest.settimeout(3)
                guest.connect(str(uds)+'_9407')
                guest.sendall(struct.pack('<IHHIIQ',0x50564350,1,3,7,1,0)+struct.pack('<QQQ',100,20,500))
                reply=struct.unpack('<IHHIIIIQQQ',e2_host.exact(guest,48))
                self.assertEqual(reply[2:5],(0,7,1))
                e2_host.exact(guest,24)
            fleetvm.control(ctl, dict(op='unregister', vm='test'))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--agent']:
        del sys.argv[1]
        with patch.object(e2_host, 'Host', SocketHost), patch.object(e2_host.os,'setpriority'), \
             patch.object(e2_host,'realtime',lambda pid: nullcontext()):
            e2_host.serve()
    else:
        unittest.main()
