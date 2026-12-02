"""Template creation, sparse image restore and pre-mount warm workers for E2."""
from array import array
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import base64
from contextlib import ExitStack, contextmanager
import ctypes
import fcntl
import json
import mmap
import os
from pathlib import Path
import socket
import sys
import struct
import shutil
import tempfile
import threading
import time
from types import SimpleNamespace

DEFAULT_TEMPLATES = Path(os.environ.get('E2_BUILD_ROOT', '/Serverless/agent-sandbox-cxl/clean-build'))/'templates'
RECORD = 4104
PAGE = 4096
SNAPSHOT_FILES = ('memory.bin', 'state.bin', 'image.json')
MINCORE = ctypes.CDLL(None, use_errno=True).mincore


def receiver_mode(value):
    if value in ('standby', 'lazy'):
        return value
    prefix, _, count = value.partition(':')
    if prefix == 'pool' and count.isascii() and count.isdecimal() and int(count) > 0:
        return f'pool:{int(count)}'
    raise ValueError('expected standby, lazy, or pool:K with positive K')


def memlog_period(value):
    period = int(value)
    if not 0 <= period <= 2**31 - 1:
        raise ValueError('expected a nonnegative number of seconds')
    return period


def add_options(parser):
    parser.add_argument('--guest-memlog', type=memlog_period, default=0, metavar='SECONDS',
                        help='sample guest memory every SECONDS (0 disables sampling)')
    parser.add_argument('--guest-hmat', choices=('on', 'off'), default='off',
                        help='describe the pool guest CXL node as a lower memory tier')
    parser.add_argument('--guest-balloon', choices=('on', 'off'), default='on',
                        help='off keeps free guest pages instead of returning them to the host')
    parser.add_argument('--receiver', default='lazy', type=receiver_mode)
    parser.add_argument('--start', choices=('boot', 'restore'), default='boot')
    parser.add_argument('--templates', type=Path, default=DEFAULT_TEMPLATES)
    parser.add_argument('--warm-pool', type=int, default=0)


def boot_args(worker, template=False):
    h = worker.host
    args = 'console=ttyS0 reboot=k panic=1 pci=off rdinit=/init nokaslr nmi_watchdog=0'
    if worker.fd is not None:
        args += ' swiotlb=noforce'
        for flag, argument in (('noscan', 'e2_noscan=1'), ('batch_promotion', 'e2_batch_promotion=1'),
                               ('remote_memmap', 'pv_remote_memmap=1'), ('numa_fast', 'e2_numa_fast=1'),
                               ('guest_budget', 'e2_budget=1')):
            if getattr(h, flag, False): args += ' ' + argument
    if worker.rootfs: args += ' fc_rootfs=1'
    if worker.fd is None:
        args += ' fc_dram=1 swiotlb=noforce' if worker.tier == 'dram' else ' fc_legacy=1'
    elif h.method == 2:
        args += ' movable_node'
    if getattr(h, 'guest_memlog', 0):
        args += f' e2_memlog={h.guest_memlog}'
    if getattr(h, 'guest_balloon', 'on') == 'off':
        args += ' e2_balloon=0'
    if template: args += ' e2_template=1'
    return args


