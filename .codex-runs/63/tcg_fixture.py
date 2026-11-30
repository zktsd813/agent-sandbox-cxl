"""Eight RL siblings. A fresh overlay is required on every rotation."""
import json
import sys
from pathlib import Path

image = 'ct__faker-ruby__faker-2970.ext4'
profiles, commands, alternatives = [], [], []
for vm in range(8):
    pool = vm == 0
    profile = dict(id=f'rl-{vm}', kind='rl', record_id=vm, group='rl-0', session_pool='rl',
                   owner='A', tier='pool' if pool else 'dram', mib=768, n0=256 if pool else 768,
                   n1=512 if pool else 0, rootfs=image, vcpus=1, expected_mib=128, node0_mean_mib=64,
                   gap_scale=4, start_s=0, cwd='/', argv=['/bin/sh','-c'])
    rows = [dict(vm=vm, index=0, heavy=False, gap_s=0, command='test ! -e /tmp/used && touch /tmp/used'),
            dict(vm=vm, index=1, heavy=False, gap_s=4*2, command=f'sleep {5+vm} && test -e /tmp/used')]
    profiles.append(profile)
    commands.extend(rows)
    alternatives.append(dict(profile=dict(profile,id=f'rl-{vm+8}',record_id=vm+8), commands=rows))
plan = dict(memory='e2',pool_select='mixed',boot_jobs=4,host_cores=4,dram_mib_per_host=65536,
            tier_rss_p75_mib=dict(rl=128),node0_cap_mib=dict(rl=256),data_mib=32768,
            initial_pool_mib=dict(A=16384,B=16384),pool_mib=34816,metadata_lanes=1,metadata_used_mib=[32])
if '--dram' in sys.argv:
    # One rapid recycler on A and one independent long-running session on B.
    profiles = profiles[1:3]
    commands = []
    alternatives = []
    for vm,p in enumerate(profiles):
        p.update(group=None,owner='AB'[vm],session_pool=f'dram-{vm}')
        rows = [dict(vm=vm,index=0,heavy=False,gap_s=0,command='test ! -e /tmp/used && touch /tmp/used'),
                dict(vm=vm,index=1,heavy=False,gap_s=1,command='sleep 2' if vm==0 else 'sleep 120')]
        commands.extend(rows)
    plan.update(memory='dram',pool_mib=0,data_mib=0,initial_pool_mib=dict(A=0,B=0),metadata_lanes=0,metadata_used_mib=[])
    del plan['pool_select']
    extra = {p['session_pool']:[] for p in profiles}
else:
    extra = dict(rl=[alternatives])
Path(sys.argv[1]).write_text(json.dumps(dict(format='fc-e2-bundle-v3',seed=63,vms=profiles,
    admission=plan,commands=commands,steady=dict(duration_s=120,extra=extra))))
