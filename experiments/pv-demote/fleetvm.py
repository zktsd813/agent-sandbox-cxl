#!/usr/bin/env python3
"""Replay one timestamped SWE trace per VM, with a common guest-ready start barrier."""
import argparse
import array
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
import random
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "implementation/virtual_machine"))
from e2_cpus import cpus as host_cpus

BIG = Path(os.environ.get("E2_BUILD_ROOT", "/Serverless/agent-sandbox-cxl/wt48/48"))
LATEST = Path("/home/ijkim/agent-sandbox-cxl-latest")
LOCKS = LATEST / ".codex-runs"
SOURCE = ROOT.parent / "44/.local/tier44-live/experiments/tier-ratio"
TIER = BIG / "stage/experiments/tier-ratio/tier.py"
INVENTORY = LATEST / "experiments/tier-ratio/plans/pv40-traces.json"
PV40 = LATEST / "experiments/tier-ratio/.local/runs/pv40"
# These core-trace SWE images survived the host cleanup; their measured Docker sessions
# used 3.8--14 core-seconds across 38--44 commands. The paired tax uses fresh fleet DRAM runs.
LIGHT = ("laravel__framework-52680", "fluent__fluentd-4655",
         "jordansissel__fpm-1850", "phpoffice__phpspreadsheet-3659")
KERNEL = BIG / "out/bzImage"
CONDITIONS = ("DRAM", "E2", "E2-hm1", "E2-mov", "E2-noscan")
HANDOFF = ("E2-hm1",)
sys.dont_write_bytecode = True


def save(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def control(path, request, fds=()):
    line = json.dumps(request).encode() + b"\n"
    rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))] if fds else []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(90)
        sock.connect(str(path))
        sent = sock.sendmsg([line], rights)
        if sent < len(line):
            # Never send a zero-length tail: the daemon may already have replied and closed,
            # and send(2) of 0 bytes on a closed peer raises EPIPE.
            sock.sendall(line[sent:])
        with sock.makefile("rb") as stream:
            row = json.loads(stream.readline())
    if not row["ok"]:
        raise ValueError(f"{request['op']}: {row['error']} {row['message']}")
    return row


class SharedRegistration:
    """A stopped QEMU's FlatView and its writable memfds, until the drain ack."""

    def __init__(self, args, directory, maps, backends):
        self.path = args.shared_control
        self.vm = str(args.guest_cid)
        self.directory = directory
        self.log = args.shared_log or self.path.parent / "pvcopyd.jsonl"
        self.offset = self.log.stat().st_size
        self.returncode = None
        with contextlib.ExitStack() as stack:
            files = {p: stack.enter_context(open(p, "r+b", buffering=0)) for p in backends}
            indices = {p: i for i, p in enumerate(files)}
            regions = []
            for entry in maps:
                gpa, size, path, offset = entry.split(":")
                regions.append(dict(gpa=int(gpa, 0), size=int(size, 0), fd_offset=int(offset, 0),
                                    node=int(backends[path].removeprefix("m")), fd=indices[path], backing="memfd"))
            control(self.path, dict(op="register", vm=self.vm, regions=regions,
                    guest=dict(transport="vsock", cid=args.guest_cid, port=args.pv_port),
                    policy=dict(headroom_pages=args.headroom_mib * 256)), [f.fileno() for f in files.values()])

    def unregister(self):
        result = control(self.path, dict(op="unregister", vm=self.vm))
        save(self.directory / "daemon-stats.json", result["stats"])
        # The total row is flushed before the ack, including when other VMs are still writing.
        with self.log.open("rb") as src, (self.directory / "pvcopyd.jsonl").open("wb") as dst:
            src.seek(self.offset)
            for line in src:
                row = json.loads(line)
                if row.get("vm") == self.vm:
                    dst.write(line)
                    if row["kind"] == "total":
                        self.returncode = 0
                        return
        raise RuntimeError(f"missing drained COPY totals for {self.vm}")


def wait_epoch(args, directory, process, phase):
    barrier = args.fleet_epoch if phase == "fleet" else args.fleet_epoch.with_name(f"epoch-{phase}")
    ready = time.monotonic_ns()
    save(directory / f"{phase}-ready.json", dict(t_ns=ready))
    while not barrier.exists():
        if process.poll() is not None or time.monotonic_ns() - ready > args.run_limit * 1e9:
            raise RuntimeError("fleet start barrier expired")
        time.sleep(.05)
    epoch = int(barrier.read_text())
    target = epoch + round(args.fleet_offset * 1e9) if phase == "fleet" else epoch
    time.sleep(max(0, (target - time.monotonic_ns()) / 1e9))
    return ready, target


def release_guest(args, directory, process, demote=False):
    ready, target = wait_epoch(args, directory, process, "demote" if demote else "fleet")
    process.stdin.write("go\n")
    process.stdin.flush()
    actual = time.monotonic_ns()
    save(directory / ("demote-release.json" if demote else "release.json"), dict(ready_ns=ready, planned_ns=target,
                                         actual_ns=actual, late_ns=max(0, actual-target)))


