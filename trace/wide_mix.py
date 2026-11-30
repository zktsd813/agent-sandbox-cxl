"""Real-image fleet that fills DRAM, with per-trace vCPU sizes [assumption].

usage: wide_mix.py --fixed78 F --width-run R1 --width-manifest M1 --mem-run R2 --mem-manifest M2 --out DIR --name N
                   [--coding 66 --rl-groups 5 --terminal 10 --charge-scale 1.25]
vCPU rule [가정]:
  coding / RL : 8 if the repo's commands reached >= 3 cores at vCPU 8 in PRIOR_RUN_DIR, else 2
  terminal    : 8 if a recorded command (vCPU 1 run) used >= 30 s CPU, else the declared cpus
Terminal traces that install packages over the network are left out (the microVMs have no network).
Admission charge per VM = min(material prior, charge-scale x measured mean DRAM of that material in the memory run).
"""
import argparse, collections, json, shlex, statistics as st, sys
from pathlib import Path

sys.path.insert(0, '/home/ijkim/agent-sandbox-cxl-wt/64/harness/trace-replay')
sys.path.insert(0, '/home/ijkim/agent-sandbox-cxl-latest/experiments/tier-ratio')
from experiment import fc_metadata_layout, fc_mixed_admission
from tb2_convert import chunks

SLOTS = dict(coding=66, rl_groups=5, terminal=10)
HEAVY_TB = ['fix-ocaml-gc']                    # compile-heavy, no network installs
LIGHT_TB = ['cancel-async-tasks', 'cobol-modernization', 'constraints-scheduling', 'filter-js-from-html', 'fix-git']
MODELS = ['Terminus2__Claude-Opus-4.6', 'Terminus2__Kimi-k2.5']
TB = Path('/Serverless/agent-sandbox-cxl/tb2'); TRAJ = Path('/home/ijkim/agent-sandbox-cxl-latest/experiments/tier-ratio/.local/tb2/traj')
DATA_MIB = 32768
NETWORK = ('apt-get update', 'apt-get install', 'apt install', 'pip install', 'pip3 install', 'npm install', 'curl ', 'wget ')


def measured(run, manifest):
    kind = {i: v['kind'] for i, v in enumerate(manifest['vms'])}
    ev = [json.loads(l) for l in open(run/'events.jsonl')]
    peak = collections.defaultdict(float)
    for e in ev:
        if e['event'] == 'command' and e.get('cpu_s') is not None and e.get('exec_s', 0) >= 1 and kind[e['vm']] != 'terminal':
            repo = e['source'].rsplit('-', 1)[0]
            peak[repo] = max(peak[repo], e['cpu_s']/e['exec_s'])
    dram = collections.defaultdict(list)
    for e in ev:
        if e['event'] == 'resource':
            for x in e['hosts'].values():
                for vm, r in x['vms'].items():
                    dram[kind[int(vm[3:])]].append(r['dram_mib'])
    return peak, {k: st.mean(v) for k, v in dram.items()}


