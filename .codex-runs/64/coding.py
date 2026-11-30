"""Make three-way replay inputs using the same eight coding sessions."""
import argparse
import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO/'harness/trace-replay'))
from experiment import fc_metadata_layout, fc_mixed_admission

# Four per host, with heavy commands early in their recorded sessions.
KEEP = (14, 21, 40, 89, 13, 37, 45, 111)
DATA_MIB = 32768
DURATION = 150


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('fixed78', type=Path)
    p.add_argument('fixed100_prior', type=Path)
    p.add_argument('out', type=Path)
    args = p.parse_args()
    source = json.loads(args.fixed78.read_text())
    prior = json.loads(args.fixed100_prior.read_text())
    old100 = next(vm for vm in prior['vms'] if vm['kind'] == 'coding')
    ids = {old: new for new, old in enumerate(KEEP)}
    commands = [dict(row, vm=ids[row['vm']]) for row in source['commands'] if row['vm'] in ids]
    args.out.mkdir(parents=True, exist_ok=True)
    for ratio in (78, 100):
        profiles = [dict(source['vms'][old], session_pool=f'coding-{new}') for old, new in ids.items()]
        cap = source['admission']['node0_cap_mib']['coding'] if ratio == 78 else old100['n0']
        if ratio == 100:
            for vm in profiles:
                vm.update(n0=cap, n1=vm['mib']-cap, node0_mean_mib=old100['node0_mean_mib'])
        _, used = fc_metadata_layout(profiles)
        plan = dict(source['admission'],
                    pool_select=f'fixed:{ratio/100:.2f}', node0_cap_mib={'coding': cap},
                    counts={'coding': len(KEEP)}, pool_counts={'coding': len(KEEP)},
                    data_mib=DATA_MIB, pool_mib=DATA_MIB+2048*len(used),
                    initial_pool_mib=dict(A=DATA_MIB//2, B=DATA_MIB//2),
                    metadata_lanes=len(used), metadata_used_mib=used,
                    limits=dict(zip('AB', fc_mixed_admission(profiles, 2, receiver='lazy'))))
        steady = dict(duration_s=DURATION, extra={vm['session_pool']: [] for vm in profiles})
        # A slot that reaches the end can restore the same recorded session again.
        manifest = dict(format=source['format'], seed=source['seed'], admission=plan,
                        vms=profiles, commands=commands, steady=steady)
        (args.out/f'coding-fixed{ratio}.json').write_text(json.dumps(manifest)+'\n')


if __name__ == '__main__':
    main()