def stage_tier(need_tiny=False):
    """Only the private checkout is writable. Prepared rootfs and traces are read in place."""
    dest = TIER.parent
    dest.mkdir(parents=True, exist_ok=True)
    cache = BIG / "tier-cache"
    cache.mkdir(parents=True, exist_ok=True)
    with (cache / "stage.lock").open("a") as staging:
        fcntl.flock(staging, fcntl.LOCK_EX)
        local = dest / ".local"
        if not local.exists():
            local.symlink_to(cache)
        for link, target in ((dest.parent / "contention", ROOT / "experiments/contention"),
                             (local / "images", SOURCE / ".local/images"),
                             (local / "traces", SOURCE / ".local/traces")):
            if not link.exists():
                link.symlink_to(target.resolve())
        # Build against the published 42/44 preimage. Publish the complete file atomically.
        with tempfile.TemporaryDirectory(dir=dest) as scratch:
            staged = Path(scratch) / "tier.py"
            shutil.copy2(ROOT.parent / "44/.local/tier-ref/tier.py", staged)
            for series in (42, 44, 47):
                subprocess.run(["patch", "-s", "--fuzz=0", staged, HERE / f"tier-ratio-{series}.patch"], check=True)
            staged.replace(TIER)
        for src in (SOURCE / ".local").glob("overlay-initrd.*"):
            if not (local / src.name).exists():
                shutil.copy2(src, local / src.name)
        extra = json.loads((SOURCE / "candidates-extra.json").read_text())
        tiny = cache / "tiny-fixture"
        if need_tiny and not (tiny / "tiny.json").is_file():
            from test_tier42 import make_input
            with tempfile.TemporaryDirectory(dir=cache) as scratch:
                build = Path(scratch) / "fixture"
                make_input(SimpleNamespace(LOCAL=build, HERE=build, sb=read_tier(TIER).sb), True)
                build.rename(tiny)
        if (tiny / "tiny.json").is_file():
            trace = json.loads((tiny / "tiny.json").read_text())
            commands = [m["extra"]["actions"][0] for m in trace["messages"] if m["role"] == "assistant"]
            # Identical GPAs now hold VM-specific bytes, checked again after demotion.
            pattern = 'B=/microvm/busybox; id=$($B cat /proc/sys/kernel/random/boot_id); '
            generate = '$B yes "$id" | $B head -c 8388608'
            commands[0]["command"] = (pattern + commands[0]["command"] + " && " + generate + " > /job/pattern-id"
                                      + " && $B sha256sum /job/pattern-id > /job/out/pattern-id.sha256")
            commands[1]["command"] = pattern + generate + " | $B cmp - /job/pattern-id && " + commands[1]["command"]
            save(local / "tiny-47c.json", trace)
            extra["traces"].append(dict(name="tiny", trace=str(local / "tiny-47c.json"), image_key=str(tiny / "images/tiny")))
        save(dest / "candidates-extra.json", extra)


def read_tier(path):
    os.environ["PV_DEMOTE_DIR"] = str(HERE)
    spec = importlib.util.spec_from_file_location("fleet_tier", path)
    tier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tier)
    return tier


def catalog(tier, names, prepared_only):
    from pvreport import command_cpu
    sizes = json.loads(INVENTORY.read_text())
    traces = {}
    for name in names:
        try:
            entry = tier.find_entry(name)
            trace = tier.trace_path(entry).resolve()
        except (KeyError, FileNotFoundError):
            if prepared_only:
                continue
            raise
        image = tier.image_dir(entry).resolve()
        if not (image / "rootfs.ext4").is_file() or not (image / "image.json").is_file():
            if prepared_only:
                continue
            raise FileNotFoundError(f"{name}: {image}/rootfs.ext4")
        ref = PV40 / name / "dram-r0/result.json"
        cpus, mismatches = [], None
        if ref.is_file():
            result = json.loads(ref.read_text())
            hz = result.get("guest_clock_hz") or 100
            cpus = [command_cpu(c, hz) for c in result["commands"]]
            mismatches = sum(c.get("expected_rc") not in (None,c["rc"]) for c in result["commands"])
        replay = tier.sb.replay.load_trace(str(trace))
        traces[name] = dict(name=name, trace=str(trace), image=str(image / "rootfs.ext4"),
                            image_digest=json.loads((image / "image.json").read_text()).get("repo_digest"),
                            trace_sha256=replay["sha256"], command_count=replay["command_count"],
                            vm_mib=sizes.get(name, entry.get("memory_mib",512)), pv40_reference=str(ref) if cpus else None,
                            reference_commands=len(cpus) if cpus else entry.get("commands"),
                            heavy_commands=sum(v >= 1 for v in cpus) if cpus else None,
                            reference_cpu_s=round(sum(cpus),3) if cpus else entry.get("docker_cpu_time_s"),
                            pv40_rc_mismatches=mismatches, source="pv40 DRAM" if cpus else "core-trace / Docker" if name in LIGHT else "fixture")
    return traces