def shape_key(shape, host):
    # Rootfs identity is assigned at mount. Device presence and engine affect state.
    tier = shape.get('tier', 'dram' if getattr(host, 'memory', 'e2') == 'dram' else 'pool')
    shape = dict(vcpus=shape.get('vcpus', 2), mib=shape['mib'], n0=shape['mib'] if tier=='dram' else shape['n0'],
                 rootfs=bool(shape.get('rootfs')), method=host.method, io_engine=host.io_engine,
                 noscan=host.noscan, batch_promotion=host.batch_promotion, remote_memmap=host.remote_memmap)
    if tier == 'pool' and getattr(host, 'guest_hmat', 'off') == 'on':
        shape['guest_hmat'] = 'on'
    shape['cmdline'] = boot_args(SimpleNamespace(host=host, tier=tier, fd=None if tier=='dram' else 1, rootfs=shape['rootfs']), True)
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
        # clone_pages runs synchronously on the daemon's main thread. A connection the
        # daemon closed (EPIPE/ECONNRESET, or EOF before a reply) has no copy still in
        # flight, so the caller may redo the pages on the CPU. A timeout keeps failing.
        try:
            sent = sock.sendmsg([request], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array('i', [image_fd, ram_fd]))])
            sock.sendall(request[sent:])
            with sock.makefile('rb') as reply:
                line = reply.readline()
        except (BrokenPipeError, ConnectionResetError) as error:
            raise RuntimeError(f'clone daemon closed the connection: {error}') from error
        if not line:
            raise RuntimeError('clone daemon closed the connection without a reply')
        value = json.loads(line)
        if not value.get('ok'): raise RuntimeError(value)
        return value


def fill_image(worker, template):
    meta = json.loads((template/'image.json').read_text())
    dram_fd = getattr(worker, 'dram_fd', None)
    dirty = array('Q', [0]) * ((worker.mib*256+63)//64) if worker.host.sparse and dram_fd is None else None
    copied = dsa_pages = daemon_cpu = 0
    daemon_fallback = None
    use_daemon = dram_fd is None and worker.host.engine == 'dsa'
    with (template/'memory.bin').open('rb') as image, mmap.mmap(dram_fd if dram_fd is not None else worker.fd, worker.mib<<20) as ram:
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
                except RuntimeError as error:
                    # A rejected/drained reply, a failed connect or a connection the daemon
                    # closed permits CPU fallback. A timed-out request keeps the worker out
                    # of guest execution.
                    use_daemon = False
                    daemon_fallback = str(error)
                    print(f'{worker.vm}: template fill falls back to CPU at page {copied}: {error}',
                          file=sys.stderr, flush=True)
            for i in range(count):
                offset = struct.unpack_from('<Q', block, i*RECORD)[0]
                if offset % PAGE or offset > len(ram)-PAGE: raise ValueError('template RAM offset')
                if not used_daemon: ram[offset:offset+PAGE] = block[i*RECORD+8:(i+1)*RECORD]
                if dirty is not None:
                    page = offset//PAGE
                    dirty[page//64] |= 1 << (page%64)
            copied += count
    if dirty is not None:
        fcntl.ioctl(worker.fd, 0x4512, dirty)  # HOST_DIRTY, existing mapper bookkeeping
    result = dict(image_bytes=meta['image_bytes'], filled_pages=copied, dsa_pages=dsa_pages,
                  daemon_cpu_ns=daemon_cpu)
    if daemon_fallback:
        result['daemon_fallback'] = daemon_fallback
    return result


class _CachestatRange(ctypes.Structure):
    _fields_ = [('off', ctypes.c_uint64), ('len', ctypes.c_uint64)]


class _Cachestat(ctypes.Structure):
    _fields_ = [('cache', ctypes.c_uint64), ('dirty', ctypes.c_uint64), ('writeback', ctypes.c_uint64),
                ('evicted', ctypes.c_uint64), ('recently_evicted', ctypes.c_uint64)]


_SYSCALL = ctypes.CDLL(None, use_errno=True).syscall
CACHESTAT = 451  # x86_64, Linux >= 6.5


def snapshot_residency(root):
    """Return cached and file bytes with cachestat(2): O(1) per file, no mapping or page walk."""
    cached = mapped = 0
    whole = _CachestatRange(0, 0)
    for name in SNAPSHOT_FILES:
        try:
            fd = os.open(root/name, os.O_RDONLY)
        except FileNotFoundError:
            continue
        try:
            size = os.fstat(fd).st_size
            if not size:
                continue
            stat = _Cachestat()
            if _SYSCALL(CACHESTAT, fd, ctypes.byref(whole), ctypes.byref(stat), 0):
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error), str(root/name))
            cached += stat.cache * PAGE
            mapped += (size + PAGE - 1) // PAGE * PAGE
        finally:
            os.close(fd)
    return cached, mapped


