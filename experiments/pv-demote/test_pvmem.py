#!/usr/bin/env python3
"""Analytic two-clock fixtures for elasticity accounting and its CSV/Markdown entry point."""
import argparse
import copy
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import pvmem
import pvreport as pv
from test_40 import fixture, tsv

G, S = 1 << 30, 10**9
OFFSET = 100 * S
CID = 6220


def inputs(root):
    root.mkdir(parents=True, exist_ok=True)
    fixture(root / "dram", dram=True)
    for cond in ("C", "E1", "E2"):
        directory = root / cond
        r = fixture(directory)
        r.update(condition=cond, pv_condition=cond, node1_mib=4096, pv_42=True, pv_valid=True,
                 guest_cid=CID, promotions=[], promote_records=[], bg_overlap=[])
        vcpu = r["host"]
        edges = []
        for idx, phase, t in ((-1, "ready", 0), (0, "start", 0), (0, "end", S),
                              (0, "post-demote", 2*S), (1, "start", 3*S), (1, "end", 4*S),
                              (1, "post-demote", 4*S), (-1, "complete", 4*S)):
            n0 = G + G*min(t, 4*S-t)//S
            n1 = 3*G-n0
            edge = dict(idx=idx, phase=phase, t_ns=OFFSET+t,
                        n0_bytes=4*G if cond == "C" else 3*n0//4,
                        n1_bytes=4*G if cond == "C" else 3*n1//4)
            if phase in ("ready", "complete"):
                edge.update(vcpu=vcpu["vcpu_at_" + phase], daemon_ticks=30 if phase == "ready" else 45)
            edges.append(edge)
            if idx >= 0:
                r["boundaries"].append(dict(idx=idx, phase=phase, t_ns=t, n0_used_kib=n0//1024,
                                            n1_used_kib=n1//1024))
        backends = [dict(node=n, size_bytes=4*G, maps=m, dev=1, ino=70+n)
                    for n, m in ((0, [0, 1]), (1, [2]))]
        samples, account = [], []
        for tick in range(41):
            t = tick * S // 10
            dram = G + G*min(t, 4*S-t)//S
            cxl = 3*G - dram
            values = (4*G, 4*G) if cond == "C" else (dram, cxl)
            samples.append(dict(t_ns=OFFSET+t, n0_bytes=values[0] if cond == "C" else 3*dram//4,
                                n1_bytes=values[1] if cond == "C" else 3*cxl//4))
            for n, size in enumerate(values):
                account.append(dict(cid=CID, map=2*n, dev=1, inode=70+n, t_ns=OFFSET+t, bytes=size))
        # A split GPA and another CID must not double or relabel the underlying inode.
        account.append({**account[0], "map": 1})
        account.append({**account[0], "cid": CID + 1, "bytes": 0, "inode": 99})
        discard = [dict(cid=CID, t1_ns=OFFSET+t, bytes=b, wall_ns=30_000_000, discard_ns=20_000_000)
                   for t, b in ((-S, 4096), (S//2, 4096), (3*S, 8192))]
        populate = [dict(cid=CID, t1_ns=OFFSET+S, populate_ns=20_000_000, src_populate_ns=5_000_000)]
        r["host_memory"] = dict(backends=backends, samples=samples, boundaries=edges, account=account,
                                discard=[] if cond == "C" else discard,
                                populate=[] if cond == "C" else populate, host_clock_hz=100)
        r["balloon"] = [] if cond == "C" else [
            dict(idx=-1, phase=phase, inflate_calls=10+i*5, inflate_pages=300+i*99,
                 inflate_ns=S+i*S//4, deflate_calls=2+i*3, deflate_pages=18+i*9,
                 deflate_ns=S//10+i*S//2, n0_held=123, n0_returned=120, n0_pending=3, n0_target=125)
            for i, phase in enumerate(("ready", "complete"))]
        samples_file = directory / "out/samples.tsv"
        guest = pv.table(samples_file)
        for s in guest:
            s["pgfault"] = 1234 + s["t_ns"]//10**6
        tsv(samples_file, guest)
        (directory / "result.json").write_text(json.dumps(r))


class MemoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        inputs(cls.root)
        cls.runs = pv.load([cls.root])
        cls.ref = pv.references(cls.runs, 1)
        cls.elastic = next(r for r in cls.runs if r["pv_condition"] == "E1")

    def summary(self, r):
        return pvmem.summarize(r, self.ref[pv.identity(r)])

    def test_known_integrals_boundaries_and_early_faults(self):
        r, edges, commands = self.summary(self.elastic)
        self.assertEqual(r["dram_source"], "account")
        self.assertAlmostEqual(r["dram_host_gib_s"], 8)
        self.assertAlmostEqual(r["dram_proc_avg_gib"], 1.5)
        self.assertAlmostEqual(r["dram_host_avg_gib"], 2)
        self.assertAlmostEqual(r["dram_host_max_gib"], 3)
        self.assertAlmostEqual(r["cxl_host_gib_s"], 4)
        self.assertAlmostEqual(r["dram_capacity_minus_host_avg_gib"], 2)
        self.assertAlmostEqual(r["cxl_capacity_minus_host_gib_s"], 12)
        self.assertAlmostEqual(r["dram_guest_used_gib_s"], 8)
        self.assertAlmostEqual(r["guest_kernel_s"], 1)
        self.assertAlmostEqual(r["pvcopyd_cpu_s"], .15)
        self.assertAlmostEqual(r["vcpu_s"], .5)
        self.assertAlmostEqual(r["heavy_tax_pct"], 25)
        self.assertEqual(r["replay_s"], 4)
        e = next(e for e in edges if e["phase"] == "post-demote")
        self.assertEqual(e["host_t_ns"]-e["guest_t_ns"], OFFSET)
        self.assertEqual((e["dram_account_gib"], e["dram_guest_used_gib"], e["dram_proc_gib"]), (3, 3, 2.25))
        self.assertEqual(e["dram_capacity_minus_host_gib"], 1)
        self.assertAlmostEqual(r["dram_post_demote_host_gib"], 2)
        ready = next(e for e in edges if e["phase"] == "ready")
        self.assertAlmostEqual(ready["dram_retained_minus_host_gib"], 3 - 120 * 4096 / G)
        self.assertIsNone(e["dram_retained_minus_host_gib"])
        self.assertTrue(commands[0]["heavy"] and commands[0]["comparable"])
        self.assertAlmostEqual(commands[0]["tax_pct"], 25)
        self.assertAlmostEqual(commands[0]["guest_pgfault"], 100)
        self.assertAlmostEqual(commands[0]["dram_host_net_mib_s"], 1024, places=4)
        self.assertAlmostEqual(commands[1]["dram_host_net_mib_s"], -1024, places=4)

    def test_costs_use_deltas_and_vm_costs_include_boot(self):
        r, _, _ = self.summary(self.elastic)
        self.assertEqual((r["inflate_calls"], r["inflate_pages"], r["inflate_s"]), (5, 99, .25))
        self.assertEqual((r["deflate_calls"], r["deflate_pages"], r["deflate_s"]), (3, 9, .5))
        self.assertEqual((r["discard_requests"], r["discard_bytes"], r["discard_wall_s"]), (2, 12288, .06))
        self.assertEqual((r["discard_s"], r["populate_s"], r["src_populate_s"]), (.04, .02, .005))
        self.assertEqual(r["vm_inflate_pages"], 399)
        self.assertEqual(r["vm_discard_requests"], 3)
        r, edges, _ = self.summary(next(r for r in self.runs if r["pv_condition"] == "C"))
        self.assertEqual(r["dram_capacity_minus_host_avg_gib"], 0)
        self.assertTrue(all(e["dram_retained_minus_host_gib"] == 0 for e in edges))
        self.assertEqual((r["inflate_calls"], r["deflate_s"], r["discard_bytes"]), (0, 0, 0))

    def test_host_move_with_constant_inode_sizes(self):
        run = copy.deepcopy(self.elastic)
        run.update(condition="H-bulk", pv_condition="H-bulk", demotions=[], operations=[])
        memory = run["host_memory"]
        memory["residency_source"] = "numa_maps"
        for sample in memory["samples"] + memory["boundaries"]:
            t = sample["t_ns"] - OFFSET
            migrated = t * G // S
            sample.update(n0_bytes=4*G, n1_bytes=4*G, residency_cpu_ns=0,
                          residency={"m0": {"0": 4*G-migrated, "2": migrated}, "m1": {"0": 0, "2": 4*G}})
        memory["boundaries"][0]["kvm"] = dict(pf_fixed=100, exits=300)
        memory["boundaries"][-1]["kvm"] = dict(pf_fixed=105, exits=320)
        event = dict(idx=0, op="demote", wall_ns=S//2, cpu_ns=S//4, moved_pages=100, failed_pages=0,
                     guest_free_pages=80, free_resident_pages=70, free_moved_pages=60)
        run["host_tier"] = dict(valid=True, events=[event, dict(event, idx=1, op="promote")], free_scan=[])
        row, edges, _ = self.summary(run)
        self.assertAlmostEqual(row["dram_host_gib_s"], 8)
        self.assertAlmostEqual(row["cxl_host_gib_s"], 24)
        self.assertAlmostEqual(row["cxl_host_avg_gib"], 6)
        self.assertEqual((row["cxl_host_max_gib"], row["cxl_source"]), (8, "numa_maps"))
        self.assertEqual((row["demote_wall_s"], row["promote_cpu_s"], row["free_moved_pages"]), (.5, .25, 60))
        self.assertEqual((row["kvm_pf_fixed"], row["kvm_exits"]), (5, 20))
        self.assertTrue(any(e.get("move_op") == "demote" and e["free_resident_pages"] == 70 for e in edges))
        del memory["boundaries"][-1]["kvm"]
        for sample in memory["samples"] + memory["boundaries"]:
            sample.pop("residency")
        row, _, _ = self.summary(run)
        self.assertIsNone(row["kvm_pf_fixed"])
        self.assertIsNone(row["dram_host_gib_s"])  # an H inode's blocks have no tier label

    def test_missing_coverage_and_identity(self):
        r = copy.deepcopy(self.elastic)
        memory = r["host_memory"]
        memory["account"] = [a for a in memory["account"] if a["t_ns"] > OFFSET]
        row, _, _ = self.summary(r)
        self.assertIsNone(row["dram_account_avg_gib"])
        self.assertEqual(row["dram_source"], "proc")
        self.assertAlmostEqual(row["dram_host_gib_s"], 6)
        memory["account"][0]["inode"] = 999
        with self.assertRaisesRegex(ValueError, "inode"):
            self.summary(r)
        del r["host_memory"]
        del r["balloon"]
        row, _, _ = self.summary(r)
        for key in ("dram_host_avg_gib", "cxl_host_max_gib", "discard_bytes", "inflate_s", "pvcopyd_cpu_s"):
            self.assertIsNone(row[key])
        self.assertFalse(pv.is_dram(dict(node0_mib=512, vm_mib=512, node1_mib=512)))
        r["commands"][0]["rc"] = 137
        bad, _, _ = self.summary(r)
        self.assertIsNone(bad["heavy_tax_pct"])
        self.assertFalse(bad["valid"])
        self.assertIn("command 0", bad["replay_issue"])
        invalid = dict(self.elastic, pv_42_configured=False)
        self.assertFalse(self.summary(invalid)[0]["valid"])

    def test_reclaim_warning_with_successful_commands(self):
        directory = self.root / "diagnostic"
        directory.mkdir()
        r = dict(self.elastic, path=str(directory))
        serial = directory / "serial.log"
        serial.write_text("123\tapplication output mentions Kernel panic\n")
        self.assertTrue(self.summary(r)[0]["valid"])
        serial.write_text("124\tSWE_STEP_END 1[   3.847120] workqueue: PF_MEMALLOC task 47(kswapd0) "
                          "is flushing !WQ_MEM_RECLAIM events_unbound:pv_copy_workfn\n")
        row, edges, commands = self.summary(r)
        self.assertFalse(row["valid"])
        self.assertIn("pv_copy_workfn", row["replay_issue"])
        self.assertTrue(all(not x["valid"] and x["path"] == str(directory) for x in edges + commands))

    def test_cli_and_repeats(self):
        out = self.root / "analysis"
        subprocess.run([sys.executable, Path(pvmem.__file__), self.root, "--out", out], check=True,
                       stdout=subprocess.DEVNULL)
        with (out / "summary.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual({r["condition"] for r in rows}, {"C", "E1", "E2", "dram"})
        for name in ("summary", "boundaries", "commands"):
            self.assertTrue((out / (name + ".md")).read_text().startswith(("#", "|")))
        bad = dict(self.elastic, completed=False, rep=2)
        summary = pvmem.report(self.runs + [bad], self.root / "grouped")
        row = next(g for g in summary if g["condition"] == "E1")
        self.assertEqual((row["reps"], row["valid_reps"], row["tax_reps"]), (2, 1, 1))
        self.assertAlmostEqual(row["dram_host_gib_s"], 8)
        self.assertEqual(row["tax_reference_source"], "legacy")
        measured_dram = copy.deepcopy(next(r for r in self.runs if pv.is_dram(r)))
        measured_dram.update(condition="dram-42", pv_42=True, pv_42_configured=True, node1_mib=0)
        for command in measured_dram["commands"]:
            command["wall_ns"] *= 2
        mixed = pvmem.report([*self.runs, measured_dram], self.root / "mixed")
        elastic = next(g for g in mixed if g["condition"] == "E1")
        self.assertEqual(elastic["tax_reference_source"], "42")
        self.assertAlmostEqual(elastic["heavy_tax_pct"], -37.5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixtures", type=Path, help="also retain generated inputs in a fresh directory")
    args, rest = parser.parse_known_args()
    if args.fixtures:
        inputs(args.fixtures)
    unittest.main(argv=[__file__, *rest])
