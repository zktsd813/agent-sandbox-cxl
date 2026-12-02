"""One host process owns FC workers, their RAM fds and the shared pv-copy daemon."""
import argparse
import base64
import ctypes
import errno
import fcntl
import json
import math
import mmap
import os
from pathlib import Path
import re
import resource
import select
import shutil
import secrets
import signal
import socket
import struct
import subprocess
import sys
import traceback
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from metal import api, exact
from e2_cpus import host_node
from e2_lanes import LANE, PAGE, metadata_sizes
from e2_start import (SNAPSHOT_FILES, Starts, add_options, boot_args, drop_snapshot_cache, evict_snapshot_async,
                      fill_snapshot, phase, snapshot_residency, snapshot_unclean, start_snapshot_writeback)

CLOCK_GETCPUCLOCKID = ctypes.CDLL(None).clock_getcpuclockid

def normal_priority():
    # Children of the high-priority agent run at the default priority.
    os.setpriority(os.PRIO_PROCESS, 0, int(os.environ.get('E2_NICE', '0')))

@contextmanager
def realtime(pid):
    if 'E2_NICE' in os.environ:
        yield
        return
    boosted = []
    try:
        for tid in os.listdir(f'/proc/{pid}/task'):
            try:
                os.sched_setscheduler(int(tid), os.SCHED_FIFO, os.sched_param(1))
                boosted.append(int(tid))
            except ProcessLookupError:
                pass
        yield
    finally:
        for tid in boosted:
            try:
                os.sched_setscheduler(tid, os.SCHED_OTHER, os.sched_param(0))
            except ProcessLookupError:
                pass


PACKET_LIMIT = 1 << 20

def packet_size(size):
    if not 0 < size < PACKET_LIMIT:
        raise ValueError(f'invalid hand-off packet length {size}')
    return size


MIB = 1 << 20
PAGE = 4096
CREATE = 0x40184501
USAGE = 0x80284509
USAGE_RETURN = 0x80384509
MAPPER_FIELDS = ('node0_homes', 'node1_homes', 'pool_free_pages', 'returned', 'scrub_ns',
                 'node0_punched_pages', 'node0_zero_refault_pages')
GUEST_ERROR = re.compile(r'\b(?:Oops:|BUG: (?:unable to handle|kernel NULL pointer|Bad page|kernel paging)|'
                         r'kernel BUG at |general protection fault|Kernel panic|EXT4-fs (?:error|warning)|Buffer I/O error)')


@contextmanager
def changes(path, proc):
    """Wake on file activity or process exit, including a final serial write."""
    libc = ctypes.CDLL(None,use_errno=True)
    with ExitStack() as close:
        notify = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if notify < 0: raise OSError(ctypes.get_errno(),'inotify_init1')
        close.callback(os.close,notify)
        if libc.inotify_add_watch(notify,os.fsencode(path),0x2 | 0x100 | 0x80) < 0:
            raise OSError(ctypes.get_errno(),str(path))
        pid = os.pidfd_open(proc.pid)
        close.callback(os.close,pid)
        poll = select.poll()
        poll.register(notify,select.POLLIN)
        poll.register(pid,select.POLLIN)
        def until(end):
            for fd,_ in poll.poll(max(0,int((end-time.monotonic())*1000)+1)):
                if fd == notify: os.read(notify,65536)
        yield until


def wait_socket(proc, path):
    end = time.monotonic() + 15
    with changes(path.parent,proc) as until:
        while not path.is_socket():
            if proc.poll() is not None or time.monotonic() >= end:
                raise RuntimeError(f"{path} did not become ready, process status {proc.poll()}")
            until(end)


def stop(proc, measure_cpu=False):
    if measure_cpu and proc.returncode is None:
        pidfd = os.pidfd_open(proc.pid)
        try:
            poll = select.poll()
            poll.register(pidfd, select.POLLIN)
            try:
                if not poll.poll(0):
                    signal.pidfd_send_signal(pidfd, signal.SIGTERM)
                if not poll.poll(10_000):
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
            return usage.ru_utime + usage.ru_stime
        finally:
            os.close(pidfd)
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def process_cpu_ns(proc):
    clock = ctypes.c_int()
    error = CLOCK_GETCPUCLOCKID(proc.pid, ctypes.byref(clock))
    if error:
        raise OSError(error, os.strerror(error))
    return time.clock_gettime_ns(clock.value)


def rpc(path, request):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(60)
        sock.connect(str(path))
        sock.sendall(json.dumps(request).encode() + b'\n')
        with sock.makefile('rb') as reader:
            reply = json.loads(reader.readline())
    if not reply.get('ok'):
        raise RuntimeError(str(reply))
    return reply


def memory(pages, n0, high, sparse):
    if sparse:
        with open('/dev/fc-e2pool', 'rb+', buffering=0) as control:
            return fcntl.ioctl(control, CREATE, bytearray(struct.pack('=3Q', pages, pages-n0 if high else 0, n0)))
    fd = os.memfd_create('fc-e2-smoke')
    os.ftruncate(fd, pages*PAGE)
    return fd


def page_counts(fd):
    return struct.unpack('=5Q', fcntl.ioctl(fd, USAGE, bytes(40)))


def mapper_stats(fd):
    try:
        counts = struct.unpack('=7Q', fcntl.ioctl(fd, USAGE_RETURN, bytes(56)))
    except OSError as err:
        if err.errno != errno.ENOTTY:
            raise
        counts = page_counts(fd)
    return dict(zip(MAPPER_FIELDS, counts))


def guest_counters(fields):
    return {key: int(value) for key, value in (word.split('=', 1) for word in fields)}

def lock_counts(fd):
    values = struct.unpack('=3Q',fcntl.ioctl(fd,0x8018450d,bytes(24)))
    return dict(zip(('calls','contended','wait_ns'),values))

def free_pages():
    with open('/dev/fc-e2pool','rb+',buffering=0) as ctl:
        return struct.unpack('=Q',fcntl.ioctl(ctl,0x8008450a,bytes(8)))[0]



def host_meminfo():
    lines=Path(f'/sys/devices/system/node/node{host_node()}/meminfo').read_text().splitlines()
    return {l.split()[2].rstrip(':'):int(l.split()[3]) for l in lines}


def sample_receipt(series, line, vcpus):
    _,index,target,cpu,rss,resident,late=line.split()
    index=int(index)
    spans=series['spans']
    if spans and spans[-1][1]+1==index: spans[-1][1]=index
    else: spans.append([index,index])
    series['count']+=1
    series['requested_core_s']+=float(target)
    series['guest_core_s']+=float(cpu)
    series['requested_mib_s']+=float(rss)
    series['resident_mib_s']+=int(resident)
    series['ram_clipped']+=round(float(rss))>int(resident)
    series['cpu_clipped']+=float(target)>vcpus
    series['max_late_s']=max(series['max_late_s'],float(late))


def core_seconds():
    selected={f'cpu{i}' for i in os.sched_getaffinity(0)}
    ticks=0
    for line in Path('/proc/stat').read_text().splitlines():
        cpu,*fields=line.split()
        if cpu in selected:
            ticks+=sum(int(fields[i]) for i in (0,1,2,5,6))
    return ticks/os.sysconf('SC_CLK_TCK')


def proc_seconds(proc):
    if proc is None:
        return 0.
    try:
        data = Path(f'/proc/{proc.pid}/stat').read_text().rsplit(')', 1)[1].split()
    except FileNotFoundError:
        # A serial reader may already have reaped a failed FC worker.
        return 0.
    return (int(data[11]) + int(data[12])) / os.sysconf('SC_CLK_TCK')


def nvme_stats():
    for line in Path('/proc/diskstats').read_text().splitlines():
        fields = line.split()
        if fields[2] == 'nvme0n1':
            return dict(nvme_read_bytes=int(fields[5])*512, nvme_write_bytes=int(fields[9])*512,
                        nvme_busy_ms=int(fields[12]))
    return dict(nvme_read_bytes=None, nvme_write_bytes=None, nvme_busy_ms=None)


