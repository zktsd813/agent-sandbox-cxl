"""Device-free E2 creation tests, including the actual fleet clone copy RPC."""
from array import array
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import io
import mmap
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import e2_host
import e2_start

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('e256_experiment',ROOT/'harness/trace-replay/experiment.py')
experiment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(experiment)
fc_start = experiment.fc_start


class Images(unittest.TestCase):
    def fill(self, engine, daemon=False):
        with tempfile.TemporaryDirectory(prefix='e256-') as tmp:
            root = Path(tmp)
            fd = os.memfd_create('e2-clone-test')
            os.ftruncate(fd, 8<<20)
            proc = None
            try:
                control = root/'copy.sock'
                if daemon:
                    binary = Path(os.environ['E2_CLONE_DAEMON'])
                    proc = subprocess.Popen([binary, '--control', control, '--engine', 'cpu', '--log', root/'pv.jsonl'])
                    e2_host.wait_socket(proc, control)
                records = [(0, b'a'*4096), (4<<20, b'b'*4096), ((8<<20)-4096, b'c'*4096)]
                (root/'memory.bin').write_bytes(b''.join(struct.pack('<Q', offset)+page for offset,page in records))
                (root/'image.json').write_text(json.dumps(dict(pages=3,image_bytes=3*4104)))
                worker = SimpleNamespace(fd=fd, mib=8, vm='clone', host=SimpleNamespace(engine=engine,control=control,sparse=True))
                noted = []
                def note(actual_fd, operation, bitmap):
                    self.assertEqual((actual_fd,operation),(fd,0x4512))
                    self.assertEqual(bitmap.itemsize,8)
                    noted.extend(bitmap)
                with patch.object(e2_start.fcntl, 'ioctl', side_effect=note):
                    result = e2_start.fill_image(worker, root)
                with mmap.mmap(fd, 8<<20) as ram:
                    for offset,page in records: self.assertEqual(ram[offset:offset+4096], page)
                    self.assertEqual(ram[4096:8192], bytes(4096))
                self.assertEqual(sum(word.bit_count() for word in noted),3)
                self.assertTrue(noted[0]&1)
                self.assertEqual(result['filled_pages'],3)
                self.assertEqual(result['dsa_pages'],0)
                if daemon: self.assertGreater(result['daemon_cpu_ns'],0)
            finally:
                if proc: e2_host.stop(proc)
                os.close(fd)

    def test_cpu_fill_and_dirty_bookkeeping(self): self.fill('cpu')
    def test_missing_daemon_falls_back_to_cpu(self): self.fill('dsa')
    @unittest.skipUnless(os.environ.get('E2_CLONE_DAEMON'), 'fleet binary supplied by build')
    def test_real_fleet_clone_rpc(self): self.fill('dsa', True)

    def test_incomplete_image_fails_before_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'image.json').write_text('{"pages":1,"image_bytes":4104}')
            (root/'memory.bin').write_bytes(b'x')
            fd = os.memfd_create('e2-incomplete')
            try:
                os.ftruncate(fd,1<<20)
                w = SimpleNamespace(fd=fd,mib=1,host=SimpleNamespace(engine='cpu'))
                with self.assertRaises(EOFError): e2_start.fill_image(w, root)
            finally: os.close(fd)

    def test_unacknowledged_daemon_copy_fails_before_guest_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'image.json').write_text('{"pages":1,"image_bytes":4104}')
            (root/'memory.bin').write_bytes(struct.pack('<Q',0)+b'a'*4096)
            fd=os.memfd_create('e2-pending-copy')
            try:
                os.ftruncate(fd,1<<20)
                worker=SimpleNamespace(fd=fd,mib=1,vm='pending',host=SimpleNamespace(engine='dsa',control='unused',sparse=False))
                with patch.object(e2_start,'daemon_copy',side_effect=TimeoutError('no copy reply')):
                    with self.assertRaises(TimeoutError): e2_start.fill_image(worker,root)
                self.assertEqual(os.pread(fd,4096,0),bytes(4096))
            finally:
                os.close(fd)

    def test_template_key_uses_geometry_cmdline_and_device_presence(self):
        h = SimpleNamespace(method=1,io_engine='Async',noscan=False,batch_promotion=False,remote_memmap=False)
        shape = dict(mib=512,n0=192,vcpus=2,rootfs='one.ext4')
        original = e2_start.shape_key(shape,h)
        self.assertEqual(original,e2_start.shape_key(dict(shape,rootfs='two.ext4'),h))
        for field,value in [('mib',1024),('n0',256),('vcpus',4),('rootfs',None)]:
            self.assertNotEqual(original,e2_start.shape_key(dict(shape,**{field:value}),h))
        h.noscan = True
        self.assertNotEqual(original,e2_start.shape_key(shape,h))
        self.assertIn('e2_template=1',json.loads(original)['cmdline'])

    def test_standby_warm_slot_skips_image_and_mount(self):
        h = SimpleNamespace(boot_jobs=2,start='restore',workers={})
        starts = e2_start.Starts(h)
        template = tempfile.TemporaryDirectory()
        self.addCleanup(template.cleanup)
        root = Path(template.name)
        (root/'image.json').write_text('{"image_bytes":4104}')
        starts.templates.get = lambda *args: root
        class Worker:
            proc = None
            def __init__(self,*args): self.phases=[]; self.role=args[2]
            def start(self,*args): return 'E2_STANDBY_READY'
            def close(self): pass
        with patch.object(e2_host,'Worker',Worker), patch.object(e2_start,'fill_image',side_effect=AssertionError('standby image fill')):
            self.assertEqual(starts.create(3,'B',{},True,True),'E2_STANDBY_READY')
            worker = h.workers[3,'B']
            self.assertEqual(starts.create(3,'B',{},True),'E2_STANDBY_READY')
            self.assertIs(h.workers[3,'B'],worker)
            self.assertEqual(worker.image['filled_pages'],0)

    def test_concurrent_creation_limit_and_same_identity_retry(self):
        import threading
        h = SimpleNamespace(boot_jobs=2,start='boot',workers={})
        starts = e2_start.Starts(h)
        lock = threading.Lock()
        active = maximum = count = 0
        class Worker:
            proc = None
            def __init__(self,host,vm,role,*args): self.role=role; self.phases=[]
            def start(self,*args):
                nonlocal active, maximum, count
                with lock:
                    active += 1
                    count += 1
                    maximum = max(maximum,active)
                time.sleep(.01)
                with lock: active -= 1
                return 'E2_READY 6.12.119 0'
        with patch.object(e2_host,'Worker',Worker), ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda vm:starts.create(vm,'A',{}),[0,1,2,3,0,1]))
        self.assertEqual(count,4)
        self.assertEqual(maximum,2)
        self.assertTrue(all(row=='E2_READY 6.12.119 0' for row in results))

    def test_clone_start_uses_snapshot_device_construction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ('out','short','bundle'): (root/name).mkdir()
            (root/'bundle/root.ext4').touch()
            host=SimpleNamespace(out=root/'out',short=root/'short',bundle=root/'bundle',
                                 memory='e2',method=1,sparse=False,control=root/'copy.sock',
                                 dram_overcommit=False,noscan=False,batch_promotion=False,
                                 remote_memmap=False,io_engine='Sync',tuned=False)
            worker=e2_host.Worker(host,4,'A',dict(mib=8,n0=4,vcpus=1,rootfs='root.ext4'))
            worker.clone_template=root/'template'
            try:
                with patch.object(e2_host.subprocess,'Popen',return_value=SimpleNamespace(pid=os.getpid())) as spawn, \
                     patch.object(e2_host,'wait_socket'), patch.object(e2_host,'api') as api:
                    self.assertEqual(worker.start(4,False),'E2_CLONE_PAUSED')
                self.assertEqual([call.args[1] for call in api.call_args_list],['/machine-config','/actions'])
                env=spawn.call_args.kwargs['env']
                self.assertEqual(env['FC_E2_CID'],'34')
                self.assertEqual(env['FC_E2_CLONE_STATE'],str(root/'template/state.bin'))
                self.assertEqual((worker.directory/'data.raw').resolve(),root/'bundle/root.ext4')
            finally:
                os.close(worker.fd)

    def test_starts_create_selects_clone_for_owner_and_standby(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('out', 'short', 'bundle', 'template'):
                (root/name).mkdir()
            template = root/'template'
            (template/'state.bin').write_bytes(b'cpu-device-state')
            (template/'memory.bin').write_bytes(struct.pack('<Q', 0)+b'x'*4096)
            (template/'image.json').write_text('{"pages":1,"image_bytes":4104}')
            host = SimpleNamespace(out=root/'out', short=root/'short', bundle=root/'bundle',
                memory='e2', method=1, sparse=False, control=root/'copy.sock',
                dram_overcommit=False, noscan=False, batch_promotion=False,
                remote_memmap=False, io_engine='Sync', tuned=False,
                start='restore', boot_jobs=2, workers={}, engine='cpu')
            starts = e2_start.Starts(host)
            starts.templates.get = lambda *args: template
            shape = dict(mib=8, n0=4, vcpus=1)
            def process(*args, **kwargs):
                return SimpleNamespace(pid=os.getpid(), stdin=io.BytesIO(),
                    poll=lambda:0, wait=lambda *args:0)
            def api(directory, path, method, body):
                self.assertIn(path, ('/machine-config', '/actions'))
                if path == '/actions':
                    self.assertEqual(body, dict(action_type='E2CloneStart'))
            try:
                with patch.object(e2_host.subprocess, 'Popen', side_effect=process) as spawn, \
                     patch.object(e2_host, 'wait_socket'), \
                     patch.object(e2_host, 'api', side_effect=api), \
                     patch.object(e2_host.Worker, 'wait', side_effect=AssertionError('guest cold boot wait')), \
                     patch.object(starts, 'mount', return_value='E2_READY 6.12.119 0') as mount:
                    for vm, role, standby in ((4, 'A', False), (5, 'B', True)):
                        with self.subTest(standby=standby):
                            ready = starts.create(vm, role, shape, standby=standby, warm=True)
                            self.assertEqual(ready, 'E2_STANDBY_READY' if standby else 'E2_CLONE_PAUSED')
                            worker = host.workers[vm, role]
                            env = spawn.call_args.kwargs['env']
                            self.assertEqual(env['FC_E2_CLONE_STATE'], str(template/'state.bin'))
                            self.assertEqual(env['FC_E2_STANDBY'], str(int(standby)))
                            self.assertEqual(os.pread(worker.fd,4096,0), bytes(4096) if standby else b'x'*4096)
                            self.assertNotIn('guest_initialization', [row['data']['name'] for row in worker.phases])
                            starts.create(vm, role, shape, standby=standby)
                    self.assertEqual(spawn.call_count, 2)
                    mount.assert_called_once_with(host.workers[4,'A'])
            finally:
                for worker in host.workers.values(): worker.close()

    def test_mount_keeps_serialized_disk_path_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            image=root/'actual.ext4'
            with image.open('wb') as stream: stream.truncate(2<<20)
            directory=root/'worker'
            directory.mkdir()
            (directory/'data.raw').symlink_to(image)
            commands=[]
            w=SimpleNamespace(proc=None,role='A',vm='vm-3',rootfs='actual.ext4',directory=directory,
                              phases=[],image=dict(image_bytes=4104,filled_pages=1),
                              serial=lambda op,payload:commands.append((op,payload)) or 0,
                              wait=lambda marker,timeout:'E2_READY 6.12.119 0')
            starts=e2_start.Starts(SimpleNamespace(boot_jobs=1))
            with patch('metal.api') as api:
                starts.mount(w)
            self.assertEqual(api.call_args_list[1].args[3],dict(drive_id='data',path_on_host='data.raw'))
            self.assertEqual(commands,[('mount','vm-3 4096')])

    def test_phase_file_contains_image_and_daemon_cpu(self):
        with tempfile.TemporaryDirectory() as tmp:
            w=SimpleNamespace(proc=None,role='A',phases=[],directory=Path(tmp))
            with e2_start.phase(w,'memory_fill') as detail:
                detail.update(image_bytes=4104,filled_pages=1,daemon_cpu_ns=123)
            row=json.loads((w.directory/'creation.jsonl').read_text())
            self.assertEqual(row['data']['filled_pages'],1)
            self.assertGreaterEqual(row['data']['cpu_ns'],123)


class Admission(unittest.TestCase):
    def test_restore_reserves_parallel_image_bytes_and_zero_standby_boot(self):
        profiles = [dict(mib=512,n0=192,owner=h,expected_mib=256,n1=320) for h in ('A','A','B','B')]
        images = {i:dict(node1_pages=8192,image_bytes=(i+1)<<20) for i in range(4)}
        one = experiment.fc_admission(profiles,'two-host',1,expected=True,template_images=images)
        two = experiment.fc_admission(profiles,'two-host',2,expected=True,template_images=images)
        self.assertEqual(two[0]['dram_mib']-one[0]['dram_mib'],1)
        self.assertEqual(two[1]['dram_mib']-one[1]['dram_mib'],3)
        self.assertTrue(all(v['boot_extra_mib']==0 for v in two))
        self.assertEqual(two[0]['boot_pool_mib'],128)

    def test_describe_uses_cached_image_before_host_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=SimpleNamespace(profiles=[dict(mib=512,n0=192,vcpus=1)],templates=Path(tmp),method=1,
                              io_engine='Sync',noscan=False,batch_promotion=False,remote_memmap=False)
            cold=fc_start.cached_images(a)
            self.assertTrue(cold[0]['estimated'])
            path=e2_start.template_path(a.templates,e2_start.shape_key(a.profiles[0],a))
            path.mkdir(parents=True)
            (path/'image.json').write_text('{"image_bytes":12582912,"node1_pages":123}')
            images=fc_start.cached_images(a)
            limits=experiment.fc_admission(a.profiles,'method1',2,template_images=images)
            self.assertEqual(limits[0]['template_image_mib'],12)
            self.assertFalse(limits[0]['template_image_estimated'])

    def test_prewarm_count_is_per_shape_and_owner(self):
        shapes = [dict(mib=512,n0=192,owner=h) for h in ('A','A','B','B')]
        calls = []
        self.assertEqual(fc_start.prewarm(list(enumerate(v['owner'] for v in shapes)), shapes,1,2,
                                         lambda vm,source:calls.append((vm,source))),2)
        self.assertEqual(set(calls),{(0,'A'),(2,'B')})


class Replay(unittest.TestCase):
    def run_fleet(self, mode, arrival=False, warm=0):
        calls=[]
        class Host:
            def __init__(self,argv,log): self.host=log.stem[-1]
            def call(self,op,vm=0,role='A',**args):
                calls.append((op,vm,role,args,time.monotonic()))
                if op in ('free','finish'): return 1<<22
                if op=='dram': return 65536
                if op=='reserve': return True
                if op=='template': return dict(node1_pages=8192,image_bytes=3<<20,pages=100)
                if op=='boot': return 'E2_READY 6.12.119 0-1'
                if op=='warm': return 'E2_CLONE_PAUSED'
                if op=='bitmap': return dict(pages=1)
                if op=='send': return 'state'
                if op=='serial':
                    if args['name'] in ('exec','execfile'): return 0
                    return dict(rc=0,demote=dict(migrated=0,host_wall_ns=0,fallback_pages=0))
                if op in ('stats','cpu'): return dict(fc_cpu_s=0,daemon_cpu_s=0,host_runner_cpu_s=0,allocated_core_busy_s=0,pvcopy={})
                if op=='seal': return {}
                if op=='evidence': return dict(engine_bytes=dict(cpu=0,dsa=0),serial_errors={})
            def close(self): pass
        with tempfile.TemporaryDirectory() as tmp, patch.object(experiment,'FCHost',Host):
            root=Path(tmp)
            (root/'root.ext4').touch()
            trace=root/'sessions.json'
            profiles=[dict(mib=512,n0=192,vcpus=2,rootfs='root.ext4',kind='coding',id=str(i),
                           owner=h,start_s=.03*i,argv=['sh','-c'],cwd='/') for i,h in enumerate('AB')]
            trace.write_text(json.dumps(dict(format='fc-e2-swe-v1',vms=profiles,commands=[
                dict(vm=i,index=0,heavy=True,gap_s=0,command='true',expected_rc=0) for i in range(2)])))
            args=['--stage','two-host','--bundle',tmp,'--out',str(root/'run'),'--peer-bundle',tmp,
                  '--peer-out',str(root/'peer'),'--trace',str(trace),'--idle-seconds','0','--policy','alternate',
                  '--start',mode,'--engine','cpu','--boot-jobs','2','--warm-pool',str(warm)]
            if arrival: args.append('--create-at-arrival')
            experiment.fc_experiment(args)
            rows=[json.loads(line) for line in (root/'run/events.jsonl').read_text().splitlines()]
            self.assertEqual(sum(row['event']=='command' for row in rows),2)
            self.assertEqual(sum(row['event']=='handoff' for row in rows),2)
            if arrival:
                self.assertEqual(sum(row['event']=='session_arrival' for row in rows),2)
            if mode=='restore':
                self.assertFalse(any(op=='action' and a.get('name')=='EptAdoptInit' for op,vm,role,a,t in calls))
                self.assertEqual(sum(op=='warm' for op,vm,role,a,t in calls),warm*4)
            else:
                self.assertEqual(sum(op=='action' and a.get('name')=='EptAdoptInit' for op,vm,role,a,t in calls),2)

    def test_boot_dispatch_and_handoff(self): self.run_fleet('boot')
    def test_restore_dispatch_and_handoff(self): self.run_fleet('restore')
    def test_restore_arrival_and_warm_pool(self): self.run_fleet('restore',True,1)


if __name__=='__main__': unittest.main()
