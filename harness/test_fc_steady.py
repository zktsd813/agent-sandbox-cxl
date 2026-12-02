"""Slot admission and concurrency at the replay deadline, without hardware."""
from concurrent.futures import Future
import threading
import time
from types import SimpleNamespace
import unittest

import fc_steady
from experiment import e2_lanes, fc_replay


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
    def test_queue_returns_the_extent_after_worker_teardown(self):
        host = Host(1024, 1024)
        lane = e2_lanes.MetadataLane()
        size = sum(e2_lanes.metadata_sizes(2048))
        profiles = [dict(kind='coding', tier='pool', session_pool='coding', meta_bytes=size)]
        sessions = [[dict(profile={'record_id': i}, commands=[{'gap_s': 0}])] for i in range(2)]
        args = SimpleNamespace(memory='e2', duration=2, boot_jobs=1, profiles=profiles, commands=[],
                               metadata_lane=lane, steady=dict(queue=True, extra={'coding': sessions}))
        owner = {0: None}
        seen = []
        start = time.monotonic()

        def create(vm, host, decision):
            self.assertEqual(args.profiles[vm]['meta_slot'], (0, 0, size))
            seen.append('create')

        def execute(row, due):
            seen.append('execute')
            return time.monotonic()-start

        def destroy(vm, generation):
            self.assertEqual(lane.used, [(0, size)])
            seen.append('destroy')

        def reassign(members, host):
            owner.update(dict.fromkeys(members, host))

        fc_steady.replay(args, {'A': host}, owner, lambda: start, execute, create, destroy,
                         reassign, lambda *_args, **_fields: None, {'coding': 100}, self.fail)
        self.assertEqual(seen, ['create', 'execute', 'destroy']*2)
        self.assertEqual(lane.used, [])

    def test_tiers_walk_the_wait_and_charge_restore_once(self):
        host = Host(0, 0)
        profile = dict(id='coding', kind='coding', record_id=1, tier='pool', n0=128,
                       session_pool='coding', cwd='/', argv=['sh', '-c'])
        commands = [dict(vm=0, index=i, gap_s=gap, command='true', heavy=False)
                    for i, gap in enumerate((0, .12, .005))]
        args = SimpleNamespace(memory='e2', sessions='steady', queue=False, duration=.45,
                               boot_jobs=1, profiles=[profile], commands=commands,
                               steady=dict(extra=dict(coding=[])), mixed=False, tiering='kernel',
                               boundary='tiers', boundary_t=.02, boundary_t2=.04, tier_disk_s=.06,
                               swe=True, heavy_cpu_s=5, policy='static', command_timeout=1, allow_diverged=False)
        events, ops = [], []
        on_disk = False

        def call(role, vm, op, **kw):
            nonlocal on_disk
            ops.append(kw.get('command', op) if kw.get('name') == 'demote' else kw.get('name', op))
            if op == 'pool_suspend':
                time.sleep(.08)  # finish after the next command was due
                on_disk = True
                return dict(bytes_written=4096, released_node0_pages=0, released_node1_pages=1)
            if op == 'pool_activate':
                if on_disk:
                    time.sleep(.01)
                    on_disk = False
                    return dict(bytes_read=4096, placement='cxl', pool_wait_ns=10,
                                reallocated_node0_pages=0, reallocated_node1_pages=1)
                return
            if op == 'pool_idle':
                return
            self.assertFalse(on_disk)
            if kw.get('name') == 'demote':
                return dict(rc=0, idle=dict(demoted=1, kept=2), boundary=dict(pages_returned=1))
            return 0

        fc_replay(args, {'A': host}, {0: 'A'}, {'A': 576}, {}, call, self.fail,
                  lambda kind, **fields: events.append((kind, fields)), self.fail, self.fail, lambda *_: None)
        self.assertEqual(ops, ['pool_activate', 'exec', 'pool_idle', 'idle 3', 'all 3', 'pool_suspend',
                               'pool_activate', 'exec', 'pool_idle', 'pool_activate', 'exec', 'pool_idle'])
        idle, all_pages, suspend, restore = [row for kind, row in events if kind == 'boundary']
        self.assertEqual([row['action'] for row in (idle, all_pages, suspend, restore)],
                         ['idle', 'all', 'disk-suspend', 'disk-restore'])
        self.assertGreaterEqual(idle['wait_so_far_s'], args.boundary_t)
        self.assertGreaterEqual(all_pages['wait_so_far_s'], args.boundary_t2)
        self.assertGreaterEqual(suspend['wait_so_far_s'], args.tier_disk_s)
        self.assertGreater(suspend['finished_s'], suspend['next_due_s'])
        self.assertEqual(suspend['late_start_s'], 0)
        self.assertEqual(restore['bytes_read'], suspend['bytes_written'])
        self.assertEqual(restore['placement'], 'cxl')
        self.assertEqual(restore['reallocated_node1_pages'], suspend['released_node1_pages'])
        measured = [row for kind, row in events if kind == 'command'][1]
        self.assertAlmostEqual(restore['late_start_s'], restore['finished_s']-measured['due_s'])
        self.assertAlmostEqual(restore['late_start_s']+measured['late_start_s'], measured['started_s']-measured['due_s'])

    def test_snapshot_waits_and_command_lateness(self):
        host = Host(0, 0)
        profile = dict(id='coding', kind='coding', record_id=1, tier='dram', n0=128,
                       session_pool='coding', cwd='/', argv=['sh', '-c'])
        commands = [dict(vm=0, index=i, gap_s=gap, command='true', heavy=False)
                    for i, gap in enumerate((0, .001, .06))]
        args = SimpleNamespace(memory='dram', sessions='steady', queue=False, duration=.5, profiles=[profile],
                               boot_jobs=1, commands=commands, steady=dict(extra=dict(coding=[])),
                               mixed=False, tiering='kernel', boundary='snapshot-cache', snapshot=True,
                               swe=True, heavy_cpu_s=5, policy='static', command_timeout=1, allow_diverged=False)
        events = []
        ops = []
        running = True

        def call(role, vm, op, **kw):
            nonlocal running
            ops.append(op)
            if op == 'snapshot_suspend':
                self.assertTrue(running)
                time.sleep(.02)
                running = False
                return dict(bytes_written=4096, pause_ns=1, state_ns=2, memory_write_ns=3, sync_ns=4,
                            process_exit_ns=5, runner_cpu_ns=1, fc_cpu_ns=2, daemon_cpu_ns=0, cpu_ns=3)
            if op == 'snapshot_restore':
                self.assertFalse(running)
                time.sleep(.01)
                running = True
                return dict(bytes_read=4096, cache_share=1, room_wait_ns=1, process_start_ns=2,
                            image_read_ns=3, state_load_ns=4, resume_ns=5,
                            runner_cpu_ns=1, fc_cpu_ns=2, daemon_cpu_ns=0, cpu_ns=3)
            self.assertEqual(op, 'serial')
            self.assertTrue(running)
            return 0

        def destroy(vm, generation):
            nonlocal running
            if running:
                ops.append('destroy')
                running = False

        fc_replay(args, {'A': host}, {0: 'A'}, {'A': 576}, {}, call, self.fail,
                  lambda kind, **fields: events.append((kind, fields)), self.fail, self.fail, destroy)
        self.assertEqual(ops, ['serial', 'snapshot_suspend', 'snapshot_restore',
                               'serial', 'snapshot_suspend', 'snapshot_restore', 'serial', 'destroy'])
        boundaries = [row for kind, row in events if kind == 'boundary']
        measured = [row for kind, row in events if kind == 'command']
        self.assertGreater(boundaries[0]['late_start_s'], 0)
        for cmd, (suspend, restore) in zip(measured[1:], zip(boundaries[::2], boundaries[1::2])):
            self.assertEqual((suspend['action'], suspend['cause']), ('suspend', 'command-end'))
            self.assertEqual((restore['action'], restore['cause']), ('restore', 'next-command'))
            self.assertEqual(restore['next_due_s'], cmd['due_s'])
            self.assertEqual(restore['issued_s'], restore['started_s'])
            self.assertEqual(suspend['bytes_written'], restore['bytes_read'])
            self.assertEqual(restore['cache_share'], 1)
            for row in (suspend, restore):
                self.assertAlmostEqual(row['late_start_s'],
                                       max(0, row['finished_s']-max(row['issued_s'], cmd['due_s'])))
            self.assertAlmostEqual(cmd['late_start_s']+suspend['late_start_s']+restore['late_start_s'],
                                   cmd['started_s']-cmd['due_s'])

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
