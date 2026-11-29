"""No-device contracts for the FC E2 dispatcher, state transfer and host RPC."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
import hashlib
import array
from contextlib import redirect_stdout
import io
import os
import socket
import struct
import time
import unittest
from unittest.mock import patch

import e2_host

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('replay_experiment',ROOT/'harness/trace-replay/experiment.py')
replay=importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


class FakeHost:
    def __init__(self,argv,log):
        self.role=log.stem[-1]
        self.data={}
        self.receipts={}
        self.checks="--handoff-checks" in " ".join(argv).split()
    def call(self,op,vm=0,role='A',**args):
        if op in ('free','finish'): return 1<<22
        if op=='dram': return 65536
        if op=='profile': return 'identical-cpu'
        if op=='reserve': return True
        if op=='boot': return 'E2_READY 6.12.119 0-1'
        if op=='zones': return {'cxl':4200,'fixed':2100,'movable':0}
        if op=='disk':
            return dict(content_sha256='ab'*32,metadata_sha256='cd'*32,files=3,equal=True,first_ok=True,ext4_errors=0)
        if op=='serial':
            cmd=args.get('command','')
            if cmd.startswith('echo '): self.data[vm]=[cmd.split()[1],'4a'*32]
            if cmd=='wait': time.sleep(.15)
            if args['name']=='exec':
                if 'exit 17' in cmd: return 17
                return 0
            return {'rc':0,'demote':dict(migrated=8,host_wall_ns=10,fallback_pages=0)}
        if op=='action' and args['name']=='MemoryTier':
            self.receipts.setdefault(f'{vm}-{role}',[]).append(dict(event='METAL_EPT_HVA_CHECK',
                data=dict(phase='after_guest_work',equal=True,present=2,absent=1022)))
        if op=='proof': return self.data[vm]
        if op=='bitmap': return {'pages':42}
        if op in ('send','receive'):
            event='E2_EXPORT' if op=='send' else 'E2_IMPORT'
            self.receipts.setdefault(f'{vm}-{role}',[]).append(dict(event=event,data=dict(epoch=2,ept_root=4096,mapping_pages=[512,0,0],present_leaves=512 if self.checks else None)))
            if op=='send': return json.dumps(self.data.pop(vm))
            self.data[vm]=json.loads(args['packet'])
        if op in ('cpu','stats'): return dict(fc_cpu_s=1,daemon_cpu_s=1,host_runner_cpu_s=1,allocated_core_busy_s=1,pvcopy={})
        if op=='evidence': return dict(self.receipts,engine_bytes=dict(cpu=8192,dsa=0))
        if op=='seal': return {'vm':dict(copy_bytes=8192,discard_bytes=4096,errors=0)}
        return None
    def close(self): pass


class DispatchTest(unittest.TestCase):
    def test_bundle_cache_rechecks_replaced_file_and_changed_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle=Path(tmp)/'bundle'
            bundle.mkdir()
            cache=Path(tmp)/'cache'
            files=[bundle/'root.ext4',bundle/'firecracker']
            for f in files: f.write_bytes(f.name.encode())
            manifest=bundle/'SHA256SUMS'
            def sign():
                manifest.write_text(''.join(hashlib.sha256(f.read_bytes()).hexdigest()+'  ./'+f.name+'\n' for f in files))
            sign()
            self.assertEqual(e2_host.verify_bundle(bundle,cache)['hashed'],2)
            self.assertEqual(e2_host.verify_bundle(bundle,cache)['reused'],2)
            mods=bundle/'modules'
            mods.mkdir()
            (mods/'kvm.ko').write_bytes(b'kvm')
            (mods/'SHA256SUMS').write_text(hashlib.sha256(b'kvm').hexdigest()+'  kvm.ko\n')
            self.assertEqual(e2_host.verify_bundle(mods,cache)['hashed'],1)
            self.assertEqual(e2_host.verify_bundle(mods,cache)['reused'],1)
            image=files[0]
            st=image.stat()
            other=bundle/'replacement'
            other.write_bytes(b'!'*st.st_size)
            os.utime(other,ns=(st.st_atime_ns,st.st_mtime_ns))
            other.replace(image)
            with self.assertRaisesRegex(ValueError,'checksum mismatch'):
                e2_host.verify_bundle(bundle,cache)
            sign()
            self.assertEqual(e2_host.verify_bundle(bundle,cache),dict(files=2,hashed=1,reused=1))
            manifest.write_text('0'*64+manifest.read_text()[64:])
            with self.assertRaisesRegex(ValueError,'checksum mismatch'):
                e2_host.verify_bundle(bundle,cache)

    def test_dram_budget_preserves_manifest_ids_and_uses_only_static_dram(self):
        seen=[]
        class DramHost(FakeHost):
            def __init__(self,argv,log):
                super().__init__(argv,log)
                assert '--sparse' not in argv and '/dev/dax' not in ' '.join(argv)
            def call(self,op,vm=0,role='A',**args):
                seen.append((op,vm,role,args.get('name')))
                if op=='boot':
                    assert not args['standby']
                    return 'FC_DRAM 6.12.119 nodes=1 srat=0'
                if op=='seal': return {}
                if op=='evidence': return dict(engine_bytes=dict(cpu=0,dsa=0),serial_errors={})
                if op=='finish': return None
                assert op in ('dram','stats','cpu','serial','disk','proof'),op
                assert op!='serial' or args['name']=='exec'
                return super().call(op,vm,role,**args)

        with tempfile.TemporaryDirectory() as tmp, patch.object(replay,'FCHost',DramHost):
            root=Path(tmp)
            (root/'SHA256SUMS').write_text('ab'*32+'  ./root.ext4\n')
            (root/'root.ext4').touch()
            profiles=[dict(mib=m,n0=256,rootfs='root.ext4',argv=['sh','-c'],cwd='/testbed') for m in (2048,4096,1024)*2]
            cmds=[dict(vm=i,index=0,heavy=True,gap_s=0,command='true',expected_rc=0) for i in range(6)]
            trace=root/'main.json'
            trace.write_text(json.dumps(dict(format='fc-e2-swe-v1',vms=profiles,commands=cmds)))
            args=['--stage','two-host','--bundle',tmp,'--out',tmp,'--peer-bundle',tmp,'--peer-out',tmp,
                  '--memory','dram','--trace',str(trace),'--idle-seconds','0']
            self.assertEqual(replay.fc_options(args).admitted,list(range(6)))
            self.assertEqual(replay.fc_options(args+['--dram-budget-gib','0']).admitted,[])
            args+=['--dram-budget-gib','3']
            replay.fc_experiment(args)
            result=json.loads((root/'results.json').read_text())
            self.assertEqual((result['memory'],result['policy'],result['admitted_vms']),('dram','static',[0,2,3,5]))
            self.assertEqual({vm:v['host'] for vm,v in result['skipped_vms'].items()},{'1':'A','4':'B'})
            self.assertEqual([(vm,host) for op,vm,host,_ in seen if op=='boot'],[(0,'A'),(2,'A'),(3,'B'),(5,'B')])
            events=[json.loads(l) for l in (root/'events.jsonl').read_text().splitlines()]
            self.assertEqual({r['vm'] for r in events if r['event']=='command'},{0,2,3,5})
            self.assertEqual(events[-1]['hops'],0)
            self.assertEqual([v['guest_mib'] for v in result['admission']],[3072,3072])
            self.assertEqual(result['coverage']['disk_checked_vms'],[0,2,3,5])
            self.assertEqual(result['coverage']['engine_copy_bytes'],0)
            with self.assertRaises(SystemExit): replay.fc_options(args+['--policy','alternate'])
            with self.assertRaises(SystemExit): replay.fc_options(args+['--handoff-checksums'])

    def test_phase_table_keeps_local_clock_domains_and_charges_daemon_once(self):
        path=ROOT/'harness/trace-replay/policy_compare.py'
        spec=importlib.util.spec_from_file_location('phase_report',path)
        report=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(report)
        ms=1000000
        def event(kind,**data): return dict(event=kind,data=dict(epoch=2,**data))
        def rpc(side,name,start,end,cpu):
            return event('E2_HOST_PHASE',side=side,name=name,start_ns=start*ms,end_ns=end*ms,
                         wall_ns=(end-start)*ms,cpu_ns=cpu*ms)
        src=[rpc('source','export',100,110,4),
             event('E2_PHASES',side='source',operation='export',stages=[['finish_daemon',3*ms,3*ms,2*ms]]),
             event('E2_EXPORT',pause_request_ns=102*ms,paused_ns=103*ms)]
        interrupted=rpc('source','incomplete_handoff',101,105,4)
        interrupted['data']['epoch']=3
        src.append(interrupted)
        dst=[rpc('dest','import',900,920,6),event('E2_IMPORT',resume_request_ns=915*ms,resumed_ns=917*ms),
             rpc('dest','verification',930,935,4),rpc('dest','verification',950,960,2)]
        run=dict(res=dict(receipts={'A':{'7-A':src},'B':{'7-B':dst}}),
                 hand=[dict(vm=7,epoch=2,stop_envelope_ns=36*ms,rpc_ns=33*ms,rpc_controller_cpu_ns=ms)])
        buf=io.StringIO()
        with redirect_stdout(buf): report.phase_table(run)
        text=buf.getvalue()
        self.assertNotIn('incomplete_handoff',text)
        self.assertIn('median [25.000, 31.000]',text)
        self.assertIn('median 0.013000, sum 0.013000',text)
        self.assertRegex(text,r'verification\s+1\s+15.000\s+15.000\s+0.006000')

    def test_fc_runtime_keeps_the_last_sample_from_an_exited_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths=[Path(tmp)/str(i) for i in range(2)]
            worker=object.__new__(e2_host.Worker)
            worker.schedstat=dict.fromkeys(paths,0)
            for p in paths: p.write_text('50 0 1')
            self.assertEqual(worker.scheduled_cpu_ns(),100)
            paths[0].unlink()
            paths[1].write_text('65 0 2')
            self.assertEqual(worker.scheduled_cpu_ns(),115)

    def test_live_load_and_both_capacity_checks(self):
        args=({'A':2,'B':0},{'A':100,'B':90},{'A':0,'B':0},80)
        self.assertEqual(replay.fc_place('A',True,*args),'B')
        self.assertEqual(replay.fc_place('A',False,*args),'A')
        for role in ('A','B'):
            args[2][role]=30
            self.assertEqual(replay.fc_place('A',True,*args),'A')
            args[2][role]=0
        args[0]['B']=2
        self.assertEqual(replay.fc_place('A',True,*args),'A')

    def test_host_rpc_matches_out_of_order_replies(self):
        program="""import sys,json
