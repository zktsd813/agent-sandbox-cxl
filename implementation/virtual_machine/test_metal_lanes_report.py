"""Lane scheduling and archived physical measurements; no VM or device access."""
import ast
import copy
import gzip
import json
import shutil
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import metal
import metal_report


class LaneTests(unittest.TestCase):
    def test_resources_are_disjoint_and_avoid_numa1(self):
        lanes=[metal.lane_resources(n) for n in range(3)]
        for left in lanes:
            self.assertFalse(set(left['cpus']) & (set(range(32,64))|set(range(96,128))))
            roles=[set(left['main_cpus']),set(left['vcpu_cpus']),{left['flush_cpu']},{left['observer_cpu']}]
            self.assertEqual(sum(map(len,roles)),len(set.union(*roles)))
            for right in lanes:
                if left is right:continue
                self.assertFalse(set(left['cpus']) & set(right['cpus']))
                self.assertFalse(set(left['devices']) & set(right['devices']))
                self.assertNotEqual(left['port'],right['port'])
                self.assertNotEqual(metal.lane_socket('/same/run',left['lane']),metal.lane_socket('/same/run',right['lane']))
            self.assertEqual(metal.thread_cpus('fc_vcpu 1',2,left['lane']),{left['vcpu_cpus'][1]})
        for spec in [[1],[0,0],[0,3]]:
            with self.assertRaises(RuntimeError):metal.lane_numbers(spec)
        for lane in [1,2]:
            a=metal.configure_lane(SimpleNamespace(),lane)
            with self.assertRaises(RuntimeError):metal.validate_lane_cpus(SimpleNamespace(lane=lane,flush_cpus='4-11'))
            metal.validate_lane_cpus(a)

    def test_lane_cli_alone_selects_placement_port_and_run_name(self):
        with patch('sys.argv',['metal.py','plan','--lane','2']):
            a=metal.arguments();self.assertEqual(a.devices,['dax58.0','dax59.0'])
        with patch('sys.argv',['metal.py','run','--lane','1','--bundle','/tmp/bundle','--root-evidence','/tmp/root.json','--output','/tmp/run']):
            a=metal.arguments();self.assertEqual(a.port,19125);self.assertEqual(a.output,Path('/tmp/run/lane1'))
            self.assertEqual(a.flush_cpus,'12')
        with patch('sys.argv',['metal.py','suite','--lanes','0','1','2','--bundle','/tmp/bundle','--output','/tmp/suite']):
            a=metal.arguments();self.assertEqual(a.lane,0);self.assertEqual(a.lanes,[0,1,2])
        with patch('sys.argv',['metal.py','plan','--lane','2','--devices','dax62.0','dax63.0']):
            with self.assertRaisesRegex(RuntimeError,'conflicts'):metal.arguments()

    def test_nonzero_lane_correctness_cli_and_schedule(self):
        for lane,case in [(1,'numa-bg-correct-cancel'),(2,'numa-bg-correct-complete-dsa')]:
            argv=['metal.py','suite','--lanes',str(lane),'--bundle','/tmp/bundle','--output','/tmp/suite','--only','^'+case+'$']
            with patch('sys.argv',argv):
                args=metal.arguments()
            rows=[]
            metal.schedule_suite(metal.select_suite_cases(args.only),args.lanes,
                                 lambda name,changes,number:dict(result='passed'),rows.append)
            self.assertEqual([(r['name'],r['lane']) for r in rows],[(case,lane)])
        for case in ['smoke','numa-bg-time-n1024-dsa-stopped-1']:
            with patch('sys.argv',['metal.py','suite','--lanes','2','--bundle','/tmp/bundle','--output','/tmp/suite','--only','^'+case+'$']):
                with self.assertRaisesRegex(RuntimeError,'requires lane0'):
                    metal.arguments()

    def test_timing_admission_checks_every_selected_lane_device_on_both_hosts(self):
        a=SimpleNamespace(remote_root=Path('/remote'))
        with patch.object(metal,'assert_idle') as idle,patch.object(metal,'remote_command',side_effect=lambda _,cmd:cmd),patch.object(metal.subprocess,'run') as remote:
            metal.assert_suite_idle(a,[0,1,2])
            devices=['/dev/dax62.0','/dev/dax63.0','/dev/dax60.0','/dev/dax61.0','/dev/dax58.0','/dev/dax59.0']
            idle.assert_called_once_with(devices)
            self.assertEqual(remote.call_args.args[0][-6:],devices)

    def test_free_lane_takes_next_case_and_timing_has_a_barrier(self):
        slow=threading.Event();active=set();mutex=threading.Lock();rows=[];starts=[]
        cases=[('smoke',{}),('slow',{}),('fails',{}),('next',{}),('time',{'measure':True}),('time2',{'measure':True})]
        def execute(name,changes,lane):
            with mutex:
                if name.startswith('time'):self.assertFalse(active);self.assertEqual(lane,0)
                self.assertNotIn(lane,active);active.add(lane);starts.append(name)
            if name=='slow':self.assertTrue(slow.wait(3))
            if name=='next':slow.set()
            with mutex:active.remove(lane)
            if name=='fails':raise RuntimeError('injected')
            return {'result':'passed'}
        metal.schedule_suite(cases,[0,1],execute,rows.append)
        self.assertEqual(starts[0],'smoke');self.assertEqual(starts[-2:],['time','time2'])
        self.assertLess(starts.index('next'),starts.index('time'))
        byname={r['name']:r for r in rows}
        self.assertEqual(byname['fails']['result'],'failed')
        self.assertEqual(byname['fails']['lane'],byname['next']['lane'])
        self.assertGreater(byname['slow']['ended_wall_ns'],byname['next']['started_wall_ns'])
        self.assertGreaterEqual(byname['time']['started_wall_ns'],max(r['ended_wall_ns'] for r in rows if r['phase']=='correctness'))
        self.assertTrue(all(r['duration_ns']>=0 for r in rows))

    def test_smoke_failure_stops_before_queue(self):
        rows=[];calls=[]
        def execute(name,changes,lane):calls.append(name);raise RuntimeError('boot')
        metal.schedule_suite([('smoke',{}),('dirty',{}),('time',{'measure':True})],[0,1],execute,rows.append)
        self.assertEqual(calls,['smoke']);self.assertEqual(rows[0]['result'],'failed')

    def test_suite_saves_all_failures_and_continues_to_timing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'suite';a=SimpleNamespace(output=root,lanes=[0,1],lane=0,only='.*')
            cases=[('smoke',{}),('bad1',{}),('bad2',{}),('good',{}),('time',{'measure':True})]
            def trial(a,root,name,changes,lane):return SimpleNamespace(name=name)
            def run(a):return dict(result='failed' if a.name.startswith('bad') else 'passed')
            with patch.object(metal,'remote_run',return_value=Path('/unused')),patch.object(metal,'remote_command',return_value=['true']),patch.object(metal,'suite_cases',return_value=cases),patch.object(metal,'suite_trial',side_effect=trial),patch.object(metal,'suite_case',side_effect=run),patch.object(metal,'assert_suite_idle'):
                with self.assertRaisesRegex(RuntimeError,'Suite failures:'):metal.run_suite(a)
            result=json.loads((root/'suite.json').read_text())
            self.assertEqual({r['name'] for r in result['failures']},{'bad1','bad2'})
            self.assertEqual(len(result['cases']),5);self.assertEqual(result['cases'][-1]['name'],'time')
            self.assertEqual(result['result'],'failed')

    def test_lane_trial_changes_all_placements_and_cpu_offsets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for lane in [0,1,2]:
                a=metal.configure_lane(SimpleNamespace(),0)
                t=metal.suite_trial(a,root,'case',{'flush_cpus':'4-11'},lane)
                self.assertEqual(t.output,root/f'lane{lane}'/'case')
                self.assertEqual(metal.flush_cpu_list(t.flush_cpus),metal.lane_resources(lane)['flush_cpus'])
                self.assertEqual(metal.get_layout(t)['ram']['device'],'/dev/'+metal.lane_resources(lane)['ram_device'])

    def test_filtered_v2_runs_use_lane_queue_then_lane0_timing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'suite'
            with patch('sys.argv',['metal.py','suite','--lanes','0','1','2','--only','^v2-',
                                   '--bundle','/tmp/bundle','--output',str(root)]):
                a=metal.arguments()
            barrier=threading.Barrier(3);calls=[]
            def execute(trial):
                if not trial.measure:barrier.wait(timeout=3)
                calls.append((trial.output.name,trial.lane,trial.flush_cpus,trial.dirty_mib,trial.measure))
                return dict(result='passed')
            with patch.object(metal,'remote_run',return_value=Path('/unused')),patch.object(metal,'remote_command',return_value=['true']),patch.object(metal,'suite_case',side_effect=execute),patch.object(metal,'assert_suite_idle'):
                metal.run_suite(a)
            result=json.loads((root/'suite.json').read_text())
            self.assertEqual(len(result['selected_cases']),51)
            self.assertEqual(len(result['cases']),51)
            self.assertEqual({lane for _,lane,_,_,measure in calls if not measure},{0,1,2})
            self.assertTrue(all(lane==0 and cpu=='4' for _,lane,cpu,_,measure in calls if measure))
            self.assertTrue(all(not measure for *_,measure in calls[:3]))
            self.assertEqual({size for *_,size,measure in calls if measure},{0,4,16,64,256})
            self.assertEqual([r['name'] for r in result['cases'][3:]],
                             [name for name,row in metal.v2_cases() if row.get('measure')])

    def test_embedded_thread_pinning_script_compiles(self):
        tree=ast.parse((metal.HERE/'metal.py').read_text())
        snippets=[n.value for n in ast.walk(tree) if isinstance(n,ast.Constant) and isinstance(n.value,str) and 'metal.pin_threads(' in n.value]
        self.assertEqual(len(snippets),1)
        compile(snippets[0],'<pin-script>','exec')


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory();cls.root=Path(cls.temp.name)
        with gzip.open(metal.HERE/'fixtures/metal-baseline.json.gz','rt') as f:cls.fixture=json.load(f)
        (cls.root/'suite.json').write_text(json.dumps(cls.fixture['suite']))
        for name,text in cls.fixture['files'].items():
            p=cls.root/name;p.parent.mkdir(exist_ok=True);p.write_text(text)
        cls.result=metal_report.compare([cls.root])
    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()

    def test_baseline_all_table_values_are_reproduced(self):
        expected=copy.deepcopy(self.fixture['expected']);actual=copy.deepcopy(self.result)
        for result in [expected,actual]:
            for table in ['suites','correctness','timing']:
                for row in result[table]:row['suite']='baseline'
        # The archived numerical evidence is unchanged; only the engine label is new.
        for table in ['correctness','timing']:
            for row in actual[table]:self.assertEqual(row.pop('engine'),'cpu')
        for row in actual['timing']:row['options']=row['options'].removeprefix('engine=cpu, ')
        self.assertEqual(actual,expected)
        def metric(name,direction='A→B',cohort='steady'):
            return next(r for r in self.result['timing'] if r['arm']=='adopt' and r['direction']==direction and r['cohort']==cohort and r['metric']==name)
        self.assertAlmostEqual(metric('tcp_ack_wait_ns')['median']/1e6,33.888272,places=4)
        self.assertTrue(42<metric('export_ns')['median']/1e6<43)
        self.assertIsNone(metric('stop_ns')['median'])
        self.assertEqual(metric('tcp_ack_wait_ns')['n'],398)
        first=metal_report.samples(json.loads(self.fixture['files']['time-A1/report.json']),[])[0]
        self.assertAlmostEqual(first['metrics']['tcp_ack_wait_ns']/1e9,1.681524397,places=9)
        self.assertEqual(next(r for r in self.result['correctness'] if r['case']=='dirty-2')['hash_records'],800)
        self.assertTrue(all(r['swe_verifier']=='passed' for r in self.result['correctness'] if r['case'].startswith('swe-')))

    def test_new_monotonic_stop_ack_components_and_tail(self):
        hop=dict(source='A',destination='B',epoch=2,stop_ns=50,source_pause_to_sent_ns=10,
            transport_estimate_ns=5,receiver_packet_to_ack_ns=35,controller_pause_to_verified_ns=90,
            export_timing=dict(total_us=5,stages_us={'release':3}),receiver=dict(
                import_timing=dict(total_us=7,stages_us={'adopt':4}),guest_ack=dict(resume=10000,ack=10025)))
        rows=metal_report.samples({'transitions':[hop]},[]);metrics=rows[0]['metrics']
        self.assertEqual(metrics['stop_ns'],50);self.assertEqual(metrics['export_tail_ns'],2000)
        self.assertEqual(metrics['guest_ack_monotonic_ns'],10025);self.assertEqual(metrics['resume_to_guest_ack_ns'],25)
        self.assertNotIn('tcp_ack_wait_ns',metrics)
        self.assertEqual(rows[0]['cohort'],'first')
        self.assertAlmostEqual(metal_report.quantile([1,2,3,4],.9),3.7)

    def test_v2_receipts_dirty_columns_and_case_name_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cases=[]
            for size in [0,4,256]:
                name=f'v2-time-dirty{size}-combo-A1';folder=root/'lane0'/name;folder.mkdir(parents=True)
                cases.append(dict(name=name,lane=0,result='passed'))
                hop=dict(source='A',epoch=1,ram_maintenance=dict(export_lines=3,import_lines=0,release_clean=True),
                    preclean=dict(source=dict(lines=5,writeback_ns=70),peer=dict(lines=0,release_clean=True,invalidate_ns=20)),
                    receiver=dict(ram_import=dict(lines=0,release_clean=True,invalidate_ns=0)))
                (folder/'report.json').write_text(json.dumps(dict(arguments=dict(dirty_mib=size,preclean=True,release_invalidate=True),transitions=[hop])))
            (root/'suite.json').write_text(json.dumps(dict(cases=cases,result='passed')))
            result=metal_report.compare([root]);text=metal_report.markdown(result)
            self.assertEqual(result['correctness'],[])
            self.assertEqual({r['dirty_mib'] for r in result['timing']},{0,4,256})
            for metric,value in [('ram_writeback_lines',3),('ram_invalidate_lines',0),('preinvalidate_lines',0),('preinvalidate_release_clean',1),('ram_import_release_clean',1)]:
                rows=[r for r in result['timing'] if r['metric']==metric]
                self.assertEqual(len(rows),3);self.assertTrue(all(r['median']==value for r in rows))
            self.assertIn('| 0 MiB | 4 MiB | 256 MiB |',text)
            self.assertIn('Dirty MiB',text)

    def test_dsa_receipt_engine_is_a_label_and_fallbacks_are_numeric(self):
        hop=dict(promotion=dict(receipt=dict(engine='dsa',dsa_fallbacks=2,copy_ns=100,total_ns=200,node0_promoted=4)),
                 bg_promotion=dict(engine='dsa',dsa_fallbacks=3,copy_ns=100,prepare_ns=20))
        metrics=metal_report.timing_metrics(hop,{}, {},None,None)
        self.assertNotIn('promotion_engine',metrics)
        self.assertEqual(metrics['promotion_dsa_fallbacks'],2)
        self.assertEqual(metrics['bg_dsa_fallbacks'],3)
        self.assertEqual(metrics['bg_prepare_ns'],20)
        self.assertEqual(metrics['promotion_per_chunk_ns'],50)

    def test_numa_receipts_mapping_tiers_pf_fixed_and_capacity_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'lane0'/'numa-time-n256-combo-A1';folder.mkdir(parents=True)
            tier=dict(demoted=128,promoted=0,node0_demoted=128,node0_promoted=0,homes=128,free=428,
                      copy_ns=1000000,map_ns=2000000,kvm_ns=3000000,eager_pages=65536,total_ns=6400000)
            hop=dict(source='A',destination='B',epoch=2,stop_ns=12000000,
                     demotion=dict(receipt=tier,control_ns=8000000,paused_ns=7000000),
                     promotion=dict(receipt=dict(tier,homes=0,node0_demoted=0,node0_promoted=128,total_ns=12800000)),
                     receiver=dict(import_timing=dict(total_us=100,stages_us=dict(map_homes=20),homes=0,map_calls=1)),
                     preclean=dict(peer=dict(premapped=128)),pf_fixed=dict(delta=0),
                     cxl_import=dict(homes=128,cxl_bytes=2048*metal.MIB),cxl_promote=dict(cxl_bytes=1792*metal.MIB))
            timeline=[dict(monotonic_ns=100,event='boot',role='A',epoch=1,homes=0,cxl_bytes=1792*metal.MIB),
                      dict(monotonic_ns=200,event='demote',role='A',epoch=1,homes=128,cxl_bytes=2048*metal.MIB)]
            report=dict(arguments=dict(node0_mib=256,dirty_mib=64,dirty_node=0,measure=True),transitions=[hop],cxl_timeline=timeline)
            (folder/'report.json').write_text(json.dumps(report))
            (root/'suite.json').write_text(json.dumps(dict(cases=[dict(name=folder.name,lane=0,result='passed')],result='passed')))
            result=metal_report.compare([root]);metrics={r['metric']:r['median'] for r in result['timing']}
            self.assertEqual(metrics['demotion_per_chunk_ns'],50000)
            self.assertEqual(metrics['import.map_homes_ns'],20000)
            self.assertEqual(metrics['import_map_calls'],1)
            self.assertEqual(metrics['import_homes'],0)
            self.assertEqual(metrics['vm_homes'],128)
            self.assertEqual(metrics['preinvalidate_premapped'],128)
            self.assertEqual(metrics['promotion_per_chunk_ns'],100000)
            self.assertEqual(metrics['pf_fixed'],0)
            self.assertEqual(len(result['cxl_timeline']),2)
            text=metal_report.markdown(result)
            self.assertIn('N0 MiB',text);self.assertIn('Demote ms/chunk',text)
            self.assertIn('Mapping ms',text);self.assertIn('CXL usage timeline',text)
            self.assertIn('1792.000',text)

    def test_homes_fault_requires_its_own_stopped_marker(self):
        self.assertFalse(metal.fault_detected('homes-tamper','METAL_HASH_REJECT guest_stopped=true'))
        self.assertFalse(metal.fault_detected('homes-tamper','METAL_HOMES_REJECT guest_stopped=false'))
        self.assertFalse(metal.fault_detected('homes-tamper','METAL_HOMES_REJECT guest_stopped=true-ish'))
        self.assertTrue(metal.fault_detected('homes-tamper','prefix METAL_HOMES_REJECT guest_stopped=true\n'))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'0002-final-vmm-log.bin'
            path.write_text('EPT_TIER_JSON {"homes":128}\nMETAL_HOMES_REJECT guest_stopped=true\n')
            records,faults=metal_report.log_records(Path(tmp),{})
            self.assertEqual(records,[(None,'EPT_TIER_JSON',dict(homes=128))])
            self.assertEqual(faults,['METAL_HOMES_REJECT guest_stopped=true'])

    def test_background_metrics_and_guest_clock_brackets_call_actual_functions(self):
        bg=dict(chunks=128,promoted=128,batches=3,cancelled=False,copy_ns=800,recopy_pages=19,
                total_ns=1000,start_mono_ns=10000,end_mono_ns=11000,pause_ns=[10,20,90],pause_max_ns=90)
        bench=dict(ready=dict(start_ns=500),host_before_ns=10000,host_after_ns=10020,
                   rows=[dict(pass_=0,start_ns=600,ns=100,bytes=4096),
                         dict(pass_=1,start_ns=1490,ns=30,bytes=4096),
                         dict(pass_=2,start_ns=1600,ns=100,bytes=4096)])
        for row in bench['rows']:row['pass']=row.pop('pass_')
        hop=dict(bg_promotion=bg,receiver=dict(node0_bench=bench),stop_ns=200,
                 demotion=dict(receipt=dict(total_ns=512,node0_demoted=128)))
        metrics=metal_report.timing_metrics(hop,{}, {},None,None)
        self.assertEqual(metrics['bg_pause_median_ns'],20);self.assertEqual(metrics['bg_pause_max_ns'],90)
        self.assertEqual(metrics['bg_recopy_pages'],19);self.assertEqual(metrics['demotion_per_chunk_ns'],4)
        self.assertEqual([r['phase'] for r in metal_report.bench_samples(hop)],['during','boundary','after'])
        hop['bg_promotion']=dict(bg,cancelled=True)
        self.assertEqual(metal_report.bench_samples(hop)[-1]['phase'],'after_cancel')
        del hop['bg_promotion'];hop['promotion']=dict(started_ns=10500,resumed_ns=11000)
        self.assertEqual([r['phase'] for r in metal_report.bench_samples(hop)],['all_cxl','boundary','after'])
        del hop['promotion'];self.assertTrue(all(r['phase']=='all_cxl' for r in metal_report.bench_samples(hop)))

    def test_bg_report_pools_batch_pauses_and_keeps_bench_phases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'lane0'/'numa-bg-time-n256-background-1';folder.mkdir(parents=True)
            def hop(pauses):
                return dict(source='A',stop_ns=200,demotion=dict(receipt=dict(total_ns=512,node0_demoted=128)),
                    bg_promotion=dict(chunks=128,promoted=128,batches=len(pauses),cancelled=False,copy_ns=800,recopy_pages=19,
                        total_ns=1000,start_mono_ns=10000,end_mono_ns=11000,pause_ns=pauses,pause_max_ns=max(pauses)),
                    receiver=dict(node0_bench=dict(ready=dict(start_ns=500),host_before_ns=10000,host_after_ns=10020,
                        rows=[{'window':0,'passes':7,'start_ns':600,'ns':100,'bytes':7*4096},{'window':1,'passes':11,'start_ns':1600,'ns':50,'bytes':11*4096}])))
            report=dict(arguments=dict(measure=True,node0_mib=256,bg_promote=True),transitions=[hop([10,100]),hop([20])])
            (folder/'report.json').write_text(json.dumps(report))
            (root/'suite.json').write_text(json.dumps(dict(result='passed',cases=[dict(name=folder.name,lane=0,result='passed')])))
            result=metal_report.compare([root]);row=result['background_promotion'][0]
            self.assertEqual(row['pause_median_ns'],20);self.assertEqual(row['pause_max_ns'],100)
            self.assertEqual(row['recopy_pages'],38);self.assertEqual(row['demotion_per_chunk_ns'],4)
            self.assertEqual({r['phase'] for r in result['node0_bench']},{'during','after'})
            self.assertEqual({r['n'] for r in result['node0_bench']},{2})
            after=next(r for r in result['node0_bench'] if r['phase']=='after')
            self.assertEqual(after['passes'],22)
            self.assertAlmostEqual(after['gib_s'],22*4096/(1024**3)/(100/1e9))
            md=metal_report.markdown(result)
            for label in ['Background promotion','node0_bench','Recopy pages total','Batch pause maximum ms']:
                self.assertIn(label,md)

    def test_parser_truncated_line_missing_measurements_and_multiple_suites(self):
        with tempfile.TemporaryDirectory() as tmp:
            second=Path(tmp)/'suite';shutil.copytree(self.root,second)
            result=metal_report.compare([self.root,second])
        self.assertEqual(len(result['correctness']),2*len(self.result['correctness']))
        self.assertEqual(len(result['timing']),2*len(self.result['timing']))
        self.assertNotEqual(result['suites'][0]['suite'],result['suites'][1]['suite'])
        text=metal_report.markdown(self.result)
        self.assertIn('| stop | ms | 0 |  |  |',text)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'0002-final-vmm-log.bin'
            p.write_text('METAL_HASH_JSON {"equal":false}\nRESTORE_TIMING {broken\nMETAL_HASH_REJECT guest_stopped=true\n')
            records,faults=metal_report.log_records(Path(tmp),{'cleanup':[{'file':'0000-cleanup.txt','role':'B'}]})
            self.assertEqual(records,[('B','METAL_HASH_JSON',{'equal':False})])
            self.assertEqual(faults,['METAL_HASH_REJECT guest_stopped=true'])


