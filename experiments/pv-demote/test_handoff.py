#!/usr/bin/env python3
"""Device-free fixtures for an already patched tier.py and root-smoke cleanup.

Run: ... python3 test_handoff.py --tier /private/copy/experiments/tier-ratio/tier.py
"""
import argparse
import ast
import ctypes
import json
import mmap
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest

HERE = Path(__file__).resolve().parent


class HandoffTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Compile real parser/accounting/job functions without importing sandbox
        # or triggering the owning session's main/CLI or KVM discovery.
        tree = ast.parse(TIER.read_text())
        names = {'make_job', 'parse_demotions', 'parse_post_demote', 'parse_pv_stats', 'parse_cmds',
                 'cached_pages', 'cache_snapshot', 'add_fairness', 'condition', 'qemu_command', 'cpu_ids', 'replay'}
        functions = ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names],
                               type_ignores=[])
        cls.ns = dict(Path=Path, ctypes=ctypes, mmap=mmap, os=os, json=json, time=time,
                      shutil=shutil, shlex=shlex, NET='10.0.2.15/24 10.0.2.2 10.0.2.3',
                      QEMU='qemu-system-x86_64', KERNEL=Path('/kernel'), HMAT={0: (119, '116G'), 1: (661, '10G')},
                      SLIT_01=14, trace_path=lambda entry: 'fixture')
        exec(compile(functions, str(TIER), 'exec'), cls.ns)

    def test_exact_trx3_rows_and_reject_bad_schema(self):
        header = ('idx from to drop_clean scanned isolated migrated failed dropped kernel_ns pv_requests pv_bytes '
                  'pv_host_wall_ns pv_host_cpu_ns fallback_pages guest_wall_ns').split()
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            path = out / 'demote-all.tsv'
            path.write_text('\t'.join(header) + '\n' + '\t'.join(map(str, range(16))) + '\n')
            row, = self.ns['parse_demotions'](out)
            self.assertEqual((row['from'], row['to'], row['pv_requests'], row['guest_wall_ns']), (1, 2, 10, 15))
            path.write_text('\t'.join(header) + '\n1\t2\n')
            with self.assertRaises(ValueError):
                self.ns['parse_demotions'](out)
            path.write_text('old header\n' + ' '.join(map(str, range(16))))
            with self.assertRaises(ValueError):
                self.ns['parse_demotions'](out)
            (out / 'pv-copy-stats.txt').write_text('1 2 8192 4 5 6 0 0\n')
            self.assertEqual(self.ns['parse_pv_stats'](out)['bytes'], 8192)
            (out / 'pv-copy-stats.txt').write_text('1 2\n')
            with self.assertRaises(ValueError):
                self.ns['parse_pv_stats'](out)

    def test_guest_io_fairness_and_residual_memory(self):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            (out / 'samples.tsv').write_text('\t'.join(['t'] + ['mem'] * 12 +
                                                     ['pgpgin', 'disk_reads', 'disk_read_sectors', 'disk_read_ms']) + '\n')
            (out / 'cmds.tsv').write_text('\t'.join(map(str, [0] * 18 + [64, 2, 128, 3])) + '\n')
            (out / 'post-demote.tsv').write_text('0\t123\t456\n')
            rows = self.ns['parse_cmds'](out, [dict(expected_rc=0, gap_s=1, command='read fixture')])
            post = self.ns['parse_post_demote'](out)
            snapshots = {0: {'START': dict(node0_file_kib=100, overlay=dict(pages=2)),
                             'STEP_END': dict(node0_file_kib=120, overlay=dict(pages=4))}}
            self.ns['add_fairness'](rows, snapshots, post, out)
            self.assertEqual(rows[0]['guest_disk_read_bytes'], 65536)
            self.assertEqual(rows[0]['vmstat']['pgpgin'], 64)
            self.assertEqual(rows[0]['outside_guest_dram_increase_kib'], 20)
            self.assertEqual(rows[0]['overlay_cache_delta_kib'], 8)
            self.assertEqual(rows[0]['node0_used_kib'], 456)
            self.assertIn('guest 밖으로 옮겨 간 DRAM(host page cache 증가분)', (out / 'fairness.tsv').read_text())
            snapshots[0]['STEP_END']['node0_file_kib'] = 90
            self.ns['add_fairness'](rows, snapshots, post, out)
            self.assertEqual(rows[0]['host_page_cache_delta_kib'], -10)
            self.assertEqual(rows[0]['outside_guest_dram_increase_kib'], 0)
            (out / 'cmds.tsv').write_text('0\t1\n')
            with self.assertRaises(ValueError):
                self.ns['parse_cmds'](out, [])

    def test_mincore_without_faulting_sparse_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'overlay'
            with path.open('wb') as file:
                file.truncate(1 << 20)
            before = self.ns['cached_pages'](path)
            after = self.ns['cached_pages'](path)
            self.assertEqual(before, dict(pages=0, page_bytes=mmap.PAGESIZE))
            self.assertEqual(after, before)
            with path.open('r+b') as file:
                file.write(b'x' * 4096)
                file.flush()
            self.assertGreaterEqual(self.ns['cached_pages'](path)['pages'], 1)
            self.assertIn('error', self.ns['cached_pages'](Path(temporary) / 'absent'))

    def test_conditions_generate_canonical_guest_jobs(self):
        trace = dict(environment=dict(env={}, interpreter=['/bin/sh', '-c'], cwd='/'),
                     batches=[dict(gap=0, actions=[dict(command='true')], observations=[])])
        for condition in 'ABCDE':
            with self.subTest(condition=condition), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                captured = {}

                def fake_run(command):
                    if command[0] == 'mkfs.ext4':
                        job = directory / 'job'
                        for name in ('pv-copy', 'demote-all', 'turnend', 'cmd/000.heavy'):
                            captured[name] = (job / name).read_text() if (job / name).exists() else None
                        self.assertEqual((job / 'trx').read_bytes(), (HERE / '.local/trx3').read_bytes())
                        self.assertEqual((job / 'init').read_bytes(), (HERE / 'tier-init3.sh').read_bytes())

                self.ns['sb'] = SimpleNamespace(replay=SimpleNamespace(load_trace=lambda path: trace), run=fake_run)
                self.ns['make_job']({}, dict(env=[]), directory, 5, 10, 2, heavy={0},
                                    pv_condition=condition, drop_clean=int(condition in 'BCD'), pv_dir=HERE)
                self.assertEqual(captured['pv-copy'], f'{int(condition in "CDE")} 0x100\n')
                self.assertEqual(captured['demote-all'], '0 1 1\n' if condition in 'BCD' else None)
                self.assertEqual(captured['turnend'], 'h\n' if condition == 'E' else None)
                self.assertEqual(captured['cmd/000.heavy'], '1\n')

    def test_e_rejects_unsupported_drop_clean(self):
        args = SimpleNamespace(pv_condition='E', mode=2, turnend=0, node0_mib=384, vm_mib=640,
                               kernel=Path('/kernel'), drop_clean=1, heavy_idx='0')
        with self.assertRaisesRegex(ValueError, 'legacy turn has no drop option'):
            self.ns['replay'](args, Path('/unused'))

    def test_root_smoke_stubs_reset_and_release_locks(self):
        import fcntl
        for fail in ('', 'setup', 'dsa', 'cpu', 'off', 'reset', 'term'):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as temporary:
                out = Path(temporary) / 'run'
                command = ['bash', str(HERE / 'kvm-dsa-smoke.sh'), '--stub', '--out', str(out)]
                if fail:
                    command += ['--stub-fail', fail]
                run = subprocess.run(command, capture_output=True, text=True, timeout=20)
                result = json.loads((out / 'result.json').read_text())
                self.assertEqual(result['passed'], not bool(fail))
                self.assertEqual(run.returncode == 0, not bool(fail))
                if fail == 'term':
                    self.assertEqual(run.returncode, 143)
                self.assertEqual(result['snapshot_retained'], fail == 'reset')
                self.assertEqual(result['reset_ok'], fail != 'reset')
                events = (out / 'stub-events.txt').read_text().splitlines()
                self.assertEqual((events[0], events[-1]), ('setup', 'reset'))
                setup = json.loads((out / 'setup-argv.json').read_text())
                self.assertEqual(setup[-4:], ['--wqs', '1', '--engines', '4'])
                for name in ('lab.lock', 'quiet.lock'):
                    with (out / 'stub-locks' / name).open('a') as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if (out / 'dsa-argv.json').exists():
                    argv = json.loads((out / 'dsa-argv.json').read_text())
                    self.assertEqual(argv[argv.index('--host-node1') + 1], '2')
                    self.assertEqual(argv[argv.index('--accel') + 1], 'kvm')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tier', required=True, type=Path)
    args, remaining = parser.parse_known_args()
    TIER = args.tier
    unittest.main(argv=[__file__, *remaining])
