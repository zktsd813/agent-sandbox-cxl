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
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measured import commands, load, memory  # noqa: E402


def kinds(res):
    out = {}
    for i, p in enumerate(res.get('profiles') or []):
        if isinstance(p, dict):
            out[p.get('vm', i)] = p.get('kind')
    return out


def slowdown(dram, run):
    per_vm = defaultdict(lambda: [0.0, 0.0])
    for k, c in run.items():
        d = dram.get(k)
        if d is None or c.get('rc') != d.get('rc') or not d.get('exec_s'):
            continue
        per_vm[k[0]][0] += c['exec_s']
        per_vm[k[0]][1] += d['exec_s']
    return per_vm


def main():
    dpath, *rest = sys.argv[1:]
    _, dev, dres = load(dpath)
    dram = commands(dev)
    total_dram = sum(c['exec_s'] for c in dram.values() if c.get('exec_s'))
    kind = kinds(dres)
    dmem, _ = memory(dev)
    rows = []
    for item in rest:
        label, path = item.split('=', 1)
        p, ev, res = load(path)
        per_vm = slowdown(dram, commands(ev))
        num = sum(v[0] for v in per_vm.values())
        den = sum(v[1] for v in per_vm.values())
        vms = [v[0] / v[1] for v in per_vm.values() if v[1]]
        by_kind = defaultdict(lambda: [0.0, 0.0])
        for vm, (a, b) in per_vm.items():
            by_kind[kind.get(vm, '?')][0] += a
            by_kind[kind.get(vm, '?')][1] += b
        mem, peak = memory(ev)
        fails = [e for e in ev if e['event'] in ('vm_failed', 'failed')]
        late = sum(e.get('late_start_s') or 0 for e in ev if e['event'] == 'boundary')
        rows.append((label, p, num / den if den else float('nan'), sum(vms) / len(vms) if vms else float('nan'),
                     den / total_dram if total_dram else float('nan'), len(per_vm), mem['total'], peak,
                     {k: a / b for k, (a, b) in by_kind.items() if b}, len(fails), (num + late) / den if den else float('nan'), late))
    print('runs:')
    print(f'  {"DRAM":10} {dpath}  host DRAM time mean {dmem["total"]:.2f} GiB')
    for r in rows:
        print(f'  {r[0]:10} {r[1]}')
    print('\n## weighted slowdown (sum of command time / DRAM-only), all VMs')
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
    print('\n## weighted slowdown by VM kind')
    for r in rows:
        print(f'  {r[0]:10} ' + '  '.join(f'{k} {v:.3f}' for k, v in sorted(r[8].items(), key=lambda x: str(x[0]))))


if __name__ == '__main__':
    main()
