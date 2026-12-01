#!/usr/bin/env python3
"""Weighted command slowdown of all VMs at a given DRAM share (budget comparison, 2026-12-01).

usage: wslow.py DRAM_RUN LABEL=RUN [LABEL=RUN ...]
Only command execution time counts (no LLM wait). A command counts when it finished in both the DRAM-only run
and the labelled run with the same return code (key: VM slot, session, trace, index).
  weighted slowdown = sum of matched command times / sum of the same commands' DRAM-only times
                      (= per-VM slowdowns averaged with each VM's DRAM-only time as the weight)
  mean slowdown     = plain mean of the per-VM slowdowns (every VM slot counts the same)
  coverage          = matched DRAM-only time / all DRAM-only command time
  with start delay  = (matched command time + boundary late starts) / DRAM-only time
Also prints host DRAM held (time mean over the steady window, from measured.py) and per-kind weighted slowdown.
"""
import argparse
import sys
from collections import defaultdict
from pathlib import Path
from statistics import fmean

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measured import commands, load, memory  # noqa: E402


def kinds(res):
    out = {}
    for i, p in enumerate(res.get('profiles') or []):
        if isinstance(p, dict):
            out[p.get('vm', i)] = p.get('kind')
    return out


def cpu(ev, res):
    """Host CPU over the steady window (1 s resource samples on host A) and core-seconds from results.json."""
    t0 = next(e['s'] for e in ev if e['event'] == 'steady_start') + 10
    cut = next((e['s'] for e in ev if e['event'] == 'session_cutoff'), max(e['s'] for e in ev))
    rs = [e for e in ev if e['event'] == 'resource' and t0 <= e['s'] <= cut]
    busy, wait = [], []
    for a, b in zip(rs, rs[1:]):
        ha, hb, dt = a['hosts']['A'], b['hosts']['A'], b['s'] - a['s']
        if dt > 0:
            busy.append((hb['busy_s'] - ha['busy_s']) / dt)
            wait.append((hb['vcpu_wait_ns'] - ha['vcpu_wait_ns']) / 1e9 / dt)
    cs = (res.get('core_seconds') or {}).get('A', {})
    sys_cpu = sum(e.get('guest_system_cpu_ns') or 0 for e in ev if e['event'] == 'boundary') / 1e9
    p90 = lambda x: sorted(x)[int(0.9 * (len(x) - 1))] if x else float('nan')
    return dict(busy_mean=sum(busy) / len(busy) if busy else float('nan'), busy_p90=p90(busy),
                wait_mean=sum(wait) / len(wait) if wait else float('nan'),
                wait_share=sum(w > 1 for w in wait) / len(wait) if wait else float('nan'),
                vm_core_s=cs.get('fc_cpu_s', float('nan')), daemon_core_s=cs.get('daemon_cpu_s', float('nan')),
                runner_core_s=cs.get('host_runner_cpu_s', float('nan')), boundary_guest_sys_s=sys_cpu)


def slowdown(dram, run):
    per_vm = defaultdict(lambda: [0.0, 0.0])
    for k, c in run.items():
        d = dram.get(k)
        if d is None or c.get('rc') != d.get('rc') or not d.get('exec_s'):
            continue
        per_vm[k[0]][0] += c['exec_s']
        per_vm[k[0]][1] += d['exec_s']
    return per_vm


def trace_key(command):
    identity = tuple(command.get(k) for k in ('source', 'source_index', 'index'))
    return (*identity, command.get('rc')) if None not in identity else None


def trace_reference(events):
    samples = defaultdict(list)
    for command in events:
        if command['event'] == 'command' and command.get('exec_s') and (key := trace_key(command)) is not None:
            samples[key].append(command['exec_s'])
    return {key: fmean(times) for key, times in samples.items()}


