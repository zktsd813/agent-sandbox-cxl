#!/usr/bin/env python3
"""Small observable fixtures for pvreport and a privately patched tier.py."""
import argparse
import ast
import csv
import ctypes
import importlib.util
import hashlib
import json
import mmap
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace
import tempfile
import time
import unittest

import pvreport as report

HERE = Path(__file__).resolve().parent
G = 1 << 20
S = 1_000_000_000
TIER, TCG_OUT, KERNEL = None, None, None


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
               rep=0, trace_sha256="abc", image="image", gap_cap=2.0, guest_clock_hz=100,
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

    def test_invalid_offload_is_not_a_valid_tax(self):
        refs = report.references(self.runs, 1)
        run = next(r for r in self.runs if not report.is_dram(r))
        run["pv_valid"] = False
        row, _ = report.summarize(run, refs[report.identity(run)])
        self.assertFalse(row["tax_valid"])
        self.assertIsNone(row["heavy_tax_pct"])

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


class TierTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if TIER is None:
            raise unittest.SkipTest("pass --tier with a private patched tier.py")
        tree = ast.parse(TIER.read_text())
        names = {"make_job", "read_tsv", "parse_cmds", "parse_post_demote", "expand_grid", "attach_host_cpu", "vcpu_snapshot",
                 "replay", "start_pv", "stop_pv", "parse_pv_stats", "parse_demotions", "pv_result", "parse_turns", "condition",
                 "add_fairness", "cache_snapshot", "cached_pages", "preread", "node_meminfo", "numa_maps", "cpu_ids", "add_run_args", "qmp_socket"}
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        nodes += [n for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id.startswith("PV_") and t.id != "PV_DIR" for t in n.targets)]
        cls.ns = dict(Path=Path, csv=csv, json=json, os=os, time=time, shutil=shutil, ctypes=ctypes,
                      mmap=mmap, queue=queue, subprocess=subprocess, threading=threading, sys=sys, hashlib=hashlib,
                      NET="net", PV_DIR=HERE, trace_path=lambda entry: "trace")
        import shlex
        cls.ns["shlex"] = shlex
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(TIER), "exec"), cls.ns)

    def test_actual_tier_replay_under_tcg(self):
        if TCG_OUT is None:
            self.skipTest("pass --tcg-out and --kernel to run the private tier.py with TCG")
        root = TCG_OUT.resolve()
        root.mkdir(parents=True, exist_ok=False)
        spec = importlib.util.spec_from_file_location("tcg_check", HERE / "tcg-check.py")
        tcg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tcg)
        template = root / "template"
        tcg.make_replay_initrd(template, HERE / ".local", 1, "bg")
        image = root / "image"
        image.mkdir()
        (image / "image.json").write_text(json.dumps(dict(env=[], repo_digest="tcg-fixture")))
        (image / "rootfs.ext4").write_bytes(b"test input" * 1024)
        trace = dict(sha256="tcg-fixture", environment=dict(env={}, interpreter=["/bin/sh", "-c"], cwd="/job"),
                     batches=[dict(gap=0, actions=[dict(command="/bin/busybox dd if=/dev/zero of=/job/pattern bs=1M count=8\n/bin/busybox sync")],
                                   observations=[dict(returncode=0)]),
                              dict(gap=.001, actions=[dict(command="/bin/busybox dd if=/job/pattern of=/dev/null bs=1M\n/bin/busybox sleep 1")],
                                   observations=[dict(returncode=0)])])

        def command(args, directory, base, job_disk, upper):
            config = SimpleNamespace(accel="tcg", node0_mib=384, node1_mib=256,
                                     host_node1=0, kernel=KERNEL.resolve(), cid=args.guest_cid,
                                     port=self.ns["PV_PORT"])
            result = tcg.qemu_command(config, directory, job_disk, template / "initrd.cpio",
                                      str(self.ns["qmp_socket"](directory)))
            return result

        def run(command):
            if command[0] == "mkfs.ext4" and "-d" in command:
                # The synthetic workload is local; the tiny host BusyBox
                # initrd has no dependency on slirp/network configuration.
                (Path(command[command.index("-d") + 1]) / "net").unlink()
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        def save(path, value):
            path.write_text(json.dumps(value, indent=2))

        overrides = dict(qemu_command=command, kvm_state=lambda: {"fixture": "TCG; no KVM access"},
                         find_entry=lambda name: dict(name=name, cwd="/job"), image_dir=lambda entry: image,
                         sb=SimpleNamespace(replay=SimpleNamespace(load_trace=lambda path: trace), run=run, save_json=save),
                         # Test the real offload path with a host CPU daemon;
                         # this override prevents opening a DSA device.
                         PV_DSA=(), PV_PORT=9448)
        previous = {key: self.ns.get(key) for key in overrides}
        self.ns.update(overrides)
        try:
            for condition, name in (("P-bg", "bg-host-cpu"), ("P-sync-cpu", "sync-guest-cpu")):
                args = SimpleNamespace(name="tcg-functional", pv_condition=condition, mode=2, turnend=0,
                    node0_mib=384, vm_mib=640, kernel=KERNEL.resolve(), drop_clean=0, heavy_idx="",
                    promote_max_pages=0, guest_cid=4940, gap_cap=2, timeout=30, max_commands=None,
                    pv_dir=HERE, upper_gib=1, vcpu_cpus="24-25", vmm_cpus="28-29", pv_cpus="30",
                    node1_dram=True, pv_wait="sleep", pv_wq="unused-in-cpu-fixture", run_limit=60,
                    keep_upper=False, rep=0)
                result = self.ns["replay"](args, root / name)
                self.assertTrue(result["completed"])
                self.assertTrue(all(c["host_vcpu"]["complete"] for c in result["commands"]))
                self.assertTrue(all(t["nice"] == 19 for t in result["host"]["vcpu_at_ready"]["threads"].values()))
                self.assertIn("pages", result["host"]["cache_at_complete"]["overlay"])
                self.assertIn("overlay_t0_ns", result["host"]["cache_at_complete"])
                self.assertEqual(len(result["promote_records"]), 2)
                self.assertTrue(result["promote_back_track"])
                self.assertIn("promote_back_track 1", result["layout"])
                self.assertTrue(all(r["bitmap_bytes"] > 0 and r["bitmap_nodes"] == 2
                                    for r in result["promote_records"]))
                if condition == "P-bg":
                    self.assertTrue(result["pv_valid"])
                    self.assertGreater(result["commands"][1]["host_pvcopyd"]["cpu_ns"], 0)
                    self.assertGreater(result["bg_overlap"][0]["overlap_ns"], 0)
            rows = report.report(report.load([root]), root / "analysis")
            self.assertEqual(len(rows), 2)
            for row in rows:
                self.assertGreater(row["host_vcpu_s"], 0)
                self.assertGreater(row["n0_integral_gib_s"], 0)
                self.assertIsNone(row["heavy_tax_pct"])  # no performance reference
        finally:
            self.ns.update(previous)

    def test_all_four_p_jobs_and_masks(self):
        parser = argparse.ArgumentParser()
        self.ns["add_run_args"](parser)
        defaults = vars(parser.parse_args(["--vm-mib", "640", "--node0-mib", "384"]))
        expected = dict(vcpu_cpus="20-27", vmm_cpus="28-29", pv_cpus="30", pv_wait="sleep",
                        gap_cap=2.0, timeout=900, upper_gib=16, run_limit=7200, mode=2)
        self.assertEqual({key: defaults[key] for key in expected}, expected)
        # Module constants are resolved at import time, independently of --pv-dir.
        module = ast.parse(TIER.read_text())
        assignments = [n for n in module.body if isinstance(n, ast.Assign) and
                       any(isinstance(t, ast.Name) and t.id in ("PV_DIR", "TRX", "INIT") for t in n.targets)]
        namespace = dict(Path=Path, os=SimpleNamespace(environ={"PV_DEMOTE_DIR": str(HERE)}))
        namespace["HERE"] = TIER.parent
        exec(compile(ast.Module(body=assignments, type_ignores=[]), str(TIER), "exec"), namespace)
        self.assertEqual(namespace["TRX"], HERE / ".local/trx3")
        self.assertEqual(namespace["INIT"], HERE / "tier-init3.sh")
        self.ns.update(TRX=namespace["TRX"], INIT=namespace["INIT"])
        trace = dict(environment=dict(env={}, interpreter=["/bin/sh", "-c"], cwd="/"),
                     batches=[dict(gap=0, actions=[dict(command="true")], observations=[])])
        for condition in self.ns["PV_PROMOTE"]:
            with self.subTest(condition=condition), tempfile.TemporaryDirectory() as temp:
                directory = Path(temp)
                captured = {}

                def run(command):
                    if command[0] == "mkfs.ext4":
                        for key in ("promote-back", "pv-copy", "demote-all", "numa"):
                            captured[key] = (directory / "job" / key).read_text().strip()

                self.ns["sb"] = SimpleNamespace(replay=SimpleNamespace(load_trace=lambda p: trace), run=run)
                self.ns["make_job"]({}, dict(env=[]), directory, 2, 30, 2, pv_dir=HERE,
                                    pv_condition=condition, promote_max_pages=512)
                self.assertEqual(captured["promote-back"], ("sync" if "sync" in condition else "bg") + " 1 0 512")
                self.assertEqual(captured["pv-copy"], ("0" if condition.endswith("cpu") else "1") + " 0x500")
                self.assertEqual(captured["numa"], "2 1")
                self.assertEqual(captured["demote-all"], "0 1 0")
        for condition in (*"ABCDE", None):
            with self.subTest(condition=condition), tempfile.TemporaryDirectory() as temp:
                directory = Path(temp)
                def run(command):
                    if command[0] == "mkfs.ext4":
                        self.assertFalse((directory / "job/promote-back").exists())
                        self.assertEqual((directory / "job/numa").read_text().strip(), "2 1")
                        self.assertEqual((directory / "job/trx").read_bytes(), namespace["TRX"].read_bytes())
                        self.assertEqual((directory / "job/init").read_bytes(), namespace["INIT"].read_bytes())
                self.ns["sb"] = SimpleNamespace(replay=SimpleNamespace(load_trace=lambda p: trace), run=run)
                self.ns["make_job"]({}, dict(env=[]), directory, 2, 30, 2,
                                    pv_condition=condition)

    def test_grid_expansion_and_space_rejection(self):
        plan = dict(grid=dict(traces=[dict(name="a", vm_mib=4096, heavy_peak_mib=1000)],
                              node0_ratios=[.5, 1], conditions=["A", "P-bg", "P-bg-cpu"]))
        rows = self.ns["expand_grid"](plan)
        self.assertEqual(len(rows), 7)
        self.assertEqual({r["node0_mib"] for r in rows}, {504, 1000, 4096})
        plan["grid"]["node0_ratios"] = [10]
        with self.assertRaises(ValueError):
            self.ns["expand_grid"](plan)

    def test_request_cpu_wall_grouping_at_real_host_boundaries(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            requests = [dict(kind="request", t0_ns=90, t1_ns=110, cpu_ns=10),
                        dict(kind="request", t0_ns=120, t1_ns=130, cpu_ns=5)]
            (directory / "pvcopyd.jsonl").write_text("\n".join(map(json.dumps, requests)))
            start = dict(t_ns=100, hz=100, threads={"7": dict(start_ticks=1, user_ticks=10, sys_ticks=20)})
            end = dict(t_ns=200, hz=100, threads={"7": dict(start_ticks=1, user_ticks=20, sys_ticks=30)})
            rows = [dict(idx=0)]
            self.ns["attach_host_cpu"](rows, {0: dict(START=start, END=end)}, directory)
            self.assertEqual(rows[0]["host_pvcopyd"]["wall_ns"], 20)
            self.assertEqual(rows[0]["host_pvcopyd"]["cpu_ns"], 10)
            self.assertEqual(rows[0]["host_pvcopyd"]["crossing_requests"], 1)
            self.assertAlmostEqual(rows[0]["host_vcpu"]["sys_s"], .1)

    def test_proc_stat_field_positions_and_thread_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            task = root / "proc/123/task/7"
            task.mkdir(parents=True)
            fields = ["0"] * 30
            fields[0], fields[11], fields[12], fields[16], fields[19] = "R", "50", "20", "19", "999"
            (task / "stat").write_text("7 (CPU 0/KVM) " + " ".join(fields))
            previous = self.ns["Path"]
            self.ns["Path"] = lambda path: root / path.lstrip("/")
            try:
                snapshot = self.ns["vcpu_snapshot"](123)
            finally:
                self.ns["Path"] = previous
            self.assertEqual(snapshot["threads"]["7"], dict(comm="CPU 0/KVM", user_ticks=50, sys_ticks=20, start_ticks=999, nice=19))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tier", type=Path)
    parser.add_argument("--tcg-out", type=Path)
    parser.add_argument("--kernel", type=Path, default=Path(".local/40/out/bzImage"))
    args, remaining = parser.parse_known_args()
    TIER = args.tier
    TCG_OUT, KERNEL = args.tcg_out, args.kernel
    unittest.main(argv=[__file__, *remaining])
