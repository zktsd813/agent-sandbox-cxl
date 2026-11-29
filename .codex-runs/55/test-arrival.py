"""Exercise arrival options at both real process-launch entry points without devices."""
import importlib.util
import os
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "implementation/virtual_machine"))
import e2_host

spec = importlib.util.spec_from_file_location("arrival_replay", REPO / "harness/trace-replay/experiment.py")
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)
OPTIONS = {"FC_E2_FULL_INVALIDATE": "1", "FC_E2_SYNC_RETIRE": "1"}


class ArrivalOptions(unittest.TestCase):
    def test_worker_forwards_only_explicit_arrival_options(self):
        class Launched(Exception):
            pass
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            worker = object.__new__(e2_host.Worker)
            worker.host = SimpleNamespace(memory="dram", dram_overcommit=False,
                                          sparse=False, bundle=directory)
            worker.fd = None
            worker.rootfs = None
            worker.sparse_dram = False
            worker.directory = directory
            worker.api_sock = directory / "api.sock"
            with patch.dict(os.environ, dict(OPTIONS, FC_EPT_PHYS="unrelated")), \
                 patch.object(e2_host.subprocess, "Popen") as launch, \
                 patch.object(e2_host, "wait_socket", side_effect=Launched):
                with self.assertRaises(Launched):
                    worker.start(0, True)
            env = launch.call_args.kwargs["env"]
            for name, value in OPTIONS.items():
                self.assertEqual(env[name], value)
            self.assertNotIn("FC_EPT_PHYS", env)

    def test_controller_forwards_modes_to_both_hosts(self):
        launches = []
        class Launched(Exception):
            pass
        class Host:
            def __init__(self, argv, log):
                launches.append(argv)
                if len(launches) == 2:
                    raise Launched
            def close(self):
                pass
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, dict(OPTIONS, FC_EPT_PHYS="unrelated")), \
             patch.object(replay, "FCHost", Host):
            with self.assertRaises(Launched):
                replay.fc_experiment(["--stage", "two-host", "--bundle", tmp,
                                      "--out", tmp, "--peer-bundle", tmp,
                                      "--peer-out", tmp, "--idle-seconds", "0", "--engine", "cpu"])
        self.assertEqual(len(launches), 2)
        for argv in launches:
            args = shlex.split(argv[-1]) if "ssh" in argv else argv
            for name, value in OPTIONS.items():
                self.assertIn(name + "=" + value, args)
            self.assertNotIn("FC_EPT_PHYS=unrelated", args)


if __name__ == "__main__":
    unittest.main()
