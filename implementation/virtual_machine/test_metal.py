"""File/socket tests; never open KVM or DAX and never SSH."""
import contextlib
import io
import json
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
        for row in result['hops']:
            self.assertGreater(row['stop_ns'],0)
            self.assertEqual(row['endpoint'],'guest_ack')
        self.assertTrue(result['guest_fifo_event'])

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
    def test_host_mismatch_refused_even_when_root_uuid_differs(self):
        a=dict(uname_v='same',kernel='same',microcode=['same'],smt_active='0',hashes={'disk':'x'},cpu_topology={},cmdline='ro root=UUID=a nosmt')
        b=dict(a,cmdline='ro root=UUID=b nosmt');self.assertEqual(metal.compare_hosts(a,b),[])
        b['hashes']={'disk':'y'};self.assertIn('host mismatch: hashes',metal.compare_hosts(a,b))

    def test_suite_order_and_400_hop_blocks(self):
        cases=metal.suite_cases();names=[name for name,_ in cases]
        self.assertEqual(names[:5],['smoke','dirty-1','dirty-2','race-2','tier-smoke'])
        self.assertEqual(len(cases),29)
        self.assertTrue(all(name.startswith('fault-') for name in names[5:10]))
        self.assertTrue(all(name.startswith('swe-') for name in names[10:13]))
        for i in range(13,29,4):
            self.assertEqual([row['baseline'] for _,row in cases[i:i+4]],[False,True,False,True])
        self.assertTrue(all(row['preclean'] for _,row in cases[21:25]))
        self.assertTrue(all(row['release_invalidate'] for _,row in cases[25:29]))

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
