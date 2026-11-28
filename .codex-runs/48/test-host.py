"""Exercise host CPU selection and the two-host DAX lifecycle using ordinary files."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"implementation/virtual_machine"))
import e2_lanes as lanes
from e2_cpus import cpu_ids, select


class HostTest(unittest.TestCase):
    def test_online_numa0_only(self):
        node = cpu_ids("0-31,64-95")
        for online in ("0-63", "0-127"):
            up = cpu_ids(online)
            for request in ("", "9-15,73-79"):
                chosen = cpu_ids(select(node, up, up, request))
                self.assertEqual(chosen, (cpu_ids(request) if request else node) & up)
            with self.assertRaises(ValueError):
                select(node, up, up, "9,32")
            with self.assertRaises(ValueError):
                select(node, up, {3}, "9")
        with self.assertRaises(ValueError):
            select(node, cpu_ids("0-63"), node, "73-79")

    def test_lanes(self):
        base = 0x3900000000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dax, mem = root/"dax", root/"memory"
            mem.mkdir()
            (mem/"auto_online_blocks").write_text("offline")
            (mem/"block_size_bytes").write_text("80000000")
            for driver in ("kmem", "device_dax"):
                (dax/"drivers"/driver).mkdir(parents=True)
            original_write = Path.write_text
            def bind(name, driver):
                d = dax/"devices"/name
                (d/"driver").unlink(missing_ok=True)
                (d/"driver").symlink_to(dax/"drivers"/driver)
                state = mem/f"memory{lanes.number(d/'resource')//lanes.LANE}"/"state"
                if driver == "kmem":
                    state.parent.mkdir(exist_ok=True)
                    original_write(state, "offline")
                else:
                    state.unlink(missing_ok=True)
            for i in range(13):
                name = f"dax{33+i}.0"
                d = dax/"devices"/name
                m = d/"mapping0"
                m.mkdir(parents=True)
                start = base + i*lanes.LANE
                for path, value in ((d/"resource", start), (d/"size", lanes.LANE), (m/"start", start),
                                    (m/"end", start+lanes.LANE-1), (m/"page_offset", 0)):
                    path.write_text(hex(value))
                (d/"align").write_text(str(4096 if i<6 else 2<<20))
                bind(name, "device_dax" if i<6 else "kmem")
            def write(path, value):
                if path.name == "unbind":
                    (dax/"devices"/value/"driver").unlink()
                elif path.name == "bind":
                    bind(value, path.parent.name)
                else:
                    return original_write(path, value)
            def run(argv, **kwargs):
                if argv[0] == "fuser":
                    return subprocess.CompletedProcess(argv, 1, b"", b"")
                self.assertEqual(argv[0:2], ["daxctl", "reconfigure-device"])
                bind(argv[-1], "kmem" if "--no-online" in argv else "device_dax")
            state = root/"state.json"
            with (patch.object(lanes, "DAX", dax), patch.object(lanes, "MEM", mem), patch.object(lanes, "MODULES", root),
                  patch.object(Path, "write_text", write), patch.object(Path, "is_char_device", return_value=True),
                  patch.object(lanes.subprocess, "run", run)):
                block = mem/f"memory{base//lanes.LANE + 12}"/"state"
                block.write_text("online")
                with self.assertRaisesRegex(ValueError, "online memory"):
                    lanes.snapshot(base, 23808, state)
                self.assertFalse(state.exists())
                block.write_text("offline")
                before = lanes.snapshot(base, 23808, state)
                self.assertEqual(len(before), 13)
                self.assertEqual(json.loads(state.read_text()), before)
                def action(name):
                    with patch.object(sys, "argv", ["e2_lanes.py", name, str(state)]):
                        lanes.main()
                # Restore an interrupted preparation, then run the full lifecycle.
                lanes.configure(before[-1], "device_dax", 4096)
                action("restore")
                action("prepare")
                for r in before:
                    live = lanes.inspect(r["name"])
                    self.assertEqual((live["start"], live["align"], live["driver"]), (r["start"],4096,"device_dax"))
                action("restore")
                action("restore")
                self.assertEqual([lanes.inspect(r["name"]) for r in before], before)


if __name__ == "__main__":
    unittest.main()
