#!/usr/bin/env python3
"""Configure/reset ONLY dsa0 through sysfs; run by the root operator.

The snapshot is saved before the first write. A failed setup attempts rollback;
if rollback fails, keep the snapshot and rerun reset after resolving the error.
"""
import argparse
import json
import os
from pathlib import Path
import sys

WQ_ATTRS = ("type", "mode", "group_id", "size", "priority", "block_on_fault",
            "max_transfer_size", "max_batch_size", "ats_disable", "prs_disable",
            "driver_name", "name")


class Config:
    def __init__(self, args):
        self.args = args
        self.root = Path(args.sysfs)
        self.device = self.root / "devices/dsa0"
        self.state = Path(args.state_file)
        self.plan = []

    def read(self, relative):
        return (self.root / relative).read_text().strip()

    def write(self, relative, value):
        value = str(value)
        self.plan.append({"path": relative, "value": value})
        if not self.args.dry_run:
            (self.root / relative).write_text(value + "\n")

    def attr(self, name, attr):
        return f"devices/{name}/{attr}"

    def check_idle(self, disabled):
        if self.read("devices/dsa0/numa_node") != "0":
            raise ValueError("dsa0 must be on NUMA 0")
        if disabled and self.read("devices/dsa0/state") != "disabled":
            raise ValueError("setup requires originally disabled dsa0")
        for i in range(8):
            name = f"wq0.{i}"
            if int(self.read(self.attr(name, "clients"))):
                raise ValueError(f"{name} has clients; stop its users first")
            if disabled and self.read(self.attr(name, "state")) != "disabled":
                raise ValueError(f"{name} is not disabled")

    def snapshot(self):
        attributes = {}
        for i in range(8):
            for attr in WQ_ATTRS:
                path = self.attr(f"wq0.{i}", attr)
                if (self.root / path).exists():
                    attributes[path] = self.read(path)
        for i in range(4):
            path = self.attr(f"engine0.{i}", "group_id")
            attributes[path] = self.read(path)
        return {"schema": 1, "device": "dsa0", "original_state": "disabled",
                "sysfs": str(self.root.resolve()), "attributes": attributes,
                "wqs": self.args.wqs, "engines": self.args.engines}

    def save(self, snapshot):
        # Exclusive creation prevents losing the only copy of the original state.
        with self.state.open("x") as f:
            os.chmod(self.state, 0o600)
            json.dump(snapshot, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())

    def setup(self):
        self.check_idle(disabled=True)
        if self.state.exists():
            raise ValueError("state file already exists; reset that session first")
        if self.read("devices/dsa0/pasid_enabled") != "1":
            raise ValueError("SVA/PASID is required")
        if self.args.wqs * self.args.size > int(self.read("devices/dsa0/max_work_queues_size")):
            raise ValueError("sum of WQ sizes exceeds device capacity")
        if int(self.read("devices/dsa0/max_batch_size")) < 1024:
            raise ValueError("device max_batch_size < 1024")
        if int(self.read("devices/dsa0/max_transfer_size")) < 2**30:
            raise ValueError("device max_transfer_size < 1 GiB")
        snapshot = self.snapshot()
        if not self.args.dry_run:
            self.save(snapshot)
        try:
            # Clear old assignments so precisely one group (0) is used.
            for i in range(8):
                self.write(self.attr(f"wq0.{i}", "size"), 0)
                self.write(self.attr(f"wq0.{i}", "group_id"), -1)
            for i in range(4):
                self.write(self.attr(f"engine0.{i}", "group_id"), 0 if i < self.args.engines else -1)
            for i in range(self.args.wqs):
                name = f"wq0.{i}"
                values = {"type": "user", "mode": "dedicated", "group_id": 0,
                          "size": self.args.size, "priority": self.args.priority,
                          "block_on_fault": self.args.bof, "max_transfer_size": 2**30,
                          "max_batch_size": 1024, "ats_disable": 0,
                          "prs_disable": 0, "driver_name": "user", "name": f"dsa31e-{i}"}
                for attr, value in values.items():
                    path = self.attr(name, attr)
                    if (self.root / path).exists():
                        self.write(path, value)
            self.write("drivers/idxd/bind", "dsa0")
            for i in range(self.args.wqs):
                self.write("drivers/user/bind", f"wq0.{i}")
            if not self.args.dry_run:
                if self.read("devices/dsa0/state") != "enabled":
                    raise ValueError("device enable did not take effect")
                for i in range(self.args.wqs):
                    if self.read(self.attr(f"wq0.{i}", "state")) != "enabled":
                        raise ValueError("WQ enable did not take effect")
        except Exception:
            if not self.args.dry_run:
                try:
                    self.reset(snapshot)
                except Exception as error:
                    print(f"rollback incomplete: {error}; keep {self.state}", file=sys.stderr)
            raise

    def reset(self, snapshot=None):
        if snapshot is None:
            snapshot = json.loads(self.state.read_text())
        if (snapshot.get("schema") != 1 or snapshot.get("device") != "dsa0" or
                snapshot.get("original_state") != "disabled" or
                snapshot.get("sysfs") != str(self.root.resolve())):
            raise ValueError("invalid snapshot identity")
        allowed = {self.attr(f"wq0.{i}", attr) for i in range(8) for attr in WQ_ATTRS}
        allowed |= {self.attr(f"engine0.{i}", "group_id") for i in range(4)}
        if set(snapshot["attributes"]) - allowed:
            raise ValueError("snapshot contains paths outside dsa0")
        self.check_idle(disabled=False)
        for i in reversed(range(8)):
            name = f"wq0.{i}"
            if self.read(self.attr(name, "state")) == "enabled":
                if i >= snapshot["wqs"] or self.read(self.attr(name, "name")) != f"dsa31e-{i}":
                    raise ValueError(f"{name} is enabled by another session")
                self.write("drivers/user/unbind", name)
        if self.read("devices/dsa0/state") == "enabled":
            self.write("drivers/idxd/unbind", "dsa0")
        # Release all sizes first; otherwise restoring a previous large queue can
        # temporarily exceed the device's shared WQ capacity.
        for i in range(8):
            self.write(self.attr(f"wq0.{i}", "size"), 0)
        for path, value in snapshot["attributes"].items():
            if self.args.dry_run or self.read(path) != value:
                self.write(path, value)
        if not self.args.dry_run:
            if self.read("devices/dsa0/state") != "disabled":
                raise ValueError("device did not return to disabled state")
            for path, value in snapshot["attributes"].items():
                if self.read(path) != value:
                    raise ValueError(f"restore mismatch: {path}")
            self.state.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "reset"))
    parser.add_argument("--wqs", type=int, choices=range(1, 5), default=1)
    parser.add_argument("--engines", type=int, choices=(1, 4), default=4)
    parser.add_argument("--size", type=int, default=32)
    parser.add_argument("--priority", type=int, choices=range(1, 16), default=10)
    parser.add_argument("--bof", type=int, choices=(0, 1), default=1)
    parser.add_argument("--state-file", default=str(Path(__file__).with_name("dsa0-state.json")))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--sysfs", default="/sys/bus/dsa", help="fixture root for tests only")
    args = parser.parse_args()
    if not 1 <= args.size <= 128:
        parser.error("--size must be in 1..128")
    if not args.dry_run and Path(args.sysfs) == Path("/sys/bus/dsa") and os.geteuid() != 0:
        parser.error("real sysfs writes require root operator; use --dry-run here")
    config = Config(args)
    try:
        getattr(config, args.action)()
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"ok": False, "error": str(error), "writes": config.plan}))
        return 1
    print(json.dumps({"ok": True, "dry_run": args.dry_run, "device": "dsa0",
                      "action": args.action, "writes": config.plan}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
