#!/usr/bin/env python3
"""Two physical hosts, existing prepared EPT worker and packet APIs. No lab setup.

plan/preflight/dry-run never open a DAX device. run/probe require operator setup.
All remote writes must stay under --remote-root. No privilege escalation here.
"""
import argparse
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import queue
import statistics
import secrets
import shlex
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

from handoff_bench import HandoffController, Sandbox, MIB, PAGE, require

HERE = Path(__file__).resolve().parent
REMOTE = Path('/home/ijkim/agent-sandbox-cxl-metal')
BASE = 0x2880000000
DAX_BYTES = 2*1024**3
EPT_BYTES = 16*MIB
META_BYTES = 64*MIB
CHUNK = 2*MIB
WINDOW_BYTES = 2*DAX_BYTES-EPT_BYTES-META_BYTES
NO_HOME = (1<<64)-1
MAX_FRAME = 32*MIB

def sha(data): return hashlib.sha256(data).hexdigest()
def quoted(argv): return shlex.join([str(x) for x in argv])
def file_sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024**2),b''):h.update(chunk)
    return h.hexdigest()

def read_json(path): return json.loads(Path(path).read_text())
def save(path, value): Path(path).write_text(json.dumps(value, indent=2)+'\n')

def layout(devices, ram_device, ram_offset, ram_bytes, ept_device, ept_offset, metadata_device, metadata_offset):
    """Pure HPA arithmetic; the live preflight independently verifies every range."""
    def index(name):
        match=re.fullmatch(r'(?:/dev/)?dax([0-9]+)\.0',name)
        require(match is not None, 'Expected daxN.0')
        n=int(match[1]);require(33<=n<=63,'Only shared region1 dax33..63; dax32 is reserved')
        return n
    nums=[index(d) for d in devices]
    require(nums and nums==list(range(nums[0],nums[0]+len(nums))), 'Devices must be unique, sorted and contiguous')
    begin=BASE+nums[0]*DAX_BYTES
    def span(device, offset, size, alignment):
        n=index(device)
        require(n in nums and 0<=offset<DAX_BYTES and offset%alignment==0 and size>0,'Invalid device/offset alignment')
        start=BASE+n*DAX_BYTES+offset
        require(start+size<=begin+len(nums)*DAX_BYTES,'Range exceeds selected devices')
        return dict(device=f'/dev/dax{n}.0',offset=offset,bytes=size,phys=start,pool_offset=start-begin)
    require(ram_bytes%(2*MIB)==0,'RAM size must be a whole 2MiB chunk')
    ram=span(ram_device,ram_offset,ram_bytes,2*MIB)
    ept=span(ept_device,ept_offset,EPT_BYTES,EPT_BYTES)
    metadata=span(metadata_device,metadata_offset,META_BYTES,PAGE)
    for part in [ept,metadata]: require(part['offset']+part['bytes']<=DAX_BYTES,'EPT/metadata must each fit one DAX device')
    for a,b in [(ram,ept),(ram,metadata),(ept,metadata)]:
        require(a['phys']+a['bytes']<=b['phys'] or b['phys']+b['bytes']<=a['phys'],'CXL regions overlap')
    return dict(devices=[f'/dev/dax{n}.0' for n in nums],phys_base=begin,device_bytes=len(nums)*DAX_BYTES,
                ram=ram,ept=ept,metadata=metadata)

def get_layout(a):
    result=layout(a.devices,a.ram_device,a.ram_offset,a.memory_mib*MIB,a.ept_device,a.ept_offset,a.metadata_device,a.metadata_offset)
    window_end=result['ram']['phys']+WINDOW_BYTES
    require(window_end<=result['ept']['phys'] and window_end<=result['metadata']['phys'], 'CXL window overlaps EPT/metadata')
    require(window_end<=result['phys_base']+result['device_bytes'],'CXL window exceeds device span')
    validate_node0(getattr(a,'node0_mib',0),a.memory_mib)
    if getattr(a,'node0_mib',0):require(result['ram']['pool_offset']==0,'NUMA RAM must begin at device span offset 0')
    require(10<=getattr(a,'slit_remote',14)<=255,'SLIT remote distance must be 10..255')
    result['window_bytes']=WINDOW_BYTES
    return result

# Keep all lane placement, CPU roles and naming here. Default flush uses CPU4
# within each eight-core lane; flush8 reuses all eight CPUs while the guest is paused.
def lane_resources(number):
    require(number in [0,1,2], 'lane must be 0, 1 or 2')
    base=8*number;ram=62-2*number;ept=ram+1
    return dict(lane=number,devices=[f'dax{ram}.0',f'dax{ept}.0'],
        ram_device=f'dax{ram}.0',ram_offset=0,memory_mib=2048,
        ept_device=f'dax{ept}.0',ept_offset=1968*MIB,metadata_device=f'dax{ept}.0',metadata_offset=1984*MIB,
        dsa_wq=f'/dev/dsa/wq0.{number}',port=19124+number,cpus=list(range(base,base+8)),main_cpus=[base,base+1],
        vcpu_cpus=[base+2,base+3],promote_cpu=base+5,copy_cpus=list(range(base+2,base+7)),observer_cpu=base+7,flush_cpu=base+4,flush_cpus=list(range(base,base+8)))

def configure_lane(a,number):
    resource=lane_resources(number)
    for key in ['lane','devices','ram_device','ram_offset','memory_mib','ept_device','ept_offset','metadata_device','metadata_offset','port']:
        setattr(a,key,resource[key])
    a.flush_cpus=str(resource['flush_cpu'])
    return a

def selected_lane(a):
    return lane_resources(getattr(a,'lane',None) or 0)

def lane_socket(directory,number):
    return '/tmp/fcm-l'+str(number)+'-'+sha(str(directory).encode())[:16]+'.sock'

def validate_lane_cpus(a):
    cpus=flush_cpu_list(a.flush_cpus)
    require(set(cpus)<=set(selected_lane(a)['flush_cpus']), 'flush CPUs must stay in the lane flush worker range')

def lane_numbers(numbers,require_zero=True):
    require(numbers and len(numbers)==len(set(numbers)), 'lanes must be nonempty and unique')
    for number in numbers:lane_resources(number)
    if require_zero:require(0 in numbers,'suite requires lane0 for smoke and timing')
    return numbers

def thread_cpus(name, vcpus, lane=0):
    match=re.fullmatch(r'fc_vcpu (\d+)',name)
    if match:
        index=int(match[1]);require(index<vcpus,'Unexpected vCPU thread')
        return {lane_resources(lane)['vcpu_cpus'][index]}
    return set(lane_resources(lane)['main_cpus'])

def pin_threads(directory,vcpus,lane=0):
    pid=int((Path(directory)/'fc.pid').read_text().split()[0]);seen=[];vcpu_count=0
    for task in (Path('/proc')/str(pid)/'task').iterdir():
        name=(task/'comm').read_text().strip();cpus=thread_cpus(name,vcpus,lane)
        os.sched_setaffinity(int(task.name),cpus)
        require(os.sched_getaffinity(int(task.name))==cpus,'Thread affinity did not stick')
        seen.append(dict(tid=int(task.name),name=name,cpus=sorted(cpus)))
        if name.startswith('fc_vcpu '):vcpu_count+=1
    require(vcpu_count==vcpus,'Missing vCPU threads');return seen

def guest_debug_options():
    # Keep the default console level: verbose printk interleaves with one-line JSON records on ttyS0.
    # Panic, hung-task, soft-lockup and RCU-stall reports are KERN_ERR or above and still print.
    return (' softlockup_panic=1 sysctl.kernel.watchdog=1 watchdog_thresh=10'
            ' sysctl.kernel.hung_task_timeout_secs=20 hung_task_panic=1'
            ' sysctl.kernel.hung_task_all_cpu_backtrace=1 softlockup_all_cpu_backtrace=1'
            ' rcupdate.rcu_cpu_stall_timeout=10 rcupdate.rcu_cpu_stall_suppress=0'
            ' panic_on_warn=1 sysrq_always_enabled=1')

def api(directory, path, method, body, timeout=180):
    payload=json.dumps(body).encode();s=socket.socket(socket.AF_UNIX);s.settimeout(timeout)
    try:
        s.connect(os.path.realpath(Path(directory)/'api.sock'))
        s.sendall(f'{method} {path} HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n'.encode()+payload)
        response=bytearray()
        while b'\r\n\r\n' not in response:
            data=s.recv(65536);require(data,'Truncated Firecracker HTTP headers');response.extend(data)
        headers,body_bytes=bytes(response).split(b'\r\n\r\n',1)
        match=re.search(rb'(?im)^content-length: (\d+)',headers)
        length=int(match[1]) if match else 0
        while len(body_bytes)<length:
            data=s.recv(length-len(body_bytes));require(data,'Truncated Firecracker HTTP body');body_bytes+=data
        response=headers+b'\r\n\r\n'+body_bytes
        status=int(response.split(b' ',2)[1])
        require(status==204,f'Firecracker API {path}: {response!r}')
        return dict(status=status)
    finally: s.close()

def exact(s, size):
    result=bytearray()
    while len(result)<size:
        part=s.recv(size-len(result));require(part,'Truncated TCP frame');result.extend(part)
    return bytes(result)

def send_frame(s, data):
    require(len(data)<=MAX_FRAME,'Oversized TCP frame');s.sendall(struct.pack('!I',len(data))+data)

def receive_frame(s):
    size=struct.unpack('!I',exact(s,4))[0];require(size<=MAX_FRAME,'Oversized TCP frame')
    return exact(s,size)

class LogTail:
    """Keep offsets and partial lines; a poll never rescans an old log."""
    def __init__(self, path):
        self.path=Path(path);self.offset=0;self.pending='';self.rows=[]
    def poll(self):
        if not self.path.exists():return
        with self.path.open() as stream:
            stream.seek(self.offset);data=stream.read();self.offset=stream.tell()
        lines=(self.pending+data).split('\n');self.pending=lines.pop()
        for line in lines:
            require('Kernel panic' not in line and 'TRACE_FATAL' not in line,'Guest failed: '+line)
            for marker in ['RESTORE_TIMING ', 'GUEST_ACK_JSON ', 'EPT_RELEASE_JSON ', 'NONCOHERENT_JSON ', 'EPT_TIER_JSON ', 'EPT_BGPROMOTE_JSON ', 'EPT_BGPROMOTE_BATCH_JSON ', 'DEMOTE_COPY_JSON ', 'OLD_HOME_CLEAN_JSON ', 'RELEASE_INVALIDATE_JSON ', 'DSA_WAIT_JSON ', 'DSA_OPERATION_JSON ', 'THREAD_CPU_JSON ', 'NODE0_BENCH_JSON ', 'GUEST_NUMA_JSON ']:
                if marker in line:
                    self.rows.append((marker.strip(),json.loads(line.split(marker,1)[1])));break
            else:
                start=line.find('{"event":')
                if start>=0:
                    try:self.rows.append(('guest',json.loads(line[start:])))
                    except json.JSONDecodeError:pass
    def wait(self, marker, match, timeout):
        deadline=time.monotonic()+timeout
        while True:
            self.poll()
            for i,(kind,row) in enumerate(self.rows):
                if kind==marker and match(row):
                    self.rows.pop(i);return row
            require(time.monotonic()<deadline,'Log event timeout: '+marker)
            time.sleep(.0005)

