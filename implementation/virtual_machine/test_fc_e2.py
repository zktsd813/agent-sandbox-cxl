"""No-device contracts for the FC E2 dispatcher, state transfer and host RPC."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import e2_host

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('replay_experiment',ROOT/'harness/trace-replay/experiment.py')
replay=importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


class DispatchTest(unittest.TestCase):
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

    def test_long_guest_command_stays_below_serial_line_limit(self):
        worker=object.__new__(e2_host.Worker)
        parts=[]
        def receipt(op,text):
            parts.append((op,text))
            return 0
        worker.serial_line=receipt
        command="printf '여러 VM'\n"*900
        self.assertEqual(worker.serial('run',command),0)
        self.assertEqual((parts[0][0],parts[-1][0]),('first','runfile'))
        self.assertTrue(all(len(s)<=768 for _,s in parts))
        self.assertEqual(e2_host.base64.b64decode(''.join(s for _,s in parts[:-1])).decode(),command)

    def test_two_host_entrypoint_uses_current_owner_after_transfer(self):
        class Host:
            def __init__(self,argv,log):
                self.role=log.stem[-1]
                self.data={}
                self.receipts={}
            def call(self,op,vm=0,role='A',**args):
                if op in ('free','finish'): return 524288
                if op=='reserve': return True
                if op=='boot': return 'E2_READY 6.12.119 0-1'
                if op=='zones': return {'cxl':4200,'fixed':2100,'movable':0}
                if op=='serial':
                    cmd=args.get('command','')
                    if cmd.startswith('echo '): self.data[vm]=[cmd.split()[1],'4a'*32]
                    if cmd=='wait': time.sleep(.15)
                    return 0
                if op=='proof': return self.data[vm]
                if op=='bitmap': return {'pages':42}
                if op in ('send','receive'):
                    event='E2_EXPORT' if op=='send' else 'E2_IMPORT'
                    self.receipts.setdefault(f'{vm}-{role}',[]).append(dict(event=event,data=dict(epoch=2,ept_root=4096)))
                    if op=='send': return json.dumps(self.data.pop(vm))
                    self.data[vm]=json.loads(args['packet'])
                if op=='stats': return dict(fc_cpu_s=1,daemon_cpu_s=1,host_runner_cpu_s=1,allocated_core_busy_s=1,pvcopy={})
                if op=='evidence': return dict(self.receipts,engine_bytes=dict(cpu=8192,dsa=0))
                if op=='seal': return {'vm':dict(copy_bytes=8192,discard_bytes=4096,errors=0)}
                return None
            def close(self): pass
        with tempfile.TemporaryDirectory() as tmp, patch.object(replay,'FCHost',Host):
            d=Path(tmp)
            trace=d/'trace'
            trace.write_text(json.dumps([dict(vm=0,at_s=0,heavy=False,command='wait'),
                dict(vm=1,at_s=.03,heavy=True,command='move'),dict(vm=1,at_s=.031,heavy=False,command='next')]))
            replay.fc_experiment(['--stage','two-host','--bundle',tmp,'--out',tmp,'--peer-bundle',tmp,
                                  '--peer-out',tmp,'--trace',str(trace),'--engine','cpu'])
            events=list(map(json.loads,(d/'events.jsonl').read_text().splitlines()))
            self.assertEqual(events[-1]['hops'],1)
            self.assertEqual([(x['command'],x['host']) for x in events if x['event']=='command' and x['vm']==1],
                             [('move','B'),('next','B')])
            self.assertEqual(json.loads((d/'results.json').read_text())['owners']['1'],'B')