def plan(args, tier):
    sizes = json.loads(INVENTORY.read_text())
    # ci-retool40 is the sole non-SWE workload in the pv40 set.
    names = args.traces.split(",") if args.traces else [*(n for n in sizes if n != "ci-retool40"), *LIGHT]
    entries = catalog(tier, dict.fromkeys(names), prepared_only=not args.traces)
    if not entries:
        raise ValueError("no prepared trace and rootfs pairs available")
    rng = random.Random(args.seed)
    if not args.traces:
        heavy = [n for n in entries if entries[n]["heavy_commands"]]
        light = [n for n in entries if n not in heavy]
        rng.shuffle(heavy)
        # Keep the K=1 hugo populate comparison, then prefer past RC-matched heavy sessions.
        heavy.sort(key=lambda n:(n != "gohugoio__hugo-12579", bool(entries[n]["pv40_rc_mismatches"])))
        rng.shuffle(light)
        if heavy and light:
            names = [group[i % len(group)] for i in range(args.k) for group in (heavy, light)]
        else:
            names = heavy or light
    cpus = tier.cpu_ids(args.cpus)
    vms = []
    for i in range(args.k):
        vm = entries[names[i % len(names)]].copy()
        total = args.vm_mib or vm["vm_mib"]
        if args.mode == "dram":
            cxl = 0
        elif args.node0_fixed_mib:
            # Design layout: small DRAM node 0 sized for the heavy step, the rest is elastic CXL node 1.
            cxl = total - min(args.node0_fixed_mib, total - 512)
        else:
            cxl = args.cxl_mib
        if total <= cxl or total < 128 or (cxl and min(total-cxl, cxl) < 64):
            raise ValueError(f"{vm['name']}: invalid guest node sizes {total-cxl}+{cxl} MiB")
        if args.pinned:
            affinity = ",".join(str(cpus[(i*args.vcpus+j) % len(cpus)]) for j in range(args.vcpus))
        else:
            affinity = args.cpus
        vm.update(slot=i, cid=args.cid+i, port=args.port+i, directory=f"vm-{i:02d}", vm_mib=total,
                  node0_mib=total-cxl, node1_mib=cxl, vcpu_cpus=affinity,
                  offset_s=round(rng.uniform(0, args.stagger_s), 6) if i else 0,
                  engine=("none" if args.mode == "dram" else "cpu" if args.tcg or
                          (args.mode == "legacy" and i) else "dsa"))
        vms.append(vm)
    return vms, entries


def workload_key(options, vms):
    bundle = tuple((v["trace_sha256"], v["image"], v.get("image_digest"), v["vm_mib"], v["vcpu_cpus"],
                    v["offset_s"], v.get("gap_cap_s", options["gap_cap"])) for v in vms)
    settings = tuple(options.get(k) for k in ("cpus", "vcpus", "tcg", "pinned", "seed", "gap_cap", "cxl_mib",
                                              "max_commands", "align_first_demote", "timeout", "upper_gib"))
    return bundle, settings


def reserve_handoff(path, cid, pages):
    """Keep the full slow-tier allocation available while simultaneous m0 transfers run."""
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pool = json.loads(path.read_text())
        owners = pool["reserved_kib"]
        if pages:
            demand = 4 * pages
            if cid in owners or sum(owners.values()) + demand > pool["limit_kib"]:
                raise ValueError(f"node 2 hand-off capacity exceeded: VM {cid} needs {demand} KiB, pool {pool}")
            owners[cid] = demand
        else:
            del owners[cid]
        save(path, pool)


def select_handoffs(args, manifest):
    """Use the corresponding DRAM VM's measured CPU, including slots with no heavy commands."""
    import pvreport
    from pvmem import replay_issue
    candidates = ([args.dram_reference / "manifest.json"] if args.dram_reference else
                  sorted(args.out.parent.glob("*/manifest.json")))
    matches = []
    for path in candidates:
        ref = json.loads(path.read_text())
        if (ref.get("state") == "complete" and ref["options"].get("condition") == "DRAM" and
                all(ref[k] == manifest[k] for k in ("kernel_sha256", "tier_sha256", "host")) and
                workload_key(ref["options"], ref["vms"]) == workload_key(manifest["options"], manifest["vms"])):
            matches.append(path)
    if len(matches) != 1:
        raise ValueError("one matching completed DRAM fleet is required; specify --dram-reference DIRECTORY")
    for vm in manifest["vms"]:
        run, = pvreport.load([matches[0].parent / vm["directory"] / "result.json"])
        issue = replay_issue(run, check_rc=False)
        if (issue or not run["completed"] or run["qemu_rc"] or not run["pv_42_configured"] or
                not pvreport.is_dram(run) or run["trace_sha256"] != vm["trace_sha256"] or run["image"] != vm["image_digest"]):
            raise ValueError(f"{vm['directory']}: invalid DRAM reference: {issue}")
        vm["heavy_idx"] = [c["idx"] for c in run["commands"] if pvreport.command_cpu(c, run["hz"]) >= 1]
        if args.align_handoff and not vm["heavy_idx"]:
            raise ValueError("the TCG hand-off barrier requires a selected command in every VM")
    manifest["dram_reference"] = str(matches[0].resolve())