class Agent:
    """One run-scoped process per host; one full-duplex TCP connection."""
    def __init__(self, directory, token, hashes=False, heartbeat=False, pf_fixed=False, node0_bench=None):
        self.node0_bench=node0_bench
        self.directory=Path(directory);self.token=token;self.hashes=hashes;self.heartbeat=heartbeat
        self.guest=LogTail(self.directory/'fc.log');self.vmm=LogTail(self.directory/'vmm.log')
        self.pf_fixed=pf_fixed;self.pf_before=None
        self.diagnostic_lock=threading.Lock();self.diagnosed=False
        self.peer=None;self.ready=threading.Event();self.replies=queue.Queue();self.send_lock=threading.Lock()
    def attach(self, connection):
        self.peer=connection;connection.settimeout(None);connection.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
        threading.Thread(target=self.peer_loop,daemon=True).start();self.ready.set()
    def send(self, message):
        require(self.ready.wait(30),'Agent peer unavailable')
        data=json.dumps(dict(message,token=self.token)).encode()
        with self.send_lock:send_frame(self.peer,data)
        return len(data)+4
    def request(self, op, **body):
        self.send(dict(op=op,**body));return self.await_reply()
    def await_reply(self):
        reply=self.replies.get(timeout=180)
        if isinstance(reply,Exception):raise reply
        require(reply.get('ok'),str(reply));return reply['result']
    def action(self, name):return api(self.directory,'/actions','PUT',dict(action_type=name))
    def diagnose_timeout(self, error):
        with self.diagnostic_lock:
            if self.diagnosed:return
            self.diagnosed=True
            result=dict(error=str(error),monotonic_ns=time.monotonic_ns(),threads=[])
            try:
                pid,start=(self.directory/'fc.pid').read_text().split()
                proc=Path('/proc')/pid;text=(proc/'stat').read_text()
                require(text[text.rfind(')')+2:].split()[19]==start,'diagnostic PID identity mismatch')
                for task in sorted((proc/'task').iterdir()):
                    row=dict(tid=int(task.name))
                    for name in ['comm','stat','status','wchan','syscall','stack']:
                        try:row[name]=(task/name).read_text()
                        except OSError as e:row[name]=str(e)
                    result['threads'].append(row)
            except Exception as e:result['proc_error']=str(e)
            # Persist /proc evidence before a possibly unresponsive VMM API call.
            save(self.directory/'timeout-diagnostics.json',result)
            try:result['api']=api(self.directory,'/actions','PUT',dict(action_type='VcpuDiagnostics'),timeout=10)
            except Exception as e:result['api_error']=str(e)
            try:
                result['uart']=[]
                for line in (self.directory/'vmm.log').read_text(errors='replace').splitlines():
                    if 'VCPU_DIAGNOSTICS_JSON ' not in line:continue
                    row=json.loads(line.split('VCPU_DIAGNOSTICS_JSON ',1)[1])
                    if row.get('uart') is not None:result['uart'].append(dict(phase=row['phase'],**row['uart']))
                result['uart']=result['uart'][-2:]
            except Exception as e:result['uart_error']=str(e)
            save(self.directory/'timeout-diagnostics.json',result)
    def peer_loop(self):
        try:
            while True:
                raw=receive_frame(self.peer);received=time.monotonic_ns();message=json.loads(raw)
                require(secrets.compare_digest(message['token'],self.token),'Foreign agent token')
                if 'ok' in message:self.replies.put(message);continue
                try:
                    if message['op']=='ping':result={}
                    elif message['op']=='preinvalidate':
                        (self.directory/'memory-manifest.json').write_text(message['manifest'])
                        self.action('EptAdoptRetire');self.action('EptAdoptClean')
                        result=self.vmm.wait('NONCOHERENT_JSON',lambda r:r['event']=='preinvalidate',180)
                        if self.pf_fixed:self.pf_before=read_pf_fixed(self.directory)
                    elif message['op']=='prepare-import':
                        if self.pf_fixed and self.pf_before is None:
                            self.action('EptAdoptRetire')
                            self.pf_before=read_pf_fixed(self.directory)
                        result={}
                    elif message['op']=='packet':
                        packet=base64.b64decode(message['packet'],validate=True)
                        require(0<len(packet)<65536,'State packet bounds')
                        (self.directory/'ept.packet').write_bytes(packet)
                        if message['proof'] is not None:(self.directory/'proof.json').write_text(message['proof'])
                        before=self.pf_before;self.pf_before=None
                        require(not self.pf_fixed or before is not None,'Missing idle receiver pf_fixed sample')
                        self.action('EptAdoptImport')
                        bench=self.start_bench() if self.node0_bench else None
                        timing=self.vmm.wait('RESTORE_TIMING',lambda r:r['scope']=='ept_import',5)
                        ack=None
                        if self.heartbeat:
                            ack=self.vmm.wait('GUEST_ACK_JSON',lambda r:r['import_start']==timing['start_ns'],6)
                            require(ack.get('ack') is not None,'Guest ACK timeout')
                        ram_import=self.vmm.wait('NONCOHERENT_JSON',lambda r:r['event']=='import',5)
                        result=dict(node0_bench=bench,pf_fixed_before_resume=before,ram_import=ram_import,ok=True,wire_bytes=len(raw)+4,packet_sha256=sha(packet),packet_received_ns=received,import_timing=timing,guest_ack=ack)
                    else:raise RuntimeError('Unknown peer operation')
                    self.send(dict(ok=True,result=result))
                except Exception as e:self.send(dict(ok=False,error=str(e)))
        except Exception as e:self.replies.put(e)
    def start_bench(self):
        passes,ms,window,stride=self.node0_bench;token=secrets.token_hex(8);before=time.monotonic_ns()
        ready=self.command(dict(op='guest',command=f'node0_bench {token} {passes}:{ms}:{window}:{stride}',
            event='trace_node0_bench',label=token,timeout=30))
        return dict(ready=ready,host_before_ns=before,host_after_ns=time.monotonic_ns())
    def drain_cpu_receipts(self,release=False):
        release_row=self.vmm.wait('RELEASE_INVALIDATE_JSON',lambda r:True,180) if release else None
        self.vmm.poll();markers={'EPT_BGPROMOTE_BATCH_JSON','DEMOTE_COPY_JSON','OLD_HOME_CLEAN_JSON','RELEASE_INVALIDATE_JSON','DSA_WAIT_JSON','DSA_OPERATION_JSON','THREAD_CPU_JSON'}
        rows=[dict(marker=k,**r) for k,r in self.vmm.rows if k in markers or (k=='RESTORE_TIMING' and r.get('scope')=='ept_retire')]
        self.vmm.rows[:]=[(k,r) for k,r in self.vmm.rows if not (k in markers or (k=='RESTORE_TIMING' and r.get('scope')=='ept_retire'))]
        if release_row is not None:rows.append(dict(marker='RELEASE_INVALIDATE_JSON',**release_row))
        return rows
    def bg_wait(self,timeout):
        deadline=time.monotonic()+timeout
        while True:
            self.vmm.poll()
            for i,(kind,row) in enumerate(self.vmm.rows):
                if kind=='EPT_BGPROMOTE_JSON':
                    self.vmm.rows.pop(i);return row
            if time.monotonic()>=deadline:return None
            time.sleep(.001)
    def command(self, message):
        op=message['op']
        if op=='cpu-receipts':return self.drain_cpu_receipts(message.get('release',False))
        if op=='pf_fixed':return read_pf_fixed(self.directory)
        if op=='bg-wait':
            # Deadline is relative to this host's Import resume, not controller time.
            timeout=180 if message['wait']=='complete' else max(0,(message['resume_ns']+int(message['wait'])*1000000-time.monotonic_ns())/1e9)
            receipt=self.bg_wait(timeout)
            require(receipt is not None or message['wait']!='complete','Background promotion timeout')
            return dict(receipt=receipt)
        if op=='bench-collect':
            token=message['label']
            end=self.command(dict(op='guest',command=f'node0_bench_collect {token}',event='trace_node0_bench_end',label=token,timeout=30))
            rows=[r for k,r in self.guest.rows if k=='NODE0_BENCH_JSON']
            self.guest.rows=[(k,r) for k,r in self.guest.rows if k!='NODE0_BENCH_JSON']
            return dict(end=end,rows=rows)
        if op=='tier':
            (self.directory/'tier.json').write_text(json.dumps(dict(chunks=message['chunks'],eager=message['eager'])))
            started=time.monotonic_ns()
            api(self.directory,'/vm','PATCH',dict(state='Paused'))
            paused=time.monotonic_ns()
            self.action('MemoryTier')
            receipt=self.vmm.wait('EPT_TIER_JSON',lambda r:True,180)
            api(self.directory,'/vm','PATCH',dict(state='Resumed'))
            resumed=time.monotonic_ns()
            return dict(receipt=receipt,control_ns=resumed-started,paused_ns=resumed-paused,
                        started_ns=started,resumed_ns=resumed)
        if op=='api':return api(self.directory,message['path'],message['method'],message['body'])
        if op=='write':
            (self.directory/message['name']).write_bytes(base64.b64decode(message['data'],validate=True));return {}
        if op=='read':return dict(data=base64.b64encode((self.directory/message['name']).read_bytes()).decode())
        if op=='event':
            try:return self.guest.wait('guest',lambda r:r.get('event')==message['event'] and (message.get('label') is None or r.get('label')==message['label']),message.get('timeout',180))
            except RuntimeError as e:
                if str(e)=='Log event timeout: guest':self.diagnose_timeout(e)
                raise
        if op=='guest':
            fd=os.open(self.directory/'input',os.O_WRONLY|os.O_NONBLOCK)
            try:os.write(fd,(message['command']+'\n').encode())
            finally:os.close(fd)
            return self.command(dict(op='event',event=message['event'],label=message['label'],timeout=message['timeout']))
        if op=='rtt':
            samples=[]
            for _ in range(message.get('samples',21)):
                started=time.monotonic_ns();self.request('ping');samples.append(time.monotonic_ns()-started)
            return dict(samples_ns=samples,median_ns=int(statistics.median(samples)))
        if op=='preclean':
            # Tier publish emits internal clean receipts; this request owns only its fresh one.
            self.vmm.poll()
            self.vmm.rows[:]=[(k,r) for k,r in self.vmm.rows if not (k=='NONCOHERENT_JSON' and r.get('event')=='clean')]
            started=time.monotonic_ns()
            self.send(dict(op='preinvalidate',manifest=(self.directory/'memory-manifest.json').read_text()))
            self.action('EptAdoptClean')
            cleaned=self.vmm.wait('NONCOHERENT_JSON',lambda r:r['event']=='clean',180)
            clean_done=time.monotonic_ns();peer=self.await_reply()
            return dict(source=cleaned,peer=peer,early_start_ns=started,source_done_ns=clean_done,
                        exposed_preinvalidate_ns=time.monotonic_ns()-clean_done)
        if op=='prepare-import':return self.request('prepare-import')
        if op=='hop':
            self.action('EptAdoptExport')
            packet=(self.directory/'ept.packet').read_bytes();require(0<len(packet)<65536,'State packet bounds')
            proof=(self.directory/'proof.json').read_text() if self.hashes else None
            timing=self.vmm.wait('RESTORE_TIMING',lambda r:r['scope']=='ept_export',5)
            ram_export=self.vmm.wait('NONCOHERENT_JSON',lambda r:r['event']=='export',5)
            self.vmm.poll()
            releases=[r for kind,r in self.vmm.rows if kind=='EPT_RELEASE_JSON'];self.vmm.rows=[(k,r) for k,r in self.vmm.rows if k!='EPT_RELEASE_JSON']
            wire_bytes=self.send(dict(op='packet',packet=base64.b64encode(packet).decode(),proof=proof));sent=time.monotonic_ns()
            # This API begins only after sendall. The destination imports concurrently.
            self.action('EptAdoptRetire')
            reply=self.replies.get(timeout=180)
            if isinstance(reply,Exception):raise reply
            require(reply.get('ok'),str(reply));receiver=reply['result']
            require(receiver['packet_sha256']==sha(packet),'Peer packet mismatch')
            return dict(ram_export=ram_export,packet_bytes=len(packet),wire_bytes=wire_bytes,packet_sent_ns=sent,export_timing=timing,receiver=receiver,proof=proof,release_receipts=releases)
        raise RuntimeError('Unknown agent command: '+op)

def agent_main(a):
    agent=Agent(a.directory,a.token,a.hashes,a.heartbeat,a.pf_fixed,
        (a.node0_bench_passes,a.node0_bench_ms,a.node0_bench_window_ms,a.node0_bench_stride) if a.node0_bench else None)
    if a.bind:
        listener=socket.socket();listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        listener.bind((a.bind,a.port));listener.listen(1);listener.settimeout(60)
        print(json.dumps(dict(listening=listener.getsockname()[1])),flush=True)
        connection,_=listener.accept();listener.close();agent.attach(connection)
    else:
        agent.attach(socket.create_connection((a.peer_ip,a.port),timeout=60))
    print(json.dumps(dict(ready=True)),flush=True)
    try:
        for line in sys.stdin:
            message=json.loads(line)
            if message['op']=='quit':print(json.dumps(dict(ok=True,result={})),flush=True);break
            try:reply=dict(ok=True,result=agent.command(message))
            except Exception as e:reply=dict(ok=False,error=str(e))
            print(json.dumps(reply),flush=True)
    finally:
        agent.peer.shutdown(socket.SHUT_RDWR);agent.peer.close()

class AgentClient:
    def __init__(self, argv, stderr):
        self.process=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=stderr,text=True,bufsize=1)
    def read(self, timeout=180):
        import select
        require(select.select([self.process.stdout],[],[],timeout)[0],'Agent response timeout')
        line=self.process.stdout.readline();require(line,'Agent exited');return json.loads(line)
    def call(self, op, **body):
        self.process.stdin.write(json.dumps(dict(op=op,**body))+'\n');self.process.stdin.flush()
        reply=self.read(body.get('timeout',180)+25);require(reply.get('ok'),str(reply));return reply['result']
    def close(self):
        try:
            if self.process.poll() is None:self.call('quit')
        finally:
            try:self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:self.process.terminate();self.process.wait(timeout=10)
            self.process.stdin.close();self.process.stdout.close()

def stop_components(row, rtt_ns):
    source=row['packet_sent_ns']-row['export_timing']['stamps_ns']['pause_request']
    r=row['receiver'];ack=r['guest_ack']
    target=(ack['ack'] if ack else r['import_timing']['stamps_ns']['resume'])-r['packet_received_ns']
    require(source>=0 and target>=0,'Invalid local monotonic interval')
    return dict(source_pause_to_sent_ns=source,rtt_median_ns=rtt_ns,transport_estimate_ns=rtt_ns//2,
                receiver_packet_to_ack_ns=target,stop_ns=source+rtt_ns//2+target,
                endpoint='guest_ack' if ack else 'resume',transport_is_estimate=True)

def build_id(path):
    data=Path(path).read_bytes()
    if str(path).endswith('.zst'):data=subprocess.check_output(['zstd','-dc',str(path)])
    elif str(path).endswith('.xz'):
        import lzma
        data=lzma.decompress(data)
    off=struct.unpack_from('<Q',data,40)[0];size,n,idx=struct.unpack_from('<HHH',data,58)
    sections=[struct.unpack_from('<IIQQQQIIQQ',data,off+i*size) for i in range(n)]
    strings=sections[idx];names=data[strings[4]:strings[4]+strings[5]]
    for section in sections:
        if names[section[0]:].split(b'\0')[0]==b'.note.gnu.build-id':
            note=data[section[4]:section[4]+section[5]]
            return note[16:].hex()
    raise ValueError('Module build ID missing')

def flush_cpu_list(spec):
    cpus=[]
    for part in spec.split(','):
        require(re.fullmatch(r'\d+(?:-\d+)?',part) is not None,'Invalid flush CPU list')
        ends=part.split('-');first=int(ends[0]);last=int(ends[-1])
        require(first<=last<1024,'Invalid flush CPU range')
        cpus.extend(range(first,last+1))
    require(len(cpus)==len(set(cpus)),'Duplicate flush CPUs')
    return cpus

def inspect_host(devices, bundle, budget_gib, flush_spec="4", lane=0, copy_engine="cpu"):
    """Read sysfs/proc and ordinary files; stat devices without opening DAX/DSA/KVM."""
    def text(path):
        try: return Path(path).read_text().strip()
        except OSError as e: return {'unavailable':str(e)}
    def command(*args):
        r=subprocess.run(args,capture_output=True,text=True)
        return r.stdout.strip() if r.returncode==0 else {'unavailable':r.stderr.strip()}
    result=dict(euid=os.geteuid(),uname_v=command('uname','-v'),kernel=command('uname','-r'),cmdline=text('/proc/cmdline'),
        microcode=sorted(set(re.findall(r'^microcode\s*:\s*(\S+)',Path('/proc/cpuinfo').read_text(),re.M))),
        smt_active=text('/sys/devices/system/cpu/smt/active'),smt_control=text('/sys/devices/system/cpu/smt/control'),loadavg=text('/proc/loadavg'),numa=text('/sys/devices/system/node/node0/meminfo'),
        processes=[],dax={},modules={},hashes={},failures=[])
    free=re.search(r'MemFree:\s+(\d+)',result['numa']);clean=re.search(r'Inactive\(file\):\s+(\d+)',result['numa'])
    result['node0_free_kib']=int(free[1]) if free else 0
    # Inactive page cache is reclaimed on demand under --membind=0; count it toward the budget.
    result['node0_available_kib']=result['node0_free_kib']+(int(clean[1]) if clean else 0)
    if result['node0_available_kib']<(budget_gib+4)*1024**2: result['failures'].append('node0 memory below budget + 4GiB')
    for line in command('ps','-eo','pid,ppid,comm,args').splitlines()[1:]:
        fields=line.split(None,3)
        if len(fields)>2 and (fields[2]=='firecracker' or fields[2].startswith('qemu-system')): result['processes'].append(line)
    result['code_hashes']={name:file_sha(HERE/name) for name in ['metal.py','handoff_bench.py','ept_adopt.py','lab.py','nfs_bench.py','verify_swe_handoff.py','experiment_sources.py']}
    result['lsmod']=command('lsmod')
    result['device_users']={}
    for device in devices:
        r=subprocess.run(['fuser','-v','/dev/'+Path(device).name],capture_output=True,text=True)
        result['device_users'][device]=dict(rc=r.returncode,stdout=r.stdout,stderr=r.stderr)
    result['flush_cpus']=flush_cpu_list(flush_spec)
    resource=lane_resources(lane)
    result['copy_engine']=copy_engine
    if copy_engine=='dsa':
        import stat
        device=Path(resource['dsa_wq']);base=Path('/sys/bus/dsa/devices')/device.name
        fields=dict(mode='dedicated',type='user',state='enabled',block_on_fault='1')
        result['dsa']=dict(device=str(device),attributes={key:text(base/key) for key in fields})
        try:present=stat.S_ISCHR(device.stat().st_mode)
        except OSError:present=False
        result['dsa']['present']=present
        result['dsa']['accessible']=os.access(device,os.R_OK|os.W_OK)
        if not present:result['failures'].append('missing DSA WQ character device '+str(device))
        for key,value in fields.items():
            if result['dsa']['attributes'][key]!=value:result['failures'].append('DSA '+device.name+' requires '+key+'='+value)
        for key,minimum in [('max_batch_size',2),('max_transfer_size',CHUNK)]:
            value=text(base/key);result['dsa']['attributes'][key]=value
            if not isinstance(value,str) or not value.isdecimal() or int(value)<minimum:result['failures'].append('DSA '+device.name+' requires '+key+'>='+str(minimum))
        for key,value in dict(numa_node='0',state='enabled',pasid_enabled='1').items():
            actual=text(Path('/sys/bus/dsa/devices/dsa0')/key)
            result['dsa'][key]=actual
            if actual!=value:result['failures'].append('DSA0 requires '+key+'='+value)
    for cpu in resource['cpus']:
        if not Path(f'/sys/devices/system/cpu/cpu{cpu}/node0').exists():result['failures'].append(f'CPU {cpu} is not on NUMA0')
    for name in ['kvm','kvm_intel','kvm_amd','pool_memory_module']:
        p=Path('/sys/module')/name
        if p.exists():
            note=p/'notes/.note.gnu.build-id'
            result['modules'][name]=dict(srcversion=text(p/'srcversion'),build_id=note.read_bytes()[16:].hex() if note.exists() else None,refcount=text(p/'refcnt'),holders=sorted(x.name for x in (p/'holders').iterdir()))
    for device in devices:
        name=Path(device).name;p=Path('/sys/bus/dax/devices')/name
        driver=(p/'driver').resolve().name if (p/'driver').exists() else 'unbound'
        result['dax'][name]=dict(size=text(p/'size'),align=text(p/'align'),driver=driver)
        if result['dax'][name]!={'size':str(DAX_BYTES),'align':'4096','driver':'device_dax'}:
            result['failures'].append(name+' requires size=2GiB, device_dax, align=4096')
    manifest=bundle/'SHA256SUMS'
    if manifest.exists():
        for line in manifest.read_text().splitlines():
            expected,name=line.split(None,1);name=name.lstrip('* ')
            path=bundle/name
            require(not Path(name).is_absolute() and '..' not in Path(name).parts,'Unsafe asset manifest')
            actual=file_sha(path)
            result['hashes'][name]=actual
            if actual!=expected:result['failures'].append('asset mismatch '+name)
    else: result['failures'].append('missing bundle SHA256SUMS')
    result['kvm_parameters']={str(p):text(p) for p in [Path('/sys/module/kvm/parameters/dax_nested_root_sync'),Path('/sys/module/kvm/parameters/nx_huge_pages')]}
    result['cpu_topology']={str(i):[text(f'/sys/devices/system/cpu/cpu{i}/topology/{field}') for field in ['physical_package_id','core_id','thread_siblings_list']] for i in resource['cpus']}
    return result

