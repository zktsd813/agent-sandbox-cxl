#!/usr/bin/env python3
"""Manifest for the tiering check: two pool VMs (one per host) on a real coding image run tierprobe.py.

usage: tierprobe_manifest.py POOL_MANIFEST OUT.json [--node0-mib 1024]
Takes VM 0 of POOL_MANIFEST (a coding image with python3), gives it node 0 = N MiB, places one copy on
each host, and replaces its commands with two probe runs: Linux NUMA balancing defaults, then a shorter
scan delay and period. The probe prints E2_PROBE lines to the serial console (serial.log of each VM).
"""
import argparse
import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO/'harness/trace-replay'))
from experiment import fc_metadata_layout, fc_mixed_admission

PROBE = Path(__file__).with_name('tierprobe.py')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('pool', type=Path)
    p.add_argument('out', type=Path)
    p.add_argument('--node0-mib', type=int, default=1024)
    a = p.parse_args()
    src = json.loads(a.pool.read_text())
    base = src['vms'][0]
    script = PROBE.read_text()
    vms, commands = [], []
    for new, owner in enumerate('AB'):
        vm = dict(base, owner=owner, n0=a.node0_mib, n1=base['mib'] - a.node0_mib, node0_mean_mib=a.node0_mib,
                  session_pool=f'tierprobe-{new}', id=f'tierprobe-{new}')
        vms.append(vm)
        for i, kind in enumerate(('default', 'fast')):
            commands.append(dict(index=i, command=f"python3 - {kind} <<'E2PROBE'\n{script}\nE2PROBE\n",
                                 expected_rc=0, recorded_gap_s=0.0, gap_s=0.0 if i == 0 else 5.0,
                                 heavy=False, heavy_source='measured_vcpu', dram_cpu_s=None,
                                 measured_vcpu_s=1.0, source='tierprobe', source_index=i, vm=new))
    caps = {k: (a.node0_mib if k == base['kind'] else v) for k, v in src['admission']['node0_cap_mib'].items()}
    _, used = fc_metadata_layout(vms)
    plan = dict(src['admission'], node0_cap_mib=caps, counts={base['kind']: 2}, pool_counts={base['kind']: 2},
                metadata_lanes=len(used), metadata_used_mib=used,
                limits=dict(zip('AB', fc_mixed_admission(vms, 1, receiver='lazy'))))
    manifest = dict(format=src['format'], seed=src['seed'], admission=plan, vms=vms, commands=commands,
                    steady=dict(src.get('steady', {}), extra={v['session_pool']: [] for v in vms}))
    a.out.write_text(json.dumps(manifest) + '\n')
    print(a.out, [(v['owner'], v['n0'], v['vcpus']) for v in vms], len(commands), 'commands')


if __name__ == '__main__':
    main()
