"""Template creation, sparse image restore and pre-mount warm workers for E2."""
from array import array
import base64
from contextlib import contextmanager
import fcntl
import json
import mmap
import os
from pathlib import Path
import socket
import struct
import shutil
import tempfile
import threading
import time
from types import SimpleNamespace

DEFAULT_TEMPLATES = Path('/Serverless/agent-sandbox-cxl/wt48/61/templates')
RECORD = 4104
PAGE = 4096


def add_options(parser):
    parser.add_argument('--start', choices=('boot', 'restore'), default='boot')
    parser.add_argument('--templates', type=Path, default=DEFAULT_TEMPLATES)
    parser.add_argument('--warm-pool', type=int, default=0)


def boot_args(worker, template=False):
    h = worker.host
    args = 'console=ttyS0 reboot=k panic=1 pci=off rdinit=/init nokaslr nmi_watchdog=0'
    if worker.fd is not None:
        args += ' swiotlb=noforce'
        for flag, argument in (('noscan', 'e2_noscan=1'), ('batch_promotion', 'e2_batch_promotion=1'),
                               ('remote_memmap', 'pv_remote_memmap=1')):
            if getattr(h, flag): args += ' ' + argument
    if worker.rootfs: args += ' fc_rootfs=1'
    if worker.fd is None:
        args += ' fc_dram=1 swiotlb=noforce' if worker.tier == 'dram' else ' fc_legacy=1'
    elif h.method == 2:
        args += ' movable_node'
    if template: args += ' e2_template=1'
    return args


def shape_key(shape, host):
    # Rootfs identity is assigned at mount. Device presence and engine affect state.
    shape = dict(vcpus=shape.get('vcpus', 2), mib=shape['mib'], n0=shape['n0'],
                 rootfs=bool(shape.get('rootfs')), method=host.method, io_engine=host.io_engine,
                 noscan=host.noscan, batch_promotion=host.batch_promotion, remote_memmap=host.remote_memmap)
    shape['cmdline'] = boot_args(SimpleNamespace(host=host, fd=1, rootfs=shape['rootfs']), True)
    return json.dumps(shape, sort_keys=True, separators=(',', ':'))


def template_path(root, key):
    # Reversible directory names encode the full template shape and command line.
    encoded = base64.urlsafe_b64encode(key.encode()).decode().rstrip('=')
    return root.joinpath(*(encoded[i:i+100] for i in range(0, len(encoded), 100)))


@contextmanager
def phase(worker, name, **fields):
    from e2_host import proc_seconds
    begin, runner, fc = time.monotonic_ns(), time.thread_time_ns(), proc_seconds(worker.proc)
    try:
        yield fields
    finally:
        end = time.monotonic_ns()
        runner = time.thread_time_ns() - runner
        fc = round((proc_seconds(worker.proc) - fc) * 1e9)
        row = dict(event='E2_HOST_PHASE', data=dict(
            name=name, side=worker.role, start_ns=begin, end_ns=end, wall_ns=end-begin,
            cpu_ns=runner+fc+fields.get('daemon_cpu_ns',0), runner_cpu_ns=runner, fc_cpu_ns=fc, **fields))
        worker.phases.append(row)
        if hasattr(worker, 'directory'):
            with (worker.directory/'creation.jsonl').open('a') as stream:
                stream.write(json.dumps(row)+'\n')


def daemon_copy(control, vm, image_fd, ram_fd, first, count):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(120)
        try:
            sock.connect(str(control))
        except OSError as error:
            raise RuntimeError('clone daemon connection unavailable') from error
        request = json.dumps(dict(op='clone_pages', vm=vm, first=first, count=count)).encode()+b'\n'
        sent = sock.sendmsg([request], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array('i', [image_fd, ram_fd]))])
        sock.sendall(request[sent:])
        with sock.makefile('rb') as reply:
            value = json.loads(reply.readline())
        if not value.get('ok'): raise RuntimeError(value)
        return value