def compare_hosts(a,b):
    issues=[]
    # root UUID differs, all other cmdline tokens must match exactly.
    for key in ['uname_v','kernel','microcode','hashes','smt_active']:
        if a[key]!=b[key]: issues.append('host mismatch: '+key)
    if a.get('code_hashes')!=b.get('code_hashes'):issues.append('host mismatch: runner code')
    if {k:v[:2] for k,v in a['cpu_topology'].items()}!={k:v[:2] for k,v in b['cpu_topology'].items()}:issues.append('host mismatch: selected physical cores')
    normalize=lambda s:[x for x in s.split() if not x.startswith('root=')]
    if normalize(a['cmdline'])!=normalize(b['cmdline']):issues.append('host mismatch: cmdline')
    return issues

class Metal(HandoffController):
    """Reuse guest protocol/frame/evidence helpers; replace all L1 operations."""
    def __init__(self,a):
        self.args=a;self.layout=get_layout(a);self.out=a.output.resolve();self.out.mkdir(parents=True,exist_ok=False)
        self.bundle=a.bundle.resolve();self.remote_bundle=a.remote_root/'bundle'
        self.receipts=[];self.transitions=[];self.active=[];self.launches=[];self.commands=[];self.trace_commands=[];self.api_events=[]
        self.control_timings=[];self.serial_number=0;self.memory_mib=a.memory_mib;self.vcpus=a.vcpus
        self.fixture=read_json(self.bundle/'manifest.json');self.trace=self.fixture['traces'][a.name]
        self.root=self.out/'workers';self.remote_run=remote_run(a)
        self.workers={r:Sandbox(vm=1,role=r,epoch=1,tier='dram') for r in ['A','B']}
        self.config={};self.token=secrets.token_hex(16);self.agents={};self.agent_logs=[];self.rtt={}
        for role,s in self.workers.items():
            s.directory=str((self.root if role=='A' else self.remote_run)/role)
            s.plan=s.directory+'/memory-plan.json';s.report=s.directory+'/memory-report.json';s.manifest_path=s.directory+'/memory-manifest.json'
    def host_command(self,role,argv):
        prefix=['nice','-n','19','numactl','--cpunodebind=0','--membind=0','taskset','-c',','.join(map(str,selected_lane(self.args)['main_cpus']))]
        return [*prefix,*map(str,argv)] if role=='A' else [*shlex.split(self.args.ssh_command),self.args.peer,quoted([*shlex.split(self.args.remote_exec_prefix),*prefix,*map(str,argv)])]
    def shell(self,role,body,kind,timeout=180):
        r=subprocess.run(self.host_command(role,['bash','-e']),input=body.encode(),capture_output=True,timeout=timeout)
        raw=r.stdout.decode();file=self.raw(kind,raw+r.stderr.decode());require(r.returncode==0,f'{role} {kind} failed: {r.stderr.decode()}')
        return raw,file
    def fetch_bytes(self,role,path,kind='fetch'):
        if role in self.agents:
            data=base64.b64decode(self.agents[role].call('read',name=Path(path).name)['data'])
            name=f'{len(self.receipts):04d}-{kind}.bin';(self.out/name).write_bytes(data)
            self.receipts.append(dict(file=name,kind=kind,sha256=sha(data)));return data
        r=subprocess.run(self.host_command(role,['cat',path]),capture_output=True,check=True,timeout=180)
        data=r.stdout;name=f'{len(self.receipts):04d}-{kind}.bin';(self.out/name).write_bytes(data)
        self.receipts.append(dict(file=name,kind=kind,sha256=sha(data)));return data
    def write_bytes(self,role,path,data,kind='write',after=''):
        require(not after,'No lab shell callbacks')
        if role in self.agents:
            self.agents[role].call('write',name=Path(path).name,data=base64.b64encode(data).decode());return
        script='from pathlib import Path;import sys;p=Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(sys.stdin.buffer.read())'
        subprocess.run(self.host_command(role,['python3','-c',script,path]),input=data,check=True,timeout=180)
    def api(self,role,directory,path,method,body):
        if role in self.agents:
            row=self.agents[role].call('api',path=path,method=method,body=body);self.api_events.append(dict(row,role=role,path=path));return row
        script="import sys;sys.path.insert(0,sys.argv[1]);import metal,json;metal.api(*sys.argv[2:5],json.loads(sys.argv[5]))"
        code=HERE if role=='A' else self.args.remote_root/'code'
        started=time.monotonic_ns()
        subprocess.run(self.host_command(role,['python3','-c',script,code,directory,path,method,json.dumps(body)]),check=True,timeout=180)
        row=dict(role=role,path=path,status=204,control_wall_ns=time.monotonic_ns()-started);self.api_events.append(row);return row
    def boot(self,role):
        s=self.workers[role];b=self.bundle if role=='A' else self.remote_bundle;l=self.layout;a=self.args
        env=dict(FC_CXL_RAM='1',FC_POOL_VM_ID='1',FC_POOL_RUN_EPOCH='1',FC_POOL_MEMORY_PLAN=s.plan,
            FC_POOL_MEMORY_REPORT=s.report,FC_POOL_MEMORY_MANIFEST=s.manifest_path,
            FC_POOL_MEMORY_METADATA_OFFSET=str(l['metadata']['pool_offset']),FC_DAX_FIXED_HVA='0x400000000000',
            FC_METAL_EPOCH_DIR=s.directory,FC_RESTORE_TIMING='1',FC_DIRTY_LEDGER='1',FC_NONCOHERENT='1',FC_NONCOHERENT_NODE='1' if role=='A' else '2',
            FC_EPT_ADOPT='1',FC_EPT_BASELINE=str(int(a.baseline)),FC_EPT_PACKET=s.directory+'/ept.packet',
            FC_EPT_DEVICE=l['ept']['device'],FC_EPT_OFFSET=str(l['ept']['offset']),FC_EPT_PHYS=str(l['ept']['phys']),
            FC_EPT_DATA_BASE=str(l['ram']['phys']),FC_EPT_DATA_BYTES=str(l['ram']['bytes']),FC_CXL_WINDOW_BYTES=str(l['window_bytes']),
            FC_METADATA_DEVICE=l['metadata']['device'],FC_METAL_DAX_DEVICES=','.join(l['devices']),
            FC_VCPU_CPU=str(selected_lane(a)['vcpu_cpus'][0]),FC_ACK_CPU=str(selected_lane(a)['observer_cpu']),
            FC_FLUSH_CPUS=a.flush_cpus,FC_RELEASE_INVALIDATE=str(int(a.release_invalidate)),
            FC_EPT_TIER_REQUEST=s.directory+'/tier.json',FC_EPT_FAIL=a.fail or '',FC_METAL_WORKLOAD=a.workload or 'swe')
        env.update(engine_environment(a))
        env.update(numa_environment(a,role,s.directory))
        if a.hashes:env.update(FC_METAL_PROOF=s.directory+'/proof.json',FC_METAL_PAGE_HASH=str(b/'page-hash'))
        if a.workload:env.update(FC_BENCH_EPOCH_GPA=str(64*MIB),FC_BENCH_INITIAL_EPOCH='1')
        image_path=b/(a.name+'.raw')
        # Unix socket paths are limited to 108 bytes; bind a short path and keep api.sock as a link to it.
        s.api_sock=lane_socket(s.directory,getattr(a,'lane',None) or 0)
        self.shell(role,f'test ! -e {shlex.quote(s.directory)}\nmkdir -p {shlex.quote(s.directory)}\nmkfifo {s.directory}/input\nln -s {shlex.quote(str(image_path))} {s.directory}/data.raw\nrm -f {s.api_sock}\nln -s {s.api_sock} {s.directory}/api.sock','worker-directory')
        self.write_bytes(role,s.directory+'/environment.json',json.dumps(env).encode())
        launch='unset FC_DIRTY_ORACLE FC_DIRTY_OUTPUT FC_METAL_PROOF FC_METAL_PAGE_HASH FC_BENCH_EPOCH_GPA FC_GUEST_NODE0_BYTES FC_GUEST_SLIT_REMOTE FC_POOL_FREE FC_POOL_STATE FC_BG_PROMOTE FC_BG_PROMOTE_BATCH FC_BG_PROMOTE_CPU FC_COPY_CPUS FC_COPY_ENGINE FC_DEMOTE_ENGINE FC_FLUSH_ENGINE FC_DSA_WAIT FC_CPU_ACCOUNTING FC_DSA_WQ\n'
        launch+='\n'.join('export '+shlex.quote(k+'='+v) for k,v in env.items())
        launch+='\ncd '+shlex.quote(s.directory)+'\nexec '+quoted([b/'firecracker','--no-seccomp','--api-sock',s.api_sock,'--log-path',s.directory+'/vmm.log'])+'\n'
        self.write_bytes(role,s.directory+'/launch.sh',launch.encode())
        self.shell(role,f'nohup bash -c {shlex.quote("exec 3<>"+s.directory+"/input; exec bash "+s.directory+"/launch.sh <&3")} > {s.directory}/fc.log 2> {s.directory}/stderr.log &\np=$!\npython3 - "$p" {s.directory}/fc.pid <<\'PID\'\nimport pathlib,sys\np=sys.argv[1];text=pathlib.Path("/proc/"+p+"/stat").read_text();start=text[text.rfind(")")+2:].split()[19];pathlib.Path(sys.argv[2]).write_text(p+" "+start+"\\n")\nPID\nfor i in $(seq 1 1000); do test ! -S {s.directory}/api.sock || exit 0; kill -0 "$p"; sleep .02; done\nexit 1','launch')
        self.active.append((role,s.directory));self.launches.append(dict(role=role,epoch=1,directory=s.directory))
        bootargs='console=ttyS0 loglevel=4 reboot=k panic=1 pci=off rdinit=/init'
        if a.guest_debug:bootargs+=guest_debug_options()
        bootargs+=guest_reservations(a.workload,a.dirty_mib,a.memory_mib,a.node0_mib,a.dirty_node,a.hashes and not a.measure,bench_enabled(a))
        if bench_enabled(a):
            start,size=node0_bench_region(a.workload,a.dirty_mib,a.node0_mib,a.dirty_node)
            bootargs+=f' lab_node0_bench_gpa={start*MIB} lab_node0_bench_bytes={size*MIB}'
        bootargs+=f' lab_node0_mib={a.node0_mib} lab_dirty_gpa={dirty_gpa(a.node0_mib,a.dirty_node)} nmi_watchdog=0'
        for path,body in [('/machine-config',dict(vcpu_count=a.vcpus,mem_size_mib=a.memory_mib,track_dirty_pages=True)),
            ('/boot-source',dict(kernel_image_path=str(b/'l2-vmlinux'),initrd_path=str(b/(a.name+'-initramfs.cpio')),boot_args=bootargs)),
            ('/drives/data',dict(drive_id='data',path_on_host='data.raw',is_root_device=False,is_read_only=True,cache_type='Writeback',io_engine='Async'))]:
            self.api(role,s.directory,path,'PUT',body)
        self.api(role,s.directory,'/actions','PUT',{'action_type':'InstanceStart'})
        code=HERE if role=='A' else self.args.remote_root/'code'
        script='import sys;sys.path.insert(0,sys.argv[1]);import metal,json;print(json.dumps(metal.pin_threads(sys.argv[2],int(sys.argv[3]),int(sys.argv[4]))))'
        self.shell(role,quoted(['python3','-c',script,code,s.directory,str(a.vcpus),str(getattr(a,'lane',None) or 0)]),'pin-threads')
        ready=self.event(s,'trace_ready')
        raw=self.fetch_bytes(role,s.directory+'/fc.log','boot-numa').decode(errors='replace')
        numa=[json.loads(line.split('GUEST_NUMA_JSON ',1)[1]) for line in raw.splitlines() if 'GUEST_NUMA_JSON ' in line]
        require(len(numa)==1,'Expected one GUEST_NUMA_JSON boot record')
        validate_guest_numa(numa[0],a.node0_mib,a.slit_remote)
        ready['numa']=numa[0]
        return ready
    def promote_metal(self,s):
        self.pause(s);l=self.layout
        plan=dict(operation='promote',vm_id='1',run_epoch='1',pool_path=l['devices'][0],allocation_generation=secrets.randbits(63) or 1,
                  ram_offset=l['ram']['pool_offset'])
        self.write_json('A',s.plan,plan)
        self.api('A',s.directory,'/actions','PUT',{'action_type':'MemoryTier'})
        self.write_json('A',s.plan,dict(operation='export',vm_id='1',run_epoch='1',pool_path=l['devices'][0]))
        self.api('A',s.directory,'/actions','PUT',{'action_type':'MemoryTier'})
        self.write_json('A',s.plan,dict(operation='export',vm_id='1',run_epoch='1',pool_path=l['devices'][0]))
        self.api('A',s.directory,'/actions','PUT',{'action_type':'MemoryTier'})
        self.resume(s);s.tier='cxl'
    def start_agents(self):
        for role in ['B','A']:
            code=HERE/'metal.py' if role=='A' else self.args.remote_root/'code/metal.py'
            argv=['python3','-u',code,'agent','--directory',self.workers[role].directory,'--token',self.token,'--port',str(self.args.port)]
            argv+=['--bind',self.args.b_ip] if role=='B' else ['--peer-ip',self.args.b_ip]
            if self.args.hashes:argv+=['--hashes']
            if self.args.workload:argv+=['--heartbeat']
            if bench_enabled(self.args):argv+=['--node0-bench','--node0-bench-passes',str(self.args.node0_bench_passes),'--node0-bench-ms',str(self.args.node0_bench_ms),'--node0-bench-window-ms',str(self.args.node0_bench_window_ms),'--node0-bench-stride',str(self.args.node0_bench_stride)]
            if self.args.measure or self.args.node0_mib:argv+=['--pf-fixed']
            log=(self.out/('agent-'+role+'.stderr')).open('w');self.agent_logs.append(log)
            self.agents[role]=AgentClient(self.host_command(role,argv),log)
            ready=self.agents[role].read(60);require(('listening' in ready) if role=='B' else ready.get('ready'),'Agent startup failed')
        require(self.agents['B'].read(60).get('ready'),'Peer agent not ready')
        self.rtt={role:agent.call('rtt') for role,agent in self.agents.items()}
    def event(self,s,event,label=None):
        if not self.agents:return super().event(s,event,label)
        receipt=self.agents[s.role].call('event',event=event,label=label,timeout=180)
        file=self.raw('guest',json.dumps(receipt)+'\n')
        return dict(file=file,receipt=receipt,vm=s.vm,role=s.role,tier=s.tier,epoch=s.epoch)
    def trace_command(self,s,operation,*args,event=None,timeout=180):
        if not self.agents:return super().trace_command(s,operation,*args,event=event,timeout=timeout)
        self.serial_number+=1;token=f'v{s.vm}e{s.epoch}c{self.serial_number}'
        command=f'{operation} {args[0]} {token}' if operation in ('run','run_async') else ' '.join([operation,token,*map(str,args)])
        sent=time.monotonic_ns()
        receipt=self.agents[s.role].call('guest',command=command,event=event or 'trace_identity',label=token,timeout=timeout)
        received=time.monotonic_ns();require(receipt.get('ok',True),'Guest event failed')
        row=dict(file=self.raw('guest',json.dumps(receipt)+'\n'),receipt=receipt,vm=s.vm,role=s.role,tier=s.tier,epoch=s.epoch,
                 operation=operation,arguments=list(args),host_send_ns=sent,host_receive_ns=received)
        self.commands.append(row)
        require(receipt.get('status',{}).get('ok',True),'Guest payload verification failed')
        return row
    def hop(self,s):
        source=s.role;dest='B' if source=='A' else 'A';target=self.workers[dest]
        # Receiver remains prepared with no vCPU execution until Import.
        if self.args.measure or self.args.node0_mib:self.agents[source].call('prepare-import')
        pause_request_ns=time.monotonic_ns()
        row=self.agents[source].call('hop')
        proof=row.pop('proof')
        row.update(pause_request_ns=pause_request_ns,controller_resume_ack_ns=time.monotonic_ns(),
                   source=source,destination=dest,epoch=s.epoch+1,proof_file=self.raw('metal-proof',proof) if proof else None)
        row.update(stop_components(row,self.rtt[source]['median_ns']))
        row['file']=self.raw('tcp-hop',json.dumps(row)+'\n');self.transitions.append(row)
        for key in ['directory','plan','report','manifest_path']:setattr(s,key,getattr(target,key))
        s.role=dest;s.epoch+=1
        return row
    def close(self):
        cleanup=[];failures=[];self.cleanup_rows=cleanup
        for role,directory in self.active:
            try:
                self.fetch_bytes(role,directory+'/timeout-diagnostics.json','timeout-diagnostics')
            except Exception:pass # Normal successful runs have no timeout evidence.
        for role,agent in getattr(self,'agents',{}).items():
            try:agent.close()
            except Exception as e:failures.append(role+' agent: '+str(e))
        self.agents={}
        for log in getattr(self,'agent_logs',[]):log.close()
        for role,directory in self.active:
            # PID and kernel start time must both match; never kill by process name.
            script='''import os,pathlib,signal,time,sys
p,t=pathlib.Path(sys.argv[1]+"/fc.pid").read_text().split();stat=pathlib.Path("/proc/"+p+"/stat")
if stat.exists():
 text=stat.read_text();assert text[text.rfind(")")+2:].split()[19]==t
 os.kill(int(p),signal.SIGTERM)
 for _ in range(100):
  if not stat.exists():break
  time.sleep(.05)
 else:raise RuntimeError("owned Firecracker did not exit")
'''
            try:
                raw,file=self.shell(role,quoted(['python3','-c',script,directory]),'cleanup')
                cleanup.append(dict(role=role,directory=directory,file=file))
            except Exception as e:
                failures.append(role+': '+str(e))
            for name,kind in [('fc.log','final-guest-log'),('vmm.log','final-vmm-log'),('stderr.log','final-stderr-log')]:
                try:self.fetch_bytes(role,directory+'/'+name,kind)
                except Exception as e:failures.append(role+' '+name+': '+str(e))
        require(not failures,'Owned worker cleanup incomplete: '+str(failures))
        return cleanup

