"""Slot admission and concurrency at the replay deadline, without hardware."""
from concurrent.futures import Future
import threading
import time
from types import SimpleNamespace
import unittest

import fc_steady


class Host:
    def __init__(self, dram, cxl):
        self.capacity = dict(dram_free_mib=dram, cxl_free_mib=cxl, cxl_reserved_mib=0)
        self.interrupted = False

    def call(self, op):
        assert op == 'capacity'
        return self.capacity.copy()

    def submit(self, op):
        assert op == 'end_sessions'
        self.interrupted = True
        result = Future()
        result.set_result(None)
        return result


class Steady(unittest.TestCase):
    def test_group_claim_uses_current_free_dram_and_unreserved_cxl(self):
        hosts = dict(A=Host(100,80), B=Host(80,80))
        admission = fc_steady.Admission(hosts,threading.Event(),time.monotonic()+2,lambda *a,**kw:None)
        hosts['A'].capacity['cxl_reserved_mib'] = 45
        self.assertEqual(admission.claim([0,1],60,40), 'B')
        self.assertEqual(admission.claim([2],80,0), 'A')
        admission.release('B',60,40)
        self.assertEqual(admission.claim([3],60,40), 'B')

    def test_wait_is_recorded_when_both_hosts_are_full(self):
        stop = threading.Event()
        hosts = dict(A=Host(0,0), B=Host(10,0))
        events = []
        def observe(kind, **args):
            events.append((kind, args))
            if kind == 'capacity_wait':
                hosts['B'].capacity.update(dram_free_mib=100,cxl_free_mib=50)
        admission = fc_steady.Admission(hosts,stop,time.monotonic()+2,observe)
        self.assertEqual(admission.claim([0,1],80,40),'B')
        self.assertGreater(events[-1][1]['capacity_wait_s'], 0)

    def test_failed_group_restore_releases_partially_created_siblings(self):
        hosts = {'A': Host(300, 0)}
        profiles = [dict(kind='rl', group='rl-0', session_pool='rl', record_id=i, tier='dram') for i in range(2)]
        a = SimpleNamespace(memory='dram', duration=5, profiles=profiles, boot_jobs=2,
                            commands=[], steady=dict(extra=dict(rl=[])))
        owner = {0:'A', 1:'A'}
        destroyed = []
        def assign(members, host):
            owner.update((vm, host) for vm in members)
        def create(vm, host, decision):
            if vm == 1:
                raise RuntimeError('restore failed')
        with self.assertRaisesRegex(RuntimeError, 'restore failed'):
            fc_steady.replay(a, hosts, owner, time.monotonic, None, create,
                             lambda vm,g:destroyed.append((vm,g)), assign, lambda *a,**kw:None,
                             {'rl':100}, self.fail)
        self.assertCountEqual(destroyed, [(0,0),(1,0),(0,1),(1,1)])
        self.assertTrue(hosts['A'].interrupted)

    def test_slow_restore_allows_other_slot_to_dispatch_and_deadline_ends_gaps(self):
        hosts = dict(A=Host(100,0), B=Host(200,0))
        slots = [dict(id=str(i),kind='coding',record_id=i,tier='dram',session_pool='coding') for i in range(2)]
        def row(vm,gap):
            return dict(vm=vm, gap_s=gap)
        a = SimpleNamespace(memory='dram', duration=.8,profiles=slots,boot_jobs=1,
            commands=[row(0,0),row(1,.1),row(1,100)],
            steady=dict(extra=dict(coding=[[dict(profile=dict(record_id=2), commands=[row(0,100)])]])))
        owner = {0:'A',1:'A'}
        loading, other_done = threading.Event(), threading.Event()
        destroyed = []
        starts = []
        start = time.monotonic()
        def execute(row, due):
            if row['vm'] == 1:
                self.assertTrue(loading.wait(.4))
                other_done.set()
            return time.monotonic()-start
        def create(vm, host, decision):
            self.assertEqual((vm,host),(0,'B'))
            loading.set()
            self.assertTrue(other_done.wait(.4))
        def reassign(group, host):
            for vm in group:
                owner[vm] = host
        def record(kind, **args):
            if kind=='session_start':
                starts.append((args['generation'],args['start_s'],args['records']))
        fc_steady.replay(a, hosts, owner, lambda:start, execute, create,
                         lambda vm,g:destroyed.append((vm,g)), reassign, record, dict(coding=10),
                         lambda *a,**kw:self.fail('unexpected command failure'))
        self.assertCountEqual(destroyed, [(0,0),(0,1),(1,0)])
        self.assertCountEqual([r for g,t,r in starts if t==0], [[0],[1]])
        self.assertEqual([r for g,t,r in starts if g], [[2]])
        self.assertTrue(all(h.interrupted for h in hosts.values()))


if __name__ == '__main__':
    unittest.main()