print('{"ready":true}',flush=True)
msgs=[json.loads(sys.stdin.readline()) for _ in range(2)]
for m in reversed(msgs): print(json.dumps(dict(id=m['id'],result=m['request']['vm'])),flush=True)
sys.stdin.read()
"""
        with tempfile.TemporaryDirectory() as d:
            host=replay.FCHost([sys.executable,'-c',program],Path(d)/'log')
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    calls=[pool.submit(host.call,'stats',vm=i) for i in (8,9)]
                    self.assertEqual([f.result() for f in calls],[8,9])
            finally:
                host.close()

    def test_serial_event_wakes_for_fragment_and_preserves_following_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            w=object.__new__(e2_host.Worker)
            w.directory=Path(d)
            w.pos=0
            with (w.directory/'serial.log').open('wb') as out:
                prog="import os,time;os.write(1,b'E2_');time.sleep(.02);os.write(1,b'DONE 1 0\\nE2_DONE 2 0\\n')"
                with subprocess.Popen([sys.executable,'-c',prog],stdout=out) as w.proc:
                    self.assertEqual(w.wait('E2_DONE 1 ',5),'E2_DONE 1 0')
                    self.assertEqual(w.wait('E2_DONE 2 ',5),'E2_DONE 2 0')

    def test_long_guest_command_stays_below_serial_line_limit(self):
        worker=object.__new__(e2_host.Worker)
        parts=[]
        def receipt(op,text,timeout=300):
            parts.append((op,text,timeout))
            return 0
        worker.serial_line=receipt
        command="printf '여러 VM'\n"*900
        self.assertEqual(worker.serial('run',command,1800),0)
        self.assertEqual(parts[-1][2],1800)
        self.assertEqual((parts[0][0],parts[-1][0]),('first','runfile'))
        self.assertTrue(all(len(s)<=768 for _,s,_ in parts))
        self.assertEqual(e2_host.base64.b64decode(''.join(s for _,s,_ in parts[:-1])).decode(),command)

    def test_mismatched_cpu_stops_before_memory_or_owner_transfer(self):
        calls=[]
        class Host:
            def __init__(self,argv,log):
                self.role=log.stem[-1]
            def call(self,op,**args):
                calls.append((op,args.get('name')))
                return {'free':1<<22,'dram':65536,'boot':'E2_READY 6.12.119 0-1','zones':{},'profile':self.role}.get(op)
            def close(self):
                pass
        with tempfile.TemporaryDirectory() as tmp, patch.object(replay,'FCHost',Host):
            with self.assertRaisesRegex(RuntimeError,'CPUID/MSR/TSC'):
                replay.fc_experiment(['--stage','two-host','--bundle',tmp,'--out',tmp,
                                      '--peer-bundle',tmp,'--peer-out',tmp,'--engine','cpu'])
        self.assertNotIn(('action','MemoryTier'),calls)
        self.assertNotIn(('send',None),calls)

    def test_two_host_entrypoint_uses_current_owner_after_transfer(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(replay,'FCHost',FakeHost):
            d=Path(tmp)
            trace=d/'trace'
            trace.write_text(json.dumps([dict(vm=0,at_s=0,heavy=False,command='wait'),
                dict(vm=1,at_s=.03,heavy=True,command='move'),dict(vm=1,at_s=.031,heavy=False,command='next')]))
            replay.fc_experiment(['--stage','two-host','--bundle',tmp,'--out',tmp,'--peer-bundle',tmp,
                                  '--peer-out',tmp,'--vms','4','--idle-seconds','0','--trace',str(trace),'--engine','cpu'])
            events=list(map(json.loads,(d/'events.jsonl').read_text().splitlines()))
            self.assertEqual(events[-1]['hops'],1)
            heavy=next(e for e in events if e['event']=='placement' and e['heavy'])
            self.assertEqual(heavy['active'],{'A':1,'B':0})
            self.assertGreater(heavy['decision_wall_ns'],0)
            self.assertGreater(heavy['decision_cpu_ns'],0)
            self.assertEqual([(x['command'],x['host']) for x in events if x['event']=='command' and x['vm']==1],
                             [('move','B'),('next','B')])
            result=json.loads((d/'results.json').read_text())
            self.assertEqual(result['owners']['1'],'B')
            self.assertFalse(result['handoff_checks'] or result['handoff_checksums'])
            self.assertEqual(next(e['verification_ns'] for e in events if e['event']=='handoff'),0)


    def test_arrivals_during_handoff_count_only_commands(self):
        received, observed = threading.Event(), threading.Event()
        class Host(FakeHost):
            def call(self,op,vm=0,role='A',**args):
                if op=='receive' and vm==1:
                    received.set()
                    self.assert_wait(observed)
                if op=='serial' and args.get('command')=='sample':
                    self.assert_wait(received)
                    observed.set()
                return super().call(op,vm,role,**args)

            @staticmethod
            def assert_wait(event):
                if not event.wait(3): raise RuntimeError('fixture missed concurrent arrival')

        with tempfile.TemporaryDirectory() as tmp, patch.object(replay,'FCHost',Host):
            d=Path(tmp)
            trace=d/'trace'
            trace.write_text(json.dumps([
                dict(vm=0,at_s=0,heavy=False,command='wait'),
                dict(vm=1,at_s=.02,heavy=True,command='move'),
                dict(vm=2,at_s=.07,heavy=True,command='sample')]))
            replay.fc_experiment(['--stage','two-host','--bundle',tmp,'--out',tmp,'--peer-bundle',tmp,
                                  '--peer-out',tmp,'--vms','4','--idle-seconds','0','--trace',str(trace),'--engine','cpu'])
            rows=[json.loads(s) for s in (d/'events.jsonl').read_text().splitlines()]
            probe=next(e for e in rows if e['event']=='placement' and e['vm']==2)
            self.assertEqual(probe['active'],{'A':1,'B':0})
            self.assertGreater(probe['reserved_pages']['B'],0)

    def test_idle_demotion_and_large_upload_do_not_count_as_commands(self):
        demoting, uploading, release = (threading.Event() for _ in range(3))
        class Host(FakeHost):
            def call(self,op,vm=0,role='A',**args):
                if op=='serial' and args.get('name')=='demote' and vm==0:
                    demoting.set()
                    if not release.wait(3): raise RuntimeError('demote not sampled')
                if op=='serial' and args.get('name')=='upload' and vm==1:
                    uploading.set()
                    if not release.wait(3): raise RuntimeError('upload not sampled')
                    return 0
                if op=='serial' and args.get('name')=='execfile': return 0
                if op=='serial' and args.get('command')=='sample':
                    if not demoting.wait(2) or not uploading.wait(2): raise RuntimeError('arrivals not concurrent')
                    release.set()
                return super().call(op,vm,role,**args)
        with tempfile.TemporaryDirectory() as tmp, patch.object(replay,'FCHost',Host):
            d=Path(tmp); trace=d/'trace'
            trace.write_text(json.dumps([dict(vm=0,at_s=0,heavy=False,command='true'),
                dict(vm=1,at_s=0,heavy=False,command='z'*2000),dict(vm=2,at_s=.05,heavy=True,command='sample')]))
            replay.fc_experiment(['--stage','two-host','--bundle',tmp,'--out',tmp,'--peer-bundle',tmp,
                                  '--peer-out',tmp,'--vms','4','--idle-seconds','0','--trace',str(trace),'--engine','cpu'])
            events=list(map(json.loads,(d/'events.jsonl').read_text().splitlines()))
            probe=next(e for e in events if e['event']=='placement' and e['vm']==2)
            self.assertEqual(probe['active'],{'A':0,'B':0})

    def test_native_trace_uses_qemu_gap_rootfs_interpreter_and_recorded_rc(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(replay,'FCHost',FakeHost):
            d=Path(tmp); bundle=d/'bundle'; bundle.mkdir()
            (bundle/'SHA256SUMS').write_text('')
            src=d/'original.traj.json'
            env=dict(interpreter=['bash','-c'],cwd='/testbed',env={'BASH_ENV':'/root/.bashrc'})
            messages=[
                dict(role='assistant',extra=dict(timestamp=5,actions=[dict(command='printf hello'),dict(command='exit 17')])),
                dict(role='tool',extra=dict(timestamp=6,returncode=0)),
                dict(role='tool',extra=dict(timestamp=7,returncode=17)),
                dict(role='assistant',extra=dict(timestamp=19,actions=[dict(command='go test ./...')]))]
            src.write_text(json.dumps(dict(info=dict(config=dict(environment_type='swe.DockerEnvironment',environment=env)),messages=messages)))
            digest=hashlib.sha256(src.read_bytes()).hexdigest()
            image=d/'rootfs.ext4';image.write_bytes(b'image fixture')
            (d/'image.json').write_text(json.dumps(dict(env=['PATH=/bin:/usr/bin'])))
            r=d/'dram.json';r.write_text(json.dumps(dict(trace_sha256=digest,condition='DRAM',guest_clock_hz=100,
                    commands=[dict(idx=0,command='printf hello',busy_ticks=400),dict(idx=1,command='exit 17',busy_ticks=1)])))
            cat=d/'catalog.json'
            cat.write_text(json.dumps({'swe':dict(name='swe',trace=str(src),trace_sha256=digest,
                                      vm_mib=5632,image=str(image),pv40_reference=str(r))}))
            manifest=d/'converted'
            cmd=[sys.executable,'-B',ROOT/'harness/trace-replay/trace2fc.py',str(src),'--catalog',cat,'--gap-cap','.02',
                 '--bundle',bundle,'--out',manifest,'--vms-per-host','1']
            subprocess.run(cmd,check=True)
            converted=json.loads(manifest.read_text())
            first=converted['commands'][:3]
            self.assertEqual([x['heavy_source'] for x in first],['dram_cpu','dram_cpu','command'])
            self.assertEqual([x['heavy'] for x in first],[True,False,True])
            self.assertEqual([x['expected_rc'] for x in first],[0,17,None])
            self.assertEqual((first[2]['recorded_gap_s'],first[2]['gap_s']),(12,.02))
            self.assertTrue((bundle/'swe.ext4').samefile(image))
            self.assertIn(hashlib.sha256(image.read_bytes()).hexdigest(),(bundle/'SHA256SUMS').read_text())
            self.assertEqual(converted['vms'][0]['argv'][-2:],['bash','-c'])
            replay.fc_experiment(['--stage','two-host','--bundle',str(bundle),'--out',tmp,'--peer-bundle',str(bundle),
                                  '--peer-out',tmp,'--idle-seconds','0','--trace',str(manifest),'--engine','cpu'])
            events=list(map(json.loads,(d/'events.jsonl').read_text().splitlines()))
            for vm in [0,1]:
                rows=[r for r in events if r.get('vm')==vm]
                prev=next(r for r in rows if r['event']=='command' and r['index']==1)
                due=next(r for r in rows if r['event']=='arrival' and r['index']==2)
                self.assertAlmostEqual(prev['finished_s']+.02,due['due_s'])
                self.assertEqual([r['rc'] for r in rows if r['event']=='command'],[0,17,0])
                self.assertGreaterEqual(sum(r['event']=='disk_check' for r in rows),2)

    @unittest.skipUnless(os.environ.get('E2_FLEET_BIN'), 'set E2_FLEET_BIN to the built CPU fleet')
    def test_real_daemon_copies_and_punches_high_gpas_in_one_sparse_fd(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp); ctl=d/'ctl'
            proc=subprocess.Popen([os.environ['E2_FLEET_BIN'],'--engine','cpu','--control',ctl,'--log',d/'logs'],
                                  stderr=subprocess.DEVNULL)
            try:
                e2_host.wait_socket(proc,ctl)
                for mib,high in [(4608,False),(5632,True)]:
                    size=mib<<20; n0=size//4
                    boundary=size-n0 if high else n0
                    edges=sorted({0,boundary,3<<30,size})
                    def gpa(off): return off if off<3<<30 else off+(1<<30)
                    regions=[dict(node=int((a<boundary)==high),gpa=gpa(a),size=b-a,fd=0,fd_offset=a,backing='memfd')
                             for a,b in zip(edges,edges[1:])]
                    vm=str(mib)
                    req=dict(op='register',vm=vm,guest=dict(transport='firecracker',uds_path=str(d/'v'),cid=33,port=9407),
                             regions=regions,policy=dict(headroom_pages=128))
                    fd=os.memfd_create('sparse-swe')
                    try:
                        os.ftruncate(fd,size)
                        with socket.socket(socket.AF_UNIX) as sock:
                            sock.connect(str(ctl))
                            sock.sendmsg([json.dumps(req).encode()+b'\n'],[(socket.SOL_SOCKET,socket.SCM_RIGHTS,array.array('i',[fd]))])
                            self.assertTrue(json.loads(sock.makefile('rb').readline())['ok'])
                        src,dst=(size-4096,boundary-4096) if high else (n0-4096,size-4096)
                        os.pwrite(fd,b'S'*4096,src)
                        with socket.socket(socket.AF_UNIX) as sock:
                            sock.settimeout(5)
                            sock.connect(str(d/'v_9407'))
                            for op,a,b in [(1,src,dst),(2,dst,0)]:
                                header=struct.pack('=IHHIIQ',0x50564350,1,op,op,1,0)
                                sock.sendall(header+struct.pack('=QQQ',gpa(a),gpa(b),4096))
                                reply=sock.recv(48,socket.MSG_WAITALL)
                                self.assertEqual(struct.unpack_from('=IHHII',reply),(0x50564350,1,0,op,1))
                                self.assertEqual(os.pread(fd,4096,dst),b'S'*4096 if op==1 else bytes(4096))
                        stats=e2_host.rpc(ctl,dict(op='unregister',vm=vm))['stats']
                        self.assertEqual((stats['copy_bytes'],stats['discard_bytes'],stats['pending']),(4096,4096,0))
                    finally:
                        os.close(fd)
            finally:
                e2_host.stop(proc)

    def test_8_and_32_vm_admission_reserves_standby_dram_and_pool(self):
        for count in (8,32):
            p=[dict(mib=512,n0=192)]*(2*count)
            limits=replay.fc_admission(p,'two-host')
            self.assertEqual(limits[0],limits[1])
            self.assertEqual(limits[0]['pool_mib'],(count+1)*320)
            self.assertEqual(limits[0]['dram_mib']-limits[0]['overhead_mib'],(count+1)*192)
        args=['--stage','two-host','--bundle','.','--out','.','--peer-bundle','.','--peer-out','.']
        self.assertEqual(replay.fc_options(args).vms,16)
        legacy=replay.fc_options(['--stage','merge','--bundle','.','--out','.','--n0','0'])
        self.assertEqual((legacy.n0,legacy.limits[0]['dram_mib']),(0,576))
        with self.assertRaises(SystemExit):
            replay.fc_options(args+['--pool-mib','2048'])
