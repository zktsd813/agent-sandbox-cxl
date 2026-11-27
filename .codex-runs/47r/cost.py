"""Ordinary-memory observations on bud05. No guest or hardware device is opened."""
import array
import ctypes
import json
import mmap
import os
from pathlib import Path
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import time

repo = Path(__file__).resolve().parents[2]
area = Path(sys.argv[1])
sys.path.insert(0, str(repo/'implementation/virtual_machine'))
sys.path.insert(0, str(repo/'harness/trace-replay'))
from e2_host import wait_socket, stop
from experiment import FCHost, fc_place

def elapsed(fn, count):
    wall, cpu = [], []
    for i in range(count):
        start, thread = time.perf_counter_ns(), time.thread_time_ns()
        fn(i)
        cpu.append(time.thread_time_ns()-thread)
        wall.append(time.perf_counter_ns()-start)
    return dict(n=count,median_wall_ns=statistics.median(wall),median_thread_ns=statistics.median(cpu))

def fleet(tmp, count):
    tmp.mkdir()
    ctl = tmp/'ctl'
    proc = subprocess.Popen([area/'bundle/pvcopyd-fleet','--engine','cpu','--control',ctl,'--log',tmp/'fleet.log'])
    def sched():
        return int(Path(f'/proc/{proc.pid}/schedstat').read_text().split()[0])
    streams = []
    try:
        wait_socket(proc,ctl)
        for i in range(count):
            vm = str(tmp/f'v{i}')
            fd = os.memfd_create('ram')
            try:
                os.ftruncate(fd,8<<20)
                regions = [dict(gpa=j<<22,size=4<<20,node=j,fd=0,fd_offset=j<<22,backing='memfd') for j in (0,1)]
                req = dict(op='register',vm=str(i),guest=dict(transport='firecracker',uds_path=vm,cid=30+i,port=9407),
                           regions=regions,policy=dict(headroom_pages=16))
                with socket.socket(socket.AF_UNIX) as s:
                    s.connect(str(ctl))
                    s.sendmsg([json.dumps(req).encode()+b'\n'],[(socket.SOL_SOCKET,socket.SCM_RIGHTS,array.array('i',[fd]))])
                    assert json.loads(s.makefile('rb').readline())['ok']
            finally:
                os.close(fd)
            stream=socket.socket(socket.AF_UNIX)
            stream.connect(vm+'_9407')
            streams.append(stream)
        time.sleep(.05)
        assert len(list(Path(f'/proc/{proc.pid}/task').iterdir()))==1
        start, cpu = time.monotonic_ns(), sched()
        time.sleep(1)
        idle, interval = sched()-cpu, time.monotonic_ns()-start
        def sync(i):
            msg=struct.pack('=IHHIIQ',0x50564350,1,3,i,2,0)+struct.pack('=QQQ',384,0,1024)*2
            s=streams[i%count]
            s.sendall(msg)
            data=s.recv(96,socket.MSG_WAITALL)
            assert len(data)==96 and struct.unpack_from('=H',data,6)[0]==0
        sync(0)
        cpu=sched()
        stats=elapsed(sync,512)
        return dict(idle_ns=idle,idle_wall_ns=interval,daemon_ns_per_sync=(sched()-cpu)/512,uds_sync=stats)
    finally:
        for s in streams: s.close()
        stop(proc)

def placement(tmp):
    # Same subprocess pipes, reader threads, JSON framing and mutex as local FCHost.
    code="""import sys,json
print('{"ready":true}',flush=True)
for s in sys.stdin:
    m=json.loads(s)
    print(json.dumps(dict(id=m['id'],result=1<<22)),flush=True)
"""
    a,b=[FCHost([sys.executable,'-Bc',code],tmp/f'host-{i}') for i in range(2)]
    active={'A':1,'B':0}; held={'A':0,'B':0}; free={'A':1<<22,'B':1<<22}
    try:
        def decide(i):
            free={k:h.call('free') for k,h in [('A',a),('B',b)]}
            dest=fc_place('A',True,active,free,held,192*256)
            assert dest=='B' and b.call('dram') and a.call('reserve')
        def pure(i): fc_place('A',True,active,free,held,192*256)
        return dict(in_process=elapsed(pure,10000),four_local_rpc=elapsed(decide,256))
    finally:
        a.close(); b.close()

def punch():
    fd=os.memfd_create('punch')
    os.ftruncate(fd,512*4096)
    libc=ctypes.CDLL(None,use_errno=True)
    try:
        with mmap.mmap(fd,0) as a, mmap.mmap(fd,0) as b:
            for i in range(512): a[i*4096]=1; assert b[i*4096]==1
            def discard(i):
                assert libc.fallocate(fd,3,ctypes.c_longlong(i*4096),ctypes.c_longlong(4096))==0
            measured=elapsed(discard,512)
            assert all(b[i*4096]==0 for i in range(512))
            return measured
    finally: os.close(fd)

def digest(tmp):
    src=(area/'fc/src/vmm/src/e2_handoff.rs').read_text()
    functions=[src[src.index('fn '+name+'('):src.index('\n}',src.index('fn '+name+'('))+2] for name in ['fnv','packet_digest']]
    bench="""
#[repr(C)] struct Timespec {sec:i64,ns:i64}
extern "C" { fn clock_gettime(clock:i32,t:*mut Timespec)->i32; }
fn thread_ns()->i64 {
    let mut t=Timespec{sec:0,ns:0}; assert_eq!(unsafe {clock_gettime(3,&mut t)},0);
    t.sec*1_000_000_000+t.ns
}
fn main() {
    for mib in [1024,4608,5632] {
        let slots=vec![17u32;mib*256];
        let (mut cpu,mut wall)=(Vec::new(),Vec::new());
        for _ in 0..33 {
            let start=std::time::Instant::now(); let t=thread_ns();
            std::hint::black_box(packet_digest(&[],std::hint::black_box(&slots)));
            cpu.push(thread_ns()-t); wall.push(start.elapsed().as_nanos());
        }
        cpu.sort_unstable();wall.sort_unstable();
        println!("{} {} {}",mib,cpu[16],wall[16]);
    }
}
"""
    rs=tmp/'digest.rs';rs.write_text('\n'.join(functions)+bench)
    exe=tmp/'digest'
    subprocess.run([area/'rust/bin/rustc','-Copt-level=3',rs,'-o',exe],check=True)
    return [dict(guest_mib=m,median_thread_ns=c,median_wall_ns=w)
            for m,c,w in (map(int,l.split()) for l in subprocess.check_output([exe],text=True).splitlines())]

with tempfile.TemporaryDirectory() as name:
    tmp=Path(name)
    print(json.dumps(dict(fleet={n:fleet(tmp/str(n),n) for n in [8,32]},placement=placement(tmp),
                          two_alias_memfd_punch=punch(),table_digest=digest(tmp)),indent=2))
