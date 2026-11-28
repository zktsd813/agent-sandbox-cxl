#!/usr/bin/env python3
"""Apply the owner's patch to a private checkout and exercise the complete tier module."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PREIMAGE = "dfeeed06a0f9f6579a6bc9d3e2a4a78eee9e62f98ec8fae414bb66daaa0b8b70"
BIND = ["nice", "-n", "19", "taskset", "-c", "16-23", "numactl", "--membind=0"]
CLI = None


def private_tier(root, source, pv_dir):
    if hashlib.sha256(source.read_bytes()).hexdigest() != PREIMAGE:
        raise ValueError("unexpected tier.py preimage")
    repo = root / "checkout"
    path = repo / "experiments/tier-ratio/tier.py"
    path.parent.mkdir(parents=True)
    shutil.copyfile(source, path)
    (repo / "experiments/contention").symlink_to(REPO / "experiments/contention")
    subprocess.run(["git", "init", "-q", repo], check=True)
    args = ["git", "-C", repo, "apply", "--whitespace=error"]
    proposal = HERE / "tier-ratio-42.patch"
    subprocess.run([*args, "--check", proposal], check=True)
    subprocess.run([*args, proposal], check=True)
    spec = importlib.util.spec_from_file_location("tier42_private", path)
    tier = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, PV_DEMOTE_DIR=str(pv_dir)):
        spec.loader.exec_module(tier)
    return tier


def make_input(tier, heavy, dentries=0):
    image = tier.LOCAL / "images/tiny"
    image.mkdir(parents=True)
    root = image / "lower"
    for name in ("microvm", "bin", "dev", "proc", "sys", "tmp", "etc", "job"):
        (root / name).mkdir(parents=True)
    shutil.copyfile("/bin/busybox", root / "microvm/busybox")
    (root / "microvm/busybox").chmod(0o755)
    (root / "bin/sh").symlink_to("/microvm/busybox")
    disk = image / "rootfs.ext4"
    subprocess.run(["truncate", "-s", "32M", disk], check=True)
    tier.sb.run(["mkfs.ext4", "-q", "-F", "-d", root, disk])
    tier.sb.save_json(image / "image.json", dict(env=[], repo_digest="42c-tcg-fixture"))
    trace = tier.LOCAL / "tiny.json"
    commands = [
        "/microvm/busybox dd if=/microvm/busybox of=/job/pattern bs=64k && /microvm/busybox sync",
        "/microvm/busybox cmp /job/pattern /microvm/busybox && /microvm/busybox sleep 0.25",
    ]
    if dentries:
        commands[0] += (f' && i=0 && while [ "$i" -lt {dentries} ]; do '
                        ': > "/job/dentry-$i" || exit 1; i=$((i+1)); done && /microvm/busybox sync')
    if heavy:
        digest = hashlib.sha256((root / "microvm/busybox").read_bytes()).hexdigest()
        commands[1] = (f"echo '{digest}  /job/pattern' > /job/checksum && "
                       "i=0 && while [ \"$i\" -lt 64 ]; do "
                       "/microvm/busybox sha256sum -cs /job/checksum || exit 1; i=$((i+1)); done && "
                       "/microvm/busybox cmp /job/pattern /microvm/busybox")
    messages = []
    for i, command in enumerate(commands):
        messages += [dict(role="assistant", extra=dict(timestamp=i+1, actions=[dict(command=command)])),
                     dict(role="tool", extra=dict(timestamp=i+1.1, returncode=0))]
    tier.sb.save_json(trace, dict(info=dict(config=dict(environment_type="tiny.DockerEnvironment",
        environment=dict(env={}, cwd="/job", interpreter=["/bin/sh", "-c"]))), messages=messages))
    tier.sb.save_json(tier.HERE / "candidates-extra.json", dict(traces=[dict(name="tiny", trace=str(trace))]))


class TierTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if CLI is None:
            raise unittest.SkipTest("run test_tier42.py with private binary paths")
        cls.root = CLI.out
        cls.root.mkdir(parents=True, exist_ok=False)
        cls.pv = cls.root / "pv"
        (cls.pv / ".local").mkdir(parents=True)
        shutil.copy2(HERE / "tier-init3.sh", cls.pv)
        shutil.copy2(CLI.pvmap, cls.pv / "pvmap.py")
        shutil.copy2(CLI.trx, cls.pv / ".local/trx3")
        shutil.copy2(CLI.daemon, cls.pv / ".local/pvcopyd")
        cls.kernel = cls.root / "bzImage"
        shutil.copy2(CLI.kernel, cls.kernel)
        cls.tier = private_tier(cls.root, CLI.preimage, cls.pv)
        make_input(cls.tier, CLI.heavy)

    def test_plan_and_jobs(self):
        tier = self.tier
        self.assertIs(tier.queue_mod, queue)
        self.assertEqual(tier.PV_DIR, self.pv)
        self.assertEqual(tier.TRX, self.pv / ".local/trx3")
        self.assertEqual(tier.INIT, self.pv / "tier-init3.sh")
        entry = tier.find_entry("tiny")
        base = tier.image_dir(entry)
        parser = argparse.ArgumentParser()
        tier.add_run_args(parser)
        defaults = parser.parse_args(["--vm-mib", "512", "--node0-mib", "256"])
        self.assertEqual((defaults.vcpu_cpus, defaults.vmm_cpus, defaults.pv_cpus, defaults.pv_wait,
                          defaults.gap_cap, defaults.timeout, defaults.upper_gib, defaults.run_limit),
                         ("20-27", "28-29", "30", "sleep", 2, 900, 16, 7200))
        conditions = [*"ABCDE", *tier.PV_PROMOTE, "E1", "E2"]
        grid = dict(traces=[dict(name="tiny", vm_mib=512, heavy_peak_mib=256, heavy_idx="0")],
                    node0_ratios=[1], conditions=conditions)
        specs = tier.plan_runs(dict(grid=grid, defaults=dict(node1_full=True)))
        self.assertFalse(specs[0]["node1_full"])
        self.assertTrue(next(s for s in specs if s.get("pv_condition") == "C")["pv_42"])
        self.assertIsNone(tier.plan_runs(dict(grid={**grid, "conditions": ["C"]}))[1].get("pv_42"))
        pair = [dict(pv_condition=c, vm_mib=512, node0_mib=256) for c in ("C", "E2")]
        self.assertTrue(tier.plan_runs(dict(runs=pair))[0]["pv_42"])
        self.assertNotIn("pv_42", pair[0])
        observed = []
        def inspect(args, directory):
            # queue() builds real CLI argv; exercise make_job, ext4 and QEMU/daemon argv for each.
            directory.mkdir(parents=True)
            cond = args.pv_condition
            trace, commands, disk = tier.make_job(entry, dict(env=[]), directory, args.gap_cap,
                args.timeout, args.mode, heavy=[0], pv_condition=cond, pv_dir=args.pv_dir,
                pv_42=args.pv_42, balloon_set=args.balloon_set)
            self.assertEqual(trace["command_count"], len(commands))
            def job_file(name):
                return subprocess.check_output(["debugfs", "-R", "cat /" + name, disk],
                                               stderr=subprocess.DEVNULL, text=True).strip()
            names = subprocess.check_output(["debugfs", "-R", "ls -p /", disk], text=True, stderr=subprocess.DEVNULL)
            measured = cond in (None, "C", "E1", "E2")
            self.assertEqual("/pv-42/" in names, measured)
            self.assertEqual("/demote-all/" in names, cond in ("B", "C", "D", "E1", "E2", *tier.PV_PROMOTE))
            self.assertEqual("/turnend/" in names, cond == "E")
            self.assertEqual("/pv-balloon/" in names, cond in tier.PV_ELASTIC)
            if cond:
                mask = "0x500" if cond in tier.PV_PROMOTE else "0x100"
                self.assertEqual(job_file("pv-copy"), f"{int(cond in tier.PV_OFFLOAD)} {mask}")
            if cond in tier.PV_ELASTIC:
                self.assertEqual(job_file("pv-balloon"), f"1 {4096 if cond == 'E1' else -1} guest host auto")
            qemu = tier.qemu_command(args, directory, base / "rootfs.ext4", disk, directory / "upper.ext4")
            mem = [v for v in qemu if v.startswith("memory-backend-memfd,")]
            self.assertEqual(len(mem), 2 if cond else 1)
            self.assertTrue(all("prealloc=" + ("off" if cond in tier.PV_ELASTIC else "on") in v for v in mem))
            self.assertEqual(qemu[qemu.index("-m")+1], "768M" if cond else "512M")
            control = tier.qmp_socket(directory).with_suffix(".ctl")
            daemon = tier.daemon_command(args, directory, ["example-map"], control) if cond in tier.PV_OFFLOAD else []
            if daemon:
                self.assertEqual("--control" in daemon, cond in tier.PV_ELASTIC)
                self.assertEqual("--account-ms" in daemon, measured)
                self.assertEqual(daemon[daemon.index("--engine")+1], "cpu" if cond == "D" else "dsa")
            disk.unlink()
            observed.append(dict(condition=cond, tag=tier.condition(args), qemu=qemu, daemon=daemon))
            return dict(completed=True, commands=commands)
        plan_path = self.root / "plan.json"
        tier.sb.save_json(plan_path, dict(out=str(self.root / "plan"), reps=1, grid=grid,
            defaults=dict(no_lock=True, node1_full=True, guest_cid=6220, pv_port=9720,
                          pv_dir=str(self.pv), kernel=str(self.kernel))))
        with patch.object(tier, "replay", inspect), patch.object(sys, "argv", ["tier.py", "queue", str(plan_path)]):
            with self.assertRaises(SystemExit) as exit_code:
                tier.main()
            self.assertEqual(exit_code.exception.code, 0)
        self.assertCountEqual([r["condition"] for r in observed], [None, *conditions])
        tier.sb.save_json(self.root / "planned-commands.json", observed)
        defaults.pv_condition = "C"
        self.assertFalse(tier.measure_memory(defaults))
        self.assertEqual(tier.node_sizes(defaults), (256, 256))
        self.assertNotIn("--account-ms", tier.daemon_command(defaults, self.root, []))
        legacy = self.root / "legacy-C"
        legacy.mkdir()
        _, _, disk = tier.make_job(entry, dict(env=[]), legacy, 2, 900, 2, pv_condition="C",
                                   pagecache_promotion=1, mapfile_promotion=1)
        files = subprocess.check_output(["debugfs", "-R", "ls -p /", disk], text=True, stderr=subprocess.DEVNULL)
        self.assertIn("/demote-all/", files)
        self.assertNotIn("/pv-42/", files)
        init = subprocess.check_output(["debugfs", "-R", "cat /init", disk], text=True, stderr=subprocess.DEVNULL)
        for knob in ("pagecache_promotion", "mapfile_promotion"):
            self.assertIn(f"echo 1 > /sys/kernel/mm/numa/{knob}", init)
        disk.unlink()
        full = dict(grid={**grid, "node0_ratios": [2]}, defaults=dict(node1_full=True))
        self.assertEqual(tier.expand_grid(full)[1]["node0_mib"], 512)
        for n0, options, sizes in ((256, [], (256, 256)), (512, ["--node1-full"], (512, 512))):
            args = parser.parse_args(["--vm-mib", "512", "--node0-mib", str(n0), "--pv-condition", "E2",
                                      "--guest-cid", "6222", "--pv-port", "9722", *options])
            self.assertEqual(tier.node_sizes(args), sizes)
            command = tier.qemu_command(args, self.root, base / "rootfs.ext4", disk, self.root / "upper.ext4")
            self.assertEqual(command[command.index("-m") + 1], f"{sum(sizes)}M")
            self.assertIn("-E2-", tier.condition(args))

    def test_copy_snapshot_excludes_copy_between_read_and_marker(self):
        req = dict(status=0, entries=3, bytes=12288, wall_ns=20, cpu_ns=9)
        # The guest read stats after two replies. A third finished before the marker arrived.
        records = [dict(req, t0_ns=t, t1_ns=t+20) for t in (10, 35)]
        records.append(dict(status=0, entries=1, bytes=4096, wall_ns=5, cpu_ns=3, t0_ns=65, t1_ns=70))
        before, after = self.tier.copy_at_guest_snapshot(records, 2)
        self.assertEqual(before, dict(requests=2, entries=6, bytes=24576, wall_ns=40, cpu_ns=18))
        self.assertEqual(after, dict(requests=1, entries=1, bytes=4096, wall_ns=5, cpu_ns=3))

    def test_kernel_printk_interleaved_with_markers(self):
        marker = self.tier.serial_marker
        self.assertEqual(marker("SWE_STEP_END 1[    3.752605] migrate_pages_batch+0xb5f\n"), "SWE_STEP_END 1")
        self.assertEqual(marker("SWE_MEM_BOUNDARY -1 ready\n"), "SWE_MEM_BOUNDARY -1 ready")
        self.assertEqual(marker("SWE_CMD_END 0 0[    4.070] stack\n"), "SWE_CMD_END 0 0")
        self.assertEqual(marker("SWE_MEM_BOUNDARY 2 post-de[    4.000] warning\n"), "")
        self.assertEqual(marker("SWE_CMD_START [    4.000] warning\n"), "")

    def test_tcg(self):
        if not CLI.tcg:
            self.skipTest("pass --tcg C/E1/E2 to boot the private module")
        tier = self.tier
        original_qemu, original_daemon = tier.qemu_command, tier.daemon_command

        def tcg(*args):
            command = original_qemu(*args)
            command = command[command.index(tier.QEMU):]
            command[1:1] = ["-accel", "tcg"]
            command[command.index("-machine")+1] = command[command.index("-machine")+1].replace(",accel=kvm", "")
            command[command.index("-cpu")+1] = "max"
            return [*BIND, *command]

        def cpu_daemon(args, directory, maps, control_path):
            # 41b predates account. The production command remains recorded by the plan test.
            command = original_daemon(args, directory, maps, control_path)
            if CLI.daemon41:
                if args.pv_condition != "C":
                    raise ValueError("41b cannot run E1/E2")
                index = command.index("--account-ms")
                del command[index:index+2]
            return command

        for cond in CLI.tcg:
            with self.subTest(condition=cond):
                i = ("C", "E1", "E2", "DRAM").index(cond)
                out = self.root / cond
                geometry = ["--node0-mib", "512"] if cond == "DRAM" else [
                    "--node0-mib", "256", "--node1-full", "--pv-condition", cond]
                argv = ["tier.py", "run", "tiny", "--vm-mib", "512", *geometry,
                        "--pv-42", "--pv-port", str(9720+i), "--guest-cid", str(6220+i),
                        "--vcpu-cpus", "20-21", "--vmm-cpus", "16-23", "--pv-cpus", "22", "--node1-dram",
                        "--kernel", str(self.kernel), "--pv-dir", str(self.pv), "--out", str(out),
                        "--upper-gib", "1", "--run-limit", "150", "--timeout", "30", "--no-lock",
                        "--headroom-mib", str(CLI.headroom_mib), "--balloon-set", CLI.balloon_set]
                with patch.object(sys, "argv", argv), patch.object(tier, "qemu_command", tcg), \
                     patch.object(tier, "daemon_command", cpu_daemon), patch.object(tier, "PV_DSA", ()):
                    tier.main()
                run = json.loads((out / "result.json").read_text())
                self.assertTrue(run["completed"])
                self.assertTrue(run["pv_42_configured"])
                self.assertEqual(run["qemu_rc"], 0)
                self.assertEqual([c["rc"] for c in run["commands"]], [0, 0])
                diagnostic = re.search(r".*(BUG:|WARNING:|Kernel panic|general protection fault|segfault at|Segmentation fault).*",
                                       (out / "serial.log").read_text())
                self.assertIsNone(diagnostic, diagnostic.group() if diagnostic else "")
                memory = run["host_memory"]
                self.assertGreater(len(memory["samples"]), 5)
                self.assertEqual([r["phase"] for r in memory["boundaries"]],
                                 ["ready", "start", "end", "post-demote", "start", "end", "post-demote", "complete"])
                self.assertEqual(set(run["host"]["maps_ready"]), {"0"})
                self.assertTrue(all(t["nice"] == 19 for t in run["host"]["vcpu_at_ready"]["threads"].values()))
                self.assertTrue(run["pinned"] and set(run["pinned"].values()) <= {20, 21})
                if cond == "DRAM":
                    self.assertEqual([b["node"] for b in memory["backends"]], [0])
                    self.assertTrue(all(r["n0_bytes"] == 512 << 20 for r in memory["boundaries"]))
                    self.assertFalse((out / "pvcopyd.cmd").exists())
                    continue
                self.assertTrue(run["pv_valid"])
                self.assertEqual(run["pvcopyd_at_guest_stats"]["requests"], run["pv_stats"]["requests"])
                for k in run["pvcopyd_at_guest_stats"]:
                    self.assertEqual(run["pvcopyd_at_guest_stats"][k] + run["pvcopyd_after_guest_stats"][k],
                                     run["pvcopyd"][k])
                self.assertEqual(len(run["demotions"]), 2)
                self.assertEqual((out / "out/bulk-knobs.txt").read_text().splitlines(),
                                 ["bulk_pages 65536", "max_entries 65536", "inflight 1"])
                self.assertTrue(all(r["n0_bytes"] > 0 and r["n1_bytes"] > 0 for r in memory["boundaries"]))
                self.assertEqual({x["node"] for x in memory["backends"]}, {0, 1})
                if not CLI.daemon41:
                    for backend in memory["backends"]:
                        rows = [a for a in memory["account"] if a["map"] in backend["maps"]]
                        self.assertTrue(rows)
                        self.assertTrue(all((a["cid"], a["dev"], a["inode"]) ==
                                            (run["guest_cid"], backend["dev"], backend["ino"]) for a in rows))
                        if cond == "C":
                            self.assertTrue(all(a["bytes"] == backend["size_bytes"] for a in rows))
                        else:
                            self.assertTrue(any(a["bytes"] < backend["size_bytes"] for a in rows))
                if cond == "C":
                    self.assertTrue(all(r["n0_bytes"] == 256 << 20 and r["n1_bytes"] == 512 << 20
                                        for r in memory["boundaries"]))
                else:
                    self.assertTrue(memory["discard"] and memory["populate"])
                    self.assertLess(memory["samples"][0]["n1_bytes"], 512 << 20)
                    self.assertEqual({r["phase"] for r in run["balloon"]},
                                     {"ready", "pre-command", "start", "end", "post-demote", "complete"})
                    with (out / "pvcopyd.jsonl").open() as f:
                        log = [json.loads(line) for line in f]
                    rule = next(r for r in log if r["kind"] == "control")
                    self.assertEqual((rule["command"], rule["cid"], rule["node"], rule["pages"], rule["status"]),
                                     ("headroom", 6220+i, 1, CLI.headroom_mib*256, "ok"))
                    sync = next(r for r in log if r["kind"] == "sync" and r["status"] == 0)
                    self.assertLess(rule["t_ns"], sync["t0_ns"])
                    host_node = sync["nodes"][1]
                    self.assertEqual((sync["nodes"][0]["flags"], host_node["flags"]), (0, 1))
                    self.assertEqual(host_node["target"],
                                     host_node["held"] + max(0, host_node["free"]-rule["pages"]))
                    post = [r for r in run["balloon"] if r["phase"] == "post-demote"]
                    self.assertTrue(all(r["n1_held"] > 0 for r in post))
                    self.assertTrue(all(r["n0_held"] == r["n0_returned"] + r["n0_pending"] for r in post))
                    methods = out / "out/balloon-set-method.txt"
                    if cond == "E1":
                        self.assertTrue(all(r["n0_held"] > 0 for r in post))
                        starts = [r for r in run["balloon"] if r["phase"] == "start"]
                        self.assertTrue(all(r["n0_target"] == r["n0_returned"] == 0 for r in starts))
                        self.assertEqual(methods.read_text().splitlines(),
                                         [f"0 {CLI.expect_setter}", f"1 {CLI.expect_setter}"])
                    else:
                        self.assertTrue(all(r["n0_held"] == r["n0_target"] == 0 for r in post))
                        self.assertFalse(methods.exists())

        if CLI.heavy and "DRAM" in CLI.tcg:
            import pvmem
            runs = pvmem.pv.load([self.root / cond for cond in CLI.tcg])
            summary = pvmem.report(runs, self.root / "analysis")
            self.assertEqual(len(summary), len(CLI.tcg))
            for row in summary:
                self.assertEqual(row["tax_reps"], 1, row["condition"])
                self.assertIsNotNone(row["heavy_tax_pct"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--preimage", type=Path, default=REPO / ".local/tier-ref/tier.py")
    p.add_argument("--pvmap", type=Path, default=HERE / "pvmap.py")
    p.add_argument("--out", required=True, type=Path, help="fresh private directory under .local")
    p.add_argument("--kernel", required=True, type=Path)
    p.add_argument("--trx", required=True, type=Path)
    p.add_argument("--daemon", required=True, type=Path)
    p.add_argument("--daemon41", action="store_true", help="omit unsupported --account-ms in the 41 C TCG fixture")
    p.add_argument("--headroom-mib", type=int, default=32)
    p.add_argument("--balloon-set", choices=("auto", "trx3", "sysfs"), default="auto")
    p.add_argument("--expect-setter", choices=("trx3", "sysfs"), default="trx3")
    p.add_argument("--tcg", nargs="+", choices=("C", "E1", "E2", "DRAM"))
    p.add_argument("--heavy", action="store_true", help="validate repeated SHA256 reads and DRAM-referenced heavy tax")
    CLI, rest = p.parse_known_args()
    CLI.out = CLI.out.resolve()
    unittest.main(argv=[__file__, *rest])
