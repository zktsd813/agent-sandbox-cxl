#!/usr/bin/env python3
"""Device-free ABI, CLI, fake completion, TCP protocol, and sysfs-plan tests.
No result in this file demonstrates DSA or noncoherent CXL behavior.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
BIN = ROOT / "dsa-bench"
spec = importlib.util.spec_from_file_location("configure", ROOT / "configure.py")
configure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(configure)


def run(*args, ok=True):
    p = subprocess.run([str(BIN), *map(str, args)], capture_output=True, text=True, timeout=15)
    if (p.returncode == 0) != ok:
        raise AssertionError((p.returncode, p.stdout, p.stderr))
    return [json.loads(line) for line in p.stdout.splitlines()]


class BenchTests(unittest.TestCase):
    def test_uapi_wire_and_batch_padding(self):
        self.assertTrue(run("--selftest")[0]["passed"])

    def test_all_copy_paths_and_directions(self):
        for op in ("memmove", "batch", "memcpy", "nt"):
            for direction in ("d2d", "d2c", "c2d"):
                for dram in ("anon", "memfd"):
                    with self.subTest(op=op, direction=direction, dram=dram):
                        rows = run("--fake", "--op", op, "--direction", direction,
                                   "--dram", dram, "--repeat", 1, "--verify")
                        self.assertTrue(rows[0]["fake"])
                        self.assertEqual(rows[0]["verified"], 1)
                        self.assertGreater(rows[0]["wall_ns"], 0)

    def test_parallel_nt_accounts_worker_cpu(self):
        row = run("--fake", "--op", "nt", "--threads", 4,
                  "--repeat", 1, "--verify")[0]
        self.assertGreater(row["worker_cpu_ns"], 0)
        self.assertGreaterEqual(row["process_cpu_ns"], row["worker_cpu_ns"])
        self.assertEqual(row["verified"], 1)

    def test_cache_operations_preserve_bytes(self):
        for op in ("flush", "clwb", "clflushopt"):
            for state in ("cold", "warm", "dirty"):
                for direction in ("d2c", "c2d", "d2d"):
                    row = run("--fake", "--op", op, "--direction", direction,
                              "--cache-state", state, "--verify", "--repeat", 1)[0]
                    self.assertEqual(row["verified"], 1)
        row = run("--fake", "--op", "flush", "--flush", "retain", "--legacy-retain",
                  "--verify", "--repeat", 1)[0]
        self.assertEqual(row["flush"], "retain")

    def test_multiple_waves_and_short_batch(self):
        row = run("--fake", "--op", "batch", "--batch", 3, "--chunks", 16,
                  "--wq", "/dev/dsa/wq0.0", "--wq", "/dev/dsa/wq0.1",
                  "--wq", "/dev/dsa/wq0.2", "--wq", "/dev/dsa/wq0.3",
                  "--bof", 1, "--cc", 1, "--verify", "--repeat", 1)[0]
        self.assertEqual(row["submissions"], 6)
        self.assertEqual(row["batch_actual_min"], 2)
        self.assertEqual(row["batch_actual_max"], 3)
        self.assertEqual(row["payload_descriptors"], 16)
        self.assertEqual(row["padded_noops"], 1)
        self.assertEqual(row["wqs_used"], 4)
        self.assertEqual(row["verified"], 1)

    def test_memmove_four_wqs(self):
        args = ["--fake", "--chunks", 16, "--verify", "--repeat", 1]
        for i in range(4):
            args += ["--wq", f"/dev/dsa/wq0.{i}"]
        row = run(*args)[0]
        self.assertEqual(row["wqs_used"], 4)
        self.assertEqual(row["payload_descriptors"], 4)
        self.assertEqual(row["verified"], 1)

    def test_fault_status_is_not_success(self):
        row = run("--fake", "--fake-status", 3, "--repeat", 1, ok=False)[0]
        self.assertIn("status=0x03", row["message"])
        row = run("--fake", "--fake-timeout", "--timeout-ms", 1, ok=False)[0]
        self.assertIn("no fallback", row["message"])

    def test_invalid_arguments_rejected_before_devices(self):
        for args in (("--chunks", 0), ("--chunks", 513), ("--batch", 1),
                     ("--direction", "wrong"), ("--offset", 1), ("--offset", -1),
                     ("--wq", "/dev/dsa/wq2.0"), ("--cpus", "32"),
                     ("--cpus", "24,24"), ("--cpus", "24,,25"),
                     ("--threads", 3), ("--cc", 2), ("--bof", 2),
                     ("--flush", "retain"), ("--fake-status", 3),
                     ("--probe", "a", "--cc", 1), ("--port", 0),
                     ("--wq", "/dev/dsa/wq0.0", "--wq", "/dev/dsa/wq0.0")):
            with self.subTest(args=args):
                self.assertEqual(run(*args, ok=False)[0]["kind"], "error")

    def test_probe_control_protocol_all_cases(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            backing = Path(temp) / "shared"
            with backing.open("wb") as f:
                f.truncate(2 * 1024 * 1024)
            for inv in (0, 1):
                for dirty in (0, 1):
                    # Readiness is the flushed stderr listen receipt, no sleep race.
                    with socket.socket() as s:
                        s.bind(("127.0.0.1", 0))
                        port = s.getsockname()[1]
                    common = ["--fake", "--fake-file", str(backing), "--port", str(port),
                              "--invalidate", str(inv), "--dirty", str(dirty), "--timeout-ms", "3000"]
                    a = subprocess.Popen([str(BIN), "--probe", "a", *common],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    try:
                        ready = a.stderr.readline()
                        self.assertIn("listening", ready)
                        b = run("--probe", "b", *common)[0]
                        stdout, stderr = a.communicate(timeout=10)
                        self.assertEqual(a.returncode, 0, (stdout, stderr))
                        self.assertTrue(b["fake"])
                        self.assertEqual(b["after_a_writeback_bad"], 0)
                        self.assertEqual(json.loads(stdout)["after_a_writeback_bad"], 0)
                    finally:
                        if a.poll() is None:
                            a.kill()
                            a.communicate()


class ConfigTests(unittest.TestCase):
    def fixture(self, temp):
        root = Path(temp) / "sysfs"
        def put(path, value):
            p = root / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(value) + "\n")
        for key, value in {"numa_node": 0, "state": "disabled", "pasid_enabled": 1,
                           "max_work_queues_size": 128, "max_batch_size": 1024,
                           "max_transfer_size": 2**31}.items():
            put(f"devices/dsa0/{key}", value)
        for i in range(8):
            values = dict.fromkeys(configure.WQ_ATTRS, "0")
            values.update(state="disabled", clients=0, type="none", mode="shared",
                          group_id=-1, name="", driver_name="")
            for key, value in values.items():
                put(f"devices/wq0.{i}/{key}", value)
        for i in range(4):
            put(f"devices/engine0.{i}/group_id", -1)
        return root, put

    def args(self, root, temp, **kw):
        values = dict(sysfs=str(root), state_file=str(Path(temp) / "state.json"),
                      dry_run=True, wqs=4, engines=4, size=32, priority=10, bof=1)
        values.update(kw)
        return argparse.Namespace(**values)

    def test_one_group_and_capacity_preflight(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            root, _ = self.fixture(temp)
            config = configure.Config(self.args(root, temp))
            before = {p: p.read_text() for p in root.rglob("*") if p.is_file()}
            config.setup()
            self.assertEqual(config.plan[-1], {"path": "drivers/user/bind", "value": "wq0.3"})
            self.assertFalse(any("dsa2" in w["path"] or "engine2" in w["path"] for w in config.plan))
            self.assertEqual(before, {p: p.read_text() for p in before})
            config = configure.Config(self.args(root, temp, size=33))
            with self.assertRaisesRegex(ValueError, "capacity"):
                config.setup()
            self.assertFalse(config.plan)

    def test_setup_reset_restores_fixture(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            root, put = self.fixture(temp)
            config = configure.Config(self.args(root, temp, dry_run=False))
            original = config.snapshot()["attributes"]
            actual_write = config.write
            # Emulate ONLY the kernel bind/unbind state transitions in this fixture.
            def write(path, value):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                actual_write(path, value)
                if path.startswith("drivers/"):
                    put(f"devices/{value}/state", "enabled" if path.endswith("/bind") else "disabled")
            config.write = write
            config.setup()
            self.assertTrue(config.state.exists())
            config.reset()
            self.assertFalse(config.state.exists())
            self.assertEqual(config.read("devices/dsa0/state"), "disabled")
            for path, value in original.items():
                self.assertEqual(config.read(path), value)

    def test_busy_or_wrong_numa_refused(self):
        for path, value in (("devices/dsa0/numa_node", 1),
                            ("devices/wq0.0/clients", 1),
                            ("devices/dsa0/state", "enabled")):
            with tempfile.TemporaryDirectory(dir=ROOT) as temp:
                root, put = self.fixture(temp)
                put(path, value)
                config = configure.Config(self.args(root, temp))
                with self.assertRaises(ValueError):
                    config.setup()
                self.assertFalse(config.plan)


if __name__ == "__main__":
    unittest.main(verbosity=2)