def assert_idle(devices):
    """Root must be able to see every process before any shared-byte reset."""
    require(os.geteuid()==0,'initialization needs root process visibility')
    # fuser with root visibility checks only this lane. Other lanes may have VMs.
    require(Path('/proc').is_dir(),'Process visibility unavailable')
    for device in devices:
        result=subprocess.run(['fuser','-v',device],capture_output=True,text=True)
        require(result.returncode==1 and not result.stdout.strip() and not result.stderr.strip(),
                'DAX device open or fuser check failed: '+device+' '+result.stdout+result.stderr)

def initialize_host(l,bundle,role):
    assert_idle(l['devices'])
    rows=[]
    for name in ['ept','metadata']:
        span=l[name];operation='zero+clwb+sfence' if role=='A' else 'clflushopt+mfence'
        commands='zero\nwb\nquit\n' if role=='A' else 'inv\nquit\n'
        r=subprocess.run([str(bundle/'metal-probe'),span['device'],str(span['offset']),str(span['bytes'])],
                         input=commands,capture_output=True,text=True,check=True)
        receipt=[json.loads(line) for line in r.stdout.splitlines()]
        clean=receipt[-1]
        require(clean['lines']==span['bytes']//64,'Initialization cache receipt mismatch')
        rows.append(dict(region=name,span=span,operation=operation,receipt=receipt,wall_ns=time.time_ns()))
    return rows

def remote_run(a):
    return a.remote_root/'runs'/a.output.resolve().relative_to(HERE/'.local/metal')

def initialize_run(a,l,rows=None):
    remote=remote_run(a)
    # Atomic reservation rejects an old B run before either host changes CXL.
    script='from pathlib import Path;import sys;p=Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True);p.mkdir(exist_ok=False)'
    subprocess.run(remote_command(a,['python3','-c',script,remote]),check=True)
    assert_idle(l['devices'])
    args=['--devices',*l['devices'],'--ram-device',l['ram']['device'],'--ram-offset',str(l['ram']['offset']),
          '--memory-mib',str(a.memory_mib),'--ept-device',l['ept']['device'],'--ept-offset',str(l['ept']['offset']),
          '--metadata-device',l['metadata']['device'],'--metadata-offset',str(l['metadata']['offset'])]
    # B idle admission precedes A writes. B invalidation follows A's completed sfence.
    subprocess.run(remote_command(a,['python3',a.remote_root/'code/metal.py','idle','--devices',*l['devices']]),check=True)
    if rows is None:rows={}
    rows['A']=initialize_host(l,a.bundle,'A')
    raw=subprocess.check_output(remote_command(a,['python3',a.remote_root/'code/metal.py','initialize',*args,
        '--bundle',a.remote_root/'bundle','--role','B','--output',remote/'initialization.json']),text=True)
    rows['B']=json.loads(raw)
    return rows

def dirty_mib(value):
    n=int(value)
    if not 0<=n<=1024:raise argparse.ArgumentTypeError('dirty MiB must be 0..1024')
    return n

def validate_node0(node0,memory):
    require(node0==0 or (4<=node0<memory<=3072 and node0%2==0), 'node0 MiB must be 0 or even, >=4, < RAM <=3072')


def pool_chunks(node0,memory=2048):
    validate_node0(node0,memory)
    require(memory*MIB<=WINDOW_BYTES,'RAM exceeds CXL window')
    return list(range(0,node0*MIB,CHUNK))+list(range(memory*MIB,WINDOW_BYTES,CHUNK))


def pool_spec(chunks):
    ranges=[]
    for offset in chunks:
        if ranges and ranges[-1][0]+ranges[-1][1]==offset:ranges[-1][1]+=CHUNK
        else:ranges.append([offset,CHUNK])
    return ','.join(f'{offset}:{size}' for offset,size in ranges)


def engine_environment(a):
    env={key:getattr(a,argument,default) for key,argument,default in [
        ('FC_COPY_ENGINE','copy_engine','cpu'),('FC_DEMOTE_ENGINE','demote_engine','cpu'),
        ('FC_FLUSH_ENGINE','flush_engine','cpu'),('FC_DSA_WAIT','dsa_wait','sleep')]}
    if 'dsa' in [env[k] for k in ['FC_COPY_ENGINE','FC_DEMOTE_ENGINE','FC_FLUSH_ENGINE']]:env['FC_DSA_WQ']=selected_lane(a)['dsa_wq']
    return env


def numa_environment(a,role,directory):
    if not a.node0_mib:return {}
    chunks=pool_chunks(a.node0_mib,a.memory_mib);half=len(chunks)//2
    env=dict(FC_GUEST_NODE0_BYTES=str(a.node0_mib*MIB),FC_GUEST_SLIT_REMOTE=str(a.slit_remote),
             FC_POOL_FREE=pool_spec(chunks[:half] if role=='A' else chunks[half:]),
             FC_COPY_CPUS=','.join(map(str,selected_lane(a)['copy_cpus'][:getattr(a,'copy_threads',1)])))
    require(1<=getattr(a,'copy_threads',1)<=len(selected_lane(a)['copy_cpus']),'copy threads must be 1..5')
    env.update(engine_environment(a))
    if getattr(a,'bg_promote',False):env.update(FC_BG_PROMOTE='1',FC_BG_PROMOTE_BATCH=str(a.bg_promote_batch),FC_BG_PROMOTE_CPU=str(selected_lane(a)['promote_cpu']))
    if getattr(a,'hashes',False) and not getattr(a,'measure',False):env['FC_POOL_STATE']=str(Path(directory)/'pool-state.json')
    return env


def validate_guest_numa(row,node0,remote):
    nodes=row['nodes']
    require([n['node'] for n in nodes]==([0,1] if node0 else [0]),'Guest NUMA nodes differ from requested topology')
    require(bool(nodes[0]['cpulist']),'Guest node 0 has no CPUs')
    if node0:
        require(not nodes[1]['cpulist'],'Guest node 1 must be CPU-less')
        require([n['distance'] for n in nodes]==[[10,remote],[remote,10]],'Guest SLIT mismatch')
        require(all(n['mem_total_kib']>0 for n in nodes),'Guest NUMA memory missing')


def check_conservation(states,node0,memory,owner,assigned=None):
    expected=set(pool_chunks(node0,memory));sets=[]
    for role in ['A','B']:
        values=states[role]['free']
        require(len(values)==len(set(values)),role+' duplicate free chunks')
        sets.append(set(values))
    entries=states[owner]['homes'];homes=[home for home in entries if home!=NO_HOME]
    expected_homes=node0//2 if assigned is None else assigned
    require(len(entries)==node0//2 and len(homes)==expected_homes,'Unexpected assigned VM homes')
    require(len(homes)==len(set(homes)),'Duplicate VM homes')
    sets.append(set(homes))
    require(all(not left & right for i,left in enumerate(sets) for right in sets[:i]),'Pool ownership overlaps')
    require(set.union(*sets)==expected,'Pool chunks lost or foreign')
    return dict(ok=True,pool=len(expected),free_A=len(sets[0]),free_B=len(sets[1]),homes=len(homes),owner=owner)


def read_pf_fixed(directory,debugfs=Path('/sys/kernel/debug/kvm')):
    # The VM is prepared/retired and stopped before import; no vCPU runs between
    # this sample and import's internal resume. Never subtract clocks across hosts.
    pid=int((Path(directory)/'fc.pid').read_text().split()[0])
    paths=list(debugfs.glob(f'{pid}-*/pf_fixed'))
    require(len(paths)==1,'Expected one readable KVM pf_fixed for owned PID '+str(pid))
    return dict(path=str(paths[0]),value=int(paths[0].read_text().strip()),monotonic_ns=time.monotonic_ns())


def dirty_gpa(node0,node):
    return (128+(node0 if node==1 else 0))*MIB


def bench_enabled(a):
    return getattr(a,'bg_promote',False) or getattr(a,'node0_bench',False)


def node0_bench_region(workload,dirty,node0,dirty_node):
    # Keep the kernel's low memory and the two check regions untouched in both arms.
    gaps=[(16,node0-2)] if node0>18 else []
    excluded=[(64,66)]
    if workload=='dirty' and dirty_node==0 and dirty:excluded.append((128,128+dirty))
    for lo,hi in excluded:
        gaps=[part for start,end in gaps for part in [(start,min(end,lo)),(max(start,hi),end)] if part[0]<part[1]]
    require(gaps,'node 0 has no safe benchmark reservation')
    start,end=max(gaps,key=lambda span:span[1]-span[0])
    return start,min(256,end-start)


def bg_wait_value(value):
    if value=='complete':return value
    if not re.fullmatch(r'[0-9]+',value):raise argparse.ArgumentTypeError('expected complete or nonnegative milliseconds')
    return str(int(value))


def positive_int(value):
    n=int(value)
    if n<=0:raise argparse.ArgumentTypeError('must be positive')
    return n


def guest_reservations(workload,dirty,memory_mib,node0=0,dirty_node=1,verify=False,bench=False):
    validate_node0(node0,memory_mib)
    require(0<=dirty<=1024,'dirty MiB must be 0..1024')
    spans=[(64,2,'heartbeat')] if workload else []
    if node0 and verify:spans.extend([(node0-2,2,'node0 check'),(node0+2,2,'node1 check')])
    if workload=='dirty' and dirty:
        start=dirty_gpa(node0,dirty_node)//MIB
        if node0:require((start+dirty<=node0 if dirty_node==0 else start>=node0),'dirty reservation outside selected node')
        spans.append((start,dirty,'payload'))
    if bench:
        start,size=node0_bench_region(workload,dirty,node0,dirty_node)
        spans.append((start,size,'node0 bench'))
    for i,(start,size,label) in enumerate(spans):
        require(start+size<=memory_mib,label+' reservation outside guest RAM')
        require(all(start+size<=other or other+count<=start for other,count,_ in spans[:i]),'guest reservations overlap')
    return ''.join(f' memmap={size}M${start}M' for start,size,_ in spans)


def numa_cases():
    combo=dict(preclean=True,release_invalidate=True,vcpus=2,flush_cpus='4',iterations=200,
               demote_before_hop=True,promote_node0=True,node0_mib=1024,dirty_mib=64)
    # node0 hops demote and promote 1 GiB each (~3 s per hop), so node0 cases use fewer round trips.
    cases=[('numa-correct-node0',dict(combo,workload='dirty',dirty_node=0,hashes=True,iterations=50)),
           ('numa-correct-node1',dict(combo,workload='dirty',dirty_node=1,hashes=True,iterations=50)),
           ('numa-homes-tamper',dict(combo,workload='dirty',hashes=True,fail='homes-tamper',iterations=2)),
           ('numa-regression-node0-zero',dict(workload='dirty',node0_mib=0,hashes=True,iterations=200,preclean=True,release_invalidate=True))]
    for node0 in [0,256,1024]:
        for dirty_node in ([1] if node0==0 else [0,1]):
            for arm in ['A1','B1','A2','B2']:
                cases.append((f'numa-time-n{node0}-dirty-node{dirty_node}-combo-{arm}',dict(combo,workload='dirty',
                    node0_mib=node0,dirty_node=dirty_node,measure=True,hashes=False,baseline=arm.startswith('B'),
                    iterations=25 if node0 else 100,
                    promote_node0=bool(node0),demote_before_hop=bool(node0))))
    # Optional placement traces are explicit --only opt-in; see select_suite_cases.
    for node0 in [256,1024]:
        cases.append((f'numa-swe-n{node0}',dict(combo,workload=None,node0_mib=node0,hashes=True,guest_meminfo=True)))
    return cases


def bg_cases():
    common=dict(preclean=True,release_invalidate=True,vcpus=2,demote_before_hop=True,iterations=25,
                workload='dirty',dirty_mib=64,node0_mib=1024,node0_bench=True)
    cases=[('numa-bg-correct-'+mode,dict(common,iterations=50 if mode=='complete' else 25,bg_promote=True,bg_promote_wait=wait,dirty_node=0,hashes=True))
           for mode,wait in [('complete','complete'),('cancel','200')]]
    for node0 in [256,1024]:
        for repeat in [1,2]:
            for mode in ['background','stopped']:
                cases.append((f'numa-bg-time-n{node0}-{mode}-{repeat}',dict(common,node0_mib=node0,dirty_node=1,
                    bg_promote=mode=='background',promote_node0=mode=='stopped',measure=True,hashes=False)))
    cases.append(('numa-bg-swe-n1024',dict(common,workload=None,bg_promote=True,hashes=True,guest_meminfo=True)))
    for repeat in [1,2]:
        for mode in ['background','stopped']:
            cases.append((f'numa-bg-time-n1024-dsa-{mode}-{repeat}',dict(common,dirty_node=1,copy_engine='dsa',
                bg_promote=mode=='background',promote_node0=mode=='stopped',measure=True,hashes=False,baseline=False)))
    cases.append(('numa-bg-correct-complete-dsa',dict(common,iterations=50,copy_engine='dsa',bg_promote=True,bg_promote_wait='complete',dirty_node=0,hashes=True)))
    cases.append(('numa-bg-swe-n1024-dsa',dict(common,copy_engine='dsa',workload=None,bg_promote=True,hashes=True,guest_meminfo=True)))
    saving=dict(common,copy_engine='dsa',demote_engine='dsa',flush_engine='dsa',dsa_wait='sleep',copy_threads=1,bg_promote=True,bg_promote_wait='complete')
    cases.append(('numa-bg-correct-cpu-saving',dict(saving,iterations=50,dirty_node=0,hashes=True)))
    for arm,options in [(1,dict(copy_engine='cpu',demote_engine='cpu',flush_engine='cpu',copy_threads=5)),
                        (2,dict(copy_engine='cpu',demote_engine='cpu',flush_engine='cpu',copy_threads=1)),
                        (3,dict(copy_engine='dsa',demote_engine='dsa',flush_engine='dsa',copy_threads=1,dsa_wait='sleep')),
                        (4,dict(copy_engine='dsa',demote_engine='dsa',flush_engine='dsa',copy_threads=1,dsa_wait='spin'))]:
        cases.append((f'numa-bg-time-cpu-saving-arm{arm}',dict(common,**options,bg_promote=True,bg_promote_wait='complete',dirty_node=1,measure=True,hashes=False)))
    cases.append(('numa-bg-swe-n1024-dsa-stopped',dict(common,copy_engine='dsa',workload=None,bg_promote=False,promote_node0=True,hashes=True,guest_meminfo=True)))
    return cases


def hop_cpu_usage(hop):
    """Inclusive receipt totals partition work; nested diagnostic rows are details."""
    source=hop['source'];dest=hop.get('destination','B' if source=='A' else 'A')
    rows=[]
    def add(host,stage,receipt,wall=None):
        if receipt and 'cpu_ns' in receipt:
            rows.append(dict(host=host,stage=stage,cpu_ns=receipt['cpu_ns'],core_seconds=receipt['cpu_ns']/1e9,wall_ns=wall))
    pre=hop.get('preclean') or {}
    tier=(hop.get('demotion') or {}).get('receipt',{})
    add(source,'demotion',tier,tier.get('total_ns'))
    add(source,'preclean',pre.get('source'),(pre.get('source') or {}).get('total_ns',(pre.get('source') or {}).get('writeback_ns')))
    add(dest,'preinvalidate',pre.get('peer'),(pre.get('peer') or {}).get('total_ns',(pre.get('peer') or {}).get('invalidate_ns')))
    export=hop.get('export_timing') or {};imported=hop.get('receiver',{}).get('import_timing') or {}
    add(source,'export',export,export.get('total_us',0)*1000)
    add(dest,'import',imported,imported.get('total_us',0)*1000)
    bg=hop.get('bg_promotion') or {}
    add(dest,'promoter',bg,bg.get('total_ns'))
    if 'caller_cpu_ns' in bg:add(dest,'promoter_join',dict(cpu_ns=bg['caller_cpu_ns']))
    for host,receipts in hop.get('cpu_receipts',{}).items():
        for receipt in receipts:
            if receipt['marker']=='RESTORE_TIMING':add(host,'retire',receipt,receipt.get('total_us',0)*1000)
            elif receipt['marker']=='EPT_BGPROMOTE_BATCH_JSON':add(host,'promotion_commit',receipt,receipt.get('pause_ns'))
            elif receipt['marker']=='RELEASE_INVALIDATE_JSON':add(host,'release_invalidate',receipt,receipt.get('end_ns',0)-receipt.get('start_ns',0))
    batches=[r for rs in hop.get('cpu_receipts',{}).values() for r in rs if r['marker']=='EPT_BGPROMOTE_BATCH_JSON']
    old_homes=[r for rs in hop.get('cpu_receipts',{}).values() for r in rs if r['marker']=='OLD_HOME_CLEAN_JSON']
    release_rows=[r for r in hop.get('cpu_receipts',{}).get(source,[]) if r['marker']=='RELEASE_INVALIDATE_JSON']
    totals={host:sum(r['cpu_ns'] for r in rows if r['host']==host)/1e9 for host in [source,dest]}
    return dict(stages=rows,source_core_seconds=totals[source],destination_core_seconds=totals[dest],total_core_seconds=sum(totals.values()),
                complete=(all('cpu_ns' in r for r in [tier,pre.get('source') or {},pre.get('peer') or {},export,imported,bg])
                          and len(batches)==bg.get('batches',len(batches)) and len(old_homes)==bg.get('promoted',len(old_homes))
                          and (not hop.get('cpu_expect_release') or len(release_rows)==1)),
                semantics='CLOCK_THREAD_CPUTIME_ID user+kernel; joined copy/flush workers included; VM vCPU and guest benchmark CPU excluded; nested copy/old-home/DSA wait diagnostics not summed twice')


def capacity_sample(report,a,homes,event,s):
    used=(a.memory_mib-a.node0_mib)*MIB+homes*CHUNK
    sample=dict(monotonic_ns=time.monotonic_ns(),event=event,role=s.role,epoch=s.epoch,homes=homes,cxl_bytes=used)
    report['cxl_timeline'].append(sample)
    return sample


def numa_demote(c,s,report):
    if not c.args.node0_mib or not c.args.demote_before_hop:return None
    row=c.agents[s.role].call('tier',chunks=[],eager=True)
    require(row['receipt']['homes']==c.args.node0_mib//2,'Demotion did not assign all homes')
    capacity_sample(report,c.args,row['receipt']['homes'],'demote',s)
    return row


def pool_snapshot(c,s,assigned):
    states={};files={}
    for role,worker in c.workers.items():
        states[role]=json.loads(c.fetch_bytes(role,worker.directory+'/pool-state.json','pool-state'))
        files[role]=c.receipts[-1]['file']
    return dict(check_conservation(states,c.args.node0_mib,c.memory_mib,s.role,assigned),state_files=files)


def finish_numa_hop(c,s,row,report):
    a=c.args
    if a.measure or a.node0_mib:
        before=row['receiver']['pf_fixed_before_resume'];after=c.agents[s.role].call('pf_fixed')
        require(before['path']==after['path'] and after['value']>=before['value'],'KVM pf_fixed counter changed identity/reset')
        row['pf_fixed']=dict(before_resume=before,after_guest=after,delta=after['value']-before['value'])
    imported=row['receiver']['import_timing']
    if a.node0_mib:
        require(0<=imported['homes']<=a.node0_mib//2,'Import mapped homes outside node 0')
        # Import may map zero new homes when preinvalidate premapped all of them.
        # The successfully transferred VM still owns every assigned node-0 home.
        row['cxl_import']=capacity_sample(report,a,row['demotion']['receipt']['homes'],'import',s)
        if a.bg_promote:
            resume=row['receiver']['import_timing']['stamps_ns']['resume']
            receipt=c.agents[s.role].call('bg-wait',wait=a.bg_promote_wait,resume_ns=resume)['receipt']
            if receipt is None:
                # This is the next-hop stop: Pause joins the promoter before any
                # pool read or MemoryTier. It never performs stopped promotion.
                started=time.monotonic_ns()
                c.api(s.role,s.directory,'/vm','PATCH',dict(state='Paused'))
                try:
                    receipt=c.agents[s.role].call('bg-wait',wait='complete',resume_ns=resume)['receipt']
                    row['bg_promotion']=receipt
                    remaining=validate_bg_receipt(receipt,a.node0_mib)
                    if a.hashes:row['pool_conservation']=pool_snapshot(c,s,remaining)
                finally:c.api(s.role,s.directory,'/vm','PATCH',dict(state='Resumed'))
                row['bg_cancel_control_ns']=time.monotonic_ns()-started
            else:
                row['bg_promotion']=receipt
                remaining=validate_bg_receipt(receipt,a.node0_mib)
                if a.hashes:row['pool_conservation']=pool_snapshot(c,s,remaining)
            row['cxl_promote']=capacity_sample(report,a,remaining,'bg-promote',s)
        else:
            if a.hashes:row['pool_conservation']=pool_snapshot(c,s,a.node0_mib//2)
        if a.promote_node0 and not a.bg_promote:
            if bench_enabled(a):time.sleep(.1)  # all node-0 CXL comparison passes
            row['promotion']=c.agents[s.role].call('tier',chunks=list(range(a.node0_mib//2)),eager=True)
            require(row['promotion']['receipt']['homes']==0,'Promotion did not return homes')
            row['cxl_promote']=capacity_sample(report,a,0,'promote',s)
            if a.hashes:row['pool_after_promotion']=pool_snapshot(c,s,0)
    else:row['cxl_import']=capacity_sample(report,a,0,'import',s)
    row['cpu_receipts']={role:c.agents[role].call('cpu-receipts',release=role==row['source'] and a.release_invalidate) for role in ['A','B']}
    row['cpu_expect_release']=a.release_invalidate
    row['cpu_usage']=hop_cpu_usage(row)
    if bench_enabled(a):
        if not row.get('bg_promotion',{}).get('cancelled'):time.sleep(.1)
        bench=row['receiver']['node0_bench']
        bench.update(c.agents[s.role].call('bench-collect',label=bench['ready']['label']))
        require(any('window' in r for r in bench['rows']),'node0 benchmark produced no passes')
        summary=[r for r in bench['rows'] if r.get('summary')]
        require(len(summary)==1 and summary[0]['passes']==sum(r['passes'] for r in bench['rows'] if 'window' in r),'node0 benchmark passes missing')


def validate_bg_receipt(row,node0):
    require(row['chunks']==node0//2 and 0<=row['promoted']<=row['chunks'],'Invalid background promotion chunk counts')
    require(row['end_mono_ns']>=row['start_mono_ns'] and row['total_ns']>=0,'Invalid background promotion clock')
    require(row['cancelled'] or row['promoted']==row['chunks'],'Incomplete background promotion without cancellation')
    require(len(row['pause_ns'])==row['batches'],'Missing background promotion batch pauses')
    return row['chunks']-row['promoted']


def validate_bg_trial(hops,wait):
    receipts=[h['bg_promotion'] for h in hops]
    require(sum(r['recopy_pages'] for r in receipts)>0,'Background correctness did not exercise dirty recopy')
    if wait=='complete':require(all(not r['cancelled'] and r['promoted']==r['chunks'] for r in receipts),'Complete trial did not finish promotion')
    else:require(any(r['cancelled'] for r in receipts),'Cancel trial did not exercise cancellation')


def v2_cases():
    combo=dict(preclean=True,release_invalidate=True,vcpus=2,flush_cpus='4',dirty_mib=256,iterations=200)
    cases=[('v2-dirty-2-combo',dict(combo,workload='dirty',hashes=True)),
           ('v2-race-2-combo',dict(combo,workload='race',hashes=True)),
           ('v2-fault-release-invalidate-combo',dict(combo,workload='dirty',hashes=True,fail='release-invalidate'))]
    sizes=[(256,['base','preclean','release-invalidate','combo'],200)]
    sizes += [(size,['base','combo'],100) for size in [0,4,16,64]]
    for size,modes,iterations in sizes:
        for mode in modes:
            for arm in ['A1','B1','A2','B2']:
                cases.append((f'v2-time-dirty{size}-{mode}-{arm}',dict(workload='dirty',measure=True,hashes=False,
                    vcpus=2,flush_cpus='4',dirty_mib=size,iterations=iterations,baseline=arm.startswith('B'),
                    preclean=mode in ['preclean','combo'],release_invalidate=mode in ['release-invalidate','combo'],heartbeat_poll_us=50)))
    return cases

def select_suite_cases(pattern):
    try:match=re.compile(pattern)
    except re.error as e:raise RuntimeError('Invalid --only regex: '+str(e)) from e
    cases=[(name,row) for name,row in suite_cases() if match.search(name) and (pattern!='.*' or not name.startswith(('numa-swe-','numa-bg-swe-')))]
    require(cases,'--only matched no suite cases: '+pattern)
    return cases

def ram_receipt(row,preclean,release_invalidate,warm,node0=False):
    exported=row['ram_export'];imported=row['receiver']['ram_import']
    source_lines=exported['lines'];dest_lines=imported['lines']
    require(source_lines>=0 and dest_lines>=0,'Negative RAM line receipt')
    if imported['release_clean']:require(dest_lines==0,'release clean import performed RAM maintenance')
    # With node-0 homes the destination always invalidates (homes move per hop), so FC never skips.
    if release_invalidate and warm and not node0:require(imported['release_clean'],'Missing warm release clean receipt')
    if node0:require(not imported['release_clean'],'node0 import must not skip RAM invalidation')
    return dict(export_lines=source_lines,import_lines=dest_lines,after_preclean=preclean,
                release_clean=imported['release_clean'],warm_destination=warm,
                scope='hop RAM cache instructions; preclean/release and EPT/metadata excluded')

def suite_cases():
    cases=[('smoke',dict(workload='dirty',vcpus=1,iterations=1,hashes=True)),
           ('dirty-1',dict(workload='dirty',vcpus=1,hashes=True)),
           ('dirty-2',dict(workload='dirty',vcpus=2,hashes=True)),
           ('race-2',dict(workload='race',vcpus=2,hashes=True)),
           ('tier-smoke',dict(workload='dirty',iterations=2,hashes=True,tier_chunks='16',tier_start=64,tier_refault='eager',tier_pre_demote=True))]
    for fault in ['ram-invalidate','ram-writeback','ept-invalidate','ept-writeback']:
        cases.append(('fault-'+fault,dict(workload='dirty',iterations=2,hashes=True,fail=fault)))
    cases.append(('fault-release-invalidate',dict(workload='dirty',iterations=2,hashes=True,fail='release-invalidate',release_invalidate=True)))
    for name in ['gin-gonic__gin-3741','php-cs-fixer__php-cs-fixer-8331','micropython__micropython-13039']:
        cases.append(('swe-'+name,dict(name=name,workload=None,hashes=True)))
    for mode,cpus,preclean,release in [('single','4',False,False),
                                        ('preclean8','4-11',True,False),('release8','4-11',False,True)]:
        for arm in ['A1','B1','A2','B2']:
            cases.append(('time-'+mode+'-'+arm,dict(workload='dirty',measure=True,baseline=arm.startswith('B'),
                flush_cpus=cpus,preclean=preclean,release_invalidate=release,heartbeat_poll_us=50)))
    return cases+v2_cases()+numa_cases()+bg_cases()

def suite_trial(a,root,name,changes,lane):
    trial=configure_lane(copy.copy(a),lane);trial.command='run';trial.output=root/f'lane{lane}'/name
    trial.output.parent.mkdir(exist_ok=True)
    trial.workload=None;trial.hashes=False;trial.measure=False;trial.baseline=False;trial.fail=None
    trial.bg_promote=False;trial.bg_promote_wait='complete';trial.bg_promote_batch=getattr(a,'bg_promote_batch',16);trial.node0_bench=False
    trial.node0_mib=0;trial.promote_node0=False;trial.demote_before_hop=False;trial.dirty_node=1;trial.guest_meminfo=False
    trial.dirty_mib=256;trial.tier_chunks='0';trial.tier_pre_demote=False;trial.vcpus=2;trial.preclean=False;trial.release_invalidate=False
    for key,value in changes.items():
        if key=='flush_cpus':
            cpus=flush_cpu_list(value);resource=selected_lane(trial)
            value=','.join(map(str,resource['flush_cpus'])) if cpus==list(range(4,12)) else str(resource['flush_cpu'])
        setattr(trial,key,value)
    return trial

def suite_root_evidence(trial):
    evidence={}
    for role in ['A','B']:
        options=[]
        for field in ['devices','ram_device','ram_offset','memory_mib','ept_device','ept_offset','metadata_device','metadata_offset']:
            value=getattr(trial,field);options+=['--'+field.replace('_','-'),*map(str,value if isinstance(value,list) else [value])]
        path=trial.output.parent/(trial.output.name+'-root-A.json') if role=='A' else remote_run(trial).parent/(trial.output.name+'-root-B.json')
        code=HERE/'metal.py' if role=='A' else trial.remote_root/'code/metal.py'
        argv=['python3',str(code),'root-check',*options,'--output',str(path)]
        raw=subprocess.check_output(argv if role=='A' else remote_command(trial,argv),text=True)
        evidence[role]=json.loads(raw)
    trial.root_evidence=trial.output.parent/(trial.output.name+'-root.json');save(trial.root_evidence,evidence)

def fault_detected(fault,logs):
    marker='METAL_HOMES_REJECT' if fault=='homes-tamper' else 'METAL_HASH_REJECT'
    return re.search(re.escape(marker)+r' guest_stopped=true(?:\s|$)',logs) is not None


def suite_case(trial):
    """One case owns its lane through cleanup; failures become queue results."""
    import fcntl
    error=None
    try:
        validate_lane_cpus(trial)
        suite_root_evidence(trial)
        with (HERE.parents[1]/'.codex-runs/quiet.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX if trial.measure else fcntl.LOCK_SH)
            run_trial(trial)
    except Exception as e:error=str(e)
    path=trial.output/'report.json'
    row=read_json(path) if path.exists() else {}
    outcome='failed'
    if trial.fail:
        logs=''.join(p.read_text(errors='replace') for p in trial.output.glob('*final-vmm-log*'))
        if error and fault_detected(trial.fail,logs) and not row.get('cleanup_error'):
            outcome='detected-stopped'
        else:error='Fault was not detected at the required stopped boundary: '+str(error)
    elif error is None and row.get('result')=='passed':outcome='passed'
    else:error=error or row.get('error') or 'Missing passed report'
    result=dict(result=outcome,report=str(path))
    if row.get('cleanup_error'):result['cleanup_error']=row['cleanup_error']
    if outcome=='failed':result['error']=error
    return result

def schedule_suite(cases,lanes,execute,record):
    """Barrier-separated phases; each lane drains the same correctness queue.

    record sees wall-clock ns for comparison and local monotonic ns for duration.
    Only this controller writes suite.json, under record's mutex.
    """
    from concurrent.futures import ThreadPoolExecutor
    lane_numbers(lanes,require_zero=any(n=='smoke' or c.get('measure') for n,c in cases))
    def run(case,lane,phase):
        name,changes=case;start=time.time_ns();clock=time.monotonic_ns()
        try:result=execute(name,changes,lane)
        except Exception as e:result=dict(result='failed',error=str(e))
        row=dict(name=name,lane=lane,phase=phase,started_wall_ns=start,ended_wall_ns=time.time_ns(),
                 duration_ns=time.monotonic_ns()-clock,**result)
        record(row);return row
    require(cases,'suite has no cases')
    if cases[0][0]=='smoke':
        smoke=run(cases[0],0,'smoke')
        if smoke['result']!='passed':return
        cases=cases[1:]
    pending=queue.Queue()
    for case in cases:
        if not case[1].get('measure'):pending.put(case)
    def worker(lane):
        while True:
            try:case=pending.get_nowait()
            except queue.Empty:return
            run(case,lane,'correctness')
    with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
        futures=[pool.submit(worker,lane) for lane in lanes]
        for future in futures:future.result()
    for case in cases:
        if case[1].get('measure'):run(case,0,'timing')

def assert_suite_idle(a,lanes):
    devices=['/dev/'+d for lane in lanes for d in lane_resources(lane)['devices']]
    assert_idle(devices)
    subprocess.run(remote_command(a,['python3',a.remote_root/'code/metal.py','idle','--devices',*devices]),check=True)

def run_suite(a):
    selected=select_suite_cases(a.only)
    root=a.output.resolve();root.mkdir(parents=True,exist_ok=False)
    lanes=lane_numbers(a.lanes or [a.lane or 0],require_zero=any(n=='smoke' or c.get('measure') for n,c in selected));lock=threading.Lock()
    report=dict(result='running',only=a.only,selected_cases=[name for name,_ in selected],lanes=[lane_resources(n) for n in lanes],cases=[],started_wall_ns=time.time_ns(),
                clock='wall ns: Unix UTC; duration ns: controller CLOCK_MONOTONIC')
    save(root/'suite.json',report)
    def record(row):
        with lock:
            report['cases'].append(row);save(root/'suite.json',report)
    try:
        script='from pathlib import Path;import sys;p=Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True);p.mkdir(exist_ok=False);[(p/("lane"+n)).mkdir() for n in sys.argv[2:]]'
        subprocess.run(remote_command(a,['python3','-c',script,remote_run(a),*map(str,lanes)]),check=True)
        def execute(name,changes,lane):
            if changes.get('measure'):
                require(not any(r.get('cleanup_error') for r in report['cases']),'Timing refused after incomplete cleanup')
                assert_suite_idle(a,lanes)
            return suite_case(suite_trial(a,root,name,changes,lane))
        schedule_suite(selected,lanes,execute,record)
        report['failures']=[r for r in report['cases'] if r['result']=='failed']
        report['result']='failed' if report['failures'] else 'passed'
        require(not report['failures'],'Suite failures: '+', '.join(r['name'] for r in report['failures']))

    except Exception as e:report.update(result='failed',error=str(e));raise
    finally:
        report['ended_wall_ns']=time.time_ns();save(root/'suite.json',report)

def run_trial(a):
    validate_lane_cpus(a)
    require(not a.fail or a.workload in ['dirty','race'],'Fault injection only for synthetic workloads')
    require(not a.fail or a.hashes,'Fault runs require hashes')
    require(a.tier_chunks=='0' or not a.baseline,'Tier split needs retained EPT')
    guest_reservations(a.workload,a.dirty_mib,a.memory_mib,a.node0_mib,a.dirty_node,a.hashes and not a.measure,bench_enabled(a))
    require(not a.bg_promote or a.node0_mib,'--bg-promote needs --node0-mib')
    require(a.node0_bench_passes>=0 and a.node0_bench_ms>0 and a.node0_bench_window_ms>0,'Invalid node0 benchmark limits')
    require(not a.node0_mib or a.demote_before_hop,'NUMA handoff needs --demote-before-hop')
    require(not a.promote_node0 or a.node0_mib,'--promote-node0 needs --node0-mib')
    require(a.fail!='homes-tamper' or a.node0_mib,'homes-tamper needs node 0')
    require(a.iterations>0,'iterations must be positive')
    require(0<a.heartbeat_poll_us<=100,'heartbeat poll must be 1..100us')
    require(a.fail!='release-invalidate' or a.release_invalidate,'release-invalidate fault needs its mode')
    require(not (a.measure and a.hashes),'Timing runs must disable hashes')
    require(re.fullmatch(r'[A-Za-z0-9_.-]+',a.output.name),'Use a simple output directory name')
    require(a.output.resolve().is_relative_to(HERE/'.local/metal'),'Run output must stay in this repo .local/metal')
    require(os.geteuid()==0,'run requires the operator root shell after module/device setup')
    require(not a.fail or a.workload in ['dirty','race'],'Fault injection is synthetic-only')
    require(a.workload!='race' or a.vcpus==2,'race requires two vCPUs')
    if a.guest_debug:
        config=(a.bundle/'guest.config').read_text().splitlines()
        for symbol in ['CONFIG_SOFTLOCKUP_DETECTOR=y','CONFIG_DETECT_HUNG_TASK=y','CONFIG_RCU_STALL_COMMON=y']:
            require(symbol in config,'--guest-debug needs a rebuilt guest kernel: '+symbol)
    l=get_layout(a);checks=preflight(a,ready=True)
    require(not checks['failures'],'Preflight refused: '+str(checks['failures']))
    require(not a.output.exists(),'A run directory already exists')
    c=Metal(a);s=copy.copy(c.workers['A'])
    report=dict(schema='metal-ept-v1',mode='ept-adopt',result='running',layout=l,preflight=checks,initialization={},
        baseline=a.baseline,arguments={k:str(v) if isinstance(v,Path) else v for k,v in vars(a).items()},
        timing='CLOCK_MONOTONIC: local source pause-to-send + run-start agent RTT median/2 estimate + local receive-to-guest-ACK; no subtraction across host clocks',
        transitions=c.transitions,receipts=c.receipts,launches=c.launches,control_commands=c.commands,
        commands=c.trace_commands,trace=c.trace,cxl_timeline=[],scope='physical hosts; explicit shared HPA; no nested or L0 oracle')
    from experiment_sources import record_sources
    report['source_hashes'],report['source_reference']=record_sources(HERE,['metal.py','metal_probe.c','firecracker.patch','kvm-dax-state.patch','shared_probe.c','swe-handoff-l2-init.sh','swe-handoff-guest-run.sh','verify_swe_handoff.py'])
    try:
        save(c.out/'report.json',report)
        initialize_run(a,l,report['initialization'])
        report['boot']=c.boot('A');seed=c.boot('B');b=c.workers['B'];c.pause(b)
        c.api('B',b.directory,'/actions','PUT',{'action_type':'EptAdoptInit'})
        prefix=c.fetch_bytes('B',b.directory+'/fc.log','prepared-seed-log')
        report['prepared_seed']=dict(directory=b.directory,file=c.receipts[-1]['file'],bytes=len(prefix),sha256=sha(prefix),ready=seed)
        c.start_agents();report['agent_rtt']=c.rtt
        report['initial_identity']=c.command_vm(s,'identity')
        if a.workload:
            mode=f'dirty{a.dirty_mib}:64:write' if a.workload=='dirty' else 'race'
            mode+='@'+str(a.heartbeat_poll_us)
            report['heartbeat']=c.trace_command(s,'heartbeat',mode,event='trace_heartbeat')
        if a.hashes and not a.workload:check_guest_disk(c,s,report,'hop0')
        c.promote_metal(s)
        capacity_sample(report,a,0,'boot',s)
        if a.node0_mib and a.hashes:
            report['numa_seed']=c.trace_command(s,'numa_seed','1',event='trace_numa_seed')
        if a.workload:
            for _ in range(a.iterations*2):
                if a.tier_chunks!='0': set_tier(c,s,selected_tiers(c),a.tier_start,a.tier_refault=='eager')
                if a.tier_pre_demote:set_tier(c,s,0,0,False)
                demotion=numa_demote(c,s,report)
                preclean=clean_metal(c,s) if a.preclean else None
                row=c.hop(s)
                row.update(preclean=preclean,demotion=demotion)
                row['ram_maintenance']=ram_receipt(row,a.preclean,a.release_invalidate,len(c.transitions)>1,bool(a.node0_mib))
                row['guest']=c.trace_command(s,'heartbeat_check',f'{s.epoch}:{int(a.workload=="dirty")}',event='trace_heartbeat_check')
                if a.node0_mib and a.hashes:
                    row['numa_guest']=c.trace_command(s,'numa_check',f'{s.epoch-1}:{s.epoch}',event='trace_numa_check')
                row['controller_pause_to_verified_ns']=row['guest']['host_receive_ns']-row['pause_request_ns']
                finish_numa_hop(c,s,row,report)
                save(c.out/'report.json',report)
        else:
            source=c.bundle/'traces'/(a.name+'.traj.json')
            (c.out/'source.traj.json').write_bytes(source.read_bytes())
            report['source_trace']=dict(file='source.traj.json',sha256=sha(source.read_bytes()))
            heavy=read_json(c.bundle/'heavy.json')['indices'][a.name];report['boundaries']=heavy
            for command in c.trace['commands']:
                if command['index'] in heavy:
                    demotion=numa_demote(c,s,report)
                    preclean=clean_metal(c,s) if a.preclean else None
                    hop=c.hop(s);hop.update(before_command=command['index'],demotion=demotion,preclean=preclean)
                    if a.node0_mib and a.hashes:
                        hop['numa_guest']=c.trace_command(s,'numa_check',f'{s.epoch-1}:{s.epoch}',event='trace_numa_check')
                    finish_numa_hop(c,s,hop,report)
                    if a.hashes:check_guest_disk(c,s,report,'before_first_command')
                    if a.tier_chunks!='0':set_tier(c,s,selected_tiers(c,command['index']),a.tier_start,a.tier_refault=='eager')
                if a.guest_meminfo:c.trace_command(s,'numa_meminfo','before',event='trace_numa_meminfo')
                row=c.trace_command(s,'run',command['index'],event='trace_end',timeout=int(c.trace['environment']['timeout'])+30)
                if a.guest_meminfo:c.trace_command(s,'numa_meminfo','after',event='trace_numa_meminfo')
                end=row['receipt'];require(end['rc']==(command['expected_returncode'] or 0) and not end['timed_out'],'SWE command failed')
                row['guest_duration_s']=end['end_s']-end['start_s'];c.trace_commands.append(row)
                if command['index'] in heavy and a.tier_chunks!='0':set_tier(c,s,0,0,False)
                if a.preclean:clean_metal(c,s)
                save(c.out/'report.json',report)
            if a.hashes:check_guest_disk(c,s,report,'final')
            report['final_identity']=c.command_vm(s,'identity')
            exported=c.trace_command(s,'export',event='trace_export',timeout=180)
            _,archive=c.frame(s,exported,'TRACE_EXPORT','guest-archive')
            report.update(guest_archive=archive,guest_archive_sha256=exported['receipt']['sha256'],guest_export=exported,
                          guest_duration_s=sum(r['guest_duration_s'] for r in c.trace_commands))
        if a.bg_promote and a.hashes:
            validate_bg_trial(c.transitions,a.bg_promote_wait)
        report['result']='passed'
    except Exception as e:
        report.update(result='failed',error=str(e));raise
    finally:
        try: report['cleanup']=c.close()
        except Exception as e:
            report.update(result='failed',cleanup_error=str(e),cleanup=c.cleanup_rows);raise
        finally:
            releases=[r for hop in c.transitions for r in hop['release_receipts']]
            report['release_rcu']=dict(waited=sum(r['waited'] for r in releases),skipped=sum(r['skipped'] for r in releases))
            save(c.out/'report.json',report)
    if not a.workload:
        import verify_swe_handoff
        try:save(c.out/'verification.json',verify_swe_handoff.verify_metal_trace(c.out/'report.json'))
        except Exception as e:
            report.update(result='failed',verification_error=str(e));save(c.out/'report.json',report);raise
    print(json.dumps(dict(result='passed',report=str(c.out/'report.json'))))

def check_guest_disk(c,s,report,phase):
    baseline=report.get('disk_baseline')
    expected=(baseline['content_sha256']+':'+baseline['metadata_sha256']) if baseline else 'baseline'
    row=c.trace_command(s,'disk_check',expected,event='trace_disk_check',timeout=120)
    receipt=row['receipt'];row.update(phase=phase,epoch=s.epoch,role=s.role)
    report.setdefault('disk_checks',[]).append(row)
    # Persist the evidence even when this check stops the trial.
    if baseline is None:report['disk_baseline']=dict(receipt)
    save(c.out/'report.json',report)
    error=('Guest disk proof could not read fixed files' if not receipt['first_ok'] or receipt['files']==0 else
           'Guest EXT4 error detected' if receipt['ext4_errors'] else
           'Guest disk proof mismatch (drop_caches retry recorded)' if not receipt['equal'] else None)
    if error:
        try:
            exported=c.trace_command(s,'export',event='trace_export',timeout=180)
            _,archive=c.frame(s,exported,'TRACE_EXPORT','disk-failure-archive')
            report['disk_failure_archive']=archive
        except Exception as e:report['disk_failure_export_error']=str(e)
        save(c.out/'report.json',report)
        raise RuntimeError(error)
    return row

def selected_tiers(c,index=None):
    from ept_adopt import tier_chunks
    return tier_chunks(c,index)

def set_tier(c,s,count,start,eager):
    chunks=count if isinstance(count,list) else list(range(start,start+count))
    require(all(0<=x<c.memory_mib//2 for x in chunks),'tier chunks outside RAM')
    chunks=[x for x in chunks if x!=32]
    c.pause(s);c.write_json(s.role,s.directory+'/tier.json',dict(chunks=chunks,eager=eager))
    c.api(s.role,s.directory,'/actions','PUT',{'action_type':'MemoryTier'});c.resume(s)

def clean_metal(c,s):
    return c.agents[s.role].call('preclean')

def remote_command(a,argv):
    return [*shlex.split(a.ssh_command),a.peer,quoted([*shlex.split(a.remote_exec_prefix),'nice','-n','19','numactl','--cpunodebind=0','--membind=0',*map(str,argv)])]

def preflight(a,ready=False):
    l=get_layout(a);local=inspect_host(l['devices'],a.bundle,a.budget_gib,getattr(a,'flush_cpus','4'),getattr(a,'lane',None) or 0,'dsa' if any(getattr(a,k,'cpu')=='dsa' for k in ['copy_engine','demote_engine','flush_engine']) else 'cpu')
    argv=['python3',a.remote_root/'code/metal.py','inspect','--flush-cpus',getattr(a,'flush_cpus','4'),'--bundle',a.remote_root/'bundle','--budget-gib',str(a.budget_gib),'--devices',*l['devices']]
    argv+=['--copy-engine','dsa' if any(getattr(a,k,'cpu')=='dsa' for k in ['copy_engine','demote_engine','flush_engine']) else 'cpu']
    if getattr(a,'lane',None) is not None:argv+=['--lane',str(a.lane)]
    raw=subprocess.check_output(remote_command(a,argv),text=True,stdin=subprocess.DEVNULL);peer=json.loads(raw)
    failures=compare_hosts(local,peer)+['A: '+x for x in local['failures']]+['B: '+x for x in peer['failures']]
    for role,row in [('A',local),('B',peer)]:
        if ready and row['euid']!=0:failures.append(role+': run needs operator root credentials')
        # Identify stock/new/unknown without loading or opening either module.
        row['module_identity']={}
        for module,file in [('kvm','kvm.ko'),('kvm_intel','kvm-intel.ko')]:
            loaded=row['modules'].get(module,{}).get('srcversion')
            expected=subprocess.check_output(['modinfo','-F','srcversion',str(a.bundle/'modules'/file)],text=True).strip()
            stock=subprocess.check_output(['modinfo','-F','srcversion',module],text=True).strip()
            loaded_id=row['modules'].get(module,{}).get('build_id')
            expected_id=build_id(a.bundle/'modules'/file)
            stock_path=subprocess.check_output(['modinfo','-n',module],text=True).strip()
            stock_id=build_id(stock_path)
            ours=loaded==expected and loaded_id==expected_id
            row['module_identity'][module]='ours' if ours else 'stock' if loaded==stock and loaded_id==stock_id else 'unknown'
            if ready and not ours:failures.append(role+': patched '+module+' not loaded (srcversion + build ID)')
        if ready:
            for device,user in row['device_users'].items():
                if user['rc']!=1 or user['stdout'].strip() or user['stderr'].strip():failures.append(role+': lane device busy/check failed '+device)
        if ready and set(row['modules'].get('kvm',{}).get('holders',[]))-{'kvm_intel'}:failures.append(role+': unexpected KVM struct consumer')
        if ready and len({tuple(v[:2]) for v in row['cpu_topology'].values()})!=len(row['cpu_topology']):failures.append(role+': controller/vCPU cores are siblings')
        if ready and 'pool_memory_module' in row['modules']:failures.append(role+': remove obsolete mapper before run')
        if ready and 'kvm_amd' in row['modules']:failures.append(role+': kvm_amd with old struct layout loaded')
        if ready and row['kvm_parameters'].get('/sys/module/kvm/parameters/dax_nested_root_sync')!='N':failures.append(role+': nested lab sync must be off')
        if ready and row['kvm_parameters'].get('/sys/module/kvm/parameters/nx_huge_pages') not in ['N','never']:failures.append(role+': nx_huge_pages must be off')
    if ready:
        require(a.root_evidence is not None,'--root-evidence required (operator root-check on both hosts)')
        root=read_json(a.root_evidence)
        for role in ['A','B']:
            row=root[role]
            if time.time()-row['wall_time']>3600 or row['failures'] or row['layout']!=l:
                failures.append(role+': stale/failed/different root evidence')
    result=dict(layout=l,A=local,B=peer,failures=failures,ready=not failures)
    if getattr(a,'output',None) and not ready:save(a.output,result)
    return result

def root_check(a):
    require(os.geteuid()==0,'root-check needs the operator root shell')
    require(os.geteuid()==0,'operator root shell required')
    l=get_layout(a);failures=[];result=dict(layout=l,wall_time=time.time(),failures=failures,resources={},fuser={})
    table=Path('/sys/firmware/acpi/tables/CEDT').read_bytes();position=36;windows=[]
    while position<len(table):
        kind,_,length=struct.unpack_from('<BBH',table,position);require(length>=4 and position+length<=len(table),'Malformed CEDT')
        if kind==1:windows.append(struct.unpack_from('<QQ',table,position+8))
        position+=length
    result['cfmws']=windows
    if windows!=[(BASE,128*1024**3)]:failures.append('Unexpected CFMWS')
    iomem=Path('/proc/iomem').read_text();result['iomem']=iomem
    for device in l['devices']:
        name=Path(device).name;actual=int((Path('/sys/bus/dax/devices')/name/'resource').read_text(),0)
        expected=BASE+int(name[3:-2])*DAX_BYTES;result['resources'][name]=actual
        if actual!=expected:failures.append(name+' HPA mismatch')
        for line in iomem.splitlines():
            match=re.match(r'\s*([0-9a-f]+)-([0-9a-f]+) : System RAM',line)
            if match and int(match[1],16)<actual+DAX_BYTES and actual<=int(match[2],16):failures.append(name+' overlaps System RAM')
        proc=subprocess.run(['fuser','-v',device],capture_output=True,text=True)
        result['fuser'][name]=dict(rc=proc.returncode,stdout=proc.stdout,stderr=proc.stderr)
        if proc.returncode!=1:failures.append(name+' fuser not empty or failed')
    save(a.output,result);print(json.dumps(result))
    return bool(failures)

def probe(a):
    processes=[];result={'stages':[],'scope':'physical shared DAX; observed visibility, no assumption that omission must fail'}
    try:
        for role in ['A','B']:
            binary=a.bundle/'metal-probe' if role=='A' else a.remote_root/'bundle/metal-probe'
            argv=['nice','-n','19','numactl','--cpunodebind=0','--membind=0','taskset','-c',a.probe_cpus,str(binary),a.probe_device,str(a.probe_offset),str(a.probe_bytes)]
            p=subprocess.Popen(argv if role=='A' else [*shlex.split(a.ssh_command),a.peer,quoted([*shlex.split(a.remote_exec_prefix),*argv])],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            processes.append(p);require(json.loads(p.stdout.readline()).get('ready'),'Probe mapping failed')
        def command(role,cmd):
            p=processes[role];p.stdin.write(cmd+'\n');p.stdin.flush();rows=[]
            while True:
                line=p.stdout.readline();require(line,'Probe exited');row=json.loads(line);rows.append(row)
                if cmd!='bench' or row.get('bench_done'):break
            result['stages'].append(dict(role='AB'[role],command=cmd,rows=rows,wall_ns=time.time_ns()));return rows[0]
        command(0,'fill 17');command(0,'wb');command(1,'inv');require(command(1,'read')['value']==17,'Initial shared pattern mismatch')
        if a.dsa_flush_probe:
            command(0,'fill 34');command(0,'wb')
            stale=command(1,'read')
            result['omission_observed_stale']=stale['value']==17 and stale['errors']==0
            require(result['omission_observed_stale'],'Probe control failed: B did not retain the old clean cache lines')
            flush=command(1,'dsa-inv '+a.probe_wq);final=command(1,'read')
            require(final['value']==34 and final['errors']==0,'DSA flush did not expose only the new peer value')
            result.update(dsa_flush=flush,scope='physical DSA cache invalidate after peer writeback, stale omission control required')
        else:
            command(0,'fill 34');command(1,'read');command(1,'inv');command(1,'read')
            command(0,'wb');command(1,'inv');final=command(1,'read')
            require(final['value']==34 and final['errors']==0,'writeback + invalidate did not publish pattern')
            command(0,'bench');command(1,'bench')
        result['result']='passed'
    finally:
        for p in processes:
            if p.poll() is None:
                p.stdin.write('quit\n');p.stdin.flush()
                try:p.wait(timeout=10)
                except subprocess.TimeoutExpired:p.terminate();p.wait(timeout=10)
        save(a.output,result)

def dry_agent_hops(root,lane=0):
    """Real agent processes/TCP with file-backed fake VMM HTTP endpoints, no KVM."""
    started=time.monotonic_ns()
    done=threading.Event();threads=[];clients={};listeners=[];fifo_fds=[];actions=[];failures=[]
    with tempfile.TemporaryDirectory(prefix='metal-api-') as short:
        def server(role,directory,listener):
            owner=role=='A';released=False;clean=False
            try:
                while not done.is_set():
                    try:conn,_=listener.accept()
                    except socket.timeout:continue
                    with conn:
                        data=bytearray()
                        while b'\r\n\r\n' not in data:data.extend(conn.recv(4096))
                        head,body=bytes(data).split(b'\r\n\r\n',1)
                        length=int(re.search(rb'Content-Length: (\d+)',head)[1])
                        while len(body)<length:body+=conn.recv(length-len(body))
                        action=json.loads(body)['action_type'];start=time.monotonic_ns()
                        actions.append(dict(role=role,action=action,start_ns=start))
                        row=None;ram=None
                        if action=='EptAdoptClean':
                            ram=dict(event='clean' if owner else 'preinvalidate',lines=0 if clean else 64,release_clean=clean)
                        elif action=='EptAdoptRetire' and released:
                            clean=True;released=False
                        if action=='EptAdoptExport':
                            owner=False;released=True;ram=dict(event='export',lines=64)
                            row=dict(scope='ept_export',start_ns=start,stamps_ns=dict(pause_request=start,packet_ready=time.monotonic_ns()))
                        elif action=='EptAdoptImport':
                            ram=dict(event='import',lines=0 if clean else 64,release_clean=clean);owner=True;clean=False
                            row=dict(scope='ept_import',start_ns=start,stamps_ns=dict(resume=time.monotonic_ns()))
                        with (directory/'vmm.log').open('a') as log:
                            if ram:log.write('NONCOHERENT_JSON '+json.dumps(ram)+'\n')
                            if row:log.write('RESTORE_TIMING '+json.dumps(row)+'\n')
                            if action=='EptAdoptImport':log.write('GUEST_ACK_JSON '+json.dumps(dict(import_start=start,resume=row['stamps_ns']['resume'],ack=time.monotonic_ns()))+'\n')
                        conn.sendall(b'HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n')
            except Exception as e:failures.append(str(e))
        try:
            token=secrets.token_hex(16)
            for role in ['B','A']:
                directory=root/role;directory.mkdir(exist_ok=True)
                if not (directory/'ept.packet').exists():(directory/'ept.packet').write_bytes(b'dry-worker-state')
                if not (directory/'proof.json').exists():(directory/'proof.json').write_text('{"dry":true}')
                (directory/'memory-manifest.json').write_text('{"dry":true}')
                (directory/'fc.log').write_text('{"event":"trace_identity","label":"dry","ok":true}\n')
                os.mkfifo(directory/'input');fifo_fds.append(os.open(directory/'input',os.O_RDWR|os.O_NONBLOCK))
                listener=socket.socket(socket.AF_UNIX);listener.bind(short+'/'+role);listener.listen(1);listener.settimeout(.1);listeners.append(listener)
                (directory/'api.sock').symlink_to(short+'/'+role)
                thread=threading.Thread(target=server,args=(role,directory,listener));thread.start();threads.append(thread)
                argv=['python3','-u',HERE/'metal.py','agent','--directory',directory,'--token',token,'--port','0' if role=='B' else str(port),'--hashes','--heartbeat']
                argv+=['--bind','127.0.0.1'] if role=='B' else ['--peer-ip','127.0.0.1']
                # A file/loopback test must never widen the invoking build/test CPU mask.
                argv=['numactl','--physcpubind='+','.join(map(str,sorted(os.sched_getaffinity(0)))),'--membind=0',*argv]
                clients[role]=AgentClient(list(map(str,argv)),subprocess.DEVNULL)
                ready=clients[role].read(10)
                if role=='B':port=ready['listening']
                else:require(ready.get('ready'),'Dry agent not ready')
            require(clients['B'].read(10).get('ready'),'Dry peer not ready')
            rtt={r:c.call('rtt',samples=7) for r,c in clients.items()}
            event=clients['A'].call('guest',command='identity dry',event='trace_identity',label='dry',timeout=1)
            require(event['ok'] and os.read(fifo_fds[1],4096)==b'identity dry\n','Guest FIFO/event protocol')
            rows=[]
            for role in ['A','B','A','B']:
                preclean=clients[role].call('preclean');row=clients[role].call('hop')
                row['preclean']=preclean;row['ram_maintenance']=ram_receipt(row,True,True,bool(rows))
                row.update(source=role,**stop_components(row,rtt[role]['median_ns']));rows.append(row)
                target=root/('B' if role=='A' else 'A')
                require((target/'ept.packet').read_bytes()==(root/role/'ept.packet').read_bytes(),'Agent packet mismatch')
                require((target/'proof.json').read_bytes()==(root/role/'proof.json').read_bytes(),'Agent proof mismatch')
            retires=[a for a in actions if a['action']=='EptAdoptRetire']
            for row in rows:
                require(any(a['role']==row['source'] and a['start_ns']>=row['packet_sent_ns'] for a in retires),'Retire preceded send')
            require(not failures,'Fake endpoint failure: '+str(failures))
            return dict(scope='mock VMM receipts; real agents/TCP; no hardware cache claim',hops=rows,rtt=rtt,actions=actions,agent_pids={r:c.process.pid for r,c in clients.items()},guest_fifo_event=True,lane=lane,tcp_port=port,
                started_monotonic_ns=started,ended_monotonic_ns=time.monotonic_ns(),
                agent_cpus={r:sorted(os.sched_getaffinity(c.process.pid)) for r,c in clients.items()})

        finally:
            for client in clients.values():client.close()
            done.set()
            for thread in threads:thread.join(2)
            for listener in listeners:listener.close()
            for fd in fifo_fds:os.close(fd)

def dry_run(a):
    """Two loopback TCP directions, packet/proof equality and sparse-file placement."""
    l=get_layout(a)
    a.output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f'metal-dry-lane{getattr(a,"lane",None) or 0}-',dir=a.output.parent) as temp:
        root=Path(temp);left=root/'A';right=root/'B';left.mkdir();right.mkdir()
        memory=root/'pool';fd=os.open(memory,os.O_CREAT|os.O_RDWR,0o600);os.ftruncate(fd,l['device_bytes'])
        changed=[0,1,a.memory_mib*MIB//PAGE-1]
        for page in changed:os.pwrite(fd,bytes([page%251])*PAGE,l['ram']['pool_offset']+page*PAGE)
        snapshot=root/'pages';snapshot.write_bytes(b''.join(os.pread(fd,PAGE,l['ram']['pool_offset']+p*PAGE) for p in changed))
        hashes=root/'hashes';subprocess.run([str(a.bundle/'page-hash'),str(snapshot),str(hashes)],check=True)
        proof=dict(pages=changed,hashes=hashes.read_bytes().hex(),layout=l)
        (left/'proof.json').write_text(json.dumps(proof));(left/'ept.packet').write_bytes(b'bounded-worker-state\0'*800)
        agents=dry_agent_hops(root,getattr(a,'lane',None) or 0);rows=agents['hops']
        import mmap
        memory=mmap.mmap(fd,l['device_bytes'])
        for page in changed:
            offset=l['ram']['pool_offset']+page*PAGE
            memory[offset:offset+PAGE]=bytes([page%251])*PAGE
        def page_hashes(data,label):
            input_file=root/(label+'.pages');output_file=root/(label+'.xxh64')
            input_file.write_bytes(data)
            subprocess.run([str(a.bundle/'page-hash'),str(input_file),str(output_file)],check=True)
            return output_file.read_bytes()
        snapshot=b''.join(memory[l['ram']['pool_offset']+p*PAGE:l['ram']['pool_offset']+(p+1)*PAGE] for p in changed)
        expected=page_hashes(snapshot,'source');actual=page_hashes(snapshot,'receiver')
        require(expected==actual,'Real page_hash comparison failed')
        corrupted=bytearray(snapshot);corrupted[0]^=1
        require(page_hashes(corrupted,'omission')!=expected,'Hash failed to detect stale page')
        memory.close();os.close(fd)
        save(a.output,dict(result='passed',layout=l,resources=selected_lane(a),changed_pages=changed,xxh64=expected.hex(),hops=rows,
            agents=agents,injected_stale_page_detected=True,scope='file/loopback and real page_hash; cache noncoherence and KVM untested'))

def arguments():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    def placement(q):
        q.add_argument('--copy-engine',choices=['cpu','dsa'],default='cpu')
        q.add_argument('--demote-engine',choices=['cpu','dsa'],default='cpu')
        q.add_argument('--flush-engine',choices=['cpu','dsa'],default='cpu')
        q.add_argument('--dsa-wait',choices=['spin','sleep'],default='sleep')
        q.add_argument('--copy-threads',type=int,choices=range(1,6),default=1)
        q.add_argument('--devices',nargs='+')
        q.add_argument('--lane',type=int,choices=[0,1,2]);q.add_argument('--ram-device');q.add_argument('--ram-offset',type=lambda s:int(s,0))
        q.add_argument('--memory-mib',type=int)
        q.add_argument('--node0-mib',type=int,default=0)
        q.add_argument('--slit-remote',type=int,default=14)
        q.add_argument('--bg-promote',action='store_true')
        q.add_argument('--bg-promote-wait',type=bg_wait_value,default='complete')
        q.add_argument('--bg-promote-batch',type=positive_int,default=16)
        q.add_argument('--ept-device');q.add_argument('--ept-offset',type=lambda s:int(s,0))
        q.add_argument('--metadata-device');q.add_argument('--metadata-offset',type=lambda s:int(s,0))
    def hosts(q):
        q.add_argument('--ssh-command',default='ssh');q.add_argument('--remote-exec-prefix',default='')
        q.add_argument('--peer',default='bud04');q.add_argument('--remote-root',type=Path,default=REMOTE)
        q.add_argument('--bundle',type=Path,required=True);q.add_argument('--budget-gib',type=int,default=8)
    for name in ['plan','preflight','run','suite','root-check','dry-run','initialize']:
        q=sub.add_parser(name);placement(q)
        if name in ['preflight','run','suite','dry-run','initialize']:hosts(q)
        if name!='plan':q.add_argument('--output',type=Path,required=True)
        if name=='preflight':q.add_argument('--flush-cpus')
        if name=='suite':q.add_argument('--lanes',nargs='+',type=int,choices=[0,1,2])
        if name in ['run','suite']:
            q.add_argument('--root-evidence',type=Path,required=name=='run')
            q.add_argument('--a-ip',default='143.248.188.122');q.add_argument('--b-ip',default='143.248.188.22');q.add_argument('--port',type=int)
            q.add_argument('--name',default='gin-gonic__gin-3741');q.add_argument('--workload',choices=['dirty','race'])
            q.add_argument('--tier-chunks',default='0');q.add_argument('--tier-start',type=int,default=64)
            q.add_argument('--tier-refault',choices=['lazy','eager'],default='lazy');q.add_argument('--tier-pre-demote',action='store_true')
            q.add_argument('--tier-history',type=Path);q.add_argument('--preclean',action='store_true');q.add_argument('--hashes',action='store_true')
            q.add_argument('--iterations',type=int,default=200);q.add_argument('--measure',action='store_true')
            q.add_argument('--vcpus',type=int,choices=[1,2],default=2);q.add_argument('--baseline',action='store_true')
            q.add_argument('--flush-cpus');q.add_argument('--release-invalidate',action='store_true')
            q.add_argument('--heartbeat-poll-us',type=int,default=50)
            q.add_argument('--dirty-mib',type=dirty_mib,default=256)
            q.add_argument('--dirty-node',type=int,choices=[0,1],default=1)
            q.add_argument('--demote-before-hop',action='store_true')
            q.add_argument('--promote-node0',action='store_true')
            q.add_argument('--node0-bench',action='store_true')
            q.add_argument('--node0-bench-passes',type=int,default=0)
            q.add_argument('--node0-bench-ms',type=positive_int,default=10000)
            q.add_argument('--node0-bench-window-ms',type=positive_int,default=100)
            q.add_argument('--node0-bench-stride',type=int,choices=[64,4096],default=4096)
            q.add_argument('--guest-meminfo',action='store_true')
            q.add_argument('--guest-debug',action='store_true',help='enable guest lockup/hung-task panic and RCU stall diagnostics')
            q.add_argument('--fail',choices=['ram-invalidate','ram-writeback','ept-invalidate','ept-writeback','release-invalidate','homes-tamper'])
        if name=='suite':q.add_argument('--only',default='.*',help='Run case names matching this regex (search); no matches is an error')
        if name=='initialize':q.add_argument('--role',choices=['B'],required=True)
    q=sub.add_parser('idle');q.add_argument('--devices',nargs='+',required=True)
    q=sub.add_parser('inspect');q.add_argument('--copy-engine',choices=['cpu','dsa'],default='cpu');q.add_argument('--lane',type=int,choices=[0,1,2]);q.add_argument('--devices',nargs='+');q.add_argument('--flush-cpus');hosts(q)
    q=sub.add_parser('agent');q.add_argument('--directory',type=Path,required=True);q.add_argument('--token',required=True)
    q.add_argument('--port',type=int,required=True);q.add_argument('--bind');q.add_argument('--peer-ip')
    q.add_argument('--hashes',action='store_true');q.add_argument('--heartbeat',action='store_true');q.add_argument('--pf-fixed',action='store_true')
    q.add_argument('--node0-bench',action='store_true');q.add_argument('--node0-bench-passes',type=int,default=0);q.add_argument('--node0-bench-ms',type=int,default=10000)
    q.add_argument('--node0-bench-window-ms',type=positive_int,default=100)
    q.add_argument('--node0-bench-stride',type=int,choices=[64,4096],default=4096)
    q=sub.add_parser('probe');hosts(q);q.add_argument('--probe-device',required=True);q.add_argument('--probe-offset',type=lambda s:int(s,0),required=True)
    q.add_argument('--dsa-flush-probe',action='store_true');q.add_argument('--probe-cpus',default='24,25');q.add_argument('--probe-wq',default='/dev/dsa/wq0.1');q.add_argument('--probe-bytes',type=lambda s:int(s,0),required=True);q.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if getattr(a,'lanes',None):
        lane_numbers(a.lanes,require_zero=any(n=='smoke' or c.get('measure') for n,c in select_suite_cases(a.only)))
        require(a.lane in [None,0],'suite --lane conflicts with --lanes')
        a.lane=0
    if getattr(a,'lane',None) is not None:
        resource=lane_resources(a.lane)
        for field in ['devices','ram_device','ram_offset','memory_mib','ept_device','ept_offset','metadata_device','metadata_offset','port']:
            if hasattr(a,field):
                value=getattr(a,field)
                if field=='devices' and value:value=[Path(d).name for d in value]
                elif field.endswith('_device') and value:value=Path(value).name
                require(value is None or value==resource[field], '--lane conflicts with --'+field.replace('_','-'))
                setattr(a,field,resource[field])
        if a.command=='run':a.output=a.output/f'lane{a.lane}'
    if hasattr(a,'ram_device'):
        for field in ['devices','ram_device','ram_offset','memory_mib','ept_device','ept_offset','metadata_device','metadata_offset']:
            require(getattr(a,field) is not None,'provide --lane or explicit --'+field.replace('_','-'))
    if hasattr(a,'flush_cpus'):
        a.flush_cpus=a.flush_cpus or str(selected_lane(a)['flush_cpu'])
        validate_lane_cpus(a)
    if hasattr(a,'port') and a.port is None:a.port=19124
    if hasattr(a,'remote_root'):require(a.remote_root.resolve().is_relative_to(REMOTE),'Remote writes must stay under '+str(REMOTE))
    return a

def main():
    a=arguments()
    if a.command=='plan':print(json.dumps(dict(layout=get_layout(a),resources=selected_lane(a),
        numa_environment={role:numa_environment(a,role,Path('/run')/role) for role in ['A','B']}),indent=2))
    elif a.command=='inspect':print(json.dumps(inspect_host(a.devices,a.bundle,a.budget_gib,a.flush_cpus,a.lane or 0,a.copy_engine)))
    elif a.command=='preflight':
        result=preflight(a);print(json.dumps(result,indent=2));return bool(result['failures'])
    elif a.command=='root-check':return root_check(a)
    elif a.command=='idle':assert_idle(a.devices)
    elif a.command=='initialize':
        result=initialize_host(get_layout(a),a.bundle,a.role);save(a.output,result);print(json.dumps(result))
    elif a.command in ['run','suite']:
        import fcntl
        from contextlib import ExitStack
        with ExitStack() as stack:
            locks=[('lab.lock',fcntl.LOCK_EX if a.command=='suite' or a.lane is None else fcntl.LOCK_SH)]
            if a.command=='run':locks.append((f'lane{a.lane or 0}.lock',fcntl.LOCK_EX))
            if a.command=='run':locks.append(('quiet.lock',fcntl.LOCK_EX if a.measure else fcntl.LOCK_SH))
            for filename,mode in locks:
                lock=stack.enter_context((HERE.parents[1]/'.codex-runs'/filename).open('a'))
                fcntl.flock(lock,mode)
            (run_suite if a.command=='suite' else run_trial)(a)
    elif a.command=='probe':
        match=re.fullmatch(r'/dev/dax([0-9]+)\.0',a.probe_device)
        require(match is not None and 33<=int(match[1])<=63,'Probe requires shared region1, excludes dax32')
        require(0<=a.probe_offset and a.probe_bytes>0 and a.probe_offset+a.probe_bytes<=DAX_BYTES,'Probe outside device')
        probe(a)
    elif a.command=='dry-run':dry_run(a)
    elif a.command=='agent':agent_main(a)
    return 0

if __name__=='__main__':sys.exit(main())