if __name__=='__main__':unittest.main()

class CpuReportTests(unittest.TestCase):
    def test_real_comparison_writes_per_hop_cpu_and_rejects_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);case=root/'numa-bg-time-cpu-saving-arm3';case.mkdir()
            hop=dict(source='A',destination='B',stop_ns=5,demotion=dict(receipt=dict(cpu_ns=10,total_ns=100)),
                export_timing=dict(cpu_ns=20),receiver=dict(import_timing=dict(cpu_ns=30)),
                preclean=dict(source=dict(cpu_ns=40),peer=dict(cpu_ns=50)),
                cpu_receipts={'A':[dict(marker='DSA_OPERATION_JSON',phase='demotion',cpu_ns=1,dsa_fallbacks=0)]})
            hop['cpu_usage']=metal.hop_cpu_usage(hop)
            report=dict(result='passed',arguments=dict(measure=True),transitions=[hop])
            (case/'report.json').write_text(json.dumps(report))
            (root/'suite.json').write_text(json.dumps(dict(result='passed',cases=[dict(name=case.name,result='passed')])) )
            result=metal_report.compare([root]);self.assertEqual(len(result['cpu_hops']),1)
            self.assertAlmostEqual(result['cpu_hops'][0]['total_core_seconds'],150/1e9)
            self.assertIn('CPU per hop',metal_report.markdown(result))
            self.assertIn('incomplete CPU accounting',metal_report.cpu_saving_failures(result)[0])
            result['cpu_hops'][0]['complete']=True
            self.assertEqual(metal_report.cpu_saving_failures(result),[])
            result['cpu_details'][0]['dsa_fallbacks']=1
            self.assertIn('DSA fallback',metal_report.cpu_saving_failures(result)[0])
