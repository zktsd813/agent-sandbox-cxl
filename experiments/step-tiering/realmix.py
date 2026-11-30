"""Price-card inputs: a small mixed fleet (26 VMs) in two shapes on the same snapshot path.

pool: node 0 = 78% of the material's heavy-second RSS median (63 fixed78 shapes), rest on CXL.
dram: node 0 = whole guest, 128 MiB CXL node (DRAM baseline on the same path).
cxlN (--node0-mib N): node 0 = N MiB for every VM, the rest on CXL (near all-CXL pool VM).
Materials only supply a spread of VM characteristics; results are analysed per section.
"""
import argparse
import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO/'harness/trace-replay'))
from experiment import fc_metadata_layout, fc_mixed_admission

WANT = dict(coding=4, rl=8, terminal=4, desktop=0, browser=0, android=0)  # real-image materials only (user 11-30)
DATA_MIB = 32768


def pick(source):
    chosen, groups = [], {}
    for i, vm in enumerate(source['vms']):
        kind = vm['kind']
        need = WANT[kind] - sum(source['vms'][j]['kind'] == kind for j in chosen)
        if need <= 0:
            continue
        g = vm.get('group')
        if g is not None:
            members = [j for j, v in enumerate(source['vms']) if v.get('group') == g]
            if len(members) <= need and g not in groups:
                groups[g] = members
                chosen.extend(members)
            continue
        chosen.append(i)
    # Alternate owners so each host gets about half of every kind.
    return chosen


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('fixed78', type=Path)
    p.add_argument('out', type=Path)
    p.add_argument('--vcpus', type=int, help='set every VM to this many vCPUs [assumption]')
    p.add_argument('--node0-mib', type=int, action='append', default=[],
                   help='also write realmix-cxlN.json with node 0 = N MiB for every VM')
    a = p.parse_args()
    src = json.loads(a.fixed78.read_text())
    keep = pick(src)
    ids = {old: new for new, old in enumerate(keep)}
    commands = [dict(r, vm=ids[r['vm']]) for r in src['commands'] if r['vm'] in ids]
    counts = {}
    for old in keep:
        counts[src['vms'][old]['kind']] = counts.get(src['vms'][old]['kind'], 0) + 1
    for name in ('pool', 'dram', *(f'cxl{n}' for n in a.node0_mib)):
        profiles = []
        for new, old in enumerate(keep):
            vm = dict(src['vms'][old], session_pool=f'realmix-{new}')
            if a.vcpus:
                vm['vcpus'] = a.vcpus
            if name == 'dram':
                n0 = vm['mib'] - 128
                vm.update(n0=n0, n1=128, node0_mean_mib=min(n0, vm['expected_mib']))
            elif name.startswith('cxl'):
                n0 = int(name[3:])
                vm.update(n0=n0, n1=vm['mib'] - n0, node0_mean_mib=min(n0, vm['expected_mib']))
            profiles.append(vm)
        caps = {k: v for k, v in src['admission']['node0_cap_mib'].items() if k in counts}
        if name == 'dram':
            caps = {k: 16384 for k in caps}
        elif name.startswith('cxl'):
            caps = {k: int(name[3:]) for k in caps}
        _, used = fc_metadata_layout(profiles)
        plan = dict(src['admission'], pool_select=('fixed:0.78' if name == 'pool' else 'fixed:1.00'),
                    node0_cap_mib=caps, counts=counts, pool_counts=counts,
                    data_mib=DATA_MIB, pool_mib=DATA_MIB + 2048*len(used),
                    initial_pool_mib=dict(A=DATA_MIB//2, B=DATA_MIB//2),
                    metadata_lanes=len(used), metadata_used_mib=used,
                    limits=dict(zip('AB', fc_mixed_admission(profiles, 1, receiver='lazy'))))
        steady = dict(src.get('steady', {}), extra={vm['session_pool']: [] for vm in profiles})
        manifest = dict(format=src['format'], seed=src['seed'], admission=plan, vms=profiles,
                        commands=commands, steady=steady)
        (a.out/f'realmix-{name}.json').write_text(json.dumps(manifest)+'\n')
        print(name, len(profiles), counts, {h: (l['dram_mib'], l['pool_mib']) for h, l in plan['limits'].items()})


if __name__ == '__main__':
    main()
