"""Receivers on the normal two-host controller and host-worker entry points."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import e2_host
import e2_start
from e2_lanes import metadata_sizes
from test_fc_e2 import FakeHost, replay


class Handoffs(unittest.TestCase):
    def run_mode(self, mode, fail=False):
        calls = []
        clean = threading.Event()
        bound = threading.Event()

        class Host(FakeHost):
            def __init__(self, argv, log):
                super().__init__(argv, log)
                self.executor = ThreadPoolExecutor(1)
                self.stock = 0

            def submit(self, op, **request):
                return self.executor.submit(self.call, op, **request)

            def call(self, op, vm=0, role='A', **args):
                calls.append((role, vm, op, args.get('standby')))
                if op == 'stock_shells':
                    self.stock = 2
                elif op == 'prepare_receiver':
                    if not clean.wait(2):
                        raise RuntimeError('source precopy did not overlap prepare')
                    time.sleep(.015)
                    if fail:
                        raise RuntimeError('clone failed')
                    if mode.startswith('pool:'):
                        assert self.stock == 2
                    bound.set()
                    return dict(epoch=args['epoch'], name=op, side='dest', cpu_ns=300, wall_ns=400,
                                shell_cpu_ns=100 if self.stock else 0)
                elif op == 'action' and 'handoff_phase' in args:
                    name = args['handoff_phase'][2]
                    if name == 'precopy':
                        clean.set()
                    if name == 'preinvalidate' and mode != 'standby':
                        assert bound.is_set()
                elif op == 'send' and mode != 'standby':
                    assert bound.is_set()
                elif op == 'release_receiver':
                    clean.clear()
                    bound.clear()
                elif op == 'template':
                    return dict(image_bytes=0,node1_pages=0)
                return super().call(op,vm,role,**args)

            def close(self):
                self.executor.shutdown()

        with tempfile.TemporaryDirectory() as tmp, patch.object(replay, 'FCHost', Host):
            root = Path(tmp)
            trace = root/'trace.json'
            trace.write_text(json.dumps([dict(vm=0, heavy=True, at_s=0, command='true')]*2))
            argv = ['--stage','two-host','--vms','2','--trace',str(trace),'--receiver',mode,
                    '--idle-seconds','0','--bundle',tmp,'--out',tmp,'--peer-bundle',tmp,'--peer-out',tmp,
                    '--engine','cpu','--policy','alternate','--handoff-link','controller']
            if fail:
                with self.assertRaisesRegex(RuntimeError, 'clone failed'):
                    replay.fc_experiment(argv)
                self.assertFalse(any(op == 'send' for _,_,op,_ in calls))
                return
            replay.fc_experiment(argv)
            report = json.loads((root/'results.json').read_text())
            self.assertEqual(report['owners']['0'], 'A')
            self.assertEqual([(h['source'], h['dest']) for h in report['handoffs']], [('A','B'), ('B','A')])
            self.assertEqual(sum(op=='boot' and standby is True for _,_,op,standby in calls),
                             2 if mode == 'standby' else 0)
            self.assertEqual(sum(op=='release_receiver' for _,_,op,_ in calls), 0 if mode=='standby' else 2)
            if mode != 'standby':
                self.assertTrue(all(h['wait_receiver_ns'] > 0 for h in report['handoffs']))

    def test_round_trips(self):
        for mode in ('standby','lazy','pool:2'):
            with self.subTest(mode=mode):
                self.run_mode(mode)

    def test_prepare_failure_leaves_source_running(self):
        self.run_mode('lazy', fail=True)

    def test_pooled_fc_identity_and_return_incarnation(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as close:
            root = Path(tmp)
            host = SimpleNamespace(out=root/'out',short=root/'short',bundle=root,control=root/'control',
                                   templates=root/'templates', method=1, io_engine='Sync', memory='e2',
                                   dram_overcommit=False, tuned=False, noscan=False, batch_promotion=False,
                                   remote_memmap=False, sparse=True, capacity=2<<30, separate_daemon=True,
                                   promote_after_handoff=False, generation=12, start='boot', boot_jobs=2,
                                   receiver='pool:2', ept='lane0,lane1', geometry=lambda _: (1<<35,1<<36),
                                   workers={}, last_export={}, retired=[], processes=e2_host.Processes())
            host.out.mkdir()
            host.short.mkdir()
            ept_bytes, table_bytes = metadata_sizes(512)
            shape = dict(vcpus=2, mib=512, n0=192, rootfs='first.ext4', meta_slot=[0,0,ept_bytes+table_bytes])
            second = dict(shape, rootfs='second.ext4', meta_slot=[1,96*4096,ept_bytes+table_bytes])
            for name in ('first.ext4','second.ext4'):
                (root/name).touch()
            host.starts = e2_start.Starts(host)
            close.callback(host.starts.close)
            native = subprocess.Popen
            envs = []
            actions = []

            def launch(command, **kwargs):
                envs.append(kwargs['env'])
                return native(['sleep', '120'], stdin=subprocess.PIPE)

            close.enter_context(patch.object(e2_host, 'memory', side_effect=lambda *_: os.memfd_create('shell')))
            close.enter_context(patch.object(e2_host.subprocess, 'Popen', side_effect=launch))
            close.enter_context(patch.object(e2_host, 'wait_socket'))
            close.enter_context(patch.object(e2_host.Worker, 'connect_resident'))
            close.enter_context(patch.object(e2_host, 'api', side_effect=lambda *args: actions.append(args)))
            template = e2_start.template_path(host.templates, e2_start.shape_key(shape,host))
            host.starts.templates.get = lambda *_: template
            host.starts.stock(shape, 3, 'A')
            host.starts.stock(second, 7, 'A')
            self.assertEqual(len(envs), 2)
            for env in envs:
                self.assertTrue({'FC_POOL_VM_ID','FC_E2_CID','FC_E2_VSOCK','FC_EPT_OFFSET'}.isdisjoint(env))
            self.assertEqual([a[3]['action_type'] for a in actions if a[1]=='/actions'], ['E2PrepareShell']*2)
            for epoch, ident, assigned in [(2,7,second),(3,3,shape),(4,7,second)]:
                host.starts.prepare(ident, 'A', assigned, epoch)
                w = host.workers[ident, 'A']
                try:
                    fields = json.loads((w.directory/'receiver.json').read_text())
                    self.assertEqual(fields['FC_POOL_VM_ID'], f'vm-{ident}')
                    self.assertEqual(fields['FC_E2_CID'], str(ident+30))
                    self.assertEqual(fields['FC_E2_VSOCK'], str(host.short/f'vm-{ident}-A'/'vsock'))
                    self.assertEqual(fields['FC_EPT_DEVICE'], 'lane'+str(assigned['meta_slot'][0]))
                    offset = assigned['meta_slot'][1]
                    self.assertEqual(int(fields['FC_EPT_PHYS']), (1<<36)+offset)
                    self.assertEqual(int(fields['FC_E2_META_OFFSET']), offset+ept_bytes)
                    self.assertEqual(int(fields['FC_E2_META_BYTES']), table_bytes)
                    self.assertEqual((w.directory/'data.raw').resolve(), root/assigned['rootfs'])
                    self.assertEqual(fields.get('FC_E2_PREVIOUS_EXPORT'), '2' if epoch==4 else None)
                finally:
                    w.retire_async()
                    e2_host.Host.call(host, 'release_receiver', ident, 'A', epoch=epoch)
            host.starts.pool.ready()
            self.assertEqual(len(host.processes.live), 2)
            self.assertEqual(len(host.retired), 3)
            self.assertEqual(len({w.proc.pid for _,w in host.retired}), 3)


if __name__ == '__main__':
    unittest.main()