def sample(pids, seen, tier, shared, sock, backends, legacy, on_cxl, physical=False):
    # /proc/PID/stat includes vCPUs. Keep final observations of exited tasks across samples.
    t = time.monotonic_ns()
    mapped = {"0": 0, "2": 0}
    for role, pid in pids:
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if pids[role,pid] not in (None,fields[19]):
            continue  # a recycled PID no longer belongs to this run
        pids[role,pid] = fields[19]
        seen[role,pid,fields[19]] = role, int(fields[11]) + int(fields[12])
        if role == "qemu":
            if physical:
                pages = tier.numa_maps(pid)
                for node in mapped:
                    mapped[node] += pages.get(node, 0)
            for tid, v in tier.vcpu_snapshot(pid, all_tasks=True)["threads"].items():
                vcpu = v["comm"].startswith("CPU ") and v["comm"].endswith(("/KVM","/TCG"))
                seen["task",int(tid),v["start_ticks"]] = ("vcpu" if vcpu else "qemu_other",
                                                          v["user_ticks"] + v["sys_ticks"])
    totals = {r:sum(ticks for role,ticks in seen.values() if role == r)
              for r in ("qemu","daemon","vcpu","qemu_other")}
    host_ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    row = dict(t_ns=t, host_busy_ticks=sum(host_ticks)-sum(host_ticks[3:5]), host_total_ticks=sum(host_ticks),
               daemon_ticks=totals["daemon"], vcpu_ticks=totals["vcpu"],
               qemu_ticks=totals["qemu"], qemu_other_ticks=totals["qemu_other"],
               qemu_accounting_gap_ticks=totals["qemu"]-totals["vcpu"]-totals["qemu_other"])
    for n in (0, 2):
        info = tier.node_meminfo(n)
        row[f"node{n}_used_kib"] = info["MemTotal"] - info["MemFree"]
        if n == 2:
            headroom = info["MemFree"] + info.get("Active(file)", 0) + info.get("Inactive(file)", 0)
            row["node2_headroom_kib"] = headroom
            if headroom < 262144:
                raise RuntimeError(f"host node 2 headroom below 256 MiB ({headroom} KiB)")
    memfd_bytes = [0, 0]
    missing = set()
    for b in backends:
        try:
            st = os.stat(b["fd"])
        except PermissionError:
            missing.add(b["node"])
            continue
        except (FileNotFoundError, ProcessLookupError):
            continue
        if (st.st_dev,st.st_ino) == (b["dev"],b["ino"]):
            memfd_bytes[b["node"]] += st.st_blocks * 512
    for node in missing:
        memfd_bytes[node] = None
    row.update(n0_memfd_bytes=memfd_bytes[0], n1_memfd_bytes=memfd_bytes[1],
               fleet_cxl_bytes=memfd_bytes[1] if on_cxl else 0)
    if physical:
        row.update({f"fleet_node{n}_mapped_bytes": p * os.sysconf("SC_PAGE_SIZE") for n, p in mapped.items()})
        row["fleet_cxl_bytes"] = row["fleet_node2_mapped_bytes"]
    if legacy:
        # Sample completed waits from the legacy daemon log; it has no queue-admission counter.
        wait = {}
        for path, state in legacy.items():
            if path.exists():
                with path.open("rb") as stream:
                    stream.seek(state[0])
                    for line in stream:
                        if not line.endswith(b"\n"):
                            break
                        state[0] += len(line)
                        if b'"kind":"request"' in line:
                            state[1] += json.loads(line)["wait_ns"]
            wait[path.parent.name] = state[1]
        row["dsa"] = dict(dsa_wait_ns=sum(wait.values()), per_vm_wait_ns=wait, waiting_vms=None,
                          queue_wait_ns=None, copy_queue_wait_ns=None)
    if shared:
        try:
            row["dsa"] = control(sock, {"op":"stats"})
        except OSError as exc:
            # The last tier worker can stop the shared daemon between the liveness check and this
            # final sample; daemon totals are still in pvcopyd.jsonl (kind=daemon_total).
            row["dsa"] = {"ok": False, "error": f"daemon unavailable: {type(exc).__name__}"}
    return row