def snapshot_unclean(root):
    """Dirty + writeback bytes of the image (cachestat). Substrate never fadvises such files."""
    total = 0
    whole = _CachestatRange(0, 0)
    for name in SNAPSHOT_FILES:
        try:
            fd = os.open(root/name, os.O_RDONLY)
        except FileNotFoundError:
            continue
        try:
            stat = _Cachestat()
            if _SYSCALL(CACHESTAT, fd, ctypes.byref(whole), ctypes.byref(stat), 0):
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error), str(root/name))
            total += (stat.dirty + stat.writeback) * PAGE
        finally:
            os.close(fd)
    return total


SYNC_FILE_RANGE = ctypes.CDLL(None, use_errno=True).sync_file_range
SYNC_FILE_RANGE.argtypes = [ctypes.c_int, ctypes.c_int64, ctypes.c_int64, ctypes.c_uint]


def start_snapshot_writeback(root):
    """Substrate's StartWriteback: start write-out of the dirty image pages in the background, no fsync."""
    def run():
        for name in SNAPSHOT_FILES:
            try:
                fd = os.open(root/name, os.O_RDONLY)
            except FileNotFoundError:
                continue
            try:
                size = os.fstat(fd).st_size
                for offset in range(0, size, 64 << 20):
                    SYNC_FILE_RANGE(fd, offset, 64 << 20, 2)  # SYNC_FILE_RANGE_WRITE
            finally:
                os.close(fd)
    threading.Thread(target=run, daemon=True, name='snap-writeback').start()


def evict_snapshot_async(root):
    """Substrate's EvictWithRetries after an eager restore: drop clean image pages, retry while dirty pages remain."""
    def pinned():
        return {name: (st.st_ino, st.st_size, st.st_mtime_ns) for name in SNAPSHOT_FILES
                if (st := os.stat(root/name)) is not None}
    try:
        pin = pinned()
    except FileNotFoundError:
        return
    def run():
        for delay in (0, .5, 1.5, 3):
            time.sleep(delay)
            try:
                if pinned() != pin:  # a newer suspend rewrote the image
                    return
                if snapshot_unclean(root):  # Substrate EvictFiles: retry once writeback has cleaned it
                    continue
                drop_snapshot_cache(root, sync=False)
                if not snapshot_residency(root)[0]:
                    return
            except FileNotFoundError:
                return
    threading.Thread(target=run, daemon=True, name='snap-evict').start()


