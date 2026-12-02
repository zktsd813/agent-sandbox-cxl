"""Price-card inputs: a small mixed fleet (26 VMs) in two shapes on the same snapshot path.

pool: node 0 = 78% of the material's heavy-second RSS median (63 fixed78 shapes), rest on CXL.
dram: node 0 = whole guest, 128 MiB CXL node (DRAM baseline on the same path).
cxlN (--node0-mib N): node 0 = N MiB for every VM, the rest on CXL (near all-CXL pool VM).
uN (--node0-uniform-mib N): reshape an existing pool manifest to N MiB on node 0, keeping at least 128 MiB on node 1.
wssP (--wss FILE --wss-frac P): node 0 = 256 MiB (guest kernel, measured 207-241 MiB) + P x the VM's working
set from wss.py (VMs on the same trace list share the largest), rounded up to 64 MiB; node0_per_vm lets VMs of
one kind differ.
Materials only supply a spread of VM characteristics; results are analysed per section.
"""
import argparse
import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO/'harness'))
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


def pick_diverse(source, want):
    """As many different traces as possible: one VM per image for coding and terminal, an equal share of every
    RL group (a group = rollouts of one task)."""
    chosen = []
    for kind, need in want.items():
        vms = [(i, v) for i, v in enumerate(source['vms']) if v['kind'] == kind]
        groups = {}
        for i, v in vms:
            if v.get('group') is not None:
                groups.setdefault(v['group'], []).append(i)
        if groups:
            per = need // len(groups)
            for g in sorted(groups):
                chosen.extend(groups[g][:per])
            continue
        seen, extra = set(), []
        for i, v in vms:
            if v.get('rootfs') in seen:
                extra.append(i)
                continue
            seen.add(v.get('rootfs'))
            chosen.append(i)
            need -= 1
            if not need:
                break
        chosen.extend(extra[:max(0, need)])
    return chosen