def tier_command(args, vm, epoch, sock, log):
    cmd = [sys.executable, str(args.tier), "run", vm["name"], "--kernel", str(args.kernel),
           "--pv-dir", str(HERE), "--out", str(args.out/vm["directory"]), "--no-lock", "--pv-42",
           "--vm-mib", str(vm["vm_mib"]), "--node0-mib", str(vm["node0_mib"]),
           "--vcpus", str(args.vcpus), "--vcpu-cpus", vm["vcpu_cpus"], "--pv-cpus", args.cpus,
           "--vmm-cpus", args.cpus, "--guest-cid", str(vm["cid"]), "--pv-port", str(vm["port"]),
           "--pv-wq", args.wq, "--gap-cap", str(vm.get("gap_cap_s", args.gap_cap)), "--timeout", str(args.timeout),
           "--run-limit", str(args.run_limit), "--upper-gib", str(args.upper_gib),
           "--fleet-epoch", str(epoch), "--fleet-offset", str(vm["offset_s"])]
    if args.tcg:
        cmd += ["--tcg", "--node1-dram"]
    if args.condition:
        cmd += ["--nokaslr", "--host-residency", "--kernel-layout", "--fleet-samples", "--rep", str(args.rep)]
        if not args.tcg:
            cmd.append("--kvm-stats")
    if args.mode != "dram":
        pv_condition = args.condition if args.condition in HANDOFF else "E2"
        cmd += ["--pv-condition", pv_condition, "--headroom-mib", str(args.headroom_mib),
                "--pressure-hold-ms", str(args.pressure_hold_ms)]
    if args.condition == "E2-mov":
        cmd.append("--node0-movable")
    if args.condition in HANDOFF:
        cmd += ["--handoff-at", "heavy", "--heavy-idx", ",".join(map(str, vm["heavy_idx"]))]
        if args.tcg:
            cmd.append("--host-move-single")
        else:
            cmd += ["--handoff-capacity", str(args.out / "handoff-capacity.json")]
        if args.align_handoff:
            cmd.append("--align-handoff")
    if args.mode == "shared":
        cmd += ["--shared-control", str(sock), "--shared-log", str(log)]
        if args.priority:
            cmd.append("--fleet-priority")
    if args.align_first_demote:
        cmd.append("--align-first-demote")
    if not args.pinned:
        cmd.append("--pool-vcpus")
    if args.max_commands:
        cmd += ["--max-commands", str(args.max_commands)]
    return cmd


def stop_groups(workers):
    # Tier and all its descendants get a private session. Only our session IDs are signalled.
    groups = {p.pid for p in workers}
    for proc in workers:
        if proc.poll() is None:
            proc.terminate()  # tier runs its unregister/stop_pv and QEMU finally block
    deadline = time.monotonic()+35
    signalled = set(groups)
    while groups:
        for proc in workers:
            proc.poll()
        ps = subprocess.check_output(["ps","-eo","pid=,pgid=,stat=,comm="], text=True)
        live = []
        for line in ps.splitlines():
            pid, group, state, name = line.split(None,3)
            if int(group) in groups and not state.startswith("Z"):
                live.append((int(pid),name))
        if not live:
            break
        for pid,name in live:
            # A dedicated WQ is drained by its owner before reset.
            sig = signal.SIGKILL if time.monotonic() > deadline and name != "pvcopyd" else signal.SIGTERM
            if pid not in signalled or sig == signal.SIGKILL:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, sig)
                signalled.add(pid)
        time.sleep(.1)


def handoff_isolation(out, vms):
    memfds, intervals, patterns = [], [], []
    for vm in vms:
        directory = out / vm["directory"]
        run = json.loads((directory / "result.json").read_text())
        memfds.extend((b["dev"], b["ino"]) for b in run["host_memory"]["backends"])
        event = run["handoff"]["events"][0]
        down, up = event["depart"], event["return"]
        if not (down["data_equal"] and up.get("ro_data_equal") and
                down["moved_pages"] == up["moved_pages"] > 0 and down["verified"] and up["verified"]):
            raise ValueError(f"{directory}: hand-off contents or placement changed")
        intervals.append((down["start_ns"], down["end_ns"]))
        if vm["name"] == "tiny":
            patterns.append((directory / "out/pattern-id.sha256").read_text().split()[0])
    overlap_ns = min(b for _, b in intervals) - max(a for a, _ in intervals)
    if overlap_ns <= 0 or len(set(memfds)) != 2 * len(vms) or len(set(patterns)) != len(patterns):
        raise ValueError("incomplete simultaneous, isolated first hand-off")
    return dict(overlap_ns=overlap_ns, memfds=memfds, pattern_sha256=patterns)