def drop_snapshot_cache(root, sync):
    for name in SNAPSHOT_FILES:
        with (root/name).open('rb') as image:
            if sync:
                os.fdatasync(image.fileno())
            os.posix_fadvise(image.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def fill_snapshot(ram_fd, root, direct):
    """Read all packed extents with the CPU into the fresh guest memfd."""
    cached, mapped = snapshot_residency(root)
    meta = json.loads((root/'image.json').read_text())
    ram_bytes = os.fstat(ram_fd).st_size
    if meta['ram_bytes'] != ram_bytes:
        raise ValueError('snapshot and guest RAM sizes differ')
    offset = end = 0
    flags = os.O_RDONLY | (os.O_DIRECT if direct else 0)
    image_fd = os.open(root/'memory.bin', flags)
    try:
        with mmap.mmap(ram_fd, ram_bytes) as ram, memoryview(ram) as target:
            for start, count in meta['extents']:
                if start < end or count <= 0 or (start | count) % PAGE or start + count > ram_bytes:
                    raise ValueError('invalid snapshot RAM extent')
                end = start + count
                while start < end:
                    read = os.preadv(image_fd, [target[start:min(end, start + (8 << 20))]], offset)
                    if not read:
                        raise EOFError('incomplete snapshot memory image')
                    start += read
                    offset += read
            if offset != meta['image_bytes'] or offset != os.fstat(image_fd).st_size:
                raise ValueError('snapshot memory image length differs from extents')
    finally:
        os.close(image_fd)
    bytes_read = offset + (root/'image.json').stat().st_size + (root/'state.bin').stat().st_size
    return dict(bytes_read=bytes_read, cache_share=cached/mapped if mapped else 0)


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
                            if worker and worker.tier == 'pool': rpc(self.host.control, dict(op='unregister', vm=worker.vm))
                        except (OSError, RuntimeError):
                            pass
                        shutil.rmtree(template_host.short)
        return root


class ShellPool:
    """The K futures per shape include replacements still under construction."""
    def __init__(self, count, jobs):
        self.count = count
        self.builders = ThreadPoolExecutor(max_workers=jobs, thread_name_prefix='shell')
        self.stock = {}
        self.lock = threading.Lock()

    def warm(self, key, make):
        with self.lock:
            if key not in self.stock:
                self.stock[key] = deque(self.builders.submit(make) for _ in range(self.count))
            pending = list(self.stock[key])
        for future in pending:
            future.result()

    def take(self, key, make):
        with self.lock:
            pending = self.stock[key]
            selected = pending.popleft()
            pending.append(self.builders.submit(make))
        return selected.result()

    def ready(self):
        with self.lock:
            pending = [future for row in self.stock.values() for future in row]
        for future in pending:
            future.result()

    def close(self):
        self.builders.shutdown(wait=True)
        try:
            for pending in self.stock.values():
                for future in pending:
                    if not future.exception():
                        future.result().close()
        finally:
            self.stock.clear()


class Starts:
    def __init__(self, host):
        self.host = host
        self.templates = Templates(host)
        self.slots = threading.BoundedSemaphore(host.boot_jobs)
        self.warm = set()
        self.lock = threading.Lock()
        self.key_locks = {}
        self.refills = {}
        receiver = getattr(host, 'receiver', 'standby')
        self.pool = ShellPool(int(receiver.split(':')[1]), host.boot_jobs) if receiver.startswith('pool:') else None

    def close(self):
        if self.pool:
            self.pool.close()

    def make_shell(self, shape, role, template, refill=None):
        from e2_host import Worker
        start, cpu = time.monotonic_ns(), time.thread_time_ns()
        worker = Worker(self.host, None, role, dict(mib=shape['mib'], n0=shape['n0'],
                                                    vcpus=shape.get('vcpus', 2)))
        try:
            worker.clone_template = template
            worker.start(None, True)
            fc_cpu = worker.scheduled_cpu_ns()
            runner = time.thread_time_ns()-cpu
            end = time.monotonic_ns()
            worker.shell_cpu_ns = runner + fc_cpu
            worker.shell_wall_ns = end - start
            if refill is not None:
                vm, epoch, generation = refill
                data = dict(epoch=epoch, session_generation=generation, side='dest', name='refill_receiver', start_ns=start, end_ns=end,
                            wall_ns=end-start, cpu_ns=runner+fc_cpu, runner_cpu_ns=runner,
                            fc_cpu_ns=fc_cpu, daemon_cpu_ns=0)
                with self.lock:
                    self.refills.setdefault((vm, role), []).append(dict(event='E2_HOST_PHASE', data=data))
            return worker
        except BaseException:
            worker.close()
            raise

    def stock(self, shape, vm, role):
        template = self.templates.get(shape, vm, role)
        self.pool.warm(template, lambda: self.make_shell(shape, role, template))

    def key_lock(self, key):
        with self.lock:
            return self.key_locks.setdefault(key, threading.RLock())

    def prepare(self, vm, role, shape, epoch):
        with self.key_lock((vm, role)):
            current = self.host.workers.get((vm, role))
            if current is not None:
                ready = getattr(current, 'receiver_phase', None)
                if ready and ready['epoch'] == epoch:
                    return ready
                raise RuntimeError(f'worker {vm}/{role} already assigned')
            return self.prepare_new(vm, role, shape, epoch)

    def prepare_new(self, vm, role, shape, epoch):
        start, cpu = time.monotonic_ns(), time.thread_time_ns()
        previous_cpu = 0
        key = vm, role
        if self.pool:
            template = template_path(self.host.templates, shape_key(shape, self.host))
            worker = self.pool.take(template, lambda: self.make_shell(shape, role, template, (vm, epoch, shape.get('generation', 0))))
            try:
                previous_cpu = worker.scheduled_cpu_ns()
                worker.role = role
                worker.bind_shell(vm, shape)
                worker.ready = 'E2_STANDBY_READY'
            except BaseException:
                worker.close()
                raise
            self.host.workers[key] = worker
        else:
            self.create(vm, role, shape, standby=True, receiver=True)
            worker = self.host.workers[key]
        end = time.monotonic_ns()
        fc_cpu = worker.scheduled_cpu_ns() - previous_cpu
        runner = time.thread_time_ns() - cpu
        data = dict(epoch=epoch, side='dest', name='prepare_receiver', start_ns=start, end_ns=end,
                    wall_ns=end-start, cpu_ns=runner+fc_cpu, runner_cpu_ns=runner, fc_cpu_ns=fc_cpu,
                    daemon_cpu_ns=0, shell_cpu_ns=getattr(worker, 'shell_cpu_ns', 0),
                    shell_wall_ns=getattr(worker, 'shell_wall_ns', 0))
        worker.phases.append(dict(event='E2_HOST_PHASE', data=data))
        worker.receiver_phase = data
        return data

    def create(self, vm, role, shape, standby=False, warm=False, legacy=False, receiver=False, guard_timeout=300):
        from e2_host import Worker, memory, rpc
        key = vm, role
        with self.key_lock(key), self.slots, ExitStack() as allocation:
            if not receiver and getattr(self.host, 'ending', False):
                raise RuntimeError('session duration elapsed')
            guard = getattr(self.host, 'pool_guard', None)
            worker = self.host.workers.get(key)
            if worker is not None:
                if key in self.warm and not warm:
                    if guard and not standby and worker.fd is not None:
                        allocation.enter_context(guard.claim(key, 'start', 0, guard_timeout))
                    self.warm.remove(key)
                    if not standby: worker.ready = self.mount(worker)
                return worker.ready
            restore = (receiver or self.host.start == 'restore') and not legacy
            template = self.templates.get(shape, vm, role) if restore else None
            meta = json.loads((template/'image.json').read_text()) if template is not None else {}
            tier = shape.get('tier', 'dram' if getattr(self.host, 'memory', 'e2') == 'dram' else 'pool')
            if guard and tier == 'pool' and not (standby or legacy):
                allocation.enter_context(guard.claim(key, 'start', meta.get('node1_pages', 0), guard_timeout))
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
                        with phase(worker, 'memory_fill', standby=standby) as detail:
                            worker.image = dict(image_bytes=meta['image_bytes'], filled_pages=0, dsa_pages=0, daemon_cpu_ns=0)
                            if not standby:
                                if worker.tier == 'dram':
                                    worker.dram_fd = memory(worker.mib*256, 0, False, False)
                                if worker.tier == 'pool' and getattr(self.host, 'disk_root', None):
                                    # Fill in the VMM's guest alias. Snapshot residency
                                    # then covers initial pages as well as later faults.
                                    worker.image['filled_pages'] = meta['pages']
                                else:
                                    worker.image = fill_image(worker, template)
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
                registered_owner = not standby and worker.fd is not None
                worker.close()
                try:
                    if registered_owner:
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
            ready = worker.wait('FC_DRAM ' if worker.tier == 'dram' else 'E2_READY ', 120)
        with phase(worker, 'ready', **worker.image): pass
        return ready
