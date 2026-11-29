"""Focused mixed-fleet admission, selection and dispatch regressions."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

repo = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(repo/'harness/trace-replay'), str(repo/'implementation/virtual_machine')]
import bundle2fc as planner
import experiment as runner
from e2_host import Worker


def inputs():
    prior = dict(coding=2288.781, rl=1349.484, desktop=3561.027,
                 browser=1411.547, terminal=989.504, android=3837.645)
    def profile(kind, index):
        return dict(id=f'{kind}-{index}', kind=kind, group=f'{kind}-{index//8}' if kind in ('rl','android') else None,
                    mib=16384 if kind=='coding' else 4096 if kind in ('desktop','browser') else 2048)
    return SimpleNamespace(a=SimpleNamespace(memory='e2', dram_gib=116, pool_gib=64,
                           smoke=False, boot_jobs=1, pool_select='ratio'), profile=profile,
                           rss75=prior, mean_cpu=dict(coding=.2162, rl=.1069, desktop=.1413,
                           browser=.1469, terminal=.1378, android=1.9819),
                           active_fraction=dict(coding=.1543, rl=.0707, terminal=.1592),
                           recorded_hot_mib=dict(desktop=886.2, browser=439.9, android=732.1),
                           cpu_std=dict(coding=.696, rl=.516, desktop=.385, browser=.315, terminal=.381, android=3.063))


class PoolTest(unittest.TestCase):
    def test_same_population_and_baseline_owner_prefix(self):
        source = inputs()
        cohorts = []
        for rule in ('ratio','cold','bursty','reserve:0','reserve:2','reserve:8'):
            source.a.pool_select = rule
            fleet, plan = planner.layout(source)
            cohorts.append([(v['id'],v['owner']) for v in fleet])
            self.assertLessEqual(sum(l['pool_mib'] for l in plan['limits'].values()), plan['data_mib'])
            self.assertTrue(all(l['dram_mib'] <= 116*1024 for l in plan['limits'].values()))
            self.assertEqual(set(v['tier'] for v in fleet), {'dram','pool'})
            if rule == 'reserve:2':
                for host in 'AB':
                    pool = [v for v in fleet if v['owner']==host and v['tier']=='pool']
                    self.assertGreaterEqual(sum(v['kind']=='coding' for v in pool), 2)
        self.assertTrue(all(c==cohorts[0] for c in cohorts))
        source.a.pool_select = None
        source.a.memory = 'dram'
        baseline, _ = planner.layout(source)
        self.assertEqual(len(baseline), 112)
        self.assertEqual([(v['id'],v['owner']) for v in baseline], cohorts[0][:112])

    def test_explicit_population(self):
        source = inputs()
        for rule in ('ratio','cold','bursty','reserve:2'):
            source.a.pool_select = rule
            fleet, _ = planner.layout(source, 113)
            self.assertEqual(len(fleet), 113)
        source.a.pool_select = 'reserve:500'
        self.assertIsNone(planner.layout(source, 113))

    def test_cost_includes_idle_pool_memmap_and_boot_residual(self):
        pool = dict(kind='coding', tier='pool', mib=16384, n0=2048, n1=14336,
                    expected_mib=2288.781, owner='A', node0_mean_mib=316)
        self.assertAlmostEqual(runner.fc_pool_charge(pool), 2288.781+224+32)
        dram = dict(pool, tier='dram', n0=16384, n1=0)
        self.assertAlmostEqual(runner.fc_resident_charge(dram), 2288.781+256)
        limits = runner.fc_mixed_admission([pool,dict(dram, owner='B')], 1)
        self.assertGreaterEqual(limits[0]['pool_mib'], 2288.781+224+32+2048)
        self.assertGreater(limits[1]['dram_mib'], 2288.781+256)

    def test_dram_worker_has_no_pool_fd(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            host = SimpleNamespace(memory='e2',dram_overcommit=False,out=root,short=root/'s')
            host.short.mkdir()
            worker = Worker(host, 0, 'A', dict(mib=512,n0=512,tier='dram'))
            self.assertIsNone(worker.fd)
            self.assertTrue(worker.sparse_dram)
            worker.close()

    def test_all_policies_exclude_heavy_dram_and_demote_only_pool(self):
        for policy in ('alternate', 'adaptive', 'overload'):
            events, calls, moves = [], [], []
            profiles = [dict(id=str(i), kind='coding', tier=t, mib=512,n0=256 if t=='pool' else 512,
                             n1=256 if t=='pool' else 0, owner='A', vcpus=2,
                             node0_mean_mib=64,expected_mib=128) for i,t in enumerate(('pool','dram'))]
            a = SimpleNamespace(profiles=profiles, memory='e2', mixed=True, tiering='step', policy=policy, vms=2,
                swe=False, command_timeout=30, allow_diverged=False, heavy_cpu_s=1, src_wait_cores=.1,
                dst_wait_cores=.25,dst_busy_frac=.8,host_cores=1 if policy=='overload' else 32,
                move_cooldown_s=0,commands=[dict(vm=i,at_s=i*.02,heavy=True,
                command='cargo test',expected_rc=0) for i in (0,1)])
            owner = {0:'A',1:'A'}
            class Host:
                def __init__(self, role):
                    self.role = role
                def call(self, op):
                    calls.append((self.role,op))
                    if op=='load': return dict(wait=1 if self.role=='A' else 0,busy=0)
                    if op=='free': return 100000
                    if op=='dram': return 100000
                    raise ValueError(op)
            def call(role,vm,op,**args):
                calls.append((vm,args.get('name',op)))
                if op=='reserve': return True
                if args['name']=='demote': return dict(rc=0,demote={})
                return dict(result=0,cpu_ns=1000000)
            def move(vm,source,dest,claimed):
                moves.append(vm)
                owner[vm]=dest
            def record(event,**fields):
                events.append(dict(event=event,**fields))
            def error(vm,phase,err,**fields):
                raise err
            runner.fc_replay(a,{h:Host(h) for h in 'AB'},owner,dict(A=10000,B=10000),{},call,move,record,error)
            self.assertEqual(owner[1],'A')
            self.assertNotIn(1,moves)
            self.assertEqual([e['vm'] for e in events if e['event']=='demote'],[0])
            dram = next(e for e in events if e['event']=='placement' and e['vm']==1)
            self.assertFalse(dram['free_pages'])
            if policy in ('alternate','adaptive'):
                self.assertEqual(moves,[0])


if __name__ == '__main__':
    unittest.main(verbosity=2)