class Worker:
    def __init__(self, host, ident, role, shape, legacy=False):
        self.mib, self.n0, self.rootfs = shape["mib"], shape["n0"], shape.get("rootfs")
        self.generation = shape.get('generation', 0)
        self.tier = shape.get('tier', 'dram' if host.memory == 'dram' else 'pool')
        self.sparse_dram = self.tier == 'dram' and (host.dram_overcommit or 'tier' in shape)
        self.vcpus = shape.get("vcpus", 2)
        self.meta_slot = shape.get("meta_slot")
        self.host = host
        self.role = role
        self.vm = f'vm-{ident}' if ident is not None else None
        if self.vm:
            self.directory = host.out / (self.vm + '-' + role)
            self.directory.mkdir()
        else:
            self.directory = Path(tempfile.mkdtemp(dir=host.out, prefix='shell-'+role+'-'))
        self.short = host.short / self.directory.name
        self.short.mkdir()
        self.api_sock = self.short / 'fc.sock'
        self.vsock = self.short / 'vsock'
        self.identity_short = None
        self.memlog_listener = None
        (self.directory/'api.sock').symlink_to(self.api_sock)
        self.proc = None
        self.serving = self.executing = self.in_command_rpc = False
        self.vcpu_wait_ns = {}
        self.sample_lock = threading.Lock()
        self.dram_fd = None
        self.fd = None if legacy or self.tier == 'dram' else memory(self.mib*256, self.n0*256, host.method == 2, host.sparse)
        self.cid = ident + 30 if ident is not None else None
        self.resident = None
        self.idle_since = None
        self.on_disk = False
        self.image_bytes = 0
        self.listener = None
        self.phases = []
        self.seq = 0
        self.pos = 0

    def attach_rootfs(self, ident):
        if self.rootfs:
            image = self.host.bundle / self.rootfs.format(vm=ident)
            if not image.is_file():
                raise FileNotFoundError(image)
            (self.directory/'data.raw').symlink_to(image)

    def metadata_slot(self, ident):
        lanes = len(self.host.ept.split(','))
        return self.meta_slot or (ident % lanes, (ident // lanes) * 80*MIB, 80*MIB)

    def identity(self, ident):
        h = self.host
        env = dict(FC_POOL_VM_ID=self.vm, FC_E2_CID=str(self.cid), FC_E2_VSOCK=str(self.vsock))
        if h.sparse:
            meta_devices=h.ept.split(',')
            lane, ept_offset, size = self.metadata_slot(ident)
            ept_bytes, table_bytes = metadata_sizes(self.mib)
            if size == ept_bytes + PAGE:
                table_bytes = PAGE
            if not (0 <= lane < len(meta_devices) and ept_offset >= 0 and ept_offset % PAGE == 0
                    and ept_offset + size <= LANE and
                    (size == ept_bytes + table_bytes or self.meta_slot is None)):
                raise ValueError(f'invalid private metadata extent: {self.meta_slot}')
            ept = meta_devices[lane]
            data_phys, ept_phys = h.geometry(ept)
            env.update(FC_E2_GENERATION=str(h.generation+self.generation), FC_NONCOHERENT_NODE='1' if self.role == 'A' else '2',
                       FC_EPT_DEVICE=ept, FC_EPT_OFFSET=str(ept_offset),
                       FC_EPT_PHYS=str(ept_phys+ept_offset), FC_EPT_DATA_BASE=str(data_phys),
                       FC_E2_META_OFFSET=str(ept_offset+ept_bytes), FC_E2_META_BYTES=str(table_bytes))
        previous = getattr(h, 'last_export', {}).get((ident, self.role))
        if previous is not None:
            env['FC_E2_PREVIOUS_EXPORT'] = str(previous)
        return env

    def bind_shell(self, ident, shape):
        self.generation = shape.get('generation', 0)
        self.vm, self.cid = f'vm-{ident}', ident+30
        self.rootfs, self.meta_slot = shape.get('rootfs'), shape.get('meta_slot')
        # The shell keeps its API and resident sockets; clients keep the VM's UDS.
        assigned = self.host.short / (self.vm+'-'+self.role)
        assigned.mkdir()
        self.identity_short = assigned
        self.vsock = assigned/'vsock'
        self.attach_rootfs(ident)
        (self.directory/'receiver.json').write_text(json.dumps(self.identity(ident)))
        self.listen_memlog()
        self.action('E2CloneStart')
        self.connect_resident()
        self.track_threads()

    def listen_memlog(self):
        if getattr(self.host, 'memlog', None) is not None:
            self.memlog_listener = self.host.memlog.listen(self.vsock, self.vm, self.generation, self.proc.pid)

    def connect_resident(self):
        if self.host.sparse and self.fd is not None:
            path = self.short/'resident.sock'
            wait_socket(self.proc, path)
            self.resident = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.resident.settimeout(180)
            self.resident.connect(str(path))

    def track_threads(self):
        self.schedstat = dict.fromkeys(Path(f"/proc/{self.proc.pid}/task").glob("*/schedstat"), 0)

        if getattr(self.host, 'steady', False):
            for path in self.schedstat:
                try:
                    thread = path.with_name('comm').read_text().strip()
                except FileNotFoundError:
                    continue
                if thread.startswith(('fc_vcpu', 'CPU ')):
                    self.vcpu_wait_ns[path] = 0

    def queue_wait_ns(self):
        for path in tuple(self.vcpu_wait_ns):
            try:
                self.vcpu_wait_ns[path] = int(path.read_text().split()[1])
            except (FileNotFoundError, ProcessLookupError):
                pass
        return sum(self.vcpu_wait_ns.values())

    def start(self, ident, standby, template=False, snapshot=None, dram_chunks=()):
        h = self.host
        clone = snapshot or getattr(self, 'clone_template', None)
        fd = str(self.fd)
        env = {k:v for k,v in os.environ.items() if not k.startswith('FC_') or
               k in ('FC_E2_FULL_INVALIDATE', 'FC_E2_SYNC_RETIRE')}
        if self.fd is not None:
            env.update(FC_ACK_CPU=str(min(os.sched_getaffinity(0))), FC_E2_RAM_FD=fd, FC_GUEST_NODE0_BYTES=str(self.n0*MIB),
                   FC_E2_METHOD=str(h.method), FC_E2_CONTROL=str(h.control),
                   FC_E2_STANDBY=str(int(standby)), FC_DAX_FIXED_HVA='0x400000000000')
            if getattr(h, 'guest_hmat', 'off') == 'on':
                env['FC_GUEST_HMAT'] = 'on'
        memlog = getattr(h, 'guest_memlog', 0)
        if template:
            env['FC_E2_TEMPLATE_OUT'] = str(h.template_out)
        room = getattr(h, 'snapshots', None)
        if room and not template:
            env.update(FC_E2_SNAPSHOT_OUT=str(room.path(self)),
                       FC_E2_SNAPSHOT_DIRECT=str(int(room.direct)))
        disk = getattr(h, 'disk_root', None)
        if disk and self.tier == 'pool' and ident is not None and not template:
            env['FC_E2_DISK_OUT'] = str(disk/self.vm)
            if snapshot:
                env.update(FC_E2_DISK_IN=str(snapshot), FC_E2_DISK_DRAM_CHUNKS=','.join(map(str, dram_chunks)))
            elif clone and not standby:
                env['FC_E2_DISK_SEED'] = str(clone)
        if clone:
            env['FC_E2_CLONE_STATE'] = str(clone/'state.bin')
        if self.tier == 'dram' and (template or clone or room):
            if self.dram_fd is None:
                self.dram_fd = memory(self.mib*256, 0, False, False)
            env['FC_DRAM_RAM_FD'] = str(self.dram_fd)
        if self.sparse_dram or self.dram_fd is not None:
            env['FC_DRAM_MEMFD'] = '1'
        if h.sparse and self.fd is not None:
            env.update(FC_RESIDENT_NATIVE='1', FC_RESIDENT_SOCK=str(self.short/'resident.sock'),
                       FC_E2_SEPARATE_DAEMON=str(int(h.separate_daemon)), FC_EPT_ADOPT='1',FC_NONCOHERENT='1',FC_DIRTY_LEDGER='1',
                       FC_EPT_DATA_BYTES=str(self.mib*MIB),FC_CXL_WINDOW_BYTES=str(h.capacity),
                       FC_EPT_PACKET=str(self.directory/'packet'),
                       FC_E2_GENERATION=str(h.generation),FC_E2_BITMAP=str(self.directory/'bitmap.json'),
                       FC_BG_PROMOTE='1' if h.promote_after_handoff else '0',FC_RESTORE_TIMING='1')
        if ident is not None:
            if self.fd is not None:
                env.update(self.identity(ident))
            elif memlog:
                env.update(FC_E2_CID=str(self.cid), FC_E2_VSOCK=str(self.vsock))
            if snapshot is None:
                self.attach_rootfs(ident)
        (self.directory/'fc.log').touch()
        log_mode = 'ab' if snapshot else 'wb'
        self.stopped = False
        self.vcpu_wait_ns.clear()
        with phase(self, 'process_start'):
            with (self.directory/'serial.log').open(log_mode) as serial, (self.directory/'stderr').open(log_mode) as err:
                self.pos = serial.tell()
                self.proc = subprocess.Popen(['setpriv','--pdeathsig','TERM','--',h.bundle/'firecracker','--no-seccomp','--api-sock',self.api_sock,
                                             '--level','Info','--log-path',self.directory/'fc.log'], stdin=subprocess.PIPE,
                                            stdout=serial,stderr=err,env=env,cwd=self.directory,pass_fds=tuple(f for f in (self.fd, self.dram_fd) if f is not None),
                                            preexec_fn=normal_priority)
            if hasattr(h, 'processes'):
                h.processes.started(self)
            wait_socket(self.proc,self.api_sock)
        args = boot_args(self, template)
        api(self.directory,'/machine-config','PUT',dict(vcpu_count=self.vcpus,mem_size_mib=self.mib,track_dirty_pages=self.tier!='dram'))
        if ident is None:
            self.action('E2PrepareShell')
            self.track_threads()
            return
        if memlog and not template:
            self.listen_memlog()
        if snapshot and not disk:
            with phase(self, 'snapshot_read') as detail:
                detail.update(fill_snapshot(self.dram_fd, snapshot, room.direct))
        if not clone:
            api(self.directory,'/boot-source','PUT',dict(kernel_image_path=str(h.bundle/'vmlinux'),
                initrd_path=str(h.bundle/'initramfs.cpio'),boot_args=args))
            if self.rootfs:
                api(self.directory,'/drives/data','PUT',dict(drive_id='data',is_root_device=False,
                    is_read_only=True,path_on_host='data.raw',io_engine=h.io_engine))
            if self.fd is not None or memlog:
                api(self.directory,'/vsock','PUT',dict(guest_cid=self.cid,uds_path=str(self.vsock)))
        with phase(self, 'state_load'):
            self.action('E2CloneStart' if clone else 'InstanceStart')
            if snapshot and room and room.direct:
                drop_snapshot_cache(snapshot, sync=False)
            elif snapshot:
                evict_snapshot_async(snapshot)  # Substrate evicts the image cache before Resume
        if clone:
            ready = 'E2_STANDBY_READY' if standby else 'E2_CLONE_PAUSED'
        else:
            with phase(self, 'guest_initialization'):
                ready = self.wait('E2_TEMPLATE_READY ' if template else 'FC_DRAM ' if self.tier=='dram' else 'FC_LEGACY ' if self.fd is None else 'E2_READY ',120)
        self.connect_resident()
        if h.tuned and self.fd is not None and not standby and not template:
            rpc(h.control, dict(op='headroom', vm=self.vm, node=1, pages=2048))
        self.track_threads()
        with phase(self, 'prepared' if standby else 'template_ready' if template else 'guest_start'):
            pass
        return ready

    def suspend_snapshot(self, root, direct):
        root.mkdir(parents=True, exist_ok=True)
        cpu = process_cpu_ns(self.proc)
        began = time.monotonic_ns()
        api(self.directory, '/vm', 'PATCH', dict(state='Paused'))
        paused = time.monotonic_ns()
        self.action('E2SnapshotSave')
        with (root/'image.json').open('rb') as metadata:
            meta = json.load(metadata)
            sync = time.monotonic_ns()
            if direct:
                os.fdatasync(metadata.fileno())
        bytes_written = sum((root/name).stat().st_size for name in SNAPSHOT_FILES)
        if direct:
            drop_snapshot_cache(root, sync=False)
        else:
            start_snapshot_writeback(root)  # Substrate: write-behind, no fsync on suspend
        stopping = time.monotonic_ns()
        self.close(measure_exit=True)
        self.serving = False
        self.api_sock.unlink(missing_ok=True)
        self.vsock.unlink(missing_ok=True)
        return dict(bytes_written=bytes_written, pause_ns=paused-began,
                    state_ns=meta['state_ns'], memory_write_ns=meta['memory_write_ns'],
                    sync_ns=meta['sync_ns']+stopping-sync, process_exit_ns=time.monotonic_ns()-stopping,
                    fc_cpu_ns=max(0, round(self.exit_cpu_s*1e9)-cpu))

    def suspend_disk(self, root):
        root.mkdir(parents=True, exist_ok=True)
        cpu = process_cpu_ns(self.proc)
        self.action('E2DiskSave')
        meta = json.loads((root/'image.json').read_text())
        bytes_written = sum((root/name).stat().st_size for name in SNAPSHOT_FILES)
        writeback = time.monotonic_ns()
        start_snapshot_writeback(root)
        stopping = time.monotonic_ns()
        self.close(measure_exit=True)
        self.serving = False
        self.api_sock.unlink(missing_ok=True)
        self.vsock.unlink(missing_ok=True)
        (self.short/'resident.sock').unlink(missing_ok=True)
        return dict(bytes_written=bytes_written, writeback_ns=stopping-writeback,
                    process_exit_ns=time.monotonic_ns()-stopping,
                    fc_cpu_ns=max(0, round(self.exit_cpu_s*1e9)-cpu),
                    released_node0_pages=meta['dram_pages'], released_node1_pages=meta['cxl_node0_pages']+meta['cxl_node1_pages'],
                    released_node0_cxl_pages=meta['cxl_node0_pages'],
                    released_mapper_registrations=1, released_fc_processes=1,
                    **{key: value for key, value in meta.items() if key.endswith('_ns')})

    def restore_snapshot(self, ident, root, dram_chunks=()):
        first = len(self.phases)
        disk = self.tier == 'pool'
        if disk:
            cached, mapped = snapshot_residency(root)
            bytes_read = sum((root/name).stat().st_size for name in SNAPSHOT_FILES)
        try:
            self.start(ident, False, snapshot=root, dram_chunks=dram_chunks)
            if disk:
                usage = mapper_stats(self.fd)
                backing = dict(reallocated_node0_pages=fcntl.ioctl(self.fd, 0x4518),
                               reallocated_node1_pages=usage['node0_homes']+usage['node1_homes'],
                               reallocated_node0_cxl_pages=usage['node0_homes'])
            with phase(self, 'snapshot_resume'):
                api(self.directory, '/vm', 'PATCH', dict(state='Resumed'))
                if self.serial('ping', timeout=30):
                    raise RuntimeError('restored guest did not answer')
        except BaseException:
            self.close()
            raise
        stages = {row['data']['name']: row['data'] for row in self.phases[first:]}
        state_load = stages['state_load']['wall_ns']
        if disk:
            read = json.loads((self.directory/'disk-restore.json').read_text())
            state_load = max(0, state_load - read['image_read_ns'])
            read.update(bytes_read=bytes_read, cache_share=cached/mapped if mapped else 0, **backing)
        else:
            sample = stages['snapshot_read']
            read = dict(image_read_ns=sample['wall_ns'], bytes_read=sample['bytes_read'], cache_share=sample['cache_share'])
        return dict(process_start_ns=stages['process_start']['wall_ns'], state_load_ns=state_load,
                    resume_ns=stages['snapshot_resume']['wall_ns'], fc_cpu_ns=process_cpu_ns(self.proc), **read)

    def wait(self, marker, timeout, observe=None):
        end = time.monotonic() + timeout
        path = self.directory/'serial.log'
        with changes(path,self.proc) as until, path.open('rb') as f:
            f.seek(self.pos)
            text = b''
            while time.monotonic() < end:
                block=f.read(65536)
                text += block
                lines = text.split(b'\n')
                for line in lines[:-1]:
                    self.pos += len(line)+1
                    line = line.decode(errors='replace').strip('\r')
                    if GUEST_ERROR.search(line):
                        raise RuntimeError(f'{path}: {line}')
                    if observe is not None:
                        observe(line)
                    if line.startswith(marker):
                        return line
                text = lines[-1]
                if len(block)==65536: continue
                if self.proc.poll() is not None:
                    if f.tell() < os.fstat(f.fileno()).st_size: continue
                    break
                until(end)
        raise RuntimeError(f'{self.vm}/{self.role} missed {marker}, see {self.directory}')

    def scheduled_cpu_ns(self):
        for path in self.schedstat:
            try:
                self.schedstat[path]=int(path.read_text().split()[0])
            except (FileNotFoundError,ProcessLookupError):
                pass  # Retain the last observed runtime of an exited thread.
        return sum(self.schedstat.values())

    def action(self, name):
        return api(self.directory,'/actions','PUT',{'action_type':name})

    def serial(self, op, command='', timeout=300):
        payload = base64.b64encode(command.encode()).decode()
        if op=='upload' or (op in ('run','exec') and len(payload)>768):
            for i in range(0,len(payload),768):
                if self.serial_line('part' if i else 'first',payload[i:i+768],timeout):
                    raise RuntimeError('guest command upload failed')
            return 0 if op=='upload' else self.serial_line(op+'file','0',timeout)
        if op=='execfile':
            return self.serial_line(op,'0',timeout)
        return self.serial_line(op,payload,timeout)

    def serial_line(self, op, payload, timeout=300):
        self.seq += 1
        self.proc.stdin.write(f'{self.seq} {op} {payload}\n'.encode())
        self.proc.stdin.flush()
        reply = {}
        def observe(line):
            tag, _, rest = line.partition(' ')
            seq, _, data = rest.partition(' ')
            if seq != str(self.seq):
                return
            if tag == 'E2_BOUNDARY_ERROR':
                raise RuntimeError(f'{self.vm}/{self.role}: {data}')
            if tag == 'E2_DEMOTE':
                fields = ('scanned','isolated','migrated','remaining','dropped','wall_ns','requests',
                          'bytes','host_wall_ns','host_cpu_ns','fallback_pages')
                reply['demote'] = dict(zip(fields, map(int, data.split()), strict=True))
            elif tag in ('E2_DEMOTE_IDLE', 'E2_BOUNDARY', 'E2_DEFLATE'):
                key = {'E2_DEMOTE_IDLE':'idle', 'E2_BOUNDARY':'boundary', 'E2_DEFLATE':'deflate'}[tag]
                reply[key] = guest_counters(data.split())
        rc = int(self.wait(f'E2_DONE {self.seq} ', timeout, observe).split()[-1])
        if op == 'demote' and payload and 'boundary' not in reply:
            raise RuntimeError(f'{self.vm}/{self.role} did not report the requested boundary')
        if (op in ('run','runfile') or (op == 'demote' and not payload)) and 'demote' not in reply:
            raise RuntimeError(f'{self.vm}/{self.role} did not report demote_all')
        return dict(rc=rc, **reply) if reply else rc

    def wait_promotion(self, offset):
        path = self.directory/'fc.log'
        end = time.monotonic()+300
        with changes(path,self.proc) as until, path.open() as stream:
            stream.seek(offset)
            partial = ''
            while time.monotonic()<end and self.proc.poll() is None:
                lines = (partial+stream.read()).split('\n')
                partial = lines.pop()
                for line in lines:
                    for tag,field in [('E2_IMPORT_JSON ','promote_chunks'),('E2_PROMOTE_JSON ','remaining')]:
                        if tag in line and json.loads(line.split(tag,1)[1])[field]==0:
                            return
                until(end)
        raise RuntimeError(f'promotion did not finish: {path}')

    def export_packet(self):
        self.resident.sendall(b'\x09')
        status, size = struct.unpack('<QQ', exact(self.resident, 16))
        if status:
            raise RuntimeError(f'resident export failed: {status}')
        return exact(self.resident, packet_size(size))

    def import_packet(self, data):
        self.resident.sendall(struct.pack('<BI', 10, packet_size(len(data))) + data)
        status, _ = struct.unpack('<QQ', exact(self.resident, 16))
        if status:
            raise RuntimeError(f'resident import failed: {status}')

    def retire_async(self):
        def retire():
            try:
                self.action('EptAdoptRetire')
            except Exception as err:
                self.retire_error = err
                print(f'{self.vm}/{self.role} retire failed: {err}',file=sys.stderr,flush=True)
        self.retire_error = None
        self.retirement = threading.Thread(target=retire,name=f'retire-{self.vm}',daemon=True)
        self.retirement.start()

    def listen_for_packet(self, address):
        if self.listener is not None:
            raise RuntimeError('hand-off listener already armed')
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind((address, 0))
            listener.listen(1)
            listener.settimeout(15)
            self.listener = listener
            self.ticket = secrets.token_bytes(32)
            return dict(address=listener.getsockname(), ticket=self.ticket.hex())
        except BaseException:
            listener.close()
            raise

    def receive_from_peer(self):
        # One endpoint and ticket per VM epoch, exchanged over controller RPC.
        with self.listener as listener:
            try:
                conn, _ = listener.accept()
            finally:
                self.listener = None
        with conn:
            conn.settimeout(180)
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.sendall(b'R')  # Exclude accept/dispatch queuing from the clock bracket.
            ticket = exact(conn, 16)
            arrived = time.monotonic_ns()
            if not secrets.compare_digest(ticket, self.ticket[:16]):
                raise ValueError('unexpected hand-off sender')
            with realtime(self.proc.pid):
                ready = time.monotonic_ns()
                conn.sendall(self.ticket[16:] + struct.pack('!QQ', arrived, ready))
                size, = struct.unpack('!I', exact(conn, 4))
                packet = exact(conn, packet_size(size))
                received = time.monotonic_ns()
                self.import_packet(packet)
                imported = time.monotonic_ns()
        return dict(received_ns=received, import_reply_ns=imported)

    def send_to_peer(self, endpoint):
        ticket = bytes.fromhex(endpoint['ticket'])
        with socket.create_connection(endpoint['address'], timeout=15) as conn:
            conn.settimeout(180)
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if exact(conn, 1) != b'R':
                raise ValueError('invalid hand-off greeting')
            sent = time.monotonic_ns()
            conn.sendall(ticket[:16])
            reply = exact(conn, 32)
            ack = time.monotonic_ns()
            if not secrets.compare_digest(reply[:16], ticket[16:]):
                raise ValueError('unexpected hand-off receiver')
            arrived, ready = struct.unpack('!QQ', reply[16:])
            with realtime(self.proc.pid):
                export_begin = time.monotonic_ns()
                packet = self.export_packet()
                sending = time.monotonic_ns()
                conn.sendall(struct.pack('!I', len(packet)) + packet)
        self.retire_async()
        # Bounds on destination CLOCK_MONOTONIC minus source CLOCK_MONOTONIC.
        return dict(export_begin_ns=export_begin, sending_ns=sending, offset_low_ns=ready-ack, offset_high_ns=arrived-sent)

    def stop_process(self, measure_cpu=False):
        if getattr(self, 'retirement', None):
            self.retirement.join()
        if self.proc and not getattr(self, 'stopped', False):
            self.queue_wait_ns()
            cpu_s = proc_seconds(self.proc)
            exited_cpu = stop(self.proc, measure_cpu)
            self.exit_cpu_s = cpu_s if exited_cpu is None else exited_cpu
            self.stopped = True
            if hasattr(self.host, 'processes'):
                self.host.processes.stopped(self, self.exit_cpu_s)

    def close(self, measure_exit=False):
        with self.sample_lock, ExitStack() as close:
            if self.memlog_listener is not None:
                self.host.memlog.remove(self.memlog_listener)
                self.memlog_listener = None
            if self.identity_short is not None:
                close.callback(shutil.rmtree, self.identity_short)
                self.identity_short = None
            if self.listener is not None: close.callback(self.listener.close)
            if self.resident is not None:
                close.callback(self.resident.close)
                self.resident = None
            if self.dram_fd is not None:
                close.callback(os.close, self.dram_fd)
                self.dram_fd = None
            if self.fd is not None:
                close.callback(os.close, self.fd)
                self.fd = None
            if self.proc:
                close.callback(self.proc.stdin.close)
                close.callback(self.stop_process, measure_exit)


class Processes:
    """Record FC lifetimes at the two operations that own them."""
    def __init__(self):
        self.lock = threading.Lock()
        self.live = {}
        self.exited_wait_ns = 0
        self.exited_cpu_s = 0
        self.events = []

    def event(self, worker, kind):
        self.events.append(dict(op=kind, t_ns=time.monotonic_ns(), vm=worker.vm, role=worker.role,
                                pid=worker.proc.pid, count=len(self.live)))

    def started(self, worker):
        with self.lock:
            self.live[worker.proc.pid] = worker
            self.event(worker, 'start')

    def stopped(self, worker, cpu_s):
        with self.lock:
            if self.live.pop(worker.proc.pid, None) is not None:
                self.exited_wait_ns += sum(worker.vcpu_wait_ns.values())
                self.exited_cpu_s += cpu_s
                self.event(worker, 'exit')


class SnapshotRoom:
    """Substrate-style booking: O(1) accounting, independent retries, eviction off the request path.

    charged = running VM memfd pages (1 s sample, provisional deltas between samples)
            + snapshot image page cache (cache mode; 1 s sample + provisional deltas)
            + bytes reserved by restores in flight.
    """
    def __init__(self, host, cap_bytes, direct):
        self.host = host
        self.root = host.out.parent/'snap'
        self.cap = cap_bytes
        self.direct = direct
        self.changed = threading.Condition()
        self.suspended = {}  # Insertion order is least recently suspended first.
        self.restoring = {}
        self.running_bytes = 0
        self.cache_bytes = 0
        self.evicting = False

    def path(self, worker):
        return self.root/worker.vm

    def cache(self):
        return {path: snapshot_residency(path)[0] for path in self.root.glob('vm-*')}

    def dram(self, sample):
        return sum(row['dram_bytes'] for row in sample['vms'].values())

    def charged(self):  # caller holds the lock
        return self.running_bytes + self.cache_bytes + sum(self.restoring.values())

    def sample(self):
        # Scan outside the room lock; suspends and restores must not queue behind the sampler.
        row = self.host.session_sample()
        cached = 0 if self.direct else sum(self.cache().values())
        running = self.dram(row)
        with self.changed:
            self.running_bytes, self.cache_bytes = running, cached
            charged = running + cached
            self.changed.notify_all()
            return dict(row, snapshot_cache_bytes=cached, running_vms=row['live_vms'],
                        suspended_vms=len(self.suspended), restoring_vms=len(self.restoring),
                        charged_dram_bytes=charged, dram_cap_bytes=self.cap,
                        dram_overshoot_bytes=max(0, charged-self.cap))

    def suspend(self, worker, bytes_written):
        with self.changed:
            self.suspended[worker] = bytes_written
            if not self.direct:
                self.cache_bytes += bytes_written  # provisional until the next sample
            self.changed.notify_all()

    def release(self, worker):
        with self.changed:
            self.suspended.pop(worker, None)
            path = self.path(worker)
            if path.exists():
                shutil.rmtree(path)
            self.changed.notify_all()

    def evict(self, want):
        """Substrate EvictFiles, least recently suspended first: clean images only, no lock held during I/O."""
        freed = 0
        try:
            with self.changed:
                order = [w for w in self.suspended if w not in self.restoring]
            for other in order:
                if freed >= want:
                    break
                path = self.path(other)
                try:
                    before = snapshot_residency(path)[0]
                    if before and not snapshot_unclean(path):
                        drop_snapshot_cache(path, sync=False)
                        freed += before - snapshot_residency(path)[0]
                except FileNotFoundError:
                    continue
        finally:
            with self.changed:
                self.cache_bytes = max(0, self.cache_bytes - freed)
                self.evicting = False
                self.changed.notify_all()

    @contextmanager
    def reserve(self, worker):
        with self.changed:
            need = self.suspended[worker]
            backoff = .05
            while True:
                if self.host.ending:
                    raise RuntimeError('session duration elapsed')
                over = self.charged() + need - self.cap
                if over <= 0:
                    self.restoring[worker] = need
                    break
                if not self.direct and not self.evicting:
                    self.evicting = True
                    threading.Thread(target=self.evict, args=(over,), daemon=True, name='snap-room-evict').start()
                self.changed.wait(backoff)  # Substrate resume retry: 50 ms backoff up to 1 s
                backoff = min(1, backoff*2)
        resumed = False
        try:
            yield
            resumed = True
        finally:
            with self.changed:
                del self.restoring[worker]
                if resumed:
                    del self.suspended[worker]
                    self.running_bytes += need  # provisional until the next sample
                    worker.serving = True
                self.changed.notify_all()


class PoolGuard:
    def __init__(self, host, reserve_mib):
        self.host = host
        self.reserve = reserve_mib * 256
        self.changed = threading.Condition()
        self.waiting = {}
        self.booked_cxl = 0
        self.stop = threading.Event()
        self.thread = None

    def notify(self):
        with self.changed:
            self.changed.notify_all()

    @contextmanager
    def claim(self, key, action, pages, timeout, node0_chunks=()):
        receipt = dict(daemon_cpu_ns=0)
        if not self.reserve and not node0_chunks:
            yield (), receipt
            return
        vm, role = key
        want = sum(count for _, count in node0_chunks)
        booking = 0
        cutoff = time.monotonic() + timeout

        def reserve_dram(pages):
            row = rpc(self.host.control, dict(op='disk_restore_dram', vm=f'vm-{vm}', pages=pages))
            receipt['daemon_cpu_ns'] += row['control_cpu_ns']
            return row['pages']

        with self.changed:
            try:
                while not self.host.ending:
                    free = free_pages() if self.reserve else 0
                    available = free - self.booked_cxl
                    can_book = not self.reserve or available >= self.reserve+pages-want
                    if want and can_book:
                        booking = reserve_dram(want)
                    chunks = []
                    dram = 0
                    for chunk, count in node0_chunks:
                        if dram + count <= booking:
                            chunks.append(chunk)
                            dram += count
                    cxl = pages - dram
                    if not self.reserve or available >= self.reserve + cxl:
                        if key in self.waiting:
                            self.host.emit('pool_guard', action='release', request=action, vm=vm, role=role, free_pages=free)
                        self.booked_cxl += cxl
                        break
                    if booking:
                        reserve_dram(0)
                        booking = 0
                    if action == 'demote':
                        self.host.emit('pool_guard', action='skip', request=action, vm=vm, role=role,
                                       free_pages=free, required_pages=self.reserve+self.booked_cxl+cxl)
                        chunks, cxl = None, 0
                        break
                    needed = cxl if can_book else pages-want
                    if key not in self.waiting:
                        self.host.emit('pool_guard', action='hold', request=action, vm=vm, role=role,
                                       free_pages=free, required_pages=self.reserve+self.booked_cxl+needed)
                    self.waiting[key] = needed
                    left = cutoff - time.monotonic()
                    if left <= 0:
                        raise RuntimeError(f'pool guard timed out waiting for {action} vm-{vm}')
                    self.changed.wait(min(.05, left))
                else:
                    raise RuntimeError('session duration elapsed')
            finally:
                self.waiting.pop(key, None)
        try:
            yield chunks, receipt
        finally:
            with self.changed:
                self.booked_cxl -= cxl
                self.changed.notify_all()
                if booking:
                    reserve_dram(0)

    def spill(self):
        with self.changed:
            target = self.reserve
            if self.waiting:
                target += min(self.waiting.values()) + self.booked_cxl
        free = free_pages()
        if free >= target:
            return False
        idle = sorted((w.idle_since, key) for key, w in list(self.host.workers.items()) if w.idle_since is not None)
        for since, key in idle:
            lock = self.host.starts.key_lock(key)
            if not lock.acquire(blocking=False):
                continue
            try:
                worker = self.host.workers.get(key)
                if worker is None or worker.idle_since != since or not worker.serving:
                    continue
                free = free_pages()
                if free >= target:
                    return False
                self.host.emit('pool_guard', action='suspend', vm=key[0], role=key[1],
                               free_pages=free, required_pages=target)
                try:
                    self.host.disk_suspend(key, worker, pressure=True)
                except Exception as error:
                    worker.idle_since = None
                    self.host.emit('pool_guard', action='suspend-error', vm=key[0], role=key[1],
                                   free_pages=free_pages(), error=str(error))
                    continue
                self.host.emit('pool_guard', action='suspended', vm=key[0], role=key[1], free_pages=free_pages())
                return True
            finally:
                lock.release()
        return False

    def run(self):
        while not self.stop.is_set() and not self.host.ending:
            if not self.spill():
                self.stop.wait(.05)

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join()


class Host:
    LOAD_PERIOD_S = 1.0  # schedstat reads of every FC thread once per second

    def load_sample(self):
        """Busy and run-queue-waiting cores of this host's FC threads over the last period."""
        with self.load_lock:
            return dict(self.load)

    def load_loop(self):
        prev, t0 = None, time.monotonic()
        while not self.load_stop.wait(self.LOAD_PERIOD_S):
            current = {}
            run = wait = 0
            for w in list(self.workers.values()):
                for path in list(getattr(w,'schedstat',{}) or ()):
                    try:
                        fields = path.read_text().split()
                        sample = int(fields[0]), int(fields[1])
                    except (FileNotFoundError,ProcessLookupError,IndexError,ValueError):
                        continue
                    current[path] = sample
                    if prev is not None:
                        earlier = prev.get(path, (0, 0))
                        run += max(0, sample[0]-earlier[0])
                        wait += max(0, sample[1]-earlier[1])
            now = time.monotonic()
            if prev is not None and now > t0:
                dt = (now-t0)*1e9
                with self.load_lock:
                    self.load = dict(busy=run/dt, wait=wait/dt, t=time.monotonic_ns(), period_s=now-t0)
            prev, t0 = current, now

    def __init__(self, args, short):
        self.__dict__.update(vars(args))
        self.processes = Processes()
        self.memlog = None
        self.session_lock = threading.RLock()
        self.ending = False
        self.emit = lambda *args, **fields: None
        self.retired = []
        self.last_export = {}
        self.load_lock = threading.Lock()
        self.load = dict(busy=0.0, wait=0.0, t=0, period_s=0.0)
        self.load_stop = threading.Event()
        self.short = Path(short)
        self.control = self.short/'copy.sock'
        self.workers = {}
        threading.Thread(target=self.load_loop, name='host_load', daemon=True).start()
        self.starts = Starts(self)
        self.daemon = None
        self.out.mkdir(parents=True,exist_ok=False)
        cap_mib = getattr(self, 'snapshot_cap_mib', 0)
        self.snapshots = SnapshotRoom(self, cap_mib*MIB, self.snapshot_direct) if cap_mib else None
        self.disk_root = self.out.resolve().parent/'snap' if getattr(self, 'disk_tiers', False) else None
        reserve_mib = getattr(self, 'pool_reserve_mib', 0) if self.sparse else 0
        self.pool_guard = PoolGuard(self, reserve_mib) if reserve_mib or self.disk_root else None
        if self.memory=='dram': return
        cmd = [self.bundle/'pvcopyd-fleet','--control',self.control,'--engine',self.engine,
               '--log',self.out/'pv.jsonl']
        budget = getattr(self, 'dram_budget_mib', None)
        if budget is not None:
            cmd += ['--dram-budget-mib', str(budget)]
        if self.tuned:
            cmd += ['--reuse-populated','--priority']
        if self.engine == 'dsa':
            cmd += ['--wq','/dev/dsa/wq0.0']
        self.daemon = subprocess.Popen(['setpriv','--pdeathsig','TERM','--',*cmd],stdout=sys.stderr,stderr=sys.stderr,
                                       preexec_fn=normal_priority)
        try:
            wait_socket(self.daemon,self.control)
        except BaseException:
            stop(self.daemon)
            raise
        if self.disk_root and reserve_mib:
            self.pool_guard.thread = threading.Thread(target=self.pool_guard.run, name='pool_guard', daemon=True)
            self.pool_guard.thread.start()

    def geometry(self, ept):
        def resource(path):
            return int((Path('/sys/bus/dax/devices')/Path(path).name/'resource').read_text(),0)
        return resource(self.data), resource(ept)

    def disk_suspend(self, key, worker, pressure=False):
        began, cpu = time.monotonic_ns(), time.thread_time_ns()
        root = self.disk_root/worker.vm
        idle = worker.idle_since
        worker.idle_since = None
        try:
            result = worker.suspend_disk(root)
        except BaseException:
            shutil.rmtree(root, ignore_errors=True)
            worker.image_bytes = 0
            raise
        worker.image_bytes = result['bytes_written']
        worker.on_disk = True
        cleared = time.monotonic_ns()
        self.call('metadata', slot=worker.metadata_slot(key[0]), operation='clear')
        result.update(released_ept_slots=1, released_metadata_slots=1,
                      metadata_release_ns=time.monotonic_ns()-cleared, room_wait_ns=0, pool_wait_ns=0,
                      wall_ns=time.monotonic_ns()-began, runner_cpu_ns=time.thread_time_ns()-cpu)
        result['cpu_ns'] = result['runner_cpu_ns'] + result['fc_cpu_ns'] + result['daemon_cpu_ns']
        if pressure:
            self.emit('boundary', action='disk-suspend', cause='pool-pressure', policy='tiers',
                      vm=key[0], role=key[1], generation=worker.generation, late_start_s=0,
                      wait_so_far_s=began/1e9-idle, **result)
        self.pool_guard.notify()
        return result

    def disk_restore(self, key, worker, timeout):
        vm, role = key
        began, cpu = time.monotonic_ns(), time.thread_time_ns()
        root = self.disk_root/worker.vm
        meta = json.loads((root/'image.json').read_text())
        count = worker.n0 // 2
        first = (worker.mib-worker.n0)//2 if self.method == 2 else 0
        populated = [0] * count
        chunk_bytes = 2*MIB
        for start, size in meta['extents']:
            end = min(start + size, (first + count)*chunk_bytes)
            start = max(start, first*chunk_bytes)
            while start < end:
                chunk = start//chunk_bytes
                edge = min(end, (chunk+1)*chunk_bytes)
                populated[chunk-first] += (edge-start)//PAGE
                start = edge
        # Empty node-0 chunks can still accept future DRAM allocations.
        plan = [(chunk, pages) for chunk, pages in enumerate(populated, first) if self.tier_restore == 'dram' or not pages]
        pending = time.monotonic_ns()
        with self.pool_guard.claim(key, 'restore', meta['image_bytes']//PAGE, timeout, plan) as (chunks, receipt):
            waited = time.monotonic_ns()-pending
            allocated = time.monotonic_ns()
            worker.fd = memory(worker.mib*256, worker.n0*256, self.method == 2, self.sparse)
            fd_ns = time.monotonic_ns()-allocated
            try:
                result = worker.restore_snapshot(vm, root, chunks)
            except BaseException:
                worker.close()
                self.unregister_if_present(worker)
                for path in (worker.api_sock, worker.vsock, worker.short/'resident.sock'):
                    path.unlink(missing_ok=True)
                self.call('metadata', slot=worker.metadata_slot(vm), operation='clear')
                raise
            worker.on_disk = False
            worker.serving = True
        shutil.rmtree(root)
        worker.image_bytes = 0
        result.update(placement=self.tier_restore, reallocated_ept_slots=1, reallocated_metadata_slots=1,
                      reallocated_mapper_registrations=1,
                      reallocated_fc_processes=1, ram_fd_ns=fd_ns, pool_wait_ns=waited, room_wait_ns=waited,
                      wall_ns=time.monotonic_ns()-began, runner_cpu_ns=time.thread_time_ns()-cpu)
        result['daemon_cpu_ns'] += receipt['daemon_cpu_ns']
        result['cpu_ns'] = result['runner_cpu_ns'] + result['fc_cpu_ns'] + result['daemon_cpu_ns']
        return result

    def unregister_if_present(self, worker):
        if self.daemon and worker.vm in rpc(self.control, dict(op='stats'))['vms']:
            rpc(self.control, dict(op='unregister', vm=worker.vm))

    def session_sample(self, queue_wait=True):
        with self.processes.lock:
            live = list(self.processes.live.values())
            wait = self.processes.exited_wait_ns
        rows = {}
        for w in live:
            # A mapper operation can sleep. Only teardown of this same worker
            # needs to wait for its sample to release the descriptor.
            with w.sample_lock:
                if queue_wait:
                    wait += w.queue_wait_ns()
                if not w.serving or w.proc.poll() is not None:
                    continue
                if self.sparse and w.fd is not None:
                    dram = fcntl.ioctl(w.fd, 0x4518)/256
                    stats = mapper_stats(w.fd)
                    cxl = (stats['node0_homes'] + stats['node1_homes'])/256
                elif self.snapshots:
                    # Account for memfd pages populated by the eager read even
                    # before the new VMM has faulted them into its page tables.
                    dram_bytes = os.fstat(w.dram_fd).st_blocks*512
                    dram = dram_bytes/MIB
                    cxl = 0
                    stats = dict(dram_bytes=dram_bytes)
                else:
                    stats = {}
                    try:
                        fields = Path(f'/proc/{w.proc.pid}/status').read_text().splitlines()
                    except (FileNotFoundError, ProcessLookupError):
                        continue
                    dram = next((int(l.split()[1])/1024 for l in fields if l.startswith('RssShmem:')), 0)
                    cxl = 0
                rows[w.vm] = dict(dram_mib=dram, cxl_mib=cxl, executing=w.executing,
                                  pid=w.proc.pid, generation=w.generation, **stats)
        return dict(live_vms=len(rows), fc_processes=len(live), vcpu_wait_ns=wait, vms=rows)

    def end_worker(self, key, active, generation, report_mapper=False):
        with self.starts.key_lock(key):
            self.last_export.pop(key, None)
            w = self.workers.get(key)
            if w is None:
                return
            with self.session_lock:
                w.serving = False
            w.stop_process()
            if active and w.fd is not None and self.daemon:
                stats = rpc(self.control, dict(op='unregister', vm=w.vm))['stats']
                w.phases.append(dict(event='E2_DAEMON',data=dict(op='unregister',reply=dict(stats=stats))))
            counts = mapper_stats(w.fd) if report_mapper and self.sparse and w.fd is not None else {}
            w.close()
            if self.snapshots:
                self.snapshots.release(w)
            if self.disk_root and w.tier == 'pool':
                root = self.disk_root/w.vm
                if root.exists():
                    shutil.rmtree(root)
            if self.pool_guard:
                self.pool_guard.notify()
            shutil.rmtree(w.short)
            archive = w.directory.with_name(f'{w.directory.name}-session-{generation}')
            w.directory.rename(archive)
            w.directory = archive
            self.retired.append((key, w))
            del self.workers[key]
            return dict(pid=w.proc.pid, mapper=counts) if report_mapper else w.proc.pid

    def call(self, op, vm=0, role='A', **args):
        if op == 'end_sessions':
            with self.session_lock:
                self.ending = True
                for w in list(self.workers.values()):
                    if w.in_command_rpc and w.proc:
                        w.queue_wait_ns()
                        w.proc.terminate()
            if self.snapshots:
                with self.snapshots.changed:
                    self.snapshots.changed.notify_all()
            if self.pool_guard:
                self.pool_guard.notify()
            return
        if op == 'end_worker':
            return self.end_worker((vm, role), args['active'], args['generation'], args.get('mapper_stats', False))
        if op == 'metadata':
            if not self.sparse:
                return
            lane, offset, size = args['slot']
            operations = 'zero\nwb\nquit\n' if args['operation']=='clear' else 'inv\nquit\n'
            for part in range(0, size, 64*MIB):
                subprocess.run([self.bundle/'metal-probe', self.ept.split(',')[lane], str(offset+part),
                                str(min(size-part,64*MIB))], input=operations, text=True,
                               stdout=subprocess.DEVNULL, check=True)
            return
        if op in ('dram','capacity','sample'):
            # Free plus clean inactive page cache; memfd faults reclaim it.
            info = host_meminfo()
            free = info['MemFree'] + info['Inactive(file)']
            if op=='dram': return free // 1024
            row = dict(busy_s=core_seconds(), host_dram_used_mib=(info['MemTotal']-free)/1024,
                       cxl_used_mib=0, cxl_free_mib=0, cxl_reserved_mib=0)
            if self.sparse:
                with open('/dev/fc-e2pool','rb+',buffering=0) as ctl:
                    available,reserved,busy=struct.unpack('=3Q',fcntl.ioctl(ctl,0x80184533,bytes(24)))
                row.update(cxl_used_mib=busy/256,cxl_free_mib=available/256,cxl_reserved_mib=reserved/256)
                row.update(pool_used_pages=busy, pool_free_pages=available-reserved)
            row['dram_free_mib'] = free/1024
            row['host_dram_node'] = host_node()
            if host_node() == 0:
                row['node0_used_mib'] = row['host_dram_used_mib']
            if op == 'sample':
                row.update(nvme_stats())
                if self.disk_root:
                    workers = list(self.workers.values())
                    row.update(vms_on_disk=sum(w.on_disk for w in workers),
                               image_bytes_on_disk=sum(w.image_bytes for w in workers))
                if getattr(self, 'steady', False):
                    if self.snapshots:
                        row.update(self.snapshots.sample())
                    else:
                        state = self.session_sample()
                        charged = round(sum(vm['dram_mib'] for vm in state['vms'].values())*MIB)
                        cap = self.dram_budget_mib*MIB if self.dram_budget_mib else None
                        row.update(state, snapshot_cache_bytes=0, running_vms=state['live_vms'], suspended_vms=0,
                                   charged_dram_bytes=charged, dram_cap_bytes=cap,
                                   dram_overshoot_bytes=max(0, charged-cap) if cap is not None else None)
                if getattr(self, 'guest_memlog', 0):
                    row['host_node_kib'] = {name: info[name] for name in
                        ('MemUsed', 'MemFree', 'FilePages', 'AnonPages', 'Active(file)',
                         'Inactive(file)', 'Shmem', 'Slab', 'PageTables') if name in info}
            return row
        if op in ('lend_free','take_free'):
            with open('/dev/fc-e2pool','rb+',buffering=0) as ctl:
                buf=bytearray(struct.pack('=3I',*args['interval']))
                fcntl.ioctl(ctl,0xc00c4534 if op=='lend_free' else 0x400c4535,buf)
                return struct.unpack('=3I',buf)
        if op == 'load':
            return self.load_sample()
        if op == 'free':
            return free_pages()
        if op == 'finish':
            self.close()
            free = free_pages() if self.sparse else None
            if args.get('timeline'):
                return dict(free=free, process_events=self.processes.events)
            return free
        key = vm,role
        if op == 'stock_shells':
            self.starts.stock(args['shape'], vm, role)
            return
        if op == 'prepare_receiver':
            return self.starts.prepare(vm, role, args['shape'], args['epoch'])
        if op in ('release_receiver', 'discard_receiver'):
            with self.starts.key_lock(key):
                if op == 'release_receiver' and self.last_export.get(key) == args['epoch']:
                    return
                worker = self.workers[key]
                if op == 'release_receiver':
                    worker.retirement.join()
                    if worker.retire_error:
                        raise worker.retire_error
                worker.close()
                # Release the identity's paths for the return trip; keep its receipts.
                shutil.rmtree(worker.short)
                suffix = f'-g{worker.generation}' if getattr(self,'steady',False) else ''
                path = worker.directory.with_name(worker.directory.name+suffix+'-'+op+'-'+str(args['epoch']))
                worker.directory.rename(path)
                worker.directory = path
                self.workers.pop(key)
                self.retired.append((key, worker))
                if op == 'release_receiver':
                    self.last_export[key] = args['epoch']
            return
        if op == 'template':
            with self.starts.slots:
                root = self.starts.templates.get(args['shape'], vm, role)
                return json.loads((root/'image.json').read_text())
        if op in ('boot', 'warm'):
            begin_cpu = time.thread_time_ns()
            ready = self.starts.create(vm, role, args['shape'], args.get('standby',False),
                                       warm=op=='warm', legacy=args.get('legacy',False),
                                       guard_timeout=args.get('command_timeout', 300))
            w = self.workers[key]
            w.generation = args['shape'].get('generation', 0)
            w.serving = op == 'boot' and not args.get('standby')
            if args.get('metrics'):
                cpu_ns = (time.thread_time_ns()-begin_cpu + w.scheduled_cpu_ns() +
                          getattr(w, 'image', {}).get('daemon_cpu_ns', 0))
                return dict(ready=ready, cpu_ns=cpu_ns)
            return ready
        if op == 'seal':
            if self.pool_guard:
                self.pool_guard.close()
            self.starts.close()
            for w in self.workers.values():
                w.stop_process()
            if not self.daemon: return {}
            active=rpc(self.control,{'op':'stats'})['vms']
            totals={vm:rpc(self.control,{'op':'unregister','vm':vm})['stats'] for vm in active}
            stop(self.daemon)  # flush the last per-request JSON records before readback
            return totals
        if op == 'evidence':
            receipts = {}
            serial_errors = {}
            recorded_samples = {}
            for (ident,r), w in [*self.retired, *self.workers.items()]:
                path = w.directory/'serial.log'
                if path.exists():
                    with path.open(errors='replace') as serial:
                        for line in serial:
                            if GUEST_ERROR.search(line):
                                serial_errors[f'{ident}-{r}'] = f'{path}: {line.strip()}'
                            if line.startswith('E2_SAMPLE '):
                                key=f'{ident}-{r}'
                                if key not in recorded_samples:
                                    recorded_samples[key]=dict(spans=[],count=0,requested_core_s=0.,guest_core_s=0.,
                                        requested_mib_s=0.,resident_mib_s=0.,ram_clipped=0,cpu_clipped=0,max_late_s=0.)
                                sample_receipt(recorded_samples[key],line,w.vcpus)
                rows = []
                log = w.directory/'fc.log'
                with log.open(errors='replace') if log.is_file() else nullcontext(()) as lines:
                    for line in lines:
                        match = re.search(r'(E2_[A-Z]+|METAL_BLOCK_IO|METAL_BLOCK_DRAIN_RETRY)_JSON (\{.*\})',line)
                        if match:
                            rows.append(dict(event=match[1],data=json.loads(match[2])))
                rows.extend(w.phases)
                if getattr(self,'steady', False):
                    for event in rows:
                        event['data']['session_generation'] = w.generation
                receipts.setdefault(f'{ident}-{r}', []).extend(rows)
            for (ident, r), rows in self.starts.refills.items():
                receipts.setdefault(f'{ident}-{r}', []).extend(rows)
            counts={'cpu':0,'dsa':0}
            if self.memory=='e2':
                with (self.out/'pv.jsonl').open() as stream:
                    for line in stream:
                        row=json.loads(line)
                        if row.get('kind')=='request' and row.get('status')==0:
                            counts[row['engine']]+=row['bytes']
            receipts['engine_bytes']=counts
            receipts['serial_errors']=serial_errors
            receipts['recorded_samples']=recorded_samples
            return receipts
        if op in ('stats','cpu'):
            if op == 'stats' and self.starts.pool:
                self.starts.pool.ready()
            workers = list(self.workers.items())
            with self.processes.lock:
                live = list(self.processes.live.values())
                fc_cpu = self.processes.exited_cpu_s + sum(proc_seconds(w.proc) for w in live)
                process_event_index = len(self.processes.events)
            cpu = {'fc_cpu_s':fc_cpu,
                   'daemon_cpu_s':proc_seconds(self.daemon),
                   'host_runner_cpu_s':time.process_time()}
            if op == 'cpu':
                if self.daemon:
                    registered=rpc(self.control,{'op':'stats'})['vms']
                    cpu['sync_requests']=sum(v['sync_requests'] for v in registered.values())
                return cpu
            rss = anon = shmem = hwm = 0
            tier_rss = dict(dram=0, pool=0)
            for w in live:
                with w.sample_lock:
                    if not w.proc or w.proc.poll() is not None:
                        continue
                    fields = dict(line.split(':',1) for line in Path(f'/proc/{w.proc.pid}/status').read_text().splitlines())
                worker_rss = int(fields['VmRSS'].split()[0])
                rss += worker_rss
                tier_rss[w.tier] += worker_rss
                anon += int(fields['RssAnon'].split()[0])
                shmem += int(fields['RssShmem'].split()[0])
                hwm += int(fields['VmHWM'].split()[0])
            info = host_meminfo()
            memory = dict(fc_rss_mib=rss/1024, fc_rss_by_tier_mib={t:kib/1024 for t,kib in tier_rss.items()},fc_anon_mib=anon/1024,fc_shmem_mib=shmem/1024,fc_sum_high_water_mib=hwm/1024,
                          host_dram_used_mib=(info['MemTotal']-info['MemFree'])/1024, host_dram_node=host_node())
            if host_node() == 0:
                memory['node0_used_mib'] = memory['host_dram_used_mib']
            pool_lock, pages, mapper = {}, {}, {}
            if self.sparse:
                backed = 0
                for (vm, role), w in workers:
                    with w.sample_lock:
                        if w.fd is None:
                            continue
                        name = f'{vm}-{role}'
                        backed += fcntl.ioctl(w.fd, 0x4518)
                        pool_lock[name] = lock_counts(w.fd)
                        pages[name] = page_counts(w.fd)
                        mapper[name] = mapper_stats(w.fd)
                memory['guest_local_dram_mib'] = backed/256
            return dict(cpu, memory=memory, fc_processes=len(live), process_event_index=process_event_index, allocated_cpus=len(os.sched_getaffinity(0)), cpu_ids=sorted(os.sched_getaffinity(0)),allocated_core_busy_s=core_seconds(),
                        pvcopy=rpc(self.control,{'op':'stats'}) if self.daemon else {},
                        pool_lock=pool_lock, pages=pages, mapper=mapper)
        if op in ('pool_idle', 'pool_activate', 'pool_suspend'):
            begin = time.monotonic_ns()
            with self.starts.key_lock(key):
                w = self.workers[key]
                if self.ending:
                    raise RuntimeError('session duration elapsed')
                if op == 'pool_idle':
                    if w.serving:
                        w.idle_since = time.monotonic()
                        self.pool_guard.notify()
                elif op == 'pool_activate':
                    w.idle_since = None
                    w.activated_at = time.monotonic()
                    if w.on_disk:
                        waited = time.monotonic_ns()-begin
                        result = self.disk_restore(key, w, args.get('command_timeout', 300))
                        result['worker_wait_ns'] = waited
                        result['wall_ns'] = time.monotonic_ns()-begin
                        return result
                elif not w.on_disk and w.serving and getattr(w, 'activated_at', 0) < args.get('decided', math.inf):
                    # A timer suspend decided before the next command's pool_activate but reaching
                    # the lock after it would close a VM that is about to run.
                    return self.disk_suspend(key, w)
            return
        w = self.workers[key]
        if op in ('snapshot_suspend', 'snapshot_restore'):
            begin, cpu = time.monotonic_ns(), time.thread_time_ns()
            with self.starts.key_lock(key):
                room = self.snapshots
                root = room.path(w)
                if op == 'snapshot_suspend':
                    result = w.suspend_snapshot(root, room.direct)
                    room.suspend(w, result['bytes_written'])
                else:
                    with room.reserve(w):
                        waited = time.monotonic_ns()-begin
                        result = w.restore_snapshot(vm, root)
                    result['room_wait_ns'] = waited
            result.update(runner_cpu_ns=time.thread_time_ns()-cpu, daemon_cpu_ns=0)
            result['cpu_ns'] = result['runner_cpu_ns'] + result['fc_cpu_ns']
            return result
        if op == 'reserve':
            try:
                fcntl.ioctl(w.fd,0x450b)
            except OSError as err:
                if err.errno == errno.ENOSPC: return False
                raise
            return True
        if op == 'action':
            return w.action(args['name'])
        if op == 'serial':
            if self.disk_root and args['name'] == 'demote':
                with self.starts.key_lock(key):
                    if w.on_disk:
                        return
                    if self.pool_guard.reserve:
                        # A demotion can first-touch one new CXL page for each
                        # resident node-0 page. Book the burst alongside restores.
                        pages = fcntl.ioctl(w.fd, 0x4518) + mapper_stats(w.fd)['node0_homes']
                        with self.pool_guard.claim(key, 'demote', pages, 0) as (allowed, _):
                            if allowed is not None:
                                return self.run_serial(w, args)
                        return
                    return self.run_serial(w, args)
            return self.run_serial(w, args)
        if op == 'pause':
            return api(w.directory,'/vm','PATCH',dict(state='Paused'))
        if op == 'resume':
            return api(w.directory,'/vm','PATCH',dict(state='Resumed'))
        if op == 'bitmap':
            w.seq += 1
            w.proc.stdin.write(f"{w.seq} bitmap 0\n".encode())
            w.proc.stdin.flush()
            line = w.wait('E2_BITMAP ',120)
            fields = dict(part.split('=') for part in line.split()[1:])
            descriptor = {k:int(val,0) for k,val in fields.items()}
            if w.wait(f'E2_DONE {w.seq} ',120).split()[-1] != '0':
                raise RuntimeError('guest hand-off bitmap failed')
            (w.directory/'bitmap.json').write_text(json.dumps(descriptor))
            return descriptor
        if op == 'listen':
            return w.listen_for_packet(args['address'])
        if op == 'send_to_peer':
            result = w.send_to_peer(args['endpoint'])
            w.serving = False
            return result
        if op == 'send':
            with realtime(w.proc.pid):
                data = w.export_packet()
            w.retire_async()
            w.serving = False
            return base64.b64encode(data).decode()
        if op in ('receive', 'receive_from_peer'):
            if op == 'receive':
                data = base64.b64decode(args['packet'], validate=True)
                with realtime(w.proc.pid):
                    w.import_packet(data)
                result = dict(status=204)
            else:
                result = w.receive_from_peer()
            w.serving = True
            if self.tuned:
                rpc(self.control, dict(op='headroom', vm=w.vm, node=1, pages=2048))
            return result
        raise ValueError(op)

    def run_serial(self, w, args):
        workload = args['name'] in ('run','runfile','exec','execfile')
        interruptible = getattr(self, 'steady', False) and (workload or args['name'] in ('upload','demote'))
        if interruptible:
            with self.session_lock:
                if self.ending:
                    raise RuntimeError('session duration elapsed')
                w.in_command_rpc = True
                w.executing = workload
        urgent = w.fd is not None and self.daemon and self.tuned and args['name'] in ('run','exec','execfile')
        if urgent:
            rpc(self.control, dict(op='deadline', vm=w.vm, at_ns=time.monotonic_ns()))
        try:
            if args.get('measure_cpu'):
                before = w.scheduled_cpu_ns()
                result = w.serial(args['name'],args.get('command',''),args.get('command_timeout',300))
                return dict(result=result, cpu_ns=w.scheduled_cpu_ns()-before)
            return w.serial(args['name'],args.get('command',''),args.get('command_timeout',300))
        except (RuntimeError, OSError) as err:
            if interruptible and self.ending:
                raise RuntimeError('session duration elapsed') from err
            raise
        finally:
            if interruptible:
                w.in_command_rpc = w.executing = False
            if urgent:
                rpc(self.control, dict(op='deadline', vm=w.vm, at_ns=0))

    def close(self):
        self.load_stop.set()
        if self.pool_guard:
            self.ending = True
            self.pool_guard.notify()
            self.pool_guard.close()
        with ExitStack() as close:
            if self.snapshots and self.snapshots.root.exists():
                close.callback(shutil.rmtree, self.snapshots.root)
            if self.disk_root and self.disk_root.exists():
                close.callback(shutil.rmtree, self.disk_root)
            if self.memlog: close.callback(self.memlog.close)
            if self.daemon: close.callback(stop,self.daemon)
            for w in self.workers.values(): close.callback(w.close)
            close.callback(self.starts.close)
            self.workers.clear()
            self.daemon=None


def serve():
    # The agent is mostly idle; when it acts it is on the hand-off or command
    # dispatch path, so it must not queue behind the VMs' vCPUs.
    os.setpriority(os.PRIO_PROCESS, 0, int(os.environ.get('E2_NICE', '-20')))
    p=argparse.ArgumentParser()
    p.add_argument('--steady', action='store_true')
    p.add_argument('--separate-daemon', action='store_true')
    add_options(p)
    p.add_argument('--boot-jobs', type=int, default=1)
    p.add_argument('--dram-overcommit',action='store_true')
    p.add_argument('--guest-budget',action='store_true')
    p.add_argument('--dram-budget-mib',type=int)
    p.add_argument('--snapshot-cap-mib',type=int,default=0)
    p.add_argument('--snapshot-direct',action='store_true')
    p.add_argument('--disk-tiers',action='store_true')
    p.add_argument('--tier-restore',choices=('cxl','dram'),default='cxl')
    p.add_argument('--pool-reserve-mib',type=int,default=1024)
    p.add_argument('--memory',choices=('dram','e2'),default='e2')
    p.add_argument('--promote-after-handoff',action='store_true',
                   help='copy node 0 residual homes back to destination DRAM after arrival (default: keep them on CXL)')
    p.add_argument('--bundle',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--method',type=int,choices=[1,2],required=True)
    p.add_argument('--generation',type=int,required=True)
    p.add_argument('--io-engine',choices=('Sync','Async'),default='Async')
    p.add_argument('--vms',type=int,required=True)
    p.add_argument('--capacity',type=int,default=2<<30)
    p.add_argument('--data',default='/dev/dax62.0')
    p.add_argument('--ept',default='/dev/dax63.0')
    p.add_argument('--engine',choices=['cpu','dsa'],default='dsa')
    for name in ('noscan','batch-promotion','remote-memmap','tuned','numa-fast'):
        p.add_argument('--'+name,action='store_true')
    p.add_argument('--sparse',action='store_true')
    args=p.parse_args()
    if args.warm_pool and args.start != 'restore': p.error('warm pool requires restore')
    if args.boot_jobs < 1 or args.warm_pool < 0: p.error('creation counts must be nonnegative and boot jobs positive')
    if args.start == 'restore' and (args.memory == 'e2' and not args.sparse):
        p.error('restore requires E2 sparse workers')
    # One host agent keeps a RAM fd and stdin pipe per worker, with temporary
    # serial/inotify/pidfds per active command. The daemon inherits this limit.
    soft,hard=resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted=(10 if args.guest_memlog else 8)*args.vms+64
    if hard!=resource.RLIM_INFINITY: wanted=min(wanted,hard)
    if soft!=resource.RLIM_INFINITY and soft<wanted:
        resource.setrlimit(resource.RLIMIT_NOFILE,(wanted,hard))
    write_lock=threading.Lock()
    with tempfile.TemporaryDirectory(prefix='fc47-') as short:
        host=Host(args,short)

        def reply(message):
            with write_lock:
                print(json.dumps(message), flush=True)

        host.emit = lambda kind, **row: reply(dict(host_event=kind, fields=row))

        if args.guest_memlog:
            from e2_memlog import GuestMemlog

            host.memlog = GuestMemlog(lambda row: reply(dict(guest_mem=row)))

        def handle(msg):
            try:
                request = msg['request']
                phase = request.pop('handoff_phase', None)
                if phase:
                    worker = host.workers[request['vm'], request['role']]
                    def sample():
                        # schedstat is ns per FC thread. Other workers and the
                        # shared daemon's unrelated requests never enter it.
                        fc = worker.scheduled_cpu_ns()
                        return time.monotonic_ns(), time.thread_time_ns(), fc
                    begin, runner, fc = sample()
                value = host.call(**request)
                if phase:
                    end, used, worker_cpu = sample()
                    epoch, side, name = phase
                    if name == 'preinvalidate':
                        value = dict(value or {}, agent_begin_ns=begin, agent_end_ns=end)
                    daemon = value['demote']['host_cpu_ns'] if name == 'demote_all' else 0
                    worker.phases.append(dict(event='E2_HOST_PHASE',data=dict(epoch=epoch,side=side,name=name,
                        start_ns=begin,end_ns=end,wall_ns=end-begin,cpu_ns=used-runner+worker_cpu-fc+daemon,
                        runner_cpu_ns=used-runner,fc_cpu_ns=worker_cpu-fc,daemon_cpu_ns=daemon)))
                result={'result':value}
            except Exception as err:
                result={'error':str(err)}
                # The harness only sees str(err); keep where it came from.
                print(f"agent op {msg.get('op')} vm {msg.get('vm')} failed:\n{traceback.format_exc()}", file=sys.stderr, flush=True)
            reply(dict(result, id=msg['id']))
        try:
            print('{"ready":true}',flush=True)
            # One extra worker for control while command readers sleep.
            with ThreadPoolExecutor(max_workers=args.vms+args.boot_jobs+2) as executor:
                for line in sys.stdin:
                    executor.submit(handle,json.loads(line))
        finally:
            host.close()


if __name__ == '__main__':
    def interrupt(signum, frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupt)
    signal.signal(signal.SIGHUP,interrupt)
    serve()
