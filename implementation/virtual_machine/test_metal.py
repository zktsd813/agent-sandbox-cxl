"""File/socket tests; never open KVM or DAX and never SSH."""
import contextlib
import io
import json
import mmap
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import metal

class MetalTests(unittest.TestCase):
    def placement(self,**changes):
        values=dict(devices=['dax62.0','dax63.0'],ram_device='dax62.0',ram_offset=0,ram_bytes=2048*metal.MIB,
                    ept_device='dax63.0',ept_offset=0,metadata_device='dax63.0',metadata_offset=16*metal.MIB)
        values.update(changes);return metal.layout(**values)
    def test_actual_firecracker_thread_names_pin_to_distinct_cores(self):
        self.assertEqual(metal.thread_cpus('fc_vcpu 0',2),{2})
        self.assertEqual(metal.thread_cpus('fc_vcpu 1',2),{3})
        self.assertEqual(metal.thread_cpus('fc_api',2),{0,1})
        with self.assertRaises(RuntimeError):metal.thread_cpus('fc_vcpu 2',2)

    def test_all_cli_entrypoints_parse(self):
        for command in ['plan','preflight','run','root-check','dry-run','inspect','agent','probe','suite','initialize','idle']:
            proc=subprocess.run(['python3',str(metal.HERE/'metal.py'),command,'--help'],capture_output=True,text=True)
            self.assertEqual(proc.returncode,0,proc.stderr)

    def test_two_gib_ram_has_nonoverlapping_single_pgmap_ept(self):
        l=self.placement();self.assertEqual(l['ram']['phys']+l['ram']['bytes'],l['ept']['phys'])
        self.assertEqual(l['metadata']['pool_offset'],2*1024**3+16*metal.MIB)
    def test_cross_device_ram_is_allowed_but_not_ept(self):
        l=self.placement(ram_offset=2*metal.MIB,ept_offset=16*metal.MIB,metadata_offset=32*metal.MIB)
        self.assertGreater(l['ram']['phys']+l['ram']['bytes'],metal.BASE+63*metal.DAX_BYTES)
        with self.assertRaises(RuntimeError):self.placement(ept_offset=metal.DAX_BYTES)
    def test_reserved_gap_duplicate_overlap_and_unaligned_refused(self):
        cases=[{'devices':['dax32.0','dax33.0']},{'devices':['dax61.0','dax63.0']},
               {'devices':['dax62.0','dax62.0']},{'metadata_offset':0},{'ram_offset':1},
               {'ram_bytes':0},{'ram_bytes':4*1024**3}]
        for case in cases:
            with self.subTest(case=case),self.assertRaises(RuntimeError):self.placement(**case)
    def test_frame_fragmentation_and_oversize_truncation(self):
        for packet in [struct.pack('!I',metal.MAX_FRAME+1),struct.pack('!I',3)+b'ab']:
            a,b=socket.socketpair()
            with a,b:
                b.sendall(packet);b.shutdown(socket.SHUT_WR)
                with self.assertRaises(RuntimeError):metal.receive_frame(a)
        a,b=socket.socketpair()
        with a,b:
            def writer():
                for c in struct.pack('!I',5)+b'hello':b.send(bytes([c]))
            thread=threading.Thread(target=writer);thread.start()
            self.assertEqual(metal.receive_frame(a),b'hello');thread.join()
    def test_resident_agents_reuse_tcp_and_processes_for_both_directions(self):
        with tempfile.TemporaryDirectory() as tmp:
            result=metal.dry_agent_hops(Path(tmp))
        self.assertEqual([r['source'] for r in result['hops']],['A','B','A','B'])
        self.assertEqual(len(set(result['agent_pids'].values())),2)
        self.assertTrue(all(set(cpus)==os.sched_getaffinity(0) for cpus in result['agent_cpus'].values()))
        for row in result['hops']:
            self.assertGreater(row['stop_ns'],0)
            self.assertEqual(row['endpoint'],'guest_ack')
        self.assertTrue(result['guest_fifo_event'])
        self.assertTrue(all(r['preclean']['peer']['release_clean'] and r['ram_maintenance']['import_lines']==0 for r in result['hops'][1:]))

    def test_agent_rejects_foreign_tokens_and_unknown_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent=metal.Agent(tmp,'expected')
            with self.assertRaisesRegex(RuntimeError,'Unknown agent command'):agent.command(dict(op='bad'))
            left,right=socket.socketpair()
            with left,right:
                agent.peer=left;thread=threading.Thread(target=agent.peer_loop);thread.start()
                metal.send_frame(right,json.dumps(dict(op='ping',token='foreign')).encode())
                error=agent.replies.get(timeout=1);thread.join(1)
                self.assertIn('Foreign agent token',str(error));self.assertFalse(thread.is_alive())
        self.assertEqual(metal.flush_cpu_list('4-6,8'),[4,5,6,8])
        for spec in ['','garbage','4-2']:
            with self.assertRaises(RuntimeError):metal.flush_cpu_list(spec)

    def test_log_partial_lines_and_monotonic_components(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'log';p.write_text('prefix GUEST_ACK_JSON {"ack":')
            tail=metal.LogTail(p);tail.poll();self.assertEqual(tail.rows,[])
            with p.open('a') as f:f.write('9}\n')
            self.assertEqual(tail.wait('GUEST_ACK_JSON',lambda r:True,.1),{'ack':9})
            tail.poll();self.assertEqual(tail.rows,[])
        row=dict(packet_sent_ns=200,export_timing=dict(start_ns=100,stamps_ns=dict(pause_request=100)),receiver=dict(packet_received_ns=9000,
            import_timing=dict(stamps_ns=dict(resume=9200)),guest_ack=dict(ack=9300)))
        result=metal.stop_components(row,20)
        self.assertEqual(result['stop_ns'],410)  # Clocks deliberately differ by 9us.
        with self.assertRaises(RuntimeError):metal.stop_components(dict(row,packet_sent_ns=0),20)

    def test_cleanup_attempts_both_hosts_after_one_failure(self):
        c=metal.Metal.__new__(metal.Metal);c.active=[('A','/owned/a'),('B','/owned/b')]
        with patch.object(c,'shell',side_effect=[RuntimeError('A unavailable'),('','b-cleanup')]) as shell,patch.object(c,'fetch_bytes'):
            with self.assertRaisesRegex(RuntimeError,'cleanup incomplete'):c.close()
        self.assertEqual([call.args[0] for call in shell.call_args_list],['A','B'])
        self.assertEqual(c.cleanup_rows,[dict(role='B',directory='/owned/b',file='b-cleanup')])

    def test_http_204_does_not_wait_for_connection_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            listener=socket.socket(socket.AF_UNIX);listener.bind(tmp+'/api.sock');listener.listen(1)
            def server():
                with listener.accept()[0] as conn:
                    conn.recv(4096);conn.sendall(b'HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n')
                    conn.recv(1)  # A correct client closes without waiting for EOF.
            t=threading.Thread(target=server);t.start()
            self.assertEqual(metal.api(tmp,'/actions','PUT',{}),{'status':204});t.join(2);listener.close();self.assertFalse(t.is_alive())

    def test_timeout_persists_proc_before_action_and_includes_uart_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp);pid=os.getpid();stat=Path(f'/proc/{pid}/stat').read_text()
            (directory/'fc.pid').write_text(f'{pid} '+stat[stat.rfind(')')+2:].split()[19]+'\n')
            listener=socket.socket(socket.AF_UNIX);listener.bind(tmp+'/api.sock');listener.listen(1)
            observed=[]
            uart=dict(ier=3,iir=196,lcr=3,mcr=11,lsr=97,rx_fifo_len=17,interrupt_count=42)
            def server():
                with listener.accept()[0] as conn:
                    request=conn.recv(4096)
                    observed.append((request,json.loads((directory/'timeout-diagnostics.json').read_text())))
                    rows=[dict(phase='requested',uart=uart),dict(phase='uart_stopped',uart=uart)]
                    (directory/'vmm.log').write_text(''.join('prefix VCPU_DIAGNOSTICS_JSON '+json.dumps(r)+'\n' for r in rows))
                    conn.sendall(b'HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n')
            thread=threading.Thread(target=server);thread.start()
            agent=metal.Agent(directory,'test');agent.diagnose_timeout('serial timeout')
            thread.join(2);listener.close();self.assertFalse(thread.is_alive())
            request,before=observed[0]
            self.assertIn(b'VcpuDiagnostics',request);self.assertTrue(before['threads']);self.assertNotIn('api',before)
            result=json.loads((directory/'timeout-diagnostics.json').read_text())
            self.assertEqual(result['api'],dict(status=204))
            self.assertEqual(result['uart'],[dict(phase=phase,**uart) for phase in ['requested','uart_stopped']])
            agent.diagnose_timeout('duplicate')  # no second API call; first failure remains
            self.assertEqual(json.loads((directory/'timeout-diagnostics.json').read_text()),result)
    def test_host_mismatch_refused_even_when_root_uuid_differs(self):
        a=dict(uname_v='same',kernel='same',microcode=['same'],smt_active='0',hashes={'disk':'x'},cpu_topology={},cmdline='ro root=UUID=a nosmt')
        b=dict(a,cmdline='ro root=UUID=b nosmt');self.assertEqual(metal.compare_hosts(a,b),[])
        b['hashes']={'disk':'y'};self.assertIn('host mismatch: hashes',metal.compare_hosts(a,b))

    def test_suite_order_and_400_hop_blocks(self):
        cases=[c for c in metal.suite_cases() if not c[0].startswith(('v2-','numa-'))];names=[name for name,_ in cases]
        self.assertEqual(names[:5],['smoke','dirty-1','dirty-2','race-2','tier-smoke'])
        self.assertEqual(len(cases),25)
        self.assertFalse(any(name.startswith('time-flush8-') for name in names))
        self.assertTrue(all(name.startswith('fault-') for name in names[5:10]))
        self.assertTrue(all(name.startswith('swe-') for name in names[10:13]))
        for i in range(13,25,4):
            self.assertEqual([row['baseline'] for _,row in cases[i:i+4]],[False,True,False,True])
        self.assertTrue(all(row['preclean'] for _,row in cases[17:21]))
        self.assertTrue(all(row['release_invalidate'] for _,row in cases[21:25]))

    def test_dirty_size_and_guest_reservation_bounds(self):
        for size in [0,1,4,16,64,256,1024]:
            self.assertEqual(metal.dirty_mib(str(size)),size)
            expected=' memmap=2M$64M'+(f' memmap={size}M$128M' if size else '')
            self.assertEqual(metal.guest_reservations('dirty',size,2048),expected)
        for value in ['-1','1025']:
            with self.assertRaises(metal.argparse.ArgumentTypeError):metal.dirty_mib(value)
        with self.assertRaises(RuntimeError):metal.guest_reservations('dirty',1024,1024)
        with self.assertRaises(RuntimeError):metal.guest_reservations('race',0,64)
        self.assertEqual(metal.guest_reservations('race',256,2048),' memmap=2M$64M')

    def test_combo_cli_and_hop_receipts(self):
        argv=['metal.py','run','--devices','dax62.0','dax63.0','--ram-device','dax62.0','--ram-offset','0','--memory-mib','2048',
              '--ept-device','dax63.0','--ept-offset','0','--metadata-device','dax63.0','--metadata-offset',str(16*metal.MIB),
              '--bundle','/tmp/bundle','--root-evidence','/tmp/root.json','--output','/tmp/out','--preclean','--release-invalidate']
        for size in [0,4,1024]:
            with patch.object(metal.sys,'argv',argv+['--dirty-mib',str(size)]):a=metal.arguments()
            self.assertTrue(a.preclean and a.release_invalidate);self.assertEqual(a.dirty_mib,size)
        with patch.object(metal.sys,'argv',argv):self.assertEqual(metal.arguments().dirty_mib,256)
        row=dict(ram_export=dict(lines=64),receiver=dict(ram_import=dict(lines=0,release_clean=True)))
        self.assertEqual(metal.ram_receipt(row,True,True,True)['import_lines'],0)
        for lines,clean in [(64,True),(0,False)]:
            row['receiver']['ram_import'].update(lines=lines,release_clean=clean)
            with self.assertRaises(RuntimeError):metal.ram_receipt(row,True,True,True)

    def test_only_regex_filters_and_refuses_empty_or_invalid(self):
        correct=metal.select_suite_cases(r'^v2-(dirty|race|fault)-')
        timing=metal.select_suite_cases(r'^v2-time-')
        self.assertEqual(len(correct),3);self.assertEqual(len(timing),48)
        self.assertEqual([name for name,_ in metal.select_suite_cases('^smoke$')],['smoke'])
        for pattern in ['[','^missing$']:
            with self.assertRaises(RuntimeError):metal.select_suite_cases(pattern)
        self.assertEqual(len(metal.select_suite_cases('.*')),120)

    def test_v2_cases_keep_abab_modes_sizes_and_fixed_iterations(self):
        cases=metal.v2_cases();self.assertEqual(len(cases),51)
        self.assertEqual([name for name,_ in cases[:3]],['v2-dirty-2-combo','v2-race-2-combo','v2-fault-release-invalidate-combo'])
        self.assertTrue(all(r['hashes'] and r['preclean'] and r['release_invalidate'] and r['iterations']==200 for _,r in cases[:3]))
        timing=cases[3:];self.assertEqual(sum(r['iterations']*2 for _,r in timing),12800)
        for i in range(0,len(timing),4):
            block=timing[i:i+4]
            self.assertEqual([n.rsplit('-',1)[1] for n,_ in block],['A1','B1','A2','B2'])
            self.assertEqual([r['baseline'] for _,r in block],[False,True,False,True])
        self.assertEqual({r['dirty_mib'] for _,r in timing},{0,4,16,64,256})
        self.assertTrue(all(r['measure'] and not r['hashes'] and r['vcpus']==2 and r['flush_cpus']=='4' for _,r in timing))

    def test_initialization_rejects_open_devices_and_visibility_errors(self):
        from types import SimpleNamespace
        for rc,out,err in [(0,'123',''),(2,'','failed'),(1,'','permission denied')]:
            with patch.object(metal.os,'geteuid',return_value=0),patch.object(metal.Path,'iterdir',return_value=[]),patch.object(metal.subprocess,'run',return_value=SimpleNamespace(returncode=rc,stdout=out,stderr=err)):
                with self.assertRaises(RuntimeError):metal.assert_idle(['/dev/dax63.0'])
        with patch.object(metal.os,'geteuid',return_value=1000):
            with self.assertRaisesRegex(RuntimeError,'root process visibility'):metal.assert_idle(['/dev/dax63.0'])
        # Other lane VMs are permitted: only the selected device's fuser matters.
        with patch.object(metal.os,'geteuid',return_value=0),patch.object(metal.subprocess,'run',return_value=SimpleNamespace(returncode=1,stdout='',stderr='')) as fuser:
            metal.assert_idle(['/dev/dax61.0']);self.assertEqual(fuser.call_args.args[0],['fuser','-v','/dev/dax61.0'])

    def test_existing_B_run_refused_before_any_reset(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            a=SimpleNamespace(remote_root=Path(tmp),output=Path(tmp))
            with patch.object(metal,'remote_run',return_value=Path(tmp)),patch.object(metal,'remote_command',side_effect=lambda _,argv:argv),patch.object(metal,'assert_idle') as idle,patch.object(metal,'initialize_host') as reset:
                with self.assertRaises(subprocess.CalledProcessError):metal.initialize_run(a,{})
                idle.assert_not_called();reset.assert_not_called()

class NumaTests(unittest.TestCase):
    def test_lane_end_layout_and_window_admission(self):
        from types import SimpleNamespace
        for lane in range(3):
            a=metal.configure_lane(SimpleNamespace(node0_mib=1024),lane)
            result=metal.get_layout(a)
            self.assertEqual(a.ept_offset,1968*metal.MIB)
            self.assertEqual(a.metadata_offset,1984*metal.MIB)
            self.assertEqual(result['ept']['pool_offset'],metal.WINDOW_BYTES)
            self.assertEqual(result['window_bytes'],4016*metal.MIB)
            self.assertEqual(result['metadata']['phys']+metal.META_BYTES,result['phys_base']+4*1024**3)
            a.ept_offset=0;a.metadata_offset=16*metal.MIB
            with self.assertRaisesRegex(RuntimeError,'window overlaps'):metal.get_layout(a)
        for n0 in [-2,2,5,2048]:
            with self.assertRaises(RuntimeError):metal.validate_node0(n0,2048)
        with self.assertRaises(RuntimeError):metal.validate_node0(1024,4096)

    def test_pool_halves_env_and_conservation_actual_functions(self):
        from types import SimpleNamespace
        for node0 in [6,256,1024]:
            a=SimpleNamespace(node0_mib=node0,memory_mib=2048,slit_remote=14,hashes=True,measure=False)
            pool=metal.pool_chunks(node0);self.assertEqual(len(pool),(node0+1968)//2)
            def offsets(role):
                env=metal.numa_environment(a,role,'/owned/'+role)
                self.assertEqual(env['FC_GUEST_NODE0_BYTES'],str(node0*metal.MIB))
                self.assertIn('FC_POOL_STATE',env)
                return [offset for part in env['FC_POOL_FREE'].split(',') for start,size in [map(int,part.split(':'))]
                        for offset in range(start,start+size,metal.CHUNK)]
            left,right=offsets('A'),offsets('B')
            self.assertEqual(left+right,pool);self.assertFalse(set(left)&set(right));self.assertLessEqual(abs(len(left)-len(right)),1)
            count=node0//2;homes=left[:count]
            states={'A':dict(free=left[count:],homes=[]),'B':dict(free=right,homes=homes)}
            check=metal.check_conservation(states,node0,2048,'B')
            self.assertTrue(check['ok']);self.assertEqual(check['homes'],count)
            promoted=dict(states,B=dict(free=right+homes,homes=[metal.NO_HOME]*count))
            self.assertEqual(metal.check_conservation(promoted,node0,2048,'B',0)['homes'],0)
            promoted['B']['free'].pop()
            with self.assertRaises(RuntimeError):metal.check_conservation(promoted,node0,2048,'B',0)
            for broken in [dict(free=right+[right[0]],homes=homes),dict(free=right+homes[:1],homes=homes),
                           dict(free=right[1:],homes=homes),dict(free=right,homes=[metal.NO_HOME]*count),
                           dict(free=right,homes=homes[:-1]+[metal.WINDOW_BYTES])]:
                with self.assertRaises(RuntimeError):metal.check_conservation(dict(states,B=broken),node0,2048,'B')
            a.measure=True
            self.assertNotIn('FC_POOL_STATE',metal.numa_environment(a,'A','/owned'))
        a.node0_mib=0
        self.assertEqual(metal.numa_environment(a,'A','/owned'),{})

    def test_numa_reservations_place_checks_and_dirty_in_requested_nodes(self):
        for n0 in [256,1024]:
            for node in [0,1]:
                text=metal.guest_reservations('dirty',64,2048,n0,node,True)
                self.assertIn(f' memmap=2M${n0-2}M',text)
                self.assertIn(f' memmap=2M${n0+2}M',text)
                self.assertIn(f' memmap=64M${128+(n0 if node else 0)}M',text)
                timing=metal.guest_reservations('dirty',64,2048,n0,node,False)
                self.assertNotIn(f' memmap=2M${n0-2}M',timing)
        with self.assertRaisesRegex(RuntimeError,'selected node'):metal.guest_reservations('dirty',256,2048,256,0)
        with self.assertRaises(RuntimeError):metal.guest_reservations('dirty',64,2048,2044,1)

    def test_numa_cases_and_real_scheduler_keep_abab_barrier(self):
        cases=metal.select_suite_cases('^numa-(correct|homes|regression)')
        self.assertEqual(len(cases),4)
        self.assertTrue(all(c['hashes'] for _,c in cases))
        expected=lambda name,c:200 if name=='numa-regression-node0-zero' else 50 if name.startswith('numa-correct') else (25 if c['node0_mib'] else 100) if name.startswith('numa-time') else c['iterations']
        self.assertTrue(all(c['iterations']==expected(name,c) for name,c in cases if not c.get('fail')))
        timing=metal.select_suite_cases('^numa-time-')
        self.assertEqual(len(timing),20)
        for i in range(0,len(timing),4):
            self.assertEqual([c['baseline'] for _,c in timing[i:i+4]],[False,True,False,True])
            self.assertTrue(all(c['measure'] and not c['hashes'] and c['preclean'] and c['release_invalidate'] for _,c in timing[i:i+4]))
        self.assertEqual({c['node0_mib'] for _,c in timing},{0,256,1024})
        self.assertEqual(len(metal.select_suite_cases('^numa-swe-')),2)
        calls=[];rows=[]
        metal.schedule_suite(cases+timing,[0,1,2],lambda name,c,lane:(calls.append((name,lane)) or dict(result='passed')),rows.append)
        self.assertTrue(all(lane==0 for name,lane in calls if name.startswith('numa-time-')))
        self.assertTrue(all(row['phase']=='timing' for row in rows[4:]))

    def test_receipts_and_pf_fixed_use_real_file_parsers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'fc.pid').write_text('123 456\n')
            stats=root/'kvm'/'123-9';stats.mkdir(parents=True);(stats/'pf_fixed').write_text('42\n')
            self.assertEqual(metal.read_pf_fixed(root,root/'kvm')['value'],42)
            (root/'vmm.log').write_text('EPT_TIER_JSON {"homes":512,"demoted":512}\nGUEST_NUMA_JSON {"nodes":[]}\n')
            tail=metal.LogTail(root/'vmm.log')
            self.assertEqual(tail.wait('EPT_TIER_JSON',lambda r:True,.1)['homes'],512)
            self.assertEqual(tail.wait('GUEST_NUMA_JSON',lambda r:True,.1),dict(nodes=[]))
            (root/'kvm'/'123-10').mkdir();(root/'kvm'/'123-10'/'pf_fixed').write_text('1')
            with self.assertRaises(RuntimeError):metal.read_pf_fixed(root,root/'kvm')
        row=dict(nodes=[dict(node=0,cpulist='0-1',mem_total_kib=200000,distance=[10,14]),
                        dict(node=1,cpulist='',mem_total_kib=1000000,distance=[14,10])])
        metal.validate_guest_numa(row,256,14)
        row['nodes'][1]['cpulist']='1'
        with self.assertRaises(RuntimeError):metal.validate_guest_numa(row,256,14)

class BackgroundPromotionTests(unittest.TestCase):
    def test_env_all_numa_runs_and_exact_lane_cpus(self):
        from types import SimpleNamespace
        for lane in [0,1,2]:
            for bg in [False,True]:
                args=SimpleNamespace(node0_mib=1024,memory_mib=2048,slit_remote=14,lane=lane,bg_promote=bg,bg_promote_batch=7)
                for role in ['A','B']:
                    env=metal.numa_environment(args,role,'/owned')
                    self.assertEqual(env['FC_COPY_CPUS'],str(8*lane+2))
                    if bg:
                        self.assertEqual(env['FC_BG_PROMOTE'],'1');self.assertEqual(env['FC_BG_PROMOTE_BATCH'],'7')
                        self.assertEqual(env['FC_BG_PROMOTE_CPU'],str(8*lane+5))
                    else:self.assertNotIn('FC_BG_PROMOTE',env)
                args.node0_mib=0;self.assertEqual(metal.numa_environment(args,'A','/owned'),{})

    def test_actual_reservation_functions_shrink_and_never_overlap(self):
        for node0 in [32,64,128,256,1024]:
            for node in [0,1]:
                dirty=64 if node0>=256 or node else 0
                start,size=metal.node0_bench_region('dirty',dirty,node0,node)
                self.assertTrue(0<size<=256);self.assertLessEqual(start+size,node0-2)
                reservations=metal.guest_reservations('dirty',dirty,2048,node0,node,True,True)
                self.assertIn(f'memmap={size}M${start}M',reservations)
        self.assertEqual(metal.node0_bench_region('dirty',64,1024,0),(192,256))
        with self.assertRaises(RuntimeError):metal.node0_bench_region('dirty',64,4,0)

    def test_dsa_cases_and_actual_lane_environments(self):
        from types import SimpleNamespace
        cases=[(name,row) for name,row in metal.bg_cases() if row.get('copy_engine')=='dsa' and 'cpu-saving' not in name]
        self.assertEqual(len(cases),6)
        self.assertEqual({name for name,row in cases if row.get('measure')},
            {f'numa-bg-time-n1024-dsa-{mode}-{repeat}' for mode in ['background','stopped'] for repeat in [1,2]})
        for lane in [0,1,2]:
            for role in ['A','B']:
                a=SimpleNamespace(lane=lane,node0_mib=1024,memory_mib=2048,slit_remote=14,copy_engine='dsa')
                env=metal.numa_environment(a,role,Path('/tmp/unused'))
                self.assertEqual(env['FC_DSA_WQ'],f'/dev/dsa/wq0.{lane}')
                self.assertEqual(env['FC_COPY_ENGINE'],'dsa')
                a.copy_engine='cpu';env=metal.numa_environment(a,role,Path('/tmp/unused'))
                self.assertNotIn('FC_DSA_WQ',env);self.assertEqual(env['FC_COPY_ENGINE'],'cpu')
        self.assertTrue(all(row['iterations']==(50 if 'correct-complete' in n else 25) and not row.get('baseline') for n,row in cases))

    def test_case_counts_scheduler_and_optional_swe(self):
        cases=[(n,c) for n,c in metal.select_suite_cases('^numa-bg-') if 'cpu-saving' not in n];self.assertEqual(len(cases),17)
        correct=[(n,c) for n,c in cases if n.startswith('numa-bg-correct')]
        timing=[(n,c) for n,c in cases if c.get('measure')]
        self.assertEqual(len(correct),3);self.assertEqual(len(timing),12)
        self.assertTrue(all(c['iterations']==(50 if 'complete' in n else 25) and c['hashes'] and c['dirty_node']==0 and c['node0_bench'] for n,c in correct))
        self.assertTrue(all(c['iterations']==25 and not c['hashes'] and not c.get('baseline',False) for _,c in timing))
        calls=[];metal.schedule_suite(correct+timing,[0,1,2],lambda n,c,l:(calls.append((n,l)) or dict(result='passed')),lambda r:None)
        self.assertTrue(all(l==0 for n,l in calls if n.startswith('numa-bg-time')))
        self.assertFalse(any(n.startswith('numa-bg-swe') for n,_ in metal.select_suite_cases('.*')))

    def test_correctness_requires_actual_recopy_and_expected_completion_or_cancel(self):
        complete=dict(chunks=512,promoted=512,cancelled=False,recopy_pages=8)
        cancelled=dict(complete,promoted=16,cancelled=True)
        metal.validate_bg_trial([dict(bg_promotion=complete)],'complete')
        metal.validate_bg_trial([dict(bg_promotion=complete),dict(bg_promotion=cancelled)],'200')
        for receipt,wait in [(dict(complete,recopy_pages=0),'complete'),(cancelled,'complete'),(complete,'200')]:
            with self.assertRaises(RuntimeError):metal.validate_bg_trial([dict(bg_promotion=receipt)],wait)

    def test_real_agent_receipt_polling_deadline_and_partial_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent=metal.Agent(tmp,'token');path=Path(tmp)/'vmm.log'
            path.write_text('EPT_BGPROMOTE_JSON {"chunks":512,')
            self.assertIsNone(agent.bg_wait(0))
            receipt=dict(chunks=512,promoted=16,batches=1,cancelled=True,copy_ns=30,recopy_pages=7,
                         pause_ns=[10],pause_max_ns=10,start_mono_ns=100,end_mono_ns=200,total_ns=100)
            path.write_text('EPT_BGPROMOTE_JSON '+json.dumps(receipt)+'\n')
            # A tail owns an append-only stream; start a fresh one after replacement.
            agent.vmm=metal.LogTail(path)
            result=agent.command(dict(op='bg-wait',wait='0',resume_ns=0))['receipt']
            self.assertEqual(result,receipt);self.assertEqual(metal.validate_bg_receipt(result,1024),496)
            self.assertIsNone(agent.command(dict(op='bg-wait',wait='1',resume_ns=0))['receipt'])
            with self.assertRaises(RuntimeError):metal.validate_bg_receipt(dict(receipt,cancelled=False),1024)
            with self.assertRaises(RuntimeError):metal.validate_bg_receipt(dict(receipt,batches=2),1024)
        self.assertEqual(metal.bg_wait_value('00200'),'200')
        for bad in ['-1','1.5','bad']:
            with self.assertRaises(Exception):metal.bg_wait_value(bad)
        with self.assertRaises(Exception):metal.positive_int('0')


class HeartbeatPayloadTests(unittest.TestCase):
    """Run the real C loop; link-wrap /dev/mem open to a private sparse file."""
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory();root=Path(cls.temp.name);cls.binary=root/'heartbeat'
        wrapper=root/'open.c'
        wrapper.write_text('''#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
int __real_open(const char *, int, ...);
int __wrap_open(const char *path, int flags, ...) {
    mode_t mode=0;
    if (flags & O_CREAT) {va_list args;va_start(args,flags);mode=va_arg(args,int);va_end(args);}
    if (!strcmp(path,"/dev/mem")) path=getenv("CXL_TEST_MEMORY");
    return __real_open(path,flags,mode);
}
''')
        # The ABI header is extracted from the tracked patch, without source caches.
        patch_text=(metal.HERE/'kvm-dax-state.patch').read_text()
        section=patch_text.split('+++ b/include/uapi/linux/kvm_dax.h\n',1)[1].split('diff --git ',1)[0]
        header=root/'kvm_dax.h';header.write_text('\n'.join(line[1:] for line in section.splitlines() if line.startswith('+'))+'\n')
        subprocess.run(['gcc','-O2','-Wall','-Wextra','-Werror','-static','-pthread',
                        f'-DCXL_KVM_DAX_HEADER="{header}"',str(metal.HERE/'shared_probe.c'),str(wrapper),
                        '-Wl,--wrap=open','-o',str(cls.binary)],check=True)
    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()

    def test_zero_small_and_one_gib_payload_across_epochs(self):
        for size in [0,4,1024]:
            with self.subTest(size=size), tempfile.TemporaryDirectory() as tmp:
                backing=Path(tmp)/'memory'
                with backing.open('wb') as f:f.truncate((128+size)*metal.MIB+4096)
                env=dict(os.environ,CXL_TEST_MEMORY=str(backing),LAB_HEARTBEAT_DIRTY_MIB=str(size),
                         LAB_HEARTBEAT_DIRTY_LINES='64',LAB_HEARTBEAT_DIRTY_MODE='write',LAB_HEARTBEAT_VCPUS='1')
                with backing.open('r+b') as f, mmap.mmap(f.fileno(),0) as memory:
                    memory[128*metal.MIB:128*metal.MIB+4096]=bytes([0xa5])*4096
                    proc=subprocess.Popen([self.binary,'heartbeat','A','2','1'],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                    try:
                        self.assertEqual(proc.stdout.readline().strip(),f'L2_DIRTY_READY mib={size}')
                        for epoch in [1,2]:
                            struct.pack_into('Q',memory,64*metal.MIB+16,epoch)
                            deadline=time.monotonic()+30
                            while struct.unpack_from('Q',memory,64*metal.MIB+136)[0]!=epoch:
                                self.assertIsNone(proc.poll());self.assertLess(time.monotonic(),deadline);time.sleep(.001)
                            self.assertEqual(struct.unpack_from('Q',memory,64*metal.MIB+40)[0],0)
                            if size:
                                last=(size*metal.MIB//4096-1)*512+63*8
                                self.assertEqual(struct.unpack_from('Q',memory,128*metal.MIB+last*8)[0],last^epoch)
                            else:self.assertEqual(memory[128*metal.MIB:128*metal.MIB+4096],bytes([0xa5])*4096)
                    finally:
                        proc.terminate();proc.communicate(timeout=10)

    def test_real_numa_payload_checks_both_reserved_regions_and_detects_corruption(self):
        for node0 in [256,1024]:
            with tempfile.TemporaryDirectory() as tmp:
                backing=Path(tmp)/'memory'
                with backing.open('wb') as f:f.truncate((node0+4)*metal.MIB)
                env=dict(os.environ,CXL_TEST_MEMORY=str(backing),LAB_GUEST_NODE0_MIB=str(node0))
                def run(*args):
                    return subprocess.run([self.binary,*args],env=env,capture_output=True,text=True,timeout=10)
                self.assertEqual(run('numa-seed','1').returncode,0)
                result=run('numa-check','1','2');self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual([r['errors'] for r in json.loads(result.stdout)['regions']],[0,0])
                for node in [0,1]:
                    self.assertEqual(run('numa-seed','2').returncode,0)
                    with backing.open('r+b') as f:
                        f.seek((node0-2 if node==0 else node0+2)*metal.MIB);f.write(bytes(8))
                    result=run('numa-check','2','3');self.assertNotEqual(result.returncode,0)
                    errors=[r['errors'] for r in json.loads(result.stdout)['regions']]
                    self.assertEqual(errors[node],1);self.assertEqual(errors[1-node],0)

    def test_dirty_payload_uses_requested_physical_gpa(self):
        with tempfile.TemporaryDirectory() as tmp:
            backing=Path(tmp)/'memory';gpa=384*metal.MIB
            with backing.open('wb') as f:f.truncate(gpa+4*metal.MIB)
            env=dict(os.environ,CXL_TEST_MEMORY=str(backing),LAB_HEARTBEAT_DIRTY_MIB='4',
                     LAB_HEARTBEAT_DIRTY_GPA=str(gpa),LAB_HEARTBEAT_DIRTY_LINES='64',LAB_HEARTBEAT_VCPUS='1')
            with backing.open('r+b') as f, mmap.mmap(f.fileno(),0) as memory:
                proc=subprocess.Popen([self.binary,'heartbeat','A','2','1'],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                try:
                    self.assertEqual(proc.stdout.readline().strip(),'L2_DIRTY_READY mib=4')
                    self.assertEqual(struct.unpack_from('Q',memory,gpa+8)[0],1)
                    self.assertEqual(struct.unpack_from('Q',memory,128*metal.MIB+8)[0],0)
                finally:proc.terminate();proc.communicate(timeout=10)

    def test_node0_bench_real_c_passes_duration_stop_and_exact_page_stride(self):
        with tempfile.TemporaryDirectory() as tmp:
            backing=Path(tmp)/'memory'
            with backing.open('wb') as f:f.truncate(1024*metal.MIB)
            env=dict(os.environ,CXL_TEST_MEMORY=str(backing),LAB_GUEST_NODE0_MIB='1024',
                     LAB_NODE0_BENCH_GPA=str(256*metal.MIB),LAB_NODE0_BENCH_BYTES=str(2*metal.MIB))
            proc=subprocess.run([self.binary,'node0-bench','3','1000','test'],env=env,capture_output=True,text=True,timeout=5)
            self.assertEqual(proc.returncode,0,proc.stderr)
            lines=proc.stdout.splitlines();self.assertEqual(json.loads(lines[0])['event'],'trace_node0_bench')
            rows=[json.loads(line.split(' ',1)[1]) for line in lines[1:]]
            self.assertEqual([r['window'] for r in rows[:-1]],[0]);self.assertEqual(rows[0]['passes'],3);self.assertEqual(rows[-1]['passes'],3)
            self.assertTrue(all(r['ns']>0 and r['bytes']==6*metal.MIB for r in rows))
            with backing.open('rb') as f:
                for page in [0,1,511]:
                    f.seek(256*metal.MIB+page*4096)
                    self.assertEqual(struct.unpack('QQ',f.read(16)),(3,0))
                f.seek(256*metal.MIB-8);self.assertEqual(f.read(8),bytes(8))
                f.seek(258*metal.MIB);self.assertEqual(f.read(8),bytes(8))
            # Actual mapped bytes distinguish the bandwidth stride from page stride.
            proc=subprocess.run([self.binary,'node0-bench','1','1000','stride','100','64'],env=env,capture_output=True,text=True,timeout=5)
            self.assertEqual(proc.returncode,0,proc.stderr)
            with backing.open('rb') as f:
                f.seek(256*metal.MIB+64);self.assertEqual(struct.unpack('QQ',f.read(16)),(1,0))
            proc=subprocess.run([self.binary,'node0-bench','0','250','windows','100','4096'],env=env,capture_output=True,text=True,timeout=5)
            windows=[json.loads(line.split(' ',1)[1]) for line in proc.stdout.splitlines()[1:-1]]
            self.assertGreaterEqual(len(windows),3)
            self.assertTrue(all(r['ns']>=100_000_000 for r in windows[:-1]))
            self.assertTrue(all(r['bytes']==r['passes']*2*metal.MIB for r in windows))
            proc=subprocess.run([self.binary,'node0-bench','0','10','time'],env=env,capture_output=True,text=True,timeout=5)
            summary=json.loads(proc.stdout.splitlines()[-1].split(' ',1)[1])
            self.assertGreaterEqual(summary['end_ns']-summary['start_ns'],10_000_000)
            proc=subprocess.Popen([self.binary,'node0-bench','0','10000','stop'],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            self.assertEqual(json.loads(proc.stdout.readline())['label'],'stop')
            proc.terminate();out,err=proc.communicate(timeout=5);self.assertEqual(proc.returncode,0,err)
            self.assertTrue(json.loads(out.splitlines()[-1].split(' ',1)[1])['summary'])
            for gpa,size in [(64,2),(1022,2),(128,256),(256,0)]:
                bad=dict(env,LAB_NODE0_BENCH_GPA=str(gpa*metal.MIB),LAB_NODE0_BENCH_BYTES=str(size*metal.MIB),
                         LAB_HEARTBEAT_DIRTY_MIB='64',LAB_HEARTBEAT_DIRTY_GPA=str(128*metal.MIB))
                result=subprocess.run([self.binary,'node0-bench','1','10','bad'],env=bad,capture_output=True,text=True,timeout=5)
                self.assertNotEqual(result.returncode,0)

    def test_invalid_payload_sizes_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            backing=Path(tmp)/'memory'
            with backing.open('wb') as f:f.truncate(129*metal.MIB)
            for value in ['-1','1025','junk','4x','']:
                env=dict(os.environ,CXL_TEST_MEMORY=str(backing),LAB_HEARTBEAT_DIRTY_MIB=value,LAB_HEARTBEAT_VCPUS='1')
                p=subprocess.run([self.binary,'heartbeat','A','2','1'],env=env,capture_output=True,text=True,timeout=5)
                self.assertNotEqual(p.returncode,0);self.assertIn('Unsupported controlled dirty size',p.stderr)

class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory();cls.binary=Path(cls.temp.name)/'probe'
        subprocess.run(['gcc','-O2','-Wall','-Wextra','-Werror','-static',str(metal.HERE/'metal_probe.c'),'-o',str(cls.binary)],check=True)
    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()
    def test_two_mappings_and_actual_cache_line_counts(self):
        with tempfile.TemporaryDirectory(dir='/dev/shm') as tmp:
            backing=Path(tmp)/'memory';backing.write_bytes(bytes(8192))
            ps=[subprocess.Popen([self.binary,backing,'0','8192'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) for _ in range(2)]
            try:
                for p in ps:self.assertTrue(json.loads(p.stdout.readline())['ready'])
                def cmd(p,text):p.stdin.write(text+'\n');p.stdin.flush();return json.loads(p.stdout.readline())
                cmd(ps[0],'fill 123');self.assertEqual(cmd(ps[0],'wb')['lines'],128)
                self.assertEqual(cmd(ps[1],'inv')['lines'],128)
                read=cmd(ps[1],'read');self.assertEqual((read['value'],read['errors']),(123,0))
                ps[0].stdin.write('bench\n');ps[0].stdin.flush();rows=[]
                while True:
                    row=json.loads(ps[0].stdout.readline());rows.append(row)
                    if row.get('bench_done'):break
                self.assertTrue(any(r.get('op')=='latency' for r in rows))
                for r in rows:
                    if 'lines' in r:self.assertEqual(r['lines'],r['bytes']//64)
            finally:
                for p in ps:p.stdin.write('quit\n');p.stdin.flush();p.communicate(timeout=10)
                self.assertTrue(all(p.returncode==0 for p in ps))
    def test_run_initialization_zeroes_only_reserved_ranges_then_B_invalidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);device=root/'file';device.write_bytes(bytes([0xa5])*24576)
            (root/'metal-probe').symlink_to(self.binary)
            span=lambda offset:dict(device=str(device),offset=offset,bytes=8192)
            layout=dict(devices=[str(device)],ept=span(4096),metadata=span(16384))
            with patch.object(metal,'assert_idle') as idle:
                a=metal.initialize_host(layout,root,'A');before=device.read_bytes()
                b=metal.initialize_host(layout,root,'B')
                self.assertEqual(idle.call_count,2)
            self.assertEqual(before[4096:12288],bytes(8192))
            self.assertEqual(before[16384:],bytes(8192))
            self.assertEqual(before[:4096],bytes([0xa5])*4096)
            self.assertEqual(before[12288:16384],bytes([0xa5])*4096)
            self.assertEqual(device.read_bytes(),before)
            self.assertTrue(all(r['receipt'][-1]['lines']==128 for r in a+b))

    def test_bad_geometry_never_maps(self):
        with tempfile.NamedTemporaryFile() as f:
            f.write(bytes(4096));f.flush()
            for offset,size in [('1','4096'),('0','8192'),('-1','4096')]:
                self.assertNotEqual(subprocess.run([self.binary,f.name,offset,size],capture_output=True).returncode,0)

if __name__=='__main__':unittest.main()

class CpuSavingTests(unittest.TestCase):
    def test_real_cli_and_arm_environments(self):
        for arm in range(1,5):
            argv=['metal.py','suite','--lanes','0','--bundle','/tmp/bundle','--output','/tmp/codex38-unused','--only',f'^numa-bg-time-cpu-saving-arm{arm}$']
            with patch.object(metal.sys,'argv',argv):args=metal.arguments()
            name,options=metal.select_suite_cases(args.only)[0]
            from types import SimpleNamespace
            args=SimpleNamespace(**vars(args));metal.configure_lane(args,0)
            for key,value in options.items():setattr(args,key,value)
            env=metal.numa_environment(args,'A','/owned')
            self.assertEqual(len(env['FC_COPY_CPUS'].split(',')),5 if arm==1 else 1)
            self.assertEqual(env['FC_DEMOTE_ENGINE'],'cpu' if arm<3 else 'dsa')
            self.assertEqual(env['FC_FLUSH_ENGINE'],'cpu' if arm<3 else 'dsa')
            self.assertEqual(env['FC_DSA_WAIT'],'spin' if arm==4 else 'sleep')
            self.assertEqual(args.iterations,25);self.assertFalse(args.hashes)
        argv=['metal.py','suite','--lanes','1','--bundle','/tmp/bundle','--output','/tmp/codex38-unused','--only','^numa-bg-correct-cpu-saving$','--guest-debug']
        with patch.object(metal.sys,'argv',argv):args=metal.arguments()
        _,options=metal.select_suite_cases(args.only)[0]
        self.assertEqual(options['iterations'],50);self.assertTrue(options['hashes'] and args.guest_debug)

    def test_per_hop_core_seconds_sum_includes_workers_without_nested_double_count(self):
        hop=dict(source='B',destination='A',demotion=dict(receipt=dict(cpu_ns=10,total_ns=100)),
                 preclean=dict(source=dict(cpu_ns=20),peer=dict(cpu_ns=30)),export_timing=dict(cpu_ns=40),
                 receiver=dict(import_timing=dict(cpu_ns=50)),bg_promotion=dict(cpu_ns=60,caller_cpu_ns=7),
                 cpu_receipts={'A':[dict(marker='EPT_BGPROMOTE_BATCH_JSON',cpu_ns=70),
                                    dict(marker='OLD_HOME_CLEAN_JSON',cpu_ns=600),dict(marker='DSA_WAIT_JSON',cpu_ns=6000)],
                               'B':[dict(marker='RELEASE_INVALIDATE_JSON',cpu_ns=80,start_ns=1,end_ns=2)]})
        usage=metal.hop_cpu_usage(hop)
        self.assertTrue(usage['complete']);self.assertAlmostEqual(usage['source_core_seconds'],150/1e9)
        self.assertAlmostEqual(usage['destination_core_seconds'],217/1e9)
        self.assertAlmostEqual(usage['total_core_seconds'],367/1e9)
        hop['receiver']['import_timing']={};self.assertFalse(metal.hop_cpu_usage(hop)['complete'])

    def test_cpu_receipt_drain_preserves_other_log_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'vmm.log';p.write_text('DSA_WAIT_JSON {"cpu_ns":3}\nEPT_BGPROMOTE_BATCH_JSON {"cpu_ns":7}\nGUEST_ACK_JSON {"ack":9}\n')
            agent=metal.Agent(tmp,'test');rows=agent.drain_cpu_receipts()
            self.assertEqual([r['cpu_ns'] for r in rows],[3,7]);self.assertEqual(agent.drain_cpu_receipts(),[])
            self.assertEqual(agent.vmm.wait('GUEST_ACK_JSON',lambda r:True,.1),dict(ack=9))

    def test_preinvalidate_is_sent_before_clean_and_old_internal_receipt_is_discarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'memory-manifest.json').write_text('{"homes":[17]}')
            log=root/'vmm.log';log.write_text('NONCOHERENT_JSON {"event":"clean","cpu_ns":1}\n')
            agent=metal.Agent(tmp,'test');events=[]
            def send(message):
                events.append(message['op']);self.assertEqual(json.loads(message['manifest'])['homes'],[17])
                agent.replies.put(dict(ok=True,result=dict(event='preinvalidate',cpu_ns=3)))
            def action(name):
                events.append(name)
                with log.open('a') as f:f.write('NONCOHERENT_JSON {"event":"clean","cpu_ns":2}\n')
            agent.send=send;agent.action=action
            result=agent.command(dict(op='preclean'))
            self.assertEqual(events,['preinvalidate','EptAdoptClean'])
            self.assertEqual((result['source']['cpu_ns'],result['peer']['cpu_ns']),(2,3))

    def test_flush_engine_configuration_also_applies_without_node0(self):
        from types import SimpleNamespace
        args=SimpleNamespace(lane=1,node0_mib=0,flush_engine='dsa')
        env=metal.engine_environment(args)
        self.assertEqual(env['FC_FLUSH_ENGINE'],'dsa');self.assertEqual(env['FC_COPY_ENGINE'],'cpu')
        self.assertEqual(env['FC_DSA_WQ'],'/dev/dsa/wq0.1');self.assertEqual(env['FC_DSA_WAIT'],'sleep')
