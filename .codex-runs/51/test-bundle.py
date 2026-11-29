"""Device-free contracts for mixed admission, fleet failure isolation, slot loans and pairing."""
from contextlib import ExitStack
import hashlib
import json
import os
import socket
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

repo=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(repo/'harness/trace-replay'),str(repo/'implementation/virtual_machine')]
import analyze
import bundle2fc
from bundle_monitor import BundleMonitor
import experiment as fc
from test_fc_e2 import FakeHost


class BundleTest(unittest.TestCase):
    def test_full_groups_and_apportionment(self):
        for n in range(13,513):
            sizes=bundle2fc.counts(n,False)
            self.assertEqual(sum(sizes.values()),n)
            self.assertGreaterEqual(min(sizes.values()),1)
            self.assertEqual(sizes['rl']%8,0)
        self.assertEqual(list(bundle2fc.counts(200,False).values()),[90,40,30,20,16,4])
        self.assertEqual(sum(bundle2fc.counts(8,True).values()),8)

    def test_group_owners_and_lane_headroom(self):
        a=SimpleNamespace(memory='e2',dram_gib=1024,pool_gib=64,smoke=False,boot_jobs=2)
        def profile(kind,index):
            return dict(id=f'{kind}-{index}',kind=kind,mib=16384 if kind=='coding' else 2048)
        prior=dict(coding=2289,rl=1349,desktop=3561,browser=1412,terminal=990,android=3838)
        inputs=SimpleNamespace(a=a,profile=profile,rss75=prior)
        for total in (25,26,50,51,160):
            fleet,plan=bundle2fc.layout(inputs,total)
            self.assertEqual(plan['data_mib']+(total+24)//25*2048,65536)
            self.assertEqual(sum(plan['initial_pool_mib'].values()),plan['data_mib'])
            for host,limit in plan['limits'].items():
                self.assertLessEqual(limit['boot_pool_mib'],plan['initial_pool_mib'][host])
            rl=[v['owner'] for v in fleet if v['kind']=='rl']
            self.assertTrue(all(len(set(rl[i:i+8]))==1 for i in range(0,len(rl),8)))
        # The measured class prior lets co-located short sessions use more
        # than a fixed half even without a move. The guest sizes stay fixed.
        def measured_profile(kind,index):
            mib=16384 if kind=='coding' else 4096 if kind in ('desktop','browser') else 2048
            return dict(id=f'{kind}-{index}',kind=kind,mib=mib)
        inputs.profile=measured_profile
        a.dram_gib=116; a.boot_jobs=1
        fleet,plan=bundle2fc.layout(inputs,29)
        self.assertGreater(max(sum(v['n1'] for v in fleet if v['owner']==h) for h in 'AB'),plan['data_mib']/2)
        self.assertTrue(all(v['n0']+v['n1']==v['mib'] and v['n0']>=v['mib']/4 for v in fleet))
        a.memory='dram'
        fleet,plan=bundle2fc.layout(inputs,25)
        self.assertTrue(all(v['n0']==v['mib'] and v['n1']==0 for v in fleet))
        self.assertEqual(plan['pool_mib'],0)
        a.dram_gib=2
        self.assertIsNone(bundle2fc.layout(inputs,25))

    def test_measured_cpu_accounts_for_idle_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp); run=d/'code-v4'; run.mkdir()
            inv=d/'inv'; inv.write_text(json.dumps(dict(traces=[dict(name='x',trace_sha256='sha')])))
            (run/'run.json').write_text(json.dumps(dict(candidates=str(inv),sample_ms=100)))
            (run/'vcpu.csv').write_text('t_ns,vm,run_ns,wait_ns\n'
               '100000000,0,70000000,0\n100000000,0,80000000,0\n200000000,1,10,0\n300000000,0,50000000,0\n')
            rows=[dict(index=i,host_start_ns=i*100000000,host_end_ns=(i+1)*100000000,rc=0,expected=0) for i in range(3)]
            (run/'sandboxes.jsonl').write_text(json.dumps(dict(trace='x',vm=0,commands=rows))+'\n')
            result,_=bundle2fc.measured_cpu(d,{'x':{'trace_sha256':'sha'}})
            self.assertEqual([result['x',i] for i in range(3)],[.15,0.,.05])

    def test_160_dispatch_with_a_failed_guest(self):
        count=160
        running=peak=0
        lock=threading.Lock()
        profiles=[dict(kind='desktop',id=f'desktop-{i}',owner='AB'[i%2],mib=384,n0=256,n1=128,
                       vcpus=(i%4)+1,start_s=0,rootfs=None,cwd='/',argv=['/bin/sh','-c']) for i in range(count)]
        limits=fc.fc_admission(profiles,'two-host',4)
        grants=dict(A=25600,B=25600)
        plan=dict(data_mib=sum(grants.values()),pool_mib=65536,metadata_lanes=7,dram_mib_per_host=131072,initial_pool_mib=grants,
                  host_cores=32,boot_jobs=4,memory='e2',counts={'desktop':count})
        commands=[dict(vm=i,index=j,source='sha',source_index=j,heavy=False,gap_s=0,expected_rc=0,command='true')
                  for i in range(count) for j in range(2)]
        class Host(FakeHost):
            def call(self,op,vm=0,role='A',**args):
                nonlocal running,peak
                if op in ('free','finish'): return grants[self.role]*256
                if op=='boot':
                    with lock:
                        running+=1; peak=max(peak,running)
                    time.sleep(.001)
                    with lock: running-=1
                    n=args['shape']['vcpus']
                    return 'E2_READY 6.12.119 '+('0' if n==1 else f'0-{n-1}')
                if op=='sample': return dict(busy_s=time.monotonic(),node0_used_mib=1024,cxl_used_mib=100,
                                              cxl_free_mib=grants[self.role]-100,cxl_reserved_mib=0)
                if op=='serial' and args['name']=='exec' and vm==51: raise RuntimeError('injected guest timeout')
                return super().call(op,vm,role,**args)
        with tempfile.TemporaryDirectory() as tmp,patch.object(fc,'FCHost',Host):
            d=Path(tmp); trace=d/'trace.json'
            trace.write_text(json.dumps(dict(format='fc-e2-bundle-v2',seed=51,library_sha256='fixture',admission=plan,vms=profiles,commands=commands)))
            (d/'bundle-manifests.json').write_text(json.dumps(dict(manifests=[hashlib.sha256(trace.read_bytes()).hexdigest()],images=[])))
            self.assertTrue(all(l['boot_pool_mib']<=grants['A'] for l in limits))
            with self.assertRaisesRegex(RuntimeError,r'failed VMs \[51\]'):
                fc.fc_experiment(['--stage','two-host','--bundle',tmp,'--peer-bundle',tmp,'--out',tmp,'--peer-out',tmp,
                                  '--keep-going','--no-handoff-checks','--policy','static','--trace',str(trace),
                                  '--engine','cpu','--idle-seconds','0'])
            run=analyze.fc_bundle_run(d)
            self.assertEqual((run['admitted'],run['boot'],run['failed'],len(run['commands'])),(160,160,{51},318))
            self.assertGreater(peak,1); self.assertLessEqual(peak,4)
            self.assertGreaterEqual(len(run['samples']),2)
            print(f'160-VM controller fixture: peak {peak} boots, 159 complete, 1 injected failure, 318 commands')

    def test_loans_under_live_pressure(self):
        ops=[]
        class Host:
            def __init__(self,fail=False): self.fail=fail
            def call(self,op,interval):
                ops.append((op,interval))
                if self.fail: raise TimeoutError('lost acknowledgement')
                return (512,interval[1],interval[2])
        def row(free,reserve): return dict(cxl_free_mib=free,cxl_reserved_mib=reserve)
        def log(kind,**fields): ops.append((kind,fields))
        m=BundleMonitor({'A':Host(),'B':Host()},0,60*1024,log)
        m.balance({'A':row(4000,0),'B':row(6000,1800)})
        self.assertFalse(ops)
        pressure={'A':row(3000,500),'B':row(12000,1000)}
        m.balance(pressure)
        self.assertEqual([op for op,_ in ops],['lend_free','pool_lend','take_free','pool_loan'])
        self.assertEqual(ops[0][1][1],1024*256)
        ops.clear(); m.hosts['A'].fail=True
        with self.assertRaises(TimeoutError): m.balance(pressure)
        self.assertEqual([op for op,_ in ops],['lend_free','pool_lend','take_free'])

    def test_pair_by_session_source_and_observed_rc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); runs=[]
            for k,(memory,policy) in enumerate([('dram','static'),('e2','static'),('e2','overload')]):
                d=root/str(k); d.mkdir()
                profiles=[dict(id='s',kind='coding',rootfs='disk')]
                plan=dict(memory=memory,data_mib=0 if k==0 else 61440,dram_mib_per_host=10000,seed=51,library_sha256='lib',host_cores=32,manifest_sha256=memory)
                (d/'results.json').write_text(json.dumps(dict(bundle_plan=plan,policy=policy,profiles=profiles)))
                events=[dict(event='boot',vm=0),dict(event='placement',vm=0,dispatch_s=1,issued_s=.5),
                        dict(event='command',vm=0,source='trace',session_id='s',source_index=0,command='cmd',
                             rc=int(k==2),finished_s=2,exec_s=.8),dict(event='pass')]
                (d/'events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
                runs.append(analyze.fc_bundle_run(d))
            output=root/'comparison.md'
            analyze.bundle_main([*(str(root/str(i)) for i in range(3)),'--out',str(output)])
            report=output.read_text()
            self.assertIn('DRAM static → CXL static | 1 | 0',report)
            self.assertIn('CXL static → CXL overload | 0 | 1',report)
            self.assertAlmostEqual(next(iter(runs[0]['commands'].values()))[1],1.5)

    @unittest.skipUnless(os.environ.get('E2_TEST_DAEMON'),'set E2_TEST_DAEMON to the compiled fleet daemon')
    def test_160_live_firecracker_ingress_sockets(self):
        sys.path.insert(0,str(repo/'experiments/pv-demote'))
        from fleetvm import control
        from test_fleet import frame,read_bytes,PAGE,REPLY
        with ExitStack() as close:
            root=Path(close.enter_context(tempfile.TemporaryDirectory()))
            ctl=root/'control'
            daemon=subprocess.Popen([os.environ['E2_TEST_DAEMON'],'--control',ctl,'--engine','cpu','--log',root/'requests'])
            close.callback(daemon.wait,15); close.callback(daemon.terminate)
            for _ in range(100):
                if ctl.exists(): break
                time.sleep(.01)
            fd=os.memfd_create('bundle-fixture'); close.callback(os.close,fd)
            os.ftruncate(fd,320*PAGE)
            streams=[]
            for i in range(160):
                uds=root/str(i); start=2*i*PAGE
                os.pwrite(fd,bytes([i+1])*PAGE,start)
                control(ctl,dict(op='register',vm=str(i),guest=dict(transport='firecracker',uds_path=str(uds),port=9407),
                        regions=[dict(gpa=n*PAGE,size=PAGE,fd=0,fd_offset=start+n*PAGE,node=n,backing='memfd') for n in (0,1)]),[fd])
                stream=close.enter_context(socket.socket(socket.AF_UNIX)); stream.settimeout(10)
                stream.connect(str(uds)+'_9407'); streams.append(stream)
            for i,stream in enumerate(streams): stream.sendall(frame(1,i+1,[(0,PAGE,PAGE)]))
            for i,stream in enumerate(streams):
                self.assertEqual(REPLY.unpack(read_bytes(stream,REPLY.size))[2:5],(0,i+1,1))
                self.assertEqual(os.pread(fd,PAGE,(2*i+1)*PAGE),bytes([i+1])*PAGE)
            tasks=len(list(Path(f'/proc/{daemon.pid}/task').iterdir()))
            fds=len(list(Path(f'/proc/{daemon.pid}/fd').iterdir()))
            for i in range(160): control(ctl,dict(op='unregister',vm=str(i)))
            self.assertEqual(control(ctl,dict(op='stats'))['vms'],{})
            print(f'160 real daemon clients: {tasks} thread(s), {fds} open FDs, 160 verified 4 KiB copies')

    def test_kernel_free_interval_between_two_disjoint_hosts(self):
        src=(repo/'implementation/virtual_machine/e2pool/e2pool.c').read_text()
        part=src[src.index('static int transfer_free('):src.index('static long create(')]
        shim=r'''
#include <stdint.h>
#include <errno.h>
#include <string.h>
#include <assert.h>
typedef uint32_t u32;
#define __user
#define min(x,y) ((x)<(y)?(x):(y))
#define LEND_FREE 1
#define TAKE_FREE 2
#define copy_from_user(a,b,s) (memcpy(a,b,s),0)
#define copy_to_user(a,b,s) (memcpy(a,b,s),0)
#define mutex_lock(x) ((void)0)
#define mutex_unlock(x) ((void)0)
#define bitmap_clear(w,s,n) memset(w+s,0,n)
#define bitmap_set(w,s,n) memset(w+s,1,n)
static u32 capacity=4096,free_pages_count,reserved;
static uint8_t a[2][4096],b[2][4096],v[2][4096],*available,*busy,*virgin;
static u32 find_next_bit(uint8_t *w,u32 n,u32 s) {while(s<n && !w[s]) s++; return s;}
static u32 find_next_zero_bit(uint8_t *w,u32 n,u32 s) {while(s<n && w[s]) s++; return s;}
#define find_first_bit(w,n) find_next_bit(w,n,0)
static void host(int h,u32 free,u32 held) {available=a[h]; busy=b[h]; virgin=v[h]; free_pages_count=free; reserved=held;}
'''
        check=r'''
int main(void) {
    host(0,2000,500); bitmap_set(available,48,2000);
    host(1,2048,0); bitmap_set(available,2048,2048);
    u32 q[3]={0,1024,1000};
    host(0,2000,500);
    assert(!transfer_free(LEND_FREE,q) && q[0]==48 && q[1]==500 && free_pages_count==1500);
    host(1,2048,0); busy[60]=1;
    assert(transfer_free(TAKE_FREE,q)==-EINVAL && free_pages_count==2048);
    busy[60]=0;
    assert(!transfer_free(TAKE_FREE,q) && free_pages_count==2548);
    assert(transfer_free(TAKE_FREE,q)==-EINVAL);
    for(u32 i=0;i<capacity;i++) {
        assert(!(a[0][i] && a[1][i]));
        assert(v[1][i]==(i>=48 && i<548));
    }
    host(0,1500,500); q[1]=1024;
    assert(!transfer_free(LEND_FREE,q) && q[1]==0 && free_pages_count==1500);
    q[0]=4095;q[1]=2; assert(transfer_free(TAKE_FREE,q)==-EINVAL);
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            binary=Path(tmp)/'slots'
            subprocess.run(['cc','-std=gnu11','-Wall','-Wextra','-Werror','-O2','-x','c','-','-o',binary],input=shim+part+check,text=True,check=True)
            subprocess.run([binary],check=True)


if __name__=='__main__': unittest.main(verbosity=2)
