"""Real-image fleet at vCPU 8: coding, RL and Terminal-Bench VMs from fixed78, GUI VMs dropped.

usage: wide8.py FIXED78 OUT_DIR VCPUS
Shape = the price-card 'dram' shape (node 0 = whole guest, 128 MiB CXL node), so CPU and DRAM are
measured without tiering effects. Refill sessions (steady.extra) are kept for the kept session pools.
vCPU count is an assumption [가정]: benchmarks declare 1-4, we give 8.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, '/home/ijkim/agent-sandbox-cxl-wt/64/harness/trace-replay')
from experiment import fc_metadata_layout, fc_mixed_admission

KEEP = ('coding', 'rl', 'terminal')
DATA_MIB = 32768


def reshape(vm, vcpus):
    vm = dict(vm, vcpus=vcpus)
    n0 = vm['mib'] - 128
    vm.update(n0=n0, n1=128, node0_mean_mib=min(n0, vm['expected_mib']))
    kind, mib, _, size = vm['session_pool'].rsplit('-', 3)
    vm['session_pool'] = f'{kind}-{mib}-{vcpus}-{size}'
    return vm


def main():
    src = json.loads(Path(sys.argv[1]).read_text())
    out, vcpus = Path(sys.argv[2]), int(sys.argv[3])
    keep = [i for i, vm in enumerate(src['vms']) if vm['kind'] in KEEP]
    ids = {old: new for new, old in enumerate(keep)}
    profiles = [reshape(src['vms'][old], vcpus) for old in keep]
    commands = [dict(r, vm=ids[r['vm']]) for r in src['commands'] if r['vm'] in ids]
    pools = {vm['session_pool'] for vm in src['vms'] if vm['kind'] in KEEP}
    extra = {}
    rename = lambda k: '-'.join(k.rsplit('-', 3)[:2] + [str(vcpus), k.rsplit('-', 1)[1]])
    for key, groups in src['steady']['extra'].items():
        if key not in pools:
            continue
        extra[rename(key)] = [[dict(r, profile=dict(r['profile'], vcpus=vcpus)) for r in g] for g in groups]
    counts = {}
    for vm in profiles:
        counts[vm['kind']] = counts.get(vm['kind'], 0) + 1
    _, used = fc_metadata_layout(profiles)
    plan = dict(src['admission'], pool_select='fixed:1.00', node0_cap_mib={k: 16384 for k in src['admission']['node0_cap_mib']},
                counts=counts, pool_counts=counts, data_mib=DATA_MIB, pool_mib=DATA_MIB + 2048*len(used),
                initial_pool_mib=dict(A=DATA_MIB//2, B=DATA_MIB//2), metadata_lanes=len(used), metadata_used_mib=used,
                limits=dict(zip('AB', fc_mixed_admission(profiles, 1, receiver='lazy'))))
    planned = {rename(k): v for k, v in src['steady'].get('planned_cycles', {}).items() if k in pools}
    steady = dict(src['steady'], extra=extra, planned_cycles=planned)
    manifest = dict(format=src['format'], seed=src['seed'], admission=plan, vms=profiles, commands=commands, steady=steady)
    path = out/f'wide{vcpus}-dram.json'
    path.write_text(json.dumps(manifest)+'\n')
    owners = {h: sum(v['owner'] == h for v in profiles) for h in 'AB'}
    print(path, len(profiles), counts, owners, {k: len(v) for k, v in extra.items()},
          {h: (l['dram_mib'], l['pool_mib']) for h, l in plan['limits'].items()})


if __name__ == '__main__':
    main()
