#!/usr/bin/env python3
"""Small observable fixtures for the archived PV reports."""
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import pvreport as report

HERE = Path(__file__).resolve().parent
G = 1 << 20
S = 1_000_000_000


def tsv(path, rows):
    if not rows:
        return
    with path.open("w") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)


def fixture(root, dram=False):
    root.mkdir()
    out = root / "out"
    out.mkdir()
    boundaries = []
    for phase, t, user, system, soft, irq in (("ready", 0, 0, 0, 0, 0), ("complete", 4*S, 200, 100, 20, 10)):
        boundaries.append(dict(idx=-1, phase=phase, t_ns=t, cpu_user_ticks=user, cpu_sys_ticks=system,
                               cpu_softirq_ticks=soft, cpu_irq_ticks=irq, cpu_iowait_ticks=999))
    samples = []
    for t, n0, n1 in ((0, 1, 2), (2*S, 3, 0), (4*S, 1, 2)):
        samples.append(dict(t_ns=t, n0_MemTotal=(8 if dram else 4)*G, n0_MemFree=((8 if dram else 4)-n0)*G, n0_AnonPages=G//4,
                            n0_FilePages=G//4, n1_MemTotal=-1 if dram else 4*G, n1_MemFree=-1 if dram else (4-n1)*G,
                            n1_AnonPages=0, n1_FilePages=0))
    commands = []
    for idx, a, b in ((0, 0, S), (1, 3*S, 4*S)):
        if dram:
            a, b = (0, int(.8*S)) if idx == 0 else (int(3.2*S), 4*S)
        commands.append(dict(idx=idx, rc=0, expected_rc=0, command="build", t0_ns=a, t1_ns=b,
            wall_ns=int(.8*S) if dram else S, busy_ticks=150,
            host_vcpu=dict(complete=True, user_s=.2, sys_s=.1),
            host_pvcopyd=dict(cpu_ns=2_000_000, wall_ns=4_000_000),
            vmstat=dict(pgpromote_success=1, numa_hint_faults=2)))
    run = dict(name="trace", condition="dram" if dram else "n0-4096m-P-bg", pv_condition=None if dram else "P-bg",
               completed=True, qemu_rc=0, vm_mib=8192, node0_mib=8192 if dram else 4096,
               rep=0, trace_file="tiny", image="image", gap_cap=2.0, guest_clock_hz=100,
               commands=commands, boundaries=boundaries, operations=[dict(idx=0, operation="demote_all",
                 t0_ns=S, t1_ns=S+200_000_000, guest_kernel_cpu_ns=100_000_000)],
               demotions=[dict(idx=0, migrated=512, kernel_ns=200_000_000, guest_wall_ns=210_000_000)],
               promotions=[dict(idx=1, migrated=256, kernel_ns=100_000_000, guest_wall_ns=110_000_000,
                                 skipped_gone=4, skipped_moved=2, failed=0, nospace=0)],
               promote_records=[dict(recorded_folios=512, recorded_pages=512, gone_pages=4,
                                     moved_pages=2, bitmap_bytes=512*1024, bitmap_nodes=2)],
               bg_overlap=[dict(idx=1, overlap_ns=100_000_000, tail_ns=0)], schedule=[dict(late_ns=3_000_000)],
               pvcopyd=dict(cpu_ns=50_000_000, wall_ns=100_000_000),
               host=dict(cache_at_ready=dict(t_ns=100*S, node0_file_kib=100*1024),
                         cache_at_complete=dict(t_ns=104*S, node0_file_kib=120*1024),
                         node0_file_delta_after_teardown_kib=999*G,
                         samples_1s=[dict(t_ns=102*S, node0_file_kib=130*1024, node2_used_kib=G)],
                         vcpu_at_ready=dict(hz=100, threads={"1": dict(start_ticks=2, user_ticks=10, sys_ticks=20)}),
                         vcpu_at_complete=dict(hz=100, threads={"1": dict(start_ticks=2, user_ticks=40, sys_ticks=40)})))
    tsv(out / "samples.tsv", samples)
    (out / "vmstat-start.txt").write_text("pgpromote_success 10\nnuma_hint_faults 20\n")
    (out / "vmstat-end.txt").write_text("pgpromote_success 15\nnuma_hint_faults 27\n")
    (root / "result.json").write_text(json.dumps(run))
    return run


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        fixture(self.root / "dram", True)
        fixture(self.root / "P-bg")
        self.runs = report.load([self.root, self.root / "P-bg"])

    def test_analytic_integral_windows_tax_cpu_and_live_host_cache(self):
        self.assertEqual(len(self.runs), 2)
        refs = report.references(self.runs, 1)
        run = next(r for r in self.runs if not report.is_dram(r))
        row, commands = report.summarize(run, refs[report.identity(run)])
        self.assertAlmostEqual(row["heavy_tax_pct"], 25)
        self.assertAlmostEqual(row["n0_integral_gib_s"], 8)
        self.assertAlmostEqual(row["n0_command_avg_gib"], 1.5)
        self.assertAlmostEqual(row["n0_llm_avg_gib"], 2.5)
        self.assertAlmostEqual(row["n1_integral_gib_s"], 4)
        self.assertAlmostEqual(row["guest_cpu_s"], 3.3)
        self.assertAlmostEqual(row["demote_guest_kernel_s"], .1)
        self.assertIsNone(row["promote_guest_kernel_s"])
        self.assertAlmostEqual(row["host_vcpu_s"], .5)
        self.assertAlmostEqual(row["host_cache_delta_gib"], 20/1024)
        self.assertAlmostEqual(row["host_cache_max_increase_gib"], 30/1024)
        self.assertEqual(row["record_overflow_pages"], 0)
        self.assertEqual(row["record_max_bitmap_mib"], .5)
        self.assertIsNone(row["record_max_slab_mib"])
        self.assertEqual(row["pgpromote_success"], 5)
        self.assertEqual(row["numa_hint_faults"], 7)
        self.assertEqual(len(commands), 2)
        # Historical 40a results still retain their slab/overflow meaning.
        run["promote_records"] = [dict(overflow_records=2, overflow_pages=8, slab_bytes=1024)]
        legacy, _ = report.summarize(run, None)
        self.assertEqual(legacy["record_overflow_pages"], 8)
        self.assertIsNone(legacy["record_max_bitmap_mib"])

    def test_missing_totals_are_na_not_anon_plus_file(self):
        run = next(r for r in self.runs if not report.is_dram(r))
        for sample in run["samples"]:
            del sample["n0_MemTotal"]
        row, _ = report.summarize(run, None)
        self.assertIsNone(row["n0_integral_gib_s"])
        self.assertIsNone(row["heavy_tax_pct"])
        run["pvcopyd"] = run["pv_stats"] = None
        row, _ = report.summarize(run, None)
        self.assertIsNone(row["host_pvcopyd_cpu_s"])

    def test_rc_divergence_and_schedule_mismatch_invalidate_tax(self):
        refs = report.references(self.runs, 1)
        run = next(r for r in self.runs if not report.is_dram(r))
        run["commands"][0]["rc"] = 137
        row, _ = report.summarize(run, refs[report.identity(run)])
        self.assertFalse(row["tax_valid"])
        self.assertIsNone(row["heavy_tax_pct"])
        run["gap_cap"] = 3
        self.assertNotIn(report.identity(run), refs)


    def test_open_loop_pairs_actual_rc_and_requires_the_same_commands(self):
        dram = next(r for r in self.runs if report.is_dram(r))
        run = next(r for r in self.runs if not report.is_dram(r))
        dram["commands"][0]["rc"] = run["commands"][0]["rc"] = 1  # both differ from the recording
        run["commands"][1]["rc"] = 2  # differs from DRAM
        ref = report.references([dram], 1, open_loop=True)[report.identity(dram)]
        row, commands = report.summarize(run, ref, open_loop=True)
        self.assertEqual([c["comparable"] for c in commands], [True, False])
        self.assertEqual((row["heavy_expected"], row["heavy_n"], row["heavy_matched_cpu_s"]), (2, 1, 1.5))
        self.assertAlmostEqual(row["heavy_tax_pct"], 25)
        run["commands"].pop()
        row, _ = report.summarize(run, ref, open_loop=True)
        self.assertFalse(row["full_dram_pair"])
        self.assertIsNone(row["heavy_tax_pct"])

    def test_cpu_tid_reuse_is_not_counted(self):
        run = next(r for r in self.runs if not report.is_dram(r))
        run["host"]["vcpu_at_complete"]["threads"]["1"]["start_ticks"] += 1
        row, _ = report.summarize(run, None)
        self.assertIsNone(row["host_vcpu_s"])

    def test_output_artifacts_and_strict_tsv(self):
        dest = self.root / "report"
        report.report(self.runs, dest)
        for name in ("runs.csv", "summary.csv", "summary.md", "commands.csv", "boundaries.csv", "boundaries.md", "footprints.csv"):
            self.assertTrue((dest / name).exists(), name)
        (self.root / "bad.tsv").write_text("a\tb\n1\n")
        with self.assertRaises(ValueError):
            report.table(self.root / "bad.tsv")
        self.assertIsNone(report.integral([(1, 2), (2, 3)], [(0, 2)]))


if __name__ == '__main__':
    unittest.main()
