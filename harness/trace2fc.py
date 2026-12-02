"""Convert QEMU SWE trajectories and image metadata into an FC fleet replay."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import tempfile

import urllib.request

from input_paths import TRACES, rootfs_image

BUILD = re.compile(r'\b(?:go\s+(?:test|build)|cargo\s+(?:build|test)|mvnw?|gradlew?|pytest|phpunit|rspec|rake\s+(?:test|spec)|composer\s+(?:install|update|dump-autoload)|make|ninja|npm\s+(?:test|run build))\b')


def read_catalog(path):
    entries = json.loads(path.read_text())
    for entry in entries.values():
        for field in ('trace', 'pv40_reference'):
            if entry.get(field) and not entry[field].startswith('https://'):
                entry[field] = str(path.parent / entry[field])
        entry['image'] = str(rootfs_image(entry['name'] + '.ext4', entry.get('image')))
    return entries


def load_trace(source):
    if source.startswith("https://"):
        with urllib.request.urlopen(source, timeout=30) as response:
            raw = response.read()
    else:
        raw = Path(source).read_bytes()
    trace = json.loads(raw)
    settings = trace["info"]["config"]
    if not settings["environment_type"].endswith(".DockerEnvironment"):
        raise ValueError(f"Only Docker traces are supported: {source}")
    environment = settings["environment"]
    if environment.get("forward_env"):
        raise ValueError("Host environment forwarding is unsupported")
    batches = []
    for message in trace["messages"]:
        extra = message.get("extra", {})
        if message["role"] == "assistant" and extra.get("actions"):
            batches.append({"at": extra.get("timestamp"), "actions": extra["actions"], "observations": []})
        elif batches and message["role"] in ("tool", "user") and "returncode" in extra:
            batches[-1]["observations"].append(extra)
    if not batches:
        raise ValueError(f"No recorded actions: {source}")
    previous_end = None
    for index, batch in enumerate(batches):
        times = [batch["at"]] + [observation.get("timestamp") for observation in batch["observations"]]
        if any(not isinstance(t, (int, float)) or isinstance(t, bool) or not math.isfinite(t) for t in times):
            raise ValueError(f"Missing/invalid timestamp in batch {index}: {source}")
        if times != sorted(times) or previous_end is not None and batch["at"] < previous_end:
            raise ValueError(f"Out-of-order timestamps in batch {index}: {source}")
        observation_count = len(batch["observations"])
        if observation_count != len(batch["actions"]) and not (index == len(batches) - 1 and observation_count == 0):
            raise ValueError(f"Incomplete observations in batch {index}: {source}")
        if any(not isinstance(action.get("command"), str) for action in batch["actions"]):
            raise ValueError(f"Unsupported action in batch {index}: {source}")
        batch["gap"] = 0 if previous_end is None else batch["at"] - previous_end
        previous_end = times[-1]
    return {"source": source, "environment": environment,
            "source_exit_status": trace["info"].get("exit_status"),
            "command_count": sum(len(batch["actions"]) for batch in batches),
            "last_action_command": batches[-1]["actions"][-1]["command"],
            "name": trace.get("instance_id") or Path(source).name, "batches": batches,
            "first": batches[0]["at"], "last": previous_end}


def session(entry, cap, threshold, pattern, n0_mib):
    trace = load_trace(entry['trace'])
    ref = None
    if entry.get('pv40_reference'):
        r = json.loads(Path(entry['pv40_reference']).read_text())
        if r['condition'].lower() != 'dram':
            raise ValueError('DRAM reference belongs to a different condition')
        ref = {c['idx']: c for c in r['commands']}
        hz = r.get('guest_clock_hz') or 100
    image = Path(entry['image']).resolve(strict=True)
    image_config = json.loads(image.with_name('image.json').read_text())
    env = dict(item.split('=', 1) for item in image_config['env'])
    guest = trace['environment']
    env.update(HOME='/root', HOSTNAME='swe-microvm')
    env.update(guest.get('env', {}))
    profile = dict(name=entry['name'], trace=entry['trace'],
                   image=str(image), rootfs=entry['name']+'.ext4', mib=entry['vm_mib'],
                   n0=n0_mib, cwd=entry.get('cwd') or guest['cwd'],
                   argv=['/microvm/busybox','env','-i',*[f'{k}={v}' for k,v in env.items()],*guest['interpreter']])
    rows = []
    for batch in trace['batches']:
        for i, action in enumerate(batch['actions']):
            cmd = action['command']
            idx = len(rows)
            cpu_s = None
            if ref is not None and idx in ref:
                c = ref[idx]
                fields = ('cpu_user_ticks','cpu_sys_ticks','cpu_softirq_ticks','cpu_irq_ticks')
                ticks = sum(c[k] for k in fields) if all(k in c for k in fields) else c.get('busy_ticks')
                if ticks is not None:
                    cpu_s = ticks / hz
            by_text = pattern is not None or cpu_s is None
            heavy = bool((pattern or BUILD).search(cmd)) if by_text else cpu_s >= threshold
            gap = batch['gap'] if idx and not i else 0.0
            rc = batch['observations'][i]['returncode'] if batch['observations'] else None
            rows.append(dict(index=idx, command=cmd, expected_rc=rc, recorded_gap_s=gap,
                             gap_s=round(min(gap,cap),3), heavy=heavy,
                             heavy_source='command' if by_text else 'dram_cpu', dram_cpu_s=cpu_s))
    return profile, rows


def stage_images(bundle, profiles):
    for p in profiles:
        name = p['rootfs']
        if Path(name).name != name:
            raise ValueError(name)
        path = bundle/name
        image = Path(p['image'])
        if path.exists() and not path.samefile(image):
            raise ValueError(f'{path} already refers to a different image')
        if not path.exists():
            path.symlink_to(image)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('traces', nargs='+', help='catalog names or .traj.json paths, repeated round-robin')
    ap.add_argument('--catalog', type=Path, default=TRACES/'swe/catalog.json')
    ap.add_argument('--out', required=True, type=Path)
    ap.add_argument('--bundle', type=Path, help='stage the selected ext4 files in the bundle')
    ap.add_argument('--vms-per-host', type=int, default=8)
    ap.add_argument('--n0-mib', type=int, help='default is an even MiB one-quarter of each VM')
    ap.add_argument('--gap-cap', type=float, default=5.0)
    ap.add_argument('--heavy-cpu-s', type=float, default=1.0)
    ap.add_argument('--heavy-regex', type=re.compile, help='classify by the command string')
    a = ap.parse_args()
    if not 1 <= a.vms_per_host <= 32 or not all(math.isfinite(x) and x >= 0 for x in (a.gap_cap,a.heavy_cpu_s)):
        ap.error('invalid fleet size, gap cap or CPU threshold')
    if len(a.traces)>2*a.vms_per_host:
        ap.error('more selected traces than VMs')
    entries = read_catalog(a.catalog)
    names = {Path(e['trace']).resolve(): n for n,e in entries.items()}
    selected = []
    for name in a.traces:
        key = name if name in entries else names.get(Path(name).resolve())
        if key is None:
            ap.error(f'{name} is not a name or trace path in {a.catalog}')
        selected.append(key)
    sessions = {}
    for n in dict.fromkeys(selected):
        e = entries[n]
        n0 = a.n0_mib if a.n0_mib is not None else (e['vm_mib']//8)*2
        if n0 < 4 or n0%2 or e['vm_mib']-n0 < 128:
            ap.error(f'{n}: invalid node sizes')
        sessions[n] = session(e,a.gap_cap,a.heavy_cpu_s,a.heavy_regex,n0)
    if a.bundle:
        stage_images(a.bundle,[p for p,_ in sessions.values()])
    profiles, commands = [], []
    for vm in range(2*a.vms_per_host):
        p, rows = sessions[selected[vm%len(selected)]]
        profiles.append(p)
        commands.extend(dict(row,vm=vm) for row in rows)
    a.out.write_text(json.dumps(dict(format='fc-e2-swe-v1',vms=profiles,commands=commands),
                                ensure_ascii=False,indent=2)+'\n')


if __name__=='__main__':
    main()
