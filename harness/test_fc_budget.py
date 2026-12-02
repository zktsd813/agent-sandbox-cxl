"""Budget and capacity plans up to host startup, without opening pool devices."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from experiment import (e2_lanes, fc_budget_plan, fc_budget_startup, fc_capacity_plan, fc_experiment,
                        fc_host_memory, fc_metadata_layout, fc_metadata_plan)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'traces'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'analysis'))
from realmix import uniform_node0
from wslow import trace_reference, trace_slowdown


def manifest():
    profiles = [dict(mib=4096, n0=512, n1=3584, kind='coding', expected_mib=1000,
                     tier='pool', owner='A', rootfs='root.ext4', argv=['sh', '-c'], cwd='/',
                     vcpus=2, start_s=0, session_pool=f'vm-{i}', node0_mean_mib=512)
                for i in range(4)]
    profiles[0].update(mib=2048, n1=1536)
    _, slots = fc_metadata_layout(profiles)
    return dict(format='fc-e2-bundle-v3', seed=0, admission=dict(
        memory='e2', node0_cap_mib={'coding': 512}, tier_rss_p75_mib={'coding': 1000},
        data_mib=2048, pool_mib=4096, initial_pool_mib=dict(A=2048, B=0),
        metadata_lanes=1, metadata_used_mib=slots, dram_mib_per_host=1, boot_jobs=1,
        pool_select='fixed:1.00'), vms=profiles,
        commands=[dict(vm=0, command='true', heavy=False, gap_s=0)],
        steady=dict(extra={v['session_pool']: [] for v in profiles}))


class Budget(unittest.TestCase):
    def test_one_lane_holds_the_84_vm_realmix_shapes(self):
        profiles = [dict(mib=16384)]*51 + [dict(mib=7168)]*8 + [dict(mib=2048)]*25
        slots, used = fc_metadata_layout(profiles, shared=False)
        self.assertEqual(used, [1978])
        self.assertEqual(len(slots), 84)
        end = 0
        for lane, offset, size in slots:
            self.assertEqual(lane, 0)
            self.assertEqual(offset, end)
            self.assertEqual(size % 4096, 0)
            end += size
        self.assertLessEqual(end, e2_lanes.LANE)
        self.assertEqual(fc_metadata_plan([dict(mib=2048)]*300)['metadata_need_lanes'], 1)

    def test_queued_plan_leases_one_lane_and_still_checks_group_size(self):
        profiles = [dict(mib=6144, group=f'g{i//8}') for i in range(373)]
        self.assertGreater(fc_metadata_plan(profiles)['metadata_need_lanes'], 1)
        self.assertEqual(fc_metadata_layout(profiles, queued=True), ([], [2048]))
        oversized = [dict(p, group='one-group') for p in profiles]
        self.assertGreater(fc_metadata_plan(oversized, queued=True)['metadata_need_lanes'], 1)
        lane = e2_lanes.MetadataLane()
        first = lane.claim([e2_lanes.LANE//2])[0]
        self.assertIsNone(lane.claim([4096, e2_lanes.LANE//2]))
        second = lane.claim([e2_lanes.LANE//2])[0]
        self.assertEqual(second[1], e2_lanes.LANE//2)
        lane.release(first)
        self.assertEqual(lane.claim([4096])[0], (0, 0, 4096))

    def test_auto_and_overridden_reserve(self):
        info = {'MemTotal': 128*1024, 'MemFree': 80*1024, 'Inactive(file)': 16*1024,
                'Shmem': 1024, 'Dirty': 512, 'Writeback': 512}
        plan = fc_budget_plan('auto', 0, 2, 8, 0, info)
        self.assertEqual(plan['node_total_mib'], 128)
        self.assertEqual(plan['non_vm_used_mib'], 34)
        self.assertEqual(plan['reserve_mib'], 42)
        self.assertEqual(plan['budget_mib'], 86)
        override = fc_budget_plan('auto:10', 0, 2, 8, 0, info)
        self.assertEqual(override['budget_mib'], 118)
        self.assertEqual(override['reserve_override_mib'], 10)
        self.assertEqual(fc_budget_plan(42, 0, 2, 8, 0, None)['budget_mib'], 42)
        self.assertEqual(fc_budget_plan(None, 42, 2, 8, 0, None)['budget_mib'], 84)

    def test_capacity_admits_56_70_84_only_with_enough_space(self):
        for count, on_disk in ((56, 0), (70, 14), (84, 28)):
            with self.subTest(count=count):
                profiles = [dict(kind='coding', expected_mib=1000)] * count
                images = dict.fromkeys(range(count), dict(image_bytes=0))
                plan = fc_capacity_plan(profiles, images, 40000, 17024, 30000, pool_reserve_mib=1024)
                self.assertEqual(plan['expected_mib'], count*1000)
                self.assertEqual(len(plan['disk_vm_slots']), on_disk)
                self.assertEqual(plan['disk_image_mib'], on_disk*1001)
                self.assertTrue(plan['fits'])
                small_disk = fc_capacity_plan(profiles, images, 40000, 16000, 14000)
                self.assertEqual(small_disk['fits'], count == 56)

    def test_startup_charges_populated_pages_not_virtual_node0(self):
        images = {0: dict(node0_pages=128*256, node1_pages=256*256, image_bytes=385<<20),
                  1: dict(node0_pages=64*256, node1_pages=512*256, image_bytes=577<<20)}
        profiles = [dict(n0=2048), dict(n0=4096, prime_mib=100)]
        plan = fc_budget_startup(dict(dram_mib=6400), profiles, images, 1, 200)
        self.assertEqual(plan['dram_mib'], 128+64+100+577+200)
        self.assertEqual(plan['boot_pool_mib'], 768)

    def test_rejected_capacity_logs_budget_before_start(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'root.ext4').touch()
            trace = root/'manifest.json'
            trace.write_text(json.dumps(manifest()))
            node = int(os.environ.get('E2_HOST_NODE', '0'))
            reserve = fc_host_memory('A', node)['MemTotal'] // 1024 - 1
            out = root/'run'
            args = ['--stage', 'two-host', '--one-host', '--sessions', 'steady', '--duration', '60',
                    '--boundary', 'idle-budget', '--dram-budget-mib', f'auto:{reserve}',
                    '--admission', 'capacity', '--trace', str(trace), '--bundle', str(root),
                    '--out', str(out), '--templates', str(root/'templates')]
            with patch('experiment.os.statvfs', return_value=SimpleNamespace(f_bavail=0, f_frsize=4096)):
                with self.assertRaisesRegex(RuntimeError, 'only 0 MiB free'):
                    fc_experiment(args)
            run = json.loads((out/'run.json').read_text())
            budget, capacity, failure = map(json.loads, (out/'events.jsonl').read_text().splitlines())
            self.assertEqual(run['dram_budget_mib'], {'A': 1})
            self.assertFalse(run['capacity_plan']['fits'])
            self.assertEqual(budget, dict(run['budget_plan']['A'], host='A', event='budget_plan', s=budget['s']))
            self.assertEqual(capacity, dict(run['capacity_plan'], host='A', event='capacity_plan', s=capacity['s']))
            self.assertEqual(failure['event'], 'failed')

    def test_uniform_preserves_workload_and_caps_small_guests(self):
        before = manifest()
        after = uniform_node0(manifest(), 2048)
        self.assertEqual([v['n0'] for v in after['vms']], [1920, 2048, 2048, 2048])
        self.assertEqual([v['n1'] for v in after['vms']], [128, 2048, 2048, 2048])
        for a, b in zip(before['vms'], after['vms']):
            self.assertEqual({k: v for k, v in a.items() if k not in ('n0', 'n1', 'node0_mean_mib')},
                             {k: v for k, v in b.items() if k not in ('n0', 'n1', 'node0_mean_mib')})
        self.assertEqual(before['commands'], after['commands'])
        self.assertEqual(before['steady'], after['steady'])
        self.assertTrue(after['admission']['node0_per_vm'])

    def test_trace_slowdown_matches_replicas_and_filters_missing_keys(self):
        def command(vm, elapsed, **fields):
            return dict(dict(event='command', vm=vm, source='trace', source_index=2,
                             index=5, rc=0, exec_s=elapsed), **fields)

        reference = trace_reference([command(0, 1), command(6, 2), command(7, 6), command(0, 3, index=6)])
        per_vm, coverage = trace_slowdown(reference, [command(69, 4), command(83, 8), command(83, 2),
                                                      command(83, 20, rc=1), command(83, 20, source=None),
                                                      command(0, 20, source_index=3)])
        self.assertEqual(per_vm, {69: [4, 3], 83: [10, 6]})
        self.assertEqual(coverage, 0.5)


if __name__ == '__main__':
    unittest.main()