def fill_image(worker, template):
    meta = json.loads((template/'image.json').read_text())
    dirty = array('Q', [0]) * ((worker.mib*256+63)//64)
    copied = dsa_pages = daemon_cpu = 0
    use_daemon = worker.host.engine == 'dsa'
    with (template/'memory.bin').open('rb') as image, mmap.mmap(worker.fd, worker.mib<<20) as ram:
        while copied < meta['pages']:
            count = min(1024, meta['pages']-copied)
            block = image.read(count*RECORD)
            if len(block) != count*RECORD: raise EOFError('incomplete template memory record')
            used_daemon = False
            if use_daemon:
                try:
                    result = daemon_copy(worker.host.control, worker.vm, image.fileno(), worker.fd, copied, count)
                    dsa_pages += result['dsa_pages']
                    daemon_cpu += result['cpu_ns']
                    used_daemon = True
                except RuntimeError:
                    # A rejected/drained reply or a failed connect permits CPU fallback.
                    # An unacknowledged request keeps the worker out of guest execution.
                    use_daemon = False
            for i in range(count):
                offset = struct.unpack_from('<Q', block, i*RECORD)[0]
                if offset % PAGE or offset > len(ram)-PAGE: raise ValueError('template RAM offset')
                if not used_daemon: ram[offset:offset+PAGE] = block[i*RECORD+8:(i+1)*RECORD]
                page = offset//PAGE
                dirty[page//64] |= 1 << (page%64)
            copied += count
    if worker.host.sparse:
        fcntl.ioctl(worker.fd, 0x4512, dirty)  # HOST_DIRTY, existing mapper bookkeeping
    return dict(image_bytes=meta['image_bytes'], filled_pages=copied, dsa_pages=dsa_pages,
                daemon_cpu_ns=daemon_cpu)


class Templates:
    def __init__(self, host):
        self.host = host
        self.lock = threading.Lock()
        self.locks = {}

    def get(self, shape, ident, role):
        from e2_host import Worker
        key = shape_key(shape, self.host)
        root = template_path(self.host.templates, key)
        with self.lock:
            lock = self.locks.setdefault(key, threading.Lock())
        with lock:
            root.parent.mkdir(parents=True, exist_ok=True)
            # flock also serializes separate host agents sharing the same template directory.
            with root.with_name(root.name+'.lock').open('a') as gate:
                fcntl.flock(gate, fcntl.LOCK_EX)
                if (root/'image.json').is_file(): return root
                with tempfile.TemporaryDirectory(prefix='build-', dir=root.parent) as scratch:
                    destination = Path(scratch)
                    template_host = SimpleNamespace(**vars(self.host))
                    template_host.sparse = False
                    template_host.start = 'boot'
                    template_host.out = destination/'worker'
                    template_host.out.mkdir()
                    template_host.short = Path(tempfile.mkdtemp(prefix='e2-template-'))
                    template_host.template_out = destination
                    worker = None
                    try:
                        worker = Worker(template_host, ident, role, shape)
                        worker.vm = 'template-'+str(ident)+'-'+role
                        worker.start(ident, False, template=True)
                        from metal import api
                        api(worker.directory, '/vm', 'PATCH', dict(state='Paused'))
                        worker.action('E2TemplateSave')
                        (destination/'shape.json').write_text(key+'\n')
                        # Move only complete template files. A failed build remains retryable.
                        root.mkdir(exist_ok=True)
                        for name in ('state.bin', 'memory.bin', 'shape.json', 'image.json'):
                            os.replace(destination/name, root/name)
                    finally:
                        if worker: worker.close()
                        try:
                            from e2_host import rpc
                            if worker: rpc(self.host.control, dict(op='unregister', vm=worker.vm))
                        except (OSError, RuntimeError):
                            pass
                        shutil.rmtree(template_host.short)
        return root


class Starts:
    def __init__(self, host):
        self.host = host
        self.templates = Templates(host)
        self.slots = threading.BoundedSemaphore(host.boot_jobs)
        self.warm = set()
        self.lock = threading.Lock()
        self.key_locks = {}

    def create(self, vm, role, shape, standby=False, warm=False, legacy=False):
        from e2_host import Worker, rpc
        key = vm, role
        with self.lock:
            lock = self.key_locks.setdefault(key, threading.Lock())
        with lock, self.slots:
            worker = self.host.workers.get(key)
            if worker is not None:
                if key in self.warm and not warm:
                    self.warm.remove(key)
                    if not standby: worker.ready = self.mount(worker)
                return worker.ready
            restore = self.host.start == 'restore' and shape.get('tier', 'pool') == 'pool' and not legacy
            template = self.templates.get(shape, vm, role) if restore else None
            try:
                worker = Worker(self.host, vm, role, shape, legacy)
            except BaseException:
                directory = self.host.out/f'vm-{vm}-{role}'
                if directory.exists():
                    directory.rename(directory.with_name(directory.name+'-failed-'+str(time.time_ns())))
                shutil.rmtree(self.host.short/f'vm-{vm}-{role}', ignore_errors=True)
                raise
            self.host.workers[key] = worker
            try:
                with phase(worker, 'create_total', warm=warm, standby=standby) as total:
                    if template is not None:
                        worker.clone_template = template
                        meta = json.loads((template/'image.json').read_text())
                        with phase(worker, 'memory_fill', standby=standby) as detail:
                            worker.image = dict(image_bytes=meta['image_bytes'], filled_pages=0, dsa_pages=0, daemon_cpu_ns=0)
                            if not standby: worker.image = fill_image(worker, template)
                            detail.update(worker.image)
                    worker.ready = worker.start(vm, standby)
                    if template is not None and not standby and not warm:
                        worker.ready = self.mount(worker)
                    if standby:
                        with phase(worker, 'ready', standby=True, **getattr(worker, 'image', {})): pass
                    if warm: self.warm.add(key)
                    total.update(getattr(worker, 'image', dict(image_bytes=0,filled_pages=0)))
                return worker.ready
            except BaseException:
                worker.close()
                try:
                    if not standby and worker.fd is not None:
                        rpc(self.host.control, dict(op='unregister', vm=worker.vm))
                except (OSError, RuntimeError):
                    pass
                self.host.workers.pop(key, None)
                # Keep the failed console/API records while allowing the same identity to retry.
                worker.directory.rename(worker.directory.with_name(worker.directory.name+'-failed-'+str(time.time_ns())))
                shutil.rmtree(worker.short)
                raise

    def mount(self, worker):
        from metal import api
        with phase(worker, 'mount'):
            api(worker.directory, '/vm', 'PATCH', dict(state='Resumed'))
            sectors = 0
            if worker.rootfs:
                image = (worker.directory/'data.raw').resolve()
                api(worker.directory, '/drives/data', 'PATCH', dict(drive_id='data', path_on_host='data.raw'))
                sectors = image.stat().st_size//512
            if worker.serial('mount', f'{worker.vm} {sectors}'): raise RuntimeError('guest mount failed')
            ready = worker.wait('E2_READY ', 120)
        with phase(worker, 'ready', **worker.image): pass
        return ready