def trace_slowdown(reference, events):
    per_vm = defaultdict(lambda: [0.0, 0.0])
    matched = set()
    for command in events:
        if command['event'] != 'command' or (key := trace_key(command)) not in reference:
            continue
        row = per_vm[command['vm']]
        row[0] += command['exec_s']
        row[1] += reference[key]
        matched.add(key)
    coverage = sum(reference[k] for k in matched) / sum(reference.values()) if reference else float('nan')
    return per_vm, coverage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trace-identity', action='store_true',
                        help='match each command to the mean DRAM time for the same source, source_index, index and exit code')
    parser.add_argument('dram', metavar='DRAM_RUN')
    parser.add_argument('runs', nargs='*', metavar='LABEL=RUN')
    args = parser.parse_intermixed_args()
    dpath, rest = args.dram, args.runs
    _, dev, dres = load(dpath)
    dram = commands(dev)
    total_dram = sum(c['exec_s'] for c in dram.values() if c.get('exec_s'))
    reference = trace_reference(dev) if args.trace_identity else None
    dmem, _ = memory(dev)
    rows, cpus = [], [('DRAM', cpu(dev, dres))]
    for item in rest:
        label, path = item.split('=', 1)
        p, ev, res = load(path)
        if args.trace_identity:
            per_vm, coverage = trace_slowdown(reference, ev)
        else:
            per_vm = slowdown(dram, commands(ev))
            coverage = sum(v[1] for v in per_vm.values()) / total_dram if total_dram else float('nan')
        num = sum(v[0] for v in per_vm.values())
        den = sum(v[1] for v in per_vm.values())
        vms = [v[0] / v[1] for v in per_vm.values() if v[1]]
        by_kind = defaultdict(lambda: [0.0, 0.0])
        kind = kinds(res) or kinds(dres)
        for vm, (a, b) in per_vm.items():
            by_kind[kind.get(vm, '?')][0] += a
            by_kind[kind.get(vm, '?')][1] += b
        mem, peak = memory(ev)
        fails = [e for e in ev if e['event'] in ('vm_failed', 'failed')]
        late = sum(e.get('late_start_s') or 0 for e in ev if e['event'] == 'boundary')
        cpus.append((label, cpu(ev, res)))
        rows.append((label, p, num / den if den else float('nan'), sum(vms) / len(vms) if vms else float('nan'),
                     coverage, len(per_vm), mem['total'], peak,
                     {k: a / b for k, (a, b) in by_kind.items() if b}, len(fails), (num + late) / den if den else float('nan'), late))
    print('runs:')
    print(f'  {"DRAM":10} {dpath}  host DRAM time mean {dmem["total"]:.2f} GiB')
    for r in rows:
        print(f'  {r[0]:10} {r[1]}')
    print('\n## weighted slowdown (sum of command time / DRAM-only), all VMs')
    if args.trace_identity:
        print('  Coverage is the share of DRAM reference time across distinct matched command identities.')
    for r in rows:
        print(f'  {r[0]:10} {r[2]:6.3f}   coverage {r[4]:5.2f}  VMs {r[5]}  failures {r[9]}')
    print('\n## weighted slowdown including next-command start delay (boundary work not finished when the command was due)')
    for r in rows:
        print(f'  {r[0]:10} {r[10]:6.3f}   start delay {r[11]:7.1f} s')
    print('\n## mean of per-VM slowdowns (every VM slot equal)')
    for r in rows:
        print(f'  {r[0]:10} {r[3]:6.3f}')
    print('\n## host DRAM held by all VMs (GiB): time mean / max')
    for r in rows:
        print(f'  {r[0]:10} {r[6]:6.2f} {r[7]:6.2f}')
    print('\n## CPU: busy host cores (mean / p90 of 1 s samples), vCPUs waiting for a core (mean cores, share of time > 1 core)')
    for label, c in cpus:
        print(f"  {label:10} busy {c['busy_mean']:5.1f} / {c['busy_p90']:5.1f}   waiting {c['wait_mean']:5.2f} / {c['wait_share']:4.2f}")
    print('\n## CPU core-seconds over the run: VMs (Firecracker) / host memory daemon / harness runner / guest CPU in boundary ops')
    for label, c in cpus:
        print(f"  {label:10} {c['vm_core_s']:8.0f} {c['daemon_core_s']:7.1f} {c['runner_core_s']:6.1f} {c['boundary_guest_sys_s']:6.1f}")
    print('\n## weighted slowdown by VM kind')
    for r in rows:
        print(f'  {r[0]:10} ' + '  '.join(f'{k} {v:.3f}' for k, v in sorted(r[8].items(), key=lambda x: str(x[0]))))


if __name__ == '__main__':
    main()
