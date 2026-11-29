"""Inside TCG: two mapper instances, two private caches and real fleet COPY."""
import array
import ctypes
from contextlib import ExitStack, contextmanager
import errno
import fcntl
import json
import mmap
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time
from types import SimpleNamespace

import e2_host

PAGE=4096
PAGES=8192
N0=4096
MAPPED=2048
port=next(p for p in Path('/sys/class/virtio-ports').glob('*') if (p/'name').read_text().strip()=='fc50.timing')
timing=open('/dev/'+port.name,'r+b',buffering=0)


def boundary(event, tag):
    timing.write((event+' '+tag+'\n').encode())
    assert timing.readline()==b'go\n'


def control(path, request, fd):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(path))
        data=json.dumps(request).encode()+b'\n'
        n=sock.sendmsg([data],[(socket.SOL_SOCKET,socket.SCM_RIGHTS,array.array('i',[fd]))])
        sock.sendall(data[n:])
        reply=json.loads(sock.makefile('rb').readline())
        assert reply['ok'],reply
        return reply


def bits(pages, indices=()):
    result=array.array('Q',[0])*(pages//64)
    for i in indices: result[i//64]|=1<<(i%64)
    return result


def pointer(buf): return buf.buffer_info()[0]


exchange=ctypes.CDLL(str(Path(__file__).with_name('owner-log.so'))).exchange
exchange.argtypes=[ctypes.c_uint,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_size_t,ctypes.c_uint64,
                   ctypes.c_uint64,ctypes.c_size_t,ctypes.c_void_p]


def run(version, audit, corrupt=False, trial=0):
    with ExitStack() as stack:
        maps=[]
        sockets=[]
        api=object.__new__(e2_host.Host)
        api.workers={}
        for side in ('A','B'):
            with open(f'/dev/pool{version}{side}','rb+',buffering=0) as ctl:
                fd=fcntl.ioctl(ctl,e2_host.CREATE,bytearray(struct.pack('=3Q',PAGES,0,N0)))
            stack.callback(os.close,fd)
            maps.append(stack.enter_context(mmap.mmap(fd,PAGES*PAGE)))
            api.workers[0,side]=SimpleNamespace(fd=fd)
            path=Path(f'/tmp/ctl{version}{side}{trial}{int(audit)}{int(corrupt)}')
            daemon=subprocess.Popen(['/bin/pvcopyd-fleet','--control',path,'--engine','cpu','--log','/dev/null'])
            stack.callback(e2_host.stop,daemon)
            e2_host.wait_socket(daemon,path)
            sockets.append(path)
        source,dest=0,1
        cache=[ctypes.create_string_buffer(65536) for _ in ('A','B')]
        media=ctypes.create_string_buffer(65536)
        consumed=[1,1]
        def fd(host): return api.workers[0,'AB'[host]].fd
        def op(host,code,arg=0): return fcntl.ioctl(fd(host),code,arg)
        op(dest,0x4508)
        # More than a thousand resident but clean CXL pages on return hops.
        for i in range(N0,N0+MAPPED): maps[source][i*PAGE]=81
        for i in range(512): maps[source][i*PAGE]=41
        selected=bits(N0,range(512))
        for generation in range(1,7):
            costs={}
            @contextmanager
            def phase(name):
                tag=f'{version} {trial} {int(audit)} {int(corrupt)} {generation} {name}'
                boundary('BEGIN',tag)
                pair=costs.setdefault(name,[0,0])
                start,cpu=time.monotonic_ns(),time.thread_time_ns()
                yield pair
                pair[0]+=time.monotonic_ns()-start
                pair[1]+=time.thread_time_ns()-cpu
                boundary('END',tag)
            def job(count):
                for begin in range(0,count,1024):
                    length=min(1024,count-begin)*PAGE
                    start=(PAGES+begin)*PAGE
                    reply=control(sockets[source],dict(op='copy_homes',vm='vm-0',src=start,dst=start+N0*PAGE,
                                                       bytes=length),fd(source))
                    assert not reply['dsa']
                    costs[current][1]+=reply['cpu_ns']
                op(source,0x4516)
            # Real PVCP writes into DRAM outside the snapshot AND into a CXL
            # page that already had a home. Neither is in the guest dirty log.
            uds=f'/tmp/vm{source}'
            req=dict(op='register',vm='vm-0',e2pool=version==50,
                     guest=dict(transport='firecracker',uds_path=uds,cid=33,port=9407),
                     regions=[dict(gpa=i*N0*PAGE,size=N0*PAGE,node=i,fd=0,fd_offset=i*N0*PAGE,backing='memfd')
                              for i in (0,1)])
            control(sockets[source],req,fd(source))
            maps[source][0]=generation
            with socket.socket(socket.AF_UNIX) as conn:
                conn.connect(uds+'_9407')
                entries=[(N0*PAGE,700*PAGE,PAGE),(0,(N0+1)*PAGE,PAGE)]
                wire=struct.pack('=IHHIIQ',0x50564350,1,1,1,len(entries),0)
                conn.sendall(wire+b''.join(struct.pack('=3Q',*e) for e in entries))
                response=conn.recv(48,socket.MSG_WAITALL)
                assert struct.unpack('=IHHIIII3Q',response)[2:5]==(0,1,2)
            assert e2_host.rpc(sockets[source],dict(op='unregister',vm='vm-0'))['stats']['copy_bytes']==2*PAGE
            op(source,0x450b)
            before=bits(PAGES,range(N0,N0+MAPPED) if generation==1 else [0])
            if version==50: op(source,0x4513,before)
            current='precopy'
            with phase(current):
                copied=op(source,0x4502,selected)
                if version==50:
                    job(copied)
                    op(source,0x4519)
            late=bits(PAGES,[5,N0+2])
            maps[source][5*PAGE]=generation+8
            maps[source][(N0+2)*PAGE]=generation+20
            if audit: api.call('audit_source',role='AB'[source])
            current='finish'
            with phase(current):
                if version==50: op(source,0x4517)
                recopy=op(source,0x4503,late)
                if version==50: job(recopy)
            slots=array.array('I',[0])*PAGES
            changed=bits(PAGES)
            table=array.array('Q',[pointer(slots),pointer(changed)])
            with phase('table'):
                if version==50:
                    wb=op(source,0x4519)
                    op(source,0x4514,table)
                    assert exchange(1,cache[source],media,len(media),consumed[source],generation+1,PAGES,pointer(changed))==0
                    consumed[source]=generation+1
                else: wb=op(source,0x4504,slots)
            if audit: expected=api.call('audit_read',role='AB'[source])
            op(source,0x4505)
            if audit: api.call('audit_expect',role='AB'[dest],hashes=[expected['home_node0'],expected['home_node1']])
            def read_log():
                received=bits(PAGES)
                assert exchange(0,cache[dest],media,len(media),consumed[dest],generation+1,PAGES,pointer(received))==0
                table[1]=pointer(received)
                return received
            if corrupt and generation==3:
                changed=read_log()
                i=N0+2
                changed[i//64]&=~(1<<(i%64))
                op(dest,0x4515,table)
                try: op(dest,0x451a)
                except OSError as e: assert e.errno==errno.EILSEQ,e
                else: raise AssertionError('stale receiver passed AUDIT_EXPECT')
                print('TCG_NEGATIVE rejected_missing_invalidation',flush=True)
                return
            with phase('import'):
                if version==50:
                    changed=read_log()
                    op(dest,0x4515,table)
                    inv=op(dest,0x451a)
                    consumed[dest]=generation+1
                else: inv=op(dest,0x4506,slots)
            stale=None
            if audit:
                got=api.call('audit_read',role='AB'[dest])
                assert expected['source_node0']==got['home_node0']==expected['home_node0']
                assert got['home_node1']==expected['home_node1']
                stale=expected['stale_precopy']
                if version==50: assert stale==expected['extra_nonzero']==0
            allocated=PAGES-slots.count(0xffffffff)
            with phase('promotion'):
                for chunk in range(N0//512): op(dest,0x4507,chunk)
            for i,value in [(0,generation),(5,generation+8),(700,81),(N0+1,generation),(N0+2,generation+20)]:
                assert maps[dest][i*PAGE]==value,(version,generation,i,value)
            print('TCG_HOP '+json.dumps(dict(version=version,trial=trial,negative=corrupt,epoch=generation,checksums=audit,
                allocated=allocated,precopy=copied,recopy=recopy,wb=wb if version==50 else allocated,
                inv=inv if version==50 else allocated,stale=stale,phases=costs)),flush=True)
            source,dest=dest,source


for trial,order in enumerate(((49,50),(50,49))):
    for revision in order: run(revision,False,trial=trial)
if '--handoff-checksums' in sys.argv:
    run(50,True)
    run(50,True,True)
print('TCG_MAPPER_PASS',flush=True)
