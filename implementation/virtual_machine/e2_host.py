"""One host process owns FC workers, their RAM fds and the shared pv-copy daemon."""
import argparse
import base64
import ctypes
import errno
import fcntl
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import resource
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from metal import api

MIB = 1 << 20
PAGE = 4096
CREATE = 0x40184501
USAGE = 0x80284509
AUDIT_SOURCE, AUDIT_EXPECT, AUDIT_READ = 0x450f, 0x40104510, 0x80484511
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


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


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


def lock_counts(fd):
    values = struct.unpack('=3Q',fcntl.ioctl(fd,0x8018450d,bytes(24)))
    return dict(zip(('calls','contended','wait_ns'),values))

def free_pages():
    with open('/dev/fc-e2pool','rb+',buffering=0) as ctl:
        return struct.unpack('=Q',fcntl.ioctl(ctl,0x8008450a,bytes(8)))[0]


def pool_smoke():
    # The allocator prefers the last returned slot. Inspect the real PFN and
    # verify that both the retained VMA and a different VM see the new backing.
    fds = []
    maps = []
    alias = None
    try:
        for _ in range(2):
            fds.append(memory(1024,512,False,True))
            maps.append(mmap.mmap(fds[-1],PAGE,offset=512*PAGE))
        a,b = maps
        a[:] = b'Q'*PAGE
        def pfn(view):
            va=ctypes.addressof(ctypes.c_char.from_buffer(view))
            with open('/proc/self/pagemap','rb',buffering=0) as f:
                value=struct.unpack('=Q',os.pread(f.fileno(),8,(va//PAGE)*8))[0]
            if not value >> 63 or not value % (1<<55):
                raise RuntimeError('PFN unavailable during physical scrub proof')
            return value % (1<<55)
        # Keep a daemon-like mapping in a second mm across punch and reuse.
        code="""import mmap,sys
with mmap.mmap(int(sys.argv[1]),4096,offset=512*4096) as view:
    print(int(view[:]==b'Q'*4096),flush=True)
    if sys.stdin.buffer.readline(): print(int(view[:]==bytes(4096)),flush=True)
"""
        alias=subprocess.Popen([sys.executable,'-Bc',code,str(fds[0])],pass_fds=(fds[0],),
                               stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        if alias.stdout.readline()!=b'1\n':
            raise RuntimeError('second process did not fault the source page')
        old=pfn(a)
        libc=ctypes.CDLL(None,use_errno=True)
        start, cpu = time.monotonic_ns(), time.thread_time_ns()
        if libc.fallocate(fds[0],3,ctypes.c_longlong(512*PAGE),ctypes.c_longlong(PAGE)):
            raise OSError(ctypes.get_errno(),'pool punch')
        wall_ns, cpu_ns = time.monotonic_ns()-start, time.thread_time_ns()-cpu
        if page_counts(fds[0])[1] or b[:] != bytes(PAGE) or pfn(b) != old:
            raise RuntimeError('4 KiB return/reuse/zero proof failed')
        b[:] = b'B'*PAGE
        alias.stdin.write(b'check\n')
        alias.stdin.flush()
        if alias.stdout.readline()!=b'1\n' or alias.wait(5)!=0:
            raise RuntimeError('daemon-like PTE still addresses the reassigned slot')
        if a[:] != bytes(PAGE) or pfn(a) == old or b[:] != b'B'*PAGE:
            raise RuntimeError('old VMA still aliases the returned page')
        return {'returned_bytes':PAGE,'same_pfn':True,'punch_wall_ns':wall_ns,'punch_cpu_ns':cpu_ns,'zero_errors':0,'old_aliases':0,'file_mapped_processes':2}
    finally:
        if alias:
            stop(alias)
            alias.stdin.close()
            alias.stdout.close()
        for m in maps: m.close()
        for fd in fds: os.close(fd)


def verify_bundle(bundle, cache_dir):
    bundle=bundle.resolve()
    cache_dir.mkdir(parents=True,exist_ok=True)
    cache=cache_dir/(hashlib.sha256(os.fsencode(bundle)).hexdigest()+'.json')
    try:
        old=json.loads(cache.read_text())
    except (FileNotFoundError,ValueError):
        old={}
    records={}
    checked=0
    def identity(st):
        return [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns]
    for line in (bundle/'SHA256SUMS').read_text().splitlines():
        digest,name=line.split('  ',1)
        relative=Path(name)
        if (not re.fullmatch('[a-f0-9]{64}',digest) or relative.is_absolute() or '..' in relative.parts
            or not relative.parts or name in records):
            raise ValueError(f'invalid bundle manifest line {line!r}')
        path=bundle/name
        record=[digest,*identity(path.stat())]
        if old.get(name)!=record:
            with path.open('rb') as stream:
                if identity(os.fstat(stream.fileno()))!=record[1:]:
                    raise ValueError(f'file changed before hashing: {path}')
                actual=hashlib.sha256()
                for chunk in iter(lambda: stream.read(4*MIB),b''):
                    actual.update(chunk)
                if actual.hexdigest()!=digest: raise ValueError(f'checksum mismatch: {path}')
            if identity(path.stat())!=record[1:]: raise ValueError(f'file changed while hashing: {path}')
            checked+=1
        records[name]=record
    if not records: raise ValueError('empty bundle manifest')
    if records!=old:
        with tempfile.NamedTemporaryFile('w',dir=cache_dir,delete=False) as f:
            json.dump(records,f)
        os.replace(f.name,cache)
    return dict(files=len(records),hashed=checked,reused=len(records)-checked)


def node0_meminfo():
    lines=Path('/sys/devices/system/node/node0/meminfo').read_text().splitlines()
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


class Worker:
    def __init__(self, host, ident, role, shape, legacy=False):
        self.mib, self.n0, self.rootfs = shape["mib"], shape["n0"], shape.get("rootfs")
        self.vcpus = shape.get("vcpus", 2)
        self.meta_slot = shape.get("meta_slot")
        self.host = host
        self.role = role
        self.vm = f'vm-{ident}'
        self.directory = host.out / (self.vm + '-' + role)
        self.directory.mkdir()
        self.short = host.short / (self.vm + '-' + role)
        self.short.mkdir()
        self.api_sock = self.short / 'fc.sock'
        self.vsock = self.short / 'vsock'
        (self.directory/'api.sock').symlink_to(self.api_sock)
        self.proc = None
        self.fd = None if legacy or host.memory=="dram" else memory(self.mib*256, self.n0*256, host.method == 2, host.sparse)
        self.cid = ident + 30
        self.phases = []
        self.seq = 0
        self.pos = 0

    def start(self, ident, standby):
        h = self.host
        fd = str(self.fd)
        env = {k:v for k,v in os.environ.items() if not k.startswith('FC_')}
        if self.fd is not None:
            env.update(FC_ACK_CPU=str(min(os.sched_getaffinity(0))), FC_E2_RAM_FD=fd, FC_GUEST_NODE0_BYTES=str(self.n0*MIB),
                   FC_POOL_VM_ID=self.vm, FC_E2_METHOD=str(h.method), FC_E2_CID=str(self.cid),
                   FC_E2_VSOCK=str(self.vsock), FC_E2_CONTROL=str(h.control),
                   FC_E2_STANDBY=str(int(standby)), FC_DAX_FIXED_HVA='0x400000000000')
        if h.memory == 'dram' and h.dram_overcommit:
            env['FC_DRAM_MEMFD'] = '1'
        if h.sparse:
            meta_devices=h.ept.split(',')
            if self.meta_slot is None:
                lane = ident % len(meta_devices)
                offset_mib = (ident // len(meta_devices)) * 80
            else:
                lane, offset_mib, size = self.meta_slot
                if not (0 <= lane < len(meta_devices) and offset_mib >= 0 and offset_mib % 16 == 0
                        and size == (80 if self.mib > 8192 else 32) and offset_mib + size <= 2048):
                    raise ValueError(f'invalid private metadata extent: {self.meta_slot}')
                env['FC_E2_COMPACT_META'] = '1'
            ept = meta_devices[lane]
            ept_offset = offset_mib * MIB
            data_phys, ept_phys = h.geometry(ept)
            env.update(FC_EPT_ADOPT='1',FC_NONCOHERENT='1',FC_DIRTY_LEDGER='1',
                       FC_NONCOHERENT_NODE='1' if self.role == 'A' else '2',
                       FC_EPT_DEVICE=ept,FC_EPT_OFFSET=str(ept_offset),
                       FC_EPT_PHYS=str(ept_phys+ept_offset),FC_EPT_DATA_BASE=str(data_phys),
                       FC_EPT_DATA_BYTES=str(self.mib*MIB),FC_CXL_WINDOW_BYTES=str(h.capacity),
                       FC_EPT_PACKET=str(self.directory/'packet'),FC_E2_META_OFFSET=str(ept_offset+16*MIB),
                       FC_E2_GENERATION=str(h.generation),FC_E2_BITMAP=str(self.directory/'bitmap.json'),
                       FC_BG_PROMOTE='1' if h.promote_after_handoff else '0',FC_RESTORE_TIMING='1')
            if h.handoff_checks: env.update(FC_METAL_PROOF='1',FC_E2_HANDOFF_CHECKS='1')
        if self.rootfs:
            image = h.bundle / self.rootfs.format(vm=ident)
            if not image.is_file():
                raise FileNotFoundError(image)
            (self.directory/'data.raw').symlink_to(image)
        (self.directory/'fc.log').touch()
        with (self.directory/'serial.log').open('wb') as serial, (self.directory/'stderr').open('wb') as err:
            self.proc = subprocess.Popen(['setpriv','--pdeathsig','TERM','--',h.bundle/'firecracker','--no-seccomp','--api-sock',self.api_sock,
                                         '--level','Info','--log-path',self.directory/'fc.log'], stdin=subprocess.PIPE,
                                        stdout=serial,stderr=err,env=env,cwd=self.directory,pass_fds=() if self.fd is None else (self.fd,))
        wait_socket(self.proc,self.api_sock)
        args = 'console=ttyS0 reboot=k panic=1 pci=off rdinit=/init nokaslr nmi_watchdog=0'
        if self.fd is not None:
            args += ' swiotlb=noforce'
            if h.noscan: args += ' e2_noscan=1'
            if h.batch_promotion: args += ' e2_batch_promotion=1'
            if h.remote_memmap: args += ' pv_remote_memmap=1'
        if self.rootfs:
            args += ' fc_rootfs=1'
        if self.fd is None:
            args += ' fc_dram=1 swiotlb=noforce' if h.memory=='dram' else ' fc_legacy=1'
        elif h.method == 2:
            args += ' movable_node'
        api(self.directory,'/machine-config','PUT',dict(vcpu_count=self.vcpus,mem_size_mib=self.mib,track_dirty_pages=h.memory!='dram'))
        api(self.directory,'/boot-source','PUT',dict(kernel_image_path=str(h.bundle/'vmlinux'),
            initrd_path=str(h.bundle/'initramfs.cpio'),boot_args=args))
        if self.rootfs:
            api(self.directory,'/drives/data','PUT',dict(drive_id='data',is_root_device=False,
                is_read_only=True,path_on_host='data.raw',io_engine=h.io_engine))
        if self.fd is not None:
            api(self.directory,'/vsock','PUT',dict(guest_cid=self.cid,uds_path=str(self.vsock)))
        self.action('InstanceStart')
        ready = self.wait('FC_DRAM ' if h.memory=='dram' else 'FC_LEGACY ' if self.fd is None else 'E2_READY ',120)
        if h.tuned and self.fd is not None and not standby:
            rpc(h.control, dict(op='headroom', vm=self.vm, node=1, pages=2048))
        self.schedstat = dict.fromkeys(Path(f"/proc/{self.proc.pid}/task").glob("*/schedstat"),0)
        return ready

    def wait(self, marker, timeout):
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
        demote=None
        if op in ('run','runfile','demote'):
            row=self.wait(f'E2_DEMOTE {self.seq} ',timeout).split()[2:]
            fields=('scanned','isolated','migrated','remaining','dropped','wall_ns','requests',
                    'bytes','host_wall_ns','host_cpu_ns','fallback_pages')
            demote=dict(zip(fields,map(int,row),strict=True))
        rc=int(self.wait(f'E2_DONE {self.seq} ',timeout).split()[-1])
        return {'rc':rc,'demote':demote} if demote is not None else rc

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

    def disk_check(self, expected, timeout):
        self.seq += 1
        payload=base64.b64encode(expected.encode()).decode()
        self.proc.stdin.write(f'{self.seq} disk {payload}\n'.encode())
        self.proc.stdin.flush()
        row=json.loads(self.wait('{"event":"trace_disk_check"',timeout))
        if self.wait(f'E2_DONE {self.seq} ',timeout).split()[-1]!='0':
            raise RuntimeError('guest disk check failed')
        return row

    def close(self):
        with ExitStack() as close:
            if self.fd is not None: close.callback(os.close,self.fd)
            if self.proc:
                close.callback(self.proc.stdin.close)
                close.callback(stop,self.proc)


class Host:
    LOAD_PERIOD_S = 1.0  # schedstat reads of every FC thread once per second

    def load_sample(self):
        """Busy and run-queue-waiting cores of this host's FC threads over the last period."""
        with self.load_lock:
            return dict(self.load)

    def load_loop(self):
        prev, t0 = None, time.monotonic()
        while not self.load_stop.wait(self.LOAD_PERIOD_S):
            run = wait = 0
            for w in list(self.workers.values()):
                for path in list(getattr(w,'schedstat',{}) or ()):
                    try:
                        f = path.read_text().split()
                        run += int(f[0]); wait += int(f[1])
                    except (FileNotFoundError,ProcessLookupError,IndexError,ValueError):
                        pass
            now = time.monotonic()
            if prev is not None and now > t0:
                dt = (now-t0)*1e9
                with self.load_lock:
                    self.load = dict(busy=max(0,run-prev[0])/dt, wait=max(0,wait-prev[1])/dt,
                                     t=time.monotonic_ns(), period_s=(now-t0))
            prev, t0 = (run,wait), now

    def __init__(self, args, short):
        self.__dict__.update(vars(args))
        self.load_lock = threading.Lock()
        self.load = dict(busy=0.0, wait=0.0, t=0, period_s=0.0)
        self.load_stop = threading.Event()
        threading.Thread(target=self.load_loop, name='host_load', daemon=True).start()
        self.short = Path(short)
        self.control = self.short/'copy.sock'
        self.workers = {}
        self.daemon = None
        self.out.mkdir(parents=True,exist_ok=False)
        if self.memory=='dram': return
        cmd = [self.bundle/'pvcopyd-fleet','--control',self.control,'--engine',self.engine,
               '--log',self.out/'pv.jsonl']
        if self.tuned:
            cmd += ['--reuse-populated','--priority']
        if self.engine == 'dsa':
            cmd += ['--wq','/dev/dsa/wq0.0']
        self.daemon = subprocess.Popen(['setpriv','--pdeathsig','TERM','--',*cmd],stdout=sys.stderr,stderr=sys.stderr)
        try:
            wait_socket(self.daemon,self.control)
        except BaseException:
            stop(self.daemon)
            raise

    def geometry(self, ept):
        def resource(path):
            return int((Path('/sys/bus/dax/devices')/Path(path).name/'resource').read_text(),0)
        return resource(self.data), resource(ept)

    def call(self, op, vm=0, role='A', **args):
        if op in ('dram','sample'):
            # Free plus clean inactive page cache (e.g. rootfs images just checksummed); memfd faults reclaim it.
            info = node0_meminfo()
            free = info['MemFree'] + info['Inactive(file)']
            if op=='dram': return free // 1024
            row = dict(busy_s=core_seconds(), node0_used_mib=(info['MemTotal']-free)/1024,
                       cxl_used_mib=0, cxl_free_mib=0, cxl_reserved_mib=0)
            if self.sparse:
                with open('/dev/fc-e2pool','rb+',buffering=0) as ctl:
                    available,reserved,busy=struct.unpack('=3Q',fcntl.ioctl(ctl,0x80184533,bytes(24)))
                row.update(cxl_used_mib=busy/256,cxl_free_mib=available/256,cxl_reserved_mib=reserved/256)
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
            return free_pages() if self.sparse else None
        if op == 'pool':
            return pool_smoke()
        key = vm,role
        if op == 'boot':
            w = Worker(self,vm,role,args['shape'],args.get('legacy',False))
            self.workers[key] = w
            return w.start(vm,args['standby'])
        if op == 'seal':
            for w in self.workers.values():
                if w.proc is not None:
                    stop(w.proc)
            if not self.daemon: return {}
            active=rpc(self.control,{'op':'stats'})['vms']
            totals={vm:rpc(self.control,{'op':'unregister','vm':vm})['stats'] for vm in active}
            stop(self.daemon)  # flush the last per-request JSON records before readback
            return totals
        if op == 'evidence':
            receipts = {}
            serial_errors = {}
            recorded_samples = {}
            for (ident,r), w in self.workers.items():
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
                        match = re.search(r'(E2_[A-Z]+|METAL_EPT_HVA_CHECK|METAL_BLOCK_IO|METAL_BLOCK_DRAIN_RETRY|METAL_PROMOTION_WINDOW)_JSON (\{.*\})',line)
                        if match:
                            rows.append(dict(event=match[1],data=json.loads(match[2])))
                rows.extend(w.phases)
                receipts[f'{ident}-{r}'] = rows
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
            cpu = {'fc_cpu_s':sum(proc_seconds(w.proc) for w in self.workers.values()),
                   'daemon_cpu_s':proc_seconds(self.daemon),
                   'host_runner_cpu_s':time.process_time()}
            if op == 'cpu':
                if self.daemon:
                    registered=rpc(self.control,{'op':'stats'})['vms']
                    cpu['sync_requests']=sum(v['sync_requests'] for v in registered.values())
                return cpu
            rss = anon = shmem = hwm = 0
            for w in self.workers.values():
                if not w.proc or w.proc.poll() is not None: continue
                fields = dict(line.split(':',1) for line in Path(f'/proc/{w.proc.pid}/status').read_text().splitlines())
                rss += int(fields['VmRSS'].split()[0])
                anon += int(fields['RssAnon'].split()[0])
                shmem += int(fields['RssShmem'].split()[0])
                hwm += int(fields['VmHWM'].split()[0])
            info = node0_meminfo()
            memory = dict(fc_rss_mib=rss/1024,fc_anon_mib=anon/1024,fc_shmem_mib=shmem/1024,fc_sum_high_water_mib=hwm/1024,
                          node0_used_mib=(info['MemTotal']-info['MemFree'])/1024)
            if self.sparse:
                memory['guest_local_dram_mib']=sum(fcntl.ioctl(w.fd,0x4518) for w in self.workers.values())/256
            return dict(cpu, memory=memory, allocated_cpus=len(os.sched_getaffinity(0)), cpu_ids=sorted(os.sched_getaffinity(0)),allocated_core_busy_s=core_seconds(),
                        pvcopy=rpc(self.control,{'op':'stats'}) if self.daemon else {},
                        pool_lock={f'{n}-{r}':lock_counts(w.fd) for (n,r),w in self.workers.items()} if self.sparse else {},
                        pages={f'{n}-{r}':page_counts(w.fd) for (n,r),w in self.workers.items()} if self.sparse else {})
        w = self.workers[key]
        if op == 'audit_source':
            fcntl.ioctl(w.fd, AUDIT_SOURCE)
            return
        if op == 'audit_expect':
            fcntl.ioctl(w.fd, AUDIT_EXPECT, struct.pack('=QQ', *args['hashes']))
            return
        if op == 'audit_read':
            data = bytearray(9 * 8)
            fcntl.ioctl(w.fd, AUDIT_READ, data)
            fields = ('source_node0','home_node0','home_node1','pages_node0','pages_node1',
                      'stale_precopy','first_stale','extra_nonzero','first_extra')
            return dict(zip(fields, struct.unpack('=9Q', data), strict=True))
        if op == 'profile':
            rows={}
            for line in (w.directory/'fc.log').read_text().splitlines():
                if 'E2_CPU_JSON ' in line:
                    data=json.loads(line.split('E2_CPU_JSON ',1)[1])
                    rows[data['vcpu']]=data
            if set(rows)!=set(range(w.vcpus)): raise RuntimeError('missing pre-run KVM CPU contract')
            return hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()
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
            urgent = self.daemon and self.tuned and args['name'] in ('run','exec','execfile')
            if urgent:
                rpc(self.control, dict(op='deadline', vm=w.vm, at_ns=time.monotonic_ns()))
            try:
                if args.get('measure_cpu'):
                    before = w.scheduled_cpu_ns()
                    result = w.serial(args['name'],args.get('command',''),args.get('command_timeout',300))
                    return dict(result=result, cpu_ns=w.scheduled_cpu_ns()-before)
                return w.serial(args['name'],args.get('command',''),args.get('command_timeout',300))
            finally:
                if urgent:
                    rpc(self.control, dict(op='deadline', vm=w.vm, at_ns=0))
        if op == 'pause':
            return api(w.directory,'/vm','PATCH',dict(state='Paused'))
        if op == 'resume':
            return api(w.directory,'/vm','PATCH',dict(state='Resumed'))
        if op == 'disk':
            return w.disk_check(args['expected'],args['command_timeout'])
        if op == 'settle':
            if self.promote_after_handoff:  # residual homes stay on CXL otherwise: nothing to wait for
                w.wait_promotion(w.import_offset)
            return
        if op == 'proof':
            w.seq += 1
            w.proc.stdin.write(f'{w.seq} proof 0\n'.encode())
            w.proc.stdin.flush()
            line = w.wait('E2_PROOF ',120)
            if w.wait(f'E2_DONE {w.seq} ',120).split()[-1]!='0':
                raise RuntimeError('guest proof failed')
            return line.split()[1:]
        if op == 'zones':
            w.seq += 1
            w.proc.stdin.write(f'{w.seq} zones 0\n'.encode())
            w.proc.stdin.flush()
            line = w.wait('E2_ZONES ',30)
            zones = {k:int(v) for k,v in (x.split('=') for x in line.split()[1:])}
            if w.wait(f'E2_DONE {w.seq} ',30).split()[-1] != '0' or not zones['cxl']:
                raise RuntimeError(f'invalid NUMA zones {zones}')
            if self.method == 2 and (not zones['movable'] or zones['fixed']):
                raise RuntimeError(f'node 0 has permanent allocations {zones}')
            return zones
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
        if op == 'send':
            w.action('EptAdoptExport')
            data = (w.directory/'packet').read_bytes()
            w.action('EptAdoptRetire')
            return base64.b64encode(data).decode()
        if op == 'receive':
            (w.directory/'packet').write_bytes(base64.b64decode(args['packet'],validate=True))
            w.import_offset=(w.directory/'fc.log').stat().st_size
            result = w.action('EptAdoptImport')
            if self.tuned:
                rpc(self.control, dict(op='headroom', vm=w.vm, node=1, pages=2048))
            return result
        raise ValueError(op)

    def close(self):
        self.load_stop.set()
        with ExitStack() as close:
            if self.daemon: close.callback(stop,self.daemon)
            for w in self.workers.values(): close.callback(w.close)
            self.workers.clear()
            self.daemon=None


def serve():
    p=argparse.ArgumentParser()
    p.add_argument('--dram-overcommit',action='store_true')
    p.add_argument('--memory',choices=('dram','e2'),default='e2')
    p.add_argument('--handoff-checks',action='store_true')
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
    for name in ('noscan','batch-promotion','remote-memmap','tuned'):
        p.add_argument('--'+name,action='store_true')
    p.add_argument('--sparse',action='store_true')
    args=p.parse_args()
    # One host agent keeps a RAM fd and stdin pipe per worker, with temporary
    # serial/inotify/pidfds per active command. The daemon inherits this limit.
    soft,hard=resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted=8*args.vms+64
    if hard!=resource.RLIM_INFINITY: wanted=min(wanted,hard)
    if soft!=resource.RLIM_INFINITY and soft<wanted:
        resource.setrlimit(resource.RLIMIT_NOFILE,(wanted,hard))
    write_lock=threading.Lock()
    with tempfile.TemporaryDirectory(prefix='fc47-') as short:
        host=Host(args,short)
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
                    daemon = value['demote']['host_cpu_ns'] if name == 'demote_all' else 0
                    worker.phases.append(dict(event='E2_HOST_PHASE',data=dict(epoch=epoch,side=side,name=name,
                        start_ns=begin,end_ns=end,wall_ns=end-begin,cpu_ns=used-runner+worker_cpu-fc+daemon,
                        runner_cpu_ns=used-runner,fc_cpu_ns=worker_cpu-fc,daemon_cpu_ns=daemon)))
                result={'result':value}
            except Exception as err:
                result={'error':str(err)}
            with write_lock:
                print(json.dumps(dict(result,id=msg['id'])),flush=True)
        try:
            print('{"ready":true}',flush=True)
            # One extra worker for control while command readers sleep.
            with ThreadPoolExecutor(max_workers=args.vms+1) as executor:
                for line in sys.stdin:
                    executor.submit(handle,json.loads(line))
        finally:
            host.close()


if __name__ == '__main__':
    def interrupt(signum, frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupt)
    signal.signal(signal.SIGHUP,interrupt)
    if sys.argv[1:2]==['verify-bundle']:
        print(json.dumps(verify_bundle(Path(sys.argv[2]),Path('/var/cache/fc-e2/checksums'))))
    else:
        serve()