def tb_profile(task, model, payload, tb_images):
    """Terminal profile + rows, the same conversion bundle2fc.tb_commands does."""
    result = TB/'runs'/model/task/'result.json'; traj = TRAJ/model/f'{task}.json'; img = TB/'images'/f'tb2-{task}'/'image.json'
    original = json.loads(result.read_text()); meta = json.loads(img.read_text())
    keys = chunks(json.loads(traj.read_bytes())); obs = original['commands']
    assert len(keys) == len(obs) and keys
    text = ''.join(k['keys'] for k in keys)
    if any(n in text for n in NETWORK):
        raise ValueError(f'{model}/{task} installs over the network')
    directory = f'tb-{model}-{task}'; host = payload/directory; host.mkdir(parents=True, exist_ok=True); guest = '/e2-replay/'+directory
    env = dict(v.split('=', 1) for v in meta['env']); env.update(HOME='/root', TERM='xterm-256color', HOSTNAME='tb2-microvm')
    (host/'rc').write_text('[ ! -f /etc/bash.bashrc ] || . /etc/bash.bashrc\n[ ! -f ~/.bashrc ] || . ~/.bashrc\n' +
                           '''PROMPT_COMMAND='__trx_rc=$?; echo $__trx_rc >&9'"${PROMPT_COMMAND:+;$PROMPT_COMMAND}"\n''')
    cmd = ['/microvm/busybox', 'env', '-i', *[f'{k}={v}' for k, v in env.items()], meta.get('shell') or '/bin/bash', '--rcfile', guest+'/rc', '-i']
    (host/'shell').write_text('#!/microvm/busybox sh\nexec '+shlex.join(cmd)+'\n'); (host/'shell').chmod(0o755)
    (host/'count').write_text(str(len(keys))+'\n'); (host/'step-control').touch()
    rows, gap = [], 0
    for j, (k, m) in enumerate(zip(keys, obs)):
        (host/f'{j:03d}.keys').write_bytes(k['keys'].encode('utf8', 'surrogateescape'))
        (host/f'{j:03d}.allow').write_text(str(k['allow']))
        rows.append(dict(command=f'/e2-replay/tb {guest} {j}', source=str(traj), source_index=j, gap_s=gap+k['gap'],
                         expected_rc=m['rc'] if m['rc'] >= 0 else None, heavy=m['busy_ticks'] >= 100, index=j))
        last = j+1 == len(keys) or keys[j+1]['step'] != k['step']
        gap = max(0, round(k['allow']-m['wall_ns']/1e9)) if last else 0
    heavy = max(m['busy_ticks'] for m in obs)/100 >= 30
    root = tb_images/f'tb2-{task}'/'rootfs.ext4'
    existing = [p for p in Path('/Serverless/agent-sandbox-cxl/wt48').glob(f'*/tb-images/tb2-{task}/rootfs.ext4') if p.is_file()]
    profile = dict(id=f'terminal-{model}-{task}', kind='terminal', cwd=meta.get('working_dir') or '/app', argv=['/bin/sh', '-c'],
                   group=None, start_s=0, name=task, image=str(existing[0].resolve() if existing else root), rootfs=f'tb2-{task}.ext4',
                   image_digest=original['image'][0], image_meta=str(img), result=str(result), trajectory=str(traj), model=model,
                   mib=original['meta']['memory_mib'], record_id=str(result), tb_payload=directory)
    return profile, rows, (8 if heavy else original['meta']['cpus'])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for k in ('fixed78', 'width_run', 'width_manifest', 'mem_run', 'mem_manifest', 'out'):
        ap.add_argument('--'+k.replace('_', '-'), type=Path, required=True)
    ap.add_argument('--name', required=True)
    ap.add_argument('--coding', type=int, default=66); ap.add_argument('--rl-groups', type=int, default=5)
    ap.add_argument('--terminal', type=int, default=10); ap.add_argument('--charge-scale', type=float, default=1.25)
    ap.add_argument('--pool-cap-scale', type=float, help='CXL pool: guest node 0 = scale x fixed-ratio cap (coding 1536, RL 896, TB 640 MiB), rest on CXL')
    a = ap.parse_args()
    SLOTS.update(coding=a.coding, rl_groups=a.rl_groups, terminal=a.terminal)
    src = json.loads(a.fixed78.read_text()); out = a.out; payload = out/'payload-tb'; tb_images = out/'tb-images'
    peak, _ = measured(a.width_run, json.loads(a.width_manifest.read_text()))
    _, mean_mib = measured(a.mem_run, json.loads(a.mem_manifest.read_text()))
    mean_mib = {k.split('/')[0]: v for k, v in mean_mib.items()}
    vcpu_of = lambda name: 8 if peak.get(name.rsplit('-', 1)[0], 0) >= 3 else 2
    rows_of = collections.defaultdict(list)
    for r in src['commands']:
        rows_of[r['vm']].append(r)
    slots = []                                             # (profile, rows, vcpus)
    # coding: initial VMs, then refill sessions promoted to slots
    coding_pool = [(dict(v), rows_of[i]) for i, v in enumerate(src['vms']) if v['kind'] == 'coding']
    coding_pool += [(dict(g[0]['profile']), g[0]['commands']) for g in src['steady']['extra']['coding-16384-4-1']]
    if SLOTS['coding'] > len(coding_pool):
        # More slots than distinct sessions: replay the first sessions again in extra VMs (like RL replicas).
        dup = [(dict(p, id=p['id']+'-dup'), rows) for p, rows in coding_pool[:SLOTS['coding']-len(coding_pool)]]
        print(f'coding: {len(dup)} sessions replayed twice')
        coding_pool = coding_pool + dup
    for p, rows in coding_pool[:SLOTS['coding']]:
        slots.append((p, rows, vcpu_of(p['name'])))
    coding_extra = coding_pool[SLOTS['coding']:]
    # RL: whole groups of 8
    groups = collections.defaultdict(list)
    for i, v in enumerate(src['vms']):
        if v['kind'] == 'rl':
            groups[v['group']].append((dict(v), rows_of[i]))
    rl_groups = list(groups.values())
    rl_extra_all = src['steady']['extra']['rl-2048-4-8']
    promoted = SLOTS['rl_groups'] - len(rl_groups)
    for g in rl_extra_all[:promoted]:
        rl_groups.append([(dict(r['profile']), r['commands']) for r in g])
    rl_extra = rl_extra_all[promoted:] + src['steady']['extra']['rl-7168-4-8']
    for n, g in enumerate(rl_groups):
        c = vcpu_of(g[0][0]['name'])
        for p, rows in g:
            slots.append((dict(p, group=f'rl-{n}'), rows, c))
    # terminal: network-free traces only
    tb = {}
    for task in HEAVY_TB + LIGHT_TB:
        for model in MODELS:
            try:
                tb[(task, model)] = tb_profile(task, model, payload, tb_images)
            except (ValueError, FileNotFoundError, AssertionError) as err:
                print('skip', model, task, err)
    heavy = [k for k in tb if k[0] in HEAVY_TB]; light = [k for k in tb if k[0] in LIGHT_TB]
    term = heavy[:3] + light[:SLOTS['terminal']-3]
    for k in term:
        slots.append(tb[k])
    # admission charge from measured DRAM
    charge = {k: min(prior_mib, a.charge_scale*mean_mib[k]) for k, prior_mib in
              (('coding', 2288.781), ('rl', 1349.484), ('terminal', 989.504))}
    profiles, commands, mem = [], [], dict(A=0.0, B=0.0)
    base_caps = dict(coding=1536, rl=896, terminal=640)
    caps = {k: max(128, round(a.pool_cap_scale*v/128)*128) for k, v in base_caps.items()} if a.pool_cap_scale else {}
    order = sorted(range(len(slots)), key=lambda i: (slots[i][0]['kind'] != 'rl', -slots[i][2]))
    group_owner = {}
    for vm_new, i in enumerate(order):
        p, rows, c = slots[i]
        p = {k: v for k, v in p.items() if k not in ('session_pool', 'owner', 'tier', 'n0', 'n1', 'node0_mean_mib', 'expected_mib', 'fixed_ratio')}
        if p['kind'] == 'rl':
            owner = group_owner.setdefault(p['group'], 'AB'[len(group_owner) % 2])
        else:
            owner = min('AB', key=lambda h: mem[h])
        exp = min(charge[p['kind']], p['mib'] - 128)
        mem[owner] += exp
        size = 8 if p['kind'] == 'rl' else 1
        n0 = min(caps[p['kind']], p['mib']-128) if a.pool_cap_scale else p['mib']-128
        p.update(vcpus=c, owner=owner, tier='pool', n0=n0, n1=p['mib']-n0, node0_mean_mib=min(n0, exp), expected_mib=exp, fixed_ratio=True,
                 session_pool=f"{p['kind']}-{p['mib']}-{c}-{size}")
        profiles.append(p)
        commands += [dict(r, vm=vm_new) for r in rows]
    # refill pools, split by the same vCPU rule; every slot pool needs a key
    extra = {p['session_pool']: [] for p in profiles}
    for p, rows in coding_extra:
        extra.setdefault(f"coding-{p['mib']}-{vcpu_of(p['name'])}-1", []).append([dict(profile=p, commands=rows)])
    for g in rl_extra:
        c = vcpu_of(g[0]['profile']['name'])
        extra.setdefault(f"rl-{g[0]['profile']['mib']}-{c}-8", []).append(g)
    for k in tb:
        if k not in term:
            p, rows, c = tb[k]
            extra.setdefault(f"terminal-{p['mib']}-{c}-1", []).append([dict(profile=p, commands=rows)])
    extra = {k: v for k, v in extra.items() if k in {p['session_pool'] for p in profiles}}
    _, used = fc_metadata_layout(profiles)
    counts = dict(collections.Counter(p['kind'] for p in profiles))
    data_mib = 65536 - 2048*len(used) if a.pool_cap_scale else DATA_MIB
    plan = dict(src['admission'], pool_select=f'fixed-cap:{a.pool_cap_scale:g}' if a.pool_cap_scale else 'fixed:1.00',
                node0_cap_mib=dict({k: 16384 for k in src['admission']['node0_cap_mib']}, **caps),
                counts=counts, pool_counts=counts, tier_rss_p75_mib=dict(src['admission']['tier_rss_p75_mib'], **charge),
                data_mib=data_mib, pool_mib=data_mib + 2048*len(used),
                initial_pool_mib=dict(A=data_mib//2, B=data_mib - data_mib//2), metadata_lanes=len(used), metadata_used_mib=used,
                limits=dict(zip('AB', fc_mixed_admission(profiles, 1, receiver='lazy'))))
    steady = dict(duration_s=src['steady']['duration_s'], planned_cycles={k: 1 for k in extra}, extra=extra)
    manifest = dict(format=src['format'], seed=src['seed'], admission=plan, vms=profiles, commands=commands, steady=steady)
    (out/f'{a.name}.json').write_text(json.dumps(manifest)+'\n')
    print('VMs', len(profiles), counts, 'per host', dict(collections.Counter(p['owner'] for p in profiles)))
    print('vCPU mix', dict(collections.Counter((p['kind'], p['vcpus']) for p in profiles)),
          'vCPU per host', {h: sum(p['vcpus'] for p in profiles if p['owner'] == h) for h in 'AB'})
    print('terminal', [(p['name'], p['model'][11:], p['vcpus'], p['owner']) for p in profiles if p['kind'] == 'terminal'])
    print('charge MiB', {k: round(v) for k, v in charge.items()}, 'expected guest GiB', {h: round(v/1024, 1) for h, v in mem.items()})
    print('limits', {h: (l['dram_mib'], l['pool_mib']) for h, l in plan['limits'].items()})
    print('refill pools', {k: len(v) for k, v in extra.items()})
    print('repo vCPU', {r: (8 if v >= 3 else 2) for r, v in sorted(peak.items())})


if __name__ == '__main__':
    main()