def run(args, tier, vms):
    out = args.out
    out.mkdir(parents=True, exist_ok=False)
    if args.tcg:
        required = sum(v["node0_mib"] for v in vms) * 1024 if args.condition in HANDOFF else 0
    else:
        required = sum(v["node1_mib"] for v in vms) * 1024
    free = tier.node_meminfo(2)["MemFree"]
    if args.node0_fixed_mib and not args.tcg:
        # Elastic node 1 (prealloc off) only consumes what is demoted; node 2 page cache is
        # reclaimable. Check that headroom instead and guard at runtime in sample().
        info = tier.node_meminfo(2)
        free = info["MemFree"] + info.get("Active(file)", 0) + info.get("Inactive(file)", 0)
        required = 0
    manifest = dict(schema=1, state="starting", options={k:str(v) if isinstance(v,Path) else v
                    for k,v in vars(args).items()}, host=socket.gethostname(), kernel=os.uname().release,
                    inventory=str(INVENTORY), reference_set=str(PV40), start_ns=time.monotonic_ns(),
                    node2_free_kib=free, node2_required_kib=required, hz=os.sysconf("SC_CLK_TCK"), vms=vms,
                    tier_sha256=hashlib.sha256(args.tier.read_bytes()).hexdigest(),
                    kernel_sha256=hashlib.sha256(args.kernel.read_bytes()).hexdigest())
    save(out / "manifest.json", manifest)
    if required > free:
        manifest.update(state="refused", error=f"node 2 needs {required} KiB, has {free} KiB free")
        save(out / "manifest.json", manifest)
        raise ValueError(manifest["error"])
    workers, daemon = [], None
    log = out / "pvcopyd.jsonl"
    epoch = out / "epoch"
    with tempfile.TemporaryDirectory(prefix="fleet47c-") as temporary:
        sock = Path(temporary) / "control"
        try:
            if args.condition in HANDOFF:
                select_handoffs(args, manifest)
                if not args.tcg:
                    manifest["handoff_headroom_kib"] = free - required
                    save(out / "handoff-capacity.json", dict(limit_kib=free-required, reserved_kib={}))
            if args.mode == "shared":
                cmd = [str(HERE/".local/pvcopyd-fleet"), "--engine", vms[0]["engine"], "--control",str(sock),
                       "--wq", args.wq, "--log", str(log), "--account-ms","100","--quantum-kib",str(args.quantum_kib)]
                if args.reuse_populated:
                    cmd.append("--reuse-populated")
                if args.priority:
                    cmd.append("--priority")
                with (out / "daemon.stderr").open("w") as stderr:
                    daemon = subprocess.Popen(cmd, stderr=stderr)
                manifest.update(daemon_pid=daemon.pid, daemon_argv=cmd)
                deadline = time.monotonic() + 30
                while not sock.exists():
                    if daemon.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError((out / "daemon.stderr").read_text() or "daemon startup timeout")
                    time.sleep(.05)
                control(sock, {"op":"stats"})
            for vm in vms:
                vm["argv"] = tier_command(args, vm, epoch, sock, log)
                env = {**os.environ, "PYTHONDONTWRITEBYTECODE":"1", "OPENBLAS_NUM_THREADS":"1",
                       "PV_FORCE_ENGINE":vm["engine"]}
                if args.condition:
                    env["PV_GUEST_OPT"] = args.condition
                    env["PV_BATCH_PROMOTION"] = str(int(args.batch_promotion))
                    env["PV_REMOTE_MEMMAP"] = str(int(args.remote_memmap))
                with (out / f"{vm['directory']}.log").open("w") as stream:
                    proc = subprocess.Popen(vm["argv"], stdout=stream, stderr=subprocess.STDOUT,
                                            env=env, start_new_session=True)
                workers.append(proc)
                vm["harness_pid"] = proc.pid
            manifest["state"] = "running"
            save(out / "manifest.json", manifest)
            next_sample = time.monotonic()
            seen, pids, backends = {}, {}, []
            legacy = {out/v["directory"]/"pvcopyd.jsonl":[0,0] for v in vms} if args.mode == "legacy" else {}
            if daemon:
                pids["daemon",daemon.pid] = None
            with (out / "host.jsonl").open("w", buffering=1) as series:
                while True:
                    for vm, proc in zip(vms, workers):
                        directory = out / vm["directory"]
                        if "pids" not in vm and (directory / "processes.json").is_file():
                            proc_info = json.loads((directory / "processes.json").read_text())
                            backends.extend(proc_info.pop("backends"))
                            vm["pids"] = proc_info
                            pids.update({(r,p):None for r,p in vm["pids"].items() if p})
                        if proc.poll() not in (None, 0):
                            raise RuntimeError(f"{vm['directory']} exited {proc.returncode}; see its .log")
                        if proc.returncode == 0 and "valid" not in vm:
                            result = json.loads((directory / "result.json").read_text())
                            vm["valid"] = bool(result["completed"] and result["qemu_rc"] == 0 and
                                               result["pv_42_configured"] and result.get("pv_valid", True))
                            vm["command_rc_matches"] = sum(c["expected_rc"] in (None,c["rc"]) for c in result["commands"])
                            vm["commands"] = len(result["commands"])
                            if args.mode == "shared":
                                stats = json.loads((directory / "daemon-stats.json").read_text())
                                vm["valid"] &= stats["pending"] == 0 and stats["errors"] == 0 and stats["fallback"] == 0
                            if args.mode != "dram":
                                vm["valid"] &= result["balloon_knobs"].get("pressure_hold_ms") == str(args.pressure_hold_ms)
                            if vm["name"] == "tiny":
                                vm["valid"] &= vm["commands"] == min(args.max_commands or 2,2) and vm["command_rc_matches"] == vm["commands"]
                            if args.condition:
                                # Replayed commands may legitimately diverge from the recorded exit code
                                # (open-loop replay); record it, and let the analyzer pair only matching rcs.
                                vm["rc_diverged"] = vm["commands"] - vm["command_rc_matches"]
                                vm["valid"] &= vm["commands"] == min(vm["command_count"], args.max_commands or vm["command_count"])
                                vm["valid"] &= result["trace_sha256"] == vm["trace_sha256"]
                                vm["valid"] &= result["image"] == vm["image_digest"]
                                vm["valid"] &= result["kernel_sha256"] == manifest["kernel_sha256"]
                                vm["valid"] &= result["accelerator"] == ("tcg" if args.tcg else "kvm")
                                vm["valid"] &= result["node1_mib"] == vm["node1_mib"]
                                vm["valid"] &= bool(result.get("node0_movable")) == (args.condition == "E2-mov")
                            if args.condition in HANDOFF:
                                handoff = result["handoff"]
                                vm["valid"] &= handoff["valid"] and [e["idx"] for e in handoff["events"]] == vm["heavy_idx"]
                            vm["ready_ns"] = result["ready_ns"]
                            vm["complete_ns"] = next((t for t,m in result["markers"] if m.startswith("SWE_COMPLETE")), None)
                            if not vm["valid"]:
                                raise RuntimeError(f"{vm['directory']}: incomplete or invalid tier result")
                    if daemon and daemon.poll() is not None:
                        raise RuntimeError("shared daemon exited during replay")
                    if not epoch.exists() and all((out/v["directory"]/"fleet-ready.json").is_file() for v in vms):
                        manifest["epoch_ns"] = time.monotonic_ns() + 250_000_000
                        save(epoch, manifest["epoch_ns"])
                    waiting = not epoch.exists()
                    for phase, align in (("demote", args.align_first_demote), ("handoff", args.align_handoff)):
                        barrier = out / f"epoch-{phase}"
                        if align and not barrier.exists():
                            waiting = True
                            if all((out/v["directory"]/f"{phase}-ready.json").is_file() for v in vms):
                                save(barrier, time.monotonic_ns()+250_000_000)
                    now = time.monotonic()
                    finished = all(p.returncode is not None for p in workers)
                    if now >= next_sample or finished:
                        row = sample(pids, seen, tier, daemon, sock, backends, legacy, not args.tcg, bool(args.condition))
                        series.write(json.dumps(row, separators=(",",":"))+"\n")
                        while next_sample <= now:
                            next_sample += 1
                    if finished:
                        break
                    if now - manifest["start_ns"]/1e9 > args.run_limit + 180:
                        raise TimeoutError("fleet run limit")
                    time.sleep(min(.1 if waiting else 1, max(0,next_sample-time.monotonic())))
            for vm in vms:
                vm["release"] = json.loads((out / vm["directory"] / "release.json").read_text())
            manifest["all_replays_overlap_s"] = max(0,(min(v["complete_ns"] for v in vms) -
                                                        max(v["ready_ns"] for v in vms))/1e9)
            if args.align_handoff:
                manifest["handoff_isolation"] = handoff_isolation(out, vms)
            if args.condition in HANDOFF and not args.tcg:
                if json.loads((out / "handoff-capacity.json").read_text())["reserved_kib"]:
                    raise ValueError("a completed VM still holds hand-off capacity")
            manifest["state"] = "complete"
        except BaseException as exc:
            manifest.update(state="failed", error=f"{type(exc).__name__}: {exc}")
            stop_groups(workers)
            raise
        finally:
            if daemon:
                daemon.terminate()
                rc = daemon.wait()
                manifest["daemon_rc"] = rc
                if rc and manifest["state"] == "complete":
                    manifest.update(state="failed", error=f"shared daemon exited {rc}")
            manifest["end_ns"] = time.monotonic_ns()
            save(out / "manifest.json", manifest)
        if manifest["state"] != "complete":
            raise RuntimeError(manifest["error"])
    print(out / "manifest.json", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--k", type=int, default=8)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--mode", choices=("shared","legacy","dram"), help="47c compatibility mode")
    ap.add_argument("--condition", choices=CONDITIONS, action="append", help="select one fleet condition (default E2)")
    ap.add_argument("--rep", type=int, default=1)
    ap.add_argument("--dram-reference", type=Path, help="matching DRAM run for per-slot hand-off boundaries")
    ap.add_argument("--align-handoff", action="store_true", help="TCG only: synchronize the first stopped transfer")
    ap.add_argument("--plan", action="store_true", help="show the selected VM geometry without launching processes")
    ap.add_argument("--expected-plan", type=Path, help="require the workload and CXL geometry of this shared-mode --plan")
    ap.add_argument("--tcg", action="store_true", help="CPU copy and node 0 RAM; hand-off tests move m0 backing to node 2 temporarily")
    ap.add_argument("--cpus", help="NUMA 0 CPU pool (default E2_CPUS or caller affinity)")
    ap.add_argument("--vcpus", type=int, default=4)
    ap.add_argument("--pinned", action="store_true")
    ap.add_argument("--seed", type=int, default=47)
    ap.add_argument("--stagger-s", type=float, default=5)
    ap.add_argument("--gap-cap", type=float, default=20)
    ap.add_argument("--cid", type=int, default=14730)
    ap.add_argument("--port", type=int, default=11730)
    ap.add_argument("--vm-mib", type=int, help="override each trace's pv40 total guest RAM")
    ap.add_argument("--cxl-mib", type=int, default=768, help="per-VM node 1 within that total")
    ap.add_argument("--node0-fixed-mib", type=int, default=0,
                    help="design layout: per-VM DRAM node 0 of this size, the rest of the VM is CXL node 1")
    ap.add_argument("--headroom-mib", type=int)
    ap.add_argument("--pressure-hold-ms", type=int, default=1000)
    ap.add_argument("--quantum-kib", type=int, default=1024)
    ap.add_argument("--reuse-populated", action="store_true", help="reuse confirmed memfd CXL write PTEs")
    ap.add_argument("--priority", action="store_true", help="give due commands one bonus quantum per round")
    ap.add_argument("--batch-promotion", action="store_true", help="enable 0012 hint promotion")
    ap.add_argument("--remote-memmap", action="store_true", help="place node 0 boot vmemmap on node 1")
    ap.add_argument("--tuned", action="store_true", help="reuse + due priority + 8 MiB headroom unless overridden")
    ap.add_argument("--traces", help="ordered comma-separated names, cycled for K slots")
    ap.add_argument("--list-traces", action="store_true")
    ap.add_argument("--align-first-demote", action="store_true", help="align the first step end to exercise a burst")
    ap.add_argument("--max-commands", type=int)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--run-limit", type=int, default=7200)
    ap.add_argument("--upper-gib", type=int, default=16)
    ap.add_argument("--kernel", type=Path, default=KERNEL)
    ap.add_argument("--tier", type=Path, default=TIER)
    ap.add_argument("--wq", default="/dev/dsa/wq0.0")
    ap.add_argument("--locks-held", action="store_true", help="caller holds the common experiment locks")
    args = ap.parse_args()
    if args.condition and len(args.condition) != 1:
        ap.error("choose one condition; movable node 0 and a leftover hand-off cannot be combined")
    args.condition = args.condition[0] if args.condition else None
    args.cpus = host_cpus(args.cpus)
    if args.condition is None and not args.mode:
        args.condition = "E2"
    if args.condition:
        mode = "dram" if args.condition == "DRAM" else "shared"
        if args.mode and args.mode != mode:
            ap.error(f"{args.condition} requires --mode {mode}")
        args.mode = mode
    if (args.batch_promotion or args.remote_memmap) and args.condition in (None, "DRAM"):
        ap.error("guest options require a named E2 condition")
    args.mode = args.mode or "shared"
    if args.align_handoff and not (args.tcg and args.condition in HANDOFF):
        ap.error("--align-handoff requires a TCG hand-off condition")
    if args.tuned:
        args.reuse_populated = args.priority = True
    if args.headroom_mib is None:
        args.headroom_mib = 8 if args.tuned else 32
    if args.max_commands is not None and args.max_commands < 1:
        ap.error("max-commands must be positive")
    if min(args.k, args.vcpus, args.cxl_mib, args.run_limit, args.upper_gib, args.timeout) <= 0 or min(
            args.gap_cap, args.stagger_s, args.pressure_hold_ms, args.headroom_mib) < 0:
        ap.error("invalid memory, CPU, VM count or timing")
    if not (3 <= args.cid <= 2**32-1-args.k and 1 <= args.port <= 2**32-1-args.k):
        ap.error("fleet CIDs/ports out of range")
    if args.mode != "shared" and (args.priority or args.reuse_populated):
        ap.error("populate reuse/priority require shared mode")
    if args.tier == TIER:
        stage_tier("tiny" in (args.traces or "").split(","))
    args.tier = args.tier.resolve()
    tier = read_tier(args.tier)
    vms, entries = plan(args, tier)
    if args.expected_plan:
        expected = json.loads(args.expected_plan.read_text())
        keys = ("slot", "name", "trace_sha256", "image", "image_digest", "vm_mib", "vcpu_cpus", "offset_s", "cid", "port")
        if len(expected) != len(vms) or any(any(v[k] != e[k] for k in keys) or
                (args.mode != "dram" and v["node1_mib"] != e["node1_mib"]) for v, e in zip(vms, expected)):
            ap.error("workload differs from the planned fleet")
        for vm, slot in zip(vms, expected):
            vm["gap_cap_s"] = slot.get("gap_cap_s", args.gap_cap)
            if not 0 <= vm["gap_cap_s"] <= args.gap_cap:
                ap.error("planned gap cap outside the requested range")
    if args.list_traces or args.plan:
        print(json.dumps(vms if args.plan else entries, indent=2))
        return
    if not args.out:
        ap.error("--out is required")
    args.out = args.out.resolve()
    cpus = set(tier.cpu_ids(args.cpus))
    node0 = set(tier.cpu_ids(Path("/sys/devices/system/node/node0/cpulist").read_text().strip()))
    if not cpus or not cpus <= node0 & os.sched_getaffinity(0) or (args.pinned and args.vcpus > len(cpus)):
        ap.error("CPU pool must fit caller affinity and node 0, with one CPU per fixed vCPU")
    os.sched_setaffinity(0, cpus)
    tier.sb.overlay_initrd()  # ensure the private stamped archive exists before parallel readers
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    with contextlib.ExitStack() as locks:
        if not args.locks_held:
            names = ("quiet",) if args.tcg else ("lab","quiet")
            for name in names:
                f = locks.enter_context((LOCKS / f"{name}.lock").open("r"))
                fcntl.flock(f, fcntl.LOCK_SH if args.tcg else fcntl.LOCK_EX)
        run(args, tier, vms)


if __name__ == "__main__":
    main()