def uniform_node0(manifest, mib):
    profiles = manifest['vms']
    caps = {}
    for vm in profiles:
        n0 = min(mib, vm['mib'] - 128)
        vm.update(n0=n0, n1=vm['mib'] - n0, node0_mean_mib=min(n0, vm['expected_mib']))
        caps[vm['kind']] = max(caps.get(vm['kind'], 0), n0)
    plan = manifest['admission']
    hosts = ('A', 'B') if plan['initial_pool_mib'].get('B') else ('A',)
    plan.update(node0_per_vm=True, node0_cap_mib=caps,
                limits=dict(zip(hosts, fc_mixed_admission(profiles, plan['boot_jobs'], receiver='lazy', hosts=hosts))))
    return manifest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('fixed78', type=Path)
    p.add_argument('out', type=Path)
    p.add_argument('--vcpus', type=int, help='set every VM to this many vCPUs [assumption]')
    p.add_argument('--data-mib', type=int, default=DATA_MIB, help='CXL pool data size over both hosts')
    p.add_argument('--pool-a-mib', type=int, help='initial pool share of host A (default half)')
    p.add_argument('--diverse', help='e.g. coding=14,rl=12,terminal=6: pick different traces (see pick_diverse)')
    p.add_argument('--replicate', type=int, default=1, help='repeat the picked VM set this many times (same images, WSS and commands)')
    p.add_argument('--one-host', action='store_true', help='place every VM on host A (bud05 only) with the whole pool')
    p.add_argument('--wss', type=Path, help='wss.py output of a DRAM-only run (per-VM working set)')
    p.add_argument('--wss-frac', type=float, action='append', default=[], help='e.g. 0.3 and 0.7')
    p.add_argument('--node0-mib', type=int, action='append', default=[],
                   help='also write realmix-cxlN.json with node 0 = N MiB for every VM')
    p.add_argument('--node0-uniform-mib', type=int, metavar='N',
                   help='reshape the input pool manifest and write realmix-uN.json')
    a = p.parse_args()
    src = json.loads(a.fixed78.read_text())
    if a.node0_uniform_mib is not None:
        n = a.node0_uniform_mib
        if n < 4 or n % 2 or any(v['tier'] != 'pool' for v in src['vms']):
            p.error('uniform node 0 needs an even MiB size of at least 4 and a pool manifest')
        with (a.out/f'realmix-u{n}.json').open('x') as stream:
            json.dump(uniform_node0(src, n), stream)
            stream.write('\n')
        return
    base = pick_diverse(src, {k: int(n) for k, n in (x.split('=') for x in a.diverse.split(','))}) if a.diverse else pick(src)
    keep = base * a.replicate
    commands = [dict(r, vm=new) for new, old in enumerate(keep) for r in src['commands'] if r['vm'] == old]
    counts = {}
    for old in keep:
        counts[src['vms'][old]['kind']] = counts.get(src['vms'][old]['kind'], 0) + 1
    wss = {r['vm']: r['wss_mib'] for r in json.loads(a.wss.read_text())['vms']} if a.wss else {}
    if wss:
        wss = {new: wss[new % len(base)] for new in range(len(keep)) if new % len(base) in wss}
    # VMs replaying the same trace list (e.g. RL siblings) share their largest working set: one shape, one template
    same = {}
    for new, old in enumerate(keep):
        same.setdefault(tuple(src['vms'][old].get('traces') or [new]), []).append(new)
    for group in same.values():
        if all(v in wss for v in group):
            top = max(wss[v] for v in group)
            wss.update({v: top for v in group})
    for name in ('pool', 'dram', *(f'cxl{n}' for n in a.node0_mib), *(f'wss{round(f * 100)}' for f in a.wss_frac)):
        profiles = []
        for new, old in enumerate(keep):
            vm = dict(src['vms'][old], session_pool=f'realmix-{new}')
            if a.vcpus:
                vm['vcpus'] = a.vcpus
            if a.one_host:
                vm['owner'] = 'A'
            if name == 'dram':
                n0 = vm['mib'] - 128
                vm.update(n0=n0, n1=128, node0_mean_mib=min(n0, vm['expected_mib']))
            elif name.startswith('cxl'):
                n0 = int(name[3:])
                vm.update(n0=n0, n1=vm['mib'] - n0, node0_mean_mib=min(n0, vm['expected_mib']))
            elif name.startswith('wss'):
                n0 = -(-int(256 + int(name[3:]) / 100 * wss[new]) // 64) * 64
                vm.update(n0=n0, n1=vm['mib'] - n0, node0_mean_mib=n0)
            profiles.append(vm)
        caps = {k: v for k, v in src['admission']['node0_cap_mib'].items() if k in counts}
        if name == 'dram':
            caps = {k: 16384 for k in caps}
        elif name.startswith('cxl'):
            caps = {k: int(name[3:]) for k in caps}
        elif name.startswith('wss'):
            caps = {k: max(v['n0'] for v in profiles if v['kind'] == k) for k in caps}
        _, used = fc_metadata_layout(profiles, shared=not a.one_host)
        plan = dict(src['admission'], pool_select=('fixed:0.78' if name == 'pool' else 'fixed:1.00'),
                    **({'node0_per_vm': True} if name.startswith('wss') else {}),
                    node0_cap_mib=caps, counts=counts, pool_counts=counts,
                    data_mib=a.data_mib, pool_mib=a.data_mib + 2048*len(used),
                    initial_pool_mib=(dict(A=a.data_mib, B=0) if a.one_host else
                                      dict(A=a.pool_a_mib or a.data_mib//2, B=a.data_mib-(a.pool_a_mib or a.data_mib//2))),
                    metadata_lanes=len(used), metadata_used_mib=used,
                    limits=dict(zip('AB', fc_mixed_admission(profiles, 1, receiver='lazy'))))
        steady = dict(src.get('steady', {}), extra={vm['session_pool']: [] for vm in profiles})
        manifest = dict(format=src['format'], seed=src['seed'], admission=plan, vms=profiles,
                        commands=commands, steady=steady)
        (a.out/f'realmix-{name}.json').write_text(json.dumps(manifest)+'\n')
        print(name, len(profiles), counts, {h: (l['dram_mib'], l['pool_mib']) for h, l in plan['limits'].items()})


if __name__ == '__main__':
    main()
