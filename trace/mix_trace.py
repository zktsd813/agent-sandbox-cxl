"""Finite mixed workload sized so that DRAM-only takes about two hours; real-image commands only.

usage: mix_trace.py --fixed78 F --azure DIR --width-run R --width-manifest M --exec-runs R1,R2 --out DIR --payload DIR
                    [--hosts 2 --load 1.3 --arrive-minutes 70 --shares human=0.5,auto=0.3,rl=0.15,terminal=0.05]
Writes <out>/mix-dram.json and <out>/mix-pool.json (same sessions, two memory shapes) and prints the sizing.

Session kinds (chosen by a measurable trait, the share of VM time spent running commands):
  human    : a user is in the loop. Skeleton = one Azure GitHub Copilot agent session (turns, tool calls per
             turn, user idle between turns); content = real commands of one SWE-bench Multilingual repo, in
             order, with the recorded LLM waits. Cut at --human-max-minutes [가정]. Mostly idle; holds memory.
  auto     : no user. k (1..--auto-max-tasks) SWE-bench trajectories of one repo back to back with their
             recorded LLM waits (measured 9-20% of VM time inside commands). Uses CPU in bursts.
  rl       : synchronous RL groups (8 siblings released together every --rl-step-s) [가정: training next to
             serving]. Siblings share a host; they are not moved.
  terminal : Terminal-Bench 2.0 Terminus-2 trajectories without network installs (compile-heavy fix-ocaml-gc
             included).
Arrivals: Poisson over --arrive-minutes. Rates are set from the live-VM shares (--shares) and --load = memory
demand / DRAM-only capacity during the arrival window, using measured DRAM per VM of each kind [실측, 11-30 and
12-01 runs] and the nominal session length (recorded waits + measured median command time).
vCPU [가정] and memory shapes are the long_trace.py rules (pool: guest node 0 = --cap-scale x fixed-ratio cap).
"""
import argparse, collections, heapq, json, random, statistics as st, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'harness/trace-replay'))
sys.path.insert(0, str(HERE))
from experiment import fc_metadata_layout, fc_mixed_admission
import long_trace as lt
import wide_mix

CODING_MIB = 6144
# Measured mean host DRAM per live VM, GiB, DRAM-only shape [실측]: human = 12-01 long2 (Azure-shaped),
# auto/rl/terminal = 11-30 wide150 (back-to-back sessions). Keyed by (kind, vCPUs).
MEM_GIB = {('human', 8): 1.13, ('human', 2): 0.41, ('auto', 8): 2.30, ('auto', 2): 0.65,
           ('rl', 8): 1.08, ('rl', 2): 0.25, ('terminal', 8): 0.49, ('terminal', 1): 0.12}
CPU_CORES = {('human', 8): 0.073, ('human', 2): 0.016, ('auto', 8): 0.413, ('auto', 2): 0.057,
             ('rl', 8): 0.277, ('rl', 2): 0.026, ('terminal', 8): 0.208, ('terminal', 1): 0.007}


def measured_exec(runs):
    ex = collections.defaultdict(list)
    for run in runs:
        for line in open(Path(run)/'events.jsonl'):
            e = json.loads(line)
            if e['event'] == 'command' and 'exec_s' in e:
                ex[(e['source'], e['source_index'])].append(e['exec_s'])
    return {k: st.median(v) for k, v in ex.items()}


def queue_model(sessions, capacity_gib, horizon_s=6*3600):
    """FIFO first-fit admission by memory, no contention [계산]. sessions: (release, dur, mem, n_vms)."""
    order = sorted(sessions)
    waiting, running, used, t, finish, waits = list(order), [], 0.0, 0.0, 0.0, []
    while waiting or running:
        progressed = True
        while progressed:
            progressed = False
            for i, (rel, dur, mem, n) in enumerate(waiting):
                if rel > t:
                    break
                if used + mem <= capacity_gib:
                    used += mem; heapq.heappush(running, (t+dur, mem)); waits.append(t-rel); finish = max(finish, t+dur)
                    waiting.pop(i); progressed = True
                    break
        nxt = [running[0][0]] if running else []
        nxt += [w[0] for w in waiting if w[0] > t][:1]
        if not nxt or t > horizon_s:
            break
        t = min(nxt)
        while running and running[0][0] <= t:
            used -= heapq.heappop(running)[1]
    return finish, waits


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for k in ('fixed78', 'azure', 'width_run', 'width_manifest', 'out', 'payload'):
        ap.add_argument('--'+k.replace('_', '-'), type=Path, required=True)
    ap.add_argument('--exec-runs', required=True, help='comma-separated run dirs with measured command times')
    ap.add_argument('--payload-src', type=Path, default=Path('/Serverless/agent-sandbox-cxl/wt48/63/payload'))
    ap.add_argument('--hosts', type=int, default=2, help='hosts the trace is sized for (capacity scales with it)')
    ap.add_argument('--capacity-gib', type=float, default=90, help='measured VM DRAM per host at the admission limit')
    ap.add_argument('--pool-gain', type=float, default=1.2, help='pool capacity / DRAM-only capacity [가정, capacity.py]')
    ap.add_argument('--load', type=float, default=1.3, help='memory demand / DRAM-only capacity while sessions arrive')
    ap.add_argument('--arrive-minutes', type=float, default=70)
    ap.add_argument('--shares', default='human=0.5,auto=0.3,rl=0.15,terminal=0.05', help='live-VM shares at DRAM-only capacity')
    ap.add_argument('--human-max-minutes', type=float, default=30)
    ap.add_argument('--auto-max-tasks', type=int, default=6)
    ap.add_argument('--rl-step-s', type=float, default=600)
    ap.add_argument('--reserve-gib', type=float, default=16)
    ap.add_argument('--cap-scale', type=float, default=1)
    ap.add_argument('--slot-margin', type=float, default=1.4, help='slots per pool = margin x nominal pool-run live VMs')
    ap.add_argument('--seed', type=int, default=11)
    ap.add_argument('--plan', action='store_true', help='print the sizing only, write nothing')
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    shares = {k: float(v) for k, v in (x.split('=') for x in a.shares.split(','))}
    src = json.loads(a.fixed78.read_text())
    peak, _ = wide_mix.measured(a.width_run, json.loads(a.width_manifest.read_text()))
    vcpu_of = lambda name: 8 if peak.get(name.rsplit('-', 1)[0], 0) >= 3 else 2
    exm = measured_exec(a.exec_runs.split(','))
    exe = lambda r: exm.get((r['source'], r['source_index']), 3.0)
    Tarr = a.arrive_minutes*60
    cap_d = a.capacity_gib*a.hosts

    streams, base = lt.coding_streams(src, a.payload_src)
    repos = sorted(streams)
    traces = {repo: [] for repo in repos}               # per repo: list of traces, each a list of (cmd, row)
    for repo in repos:
        cur = None
        for cmd, r in streams[repo]:
            if r['source'] != cur:
                traces[repo].append([]); cur = r['source']
            traces[repo][-1].append((cmd, r))
    sk = [s for s in lt.skeletons(a.azure) if sum(n for _, n in s) >= 1]

    # ---- one-session builders (also used to estimate mean length and memory)
    cursor = collections.Counter(); tcursor = collections.Counter()
    def human(repo, s):
        rows, clock, limit = [], 0.0, a.human_max_minutes*60
        for turn, (idle, n) in enumerate(s):
            if turn and clock + idle >= limit:
                break
            clock += idle if turn else 0.0
            for j in range(min(n, 40)):
                stream = streams[repo]
                if cursor[repo] >= len(stream):
                    cursor[repo] = 0
                cmd, r = stream[cursor[repo]]; cursor[repo] += 1
                gap = (idle if turn else 0.0) if j == 0 else r.get('gap_s', 0)
                clock += (r.get('gap_s', 0) if j else 0) + exe(r)
                rows.append((cmd, r, gap, turn))
        return rows
    def auto(repo, k):
        rows = []
        for task in range(k):
            tr = traces[repo][tcursor[repo] % len(traces[repo])]; tcursor[repo] += 1
            for cmd, r in tr:
                rows.append((cmd, r, r.get('gap_s', 0), task))
        return rows
    def length(rows):
        return sum(g + exe(r) for _, r, g, _ in rows)

    # ---- mean length and memory per kind (sampled), then arrival rates
    probe = {}
    hs = [human(rnd.choice(repos), rnd.choice(sk)) for _ in range(3000)]
    probe['human'] = (st.mean(length(x) for x in hs),
                      st.mean(MEM_GIB[('human', vcpu_of(base[x[0][1]['source'].rsplit('-', 1)[0]]['name']))] for x in hs if x))
    au = [(repo, rnd.randint(1, a.auto_max_tasks)) for repo in (rnd.choice(repos) for _ in range(2000))]
    probe['auto'] = (st.mean(length(auto(r, k)) for r, k in au), st.mean(MEM_GIB[('auto', vcpu_of(base[r]['name']))] for r, _ in au))
    cursor.clear(); tcursor.clear()
    gby = collections.defaultdict(list)
    for i, v in enumerate(src['vms']):
        if v['kind'] == 'rl':
            gby[v['group']].append((dict(v), [r for r in src['commands'] if r['vm'] == i]))
    rl_src = list(gby.values())
    for key in ('rl-2048-4-8', 'rl-7168-4-8'):
        rl_src += [[(dict(r['profile']), r['commands']) for r in g] for g in src['steady']['extra'][key]]
    rl_src = [g for g in rl_src if g[0][0]['mib'] == 2048]
    glen = lambda g: max(sum(r.get('gap_s', 0) + exe(r) for r in rows) for _, rows in g)
    probe['rl'] = (st.mean(glen(g) for g in rl_src), st.mean(MEM_GIB[('rl', vcpu_of(g[0][0]['name']))] for g in rl_src))
    tb = {}
    for task in wide_mix.HEAVY_TB + wide_mix.LIGHT_TB:
        for model in wide_mix.MODELS:
            try:
                tb[(task, model)] = wide_mix.tb_profile(task, model, a.out/'payload-tb', a.out/'tb-images')
            except (ValueError, FileNotFoundError, AssertionError):
                pass
    tbl = sorted(tb)
    tlen = lambda rows: sum(r['gap_s'] + 3.0 for r in rows)
    probe['terminal'] = (st.mean(tlen(tb[k][1]) for k in tbl), st.mean(MEM_GIB[('terminal', 8 if tb[k][2] == 8 else 1)] for k in tbl))
    mem_per_vm = sum(shares[k]*probe[k][1] for k in shares)
    n_star = a.load*cap_d/mem_per_vm                     # live VMs the arrivals would hold if never queued
    rate = {k: shares[k]*n_star/probe[k][0] for k in shares}   # VMs per second
    rate['rl'] /= 8                                           # groups per second
    groups_per_step = max(1, round(rate['rl']*a.rl_step_s))
    print(f'sizing for {a.hosts} host(s): DRAM-only capacity {cap_d:.0f} GiB of VM DRAM [실측 limit], load {a.load}, '
          f'arrivals over {a.arrive_minutes:.0f} min')
    for k in shares:
        print(f'  {k}: mean length {probe[k][0]/60:.1f} min, DRAM per VM {probe[k][1]:.2f} GiB, '
              f'arrivals {rate[k]*60:.2f}/min{" groups" if k == "rl" else ""}')
    print(f'  live VMs if never queued {n_star:.0f}; DRAM-only holds about {cap_d/mem_per_vm:.0f}; RL groups per step {groups_per_step}')

    # ---- draw the sessions
    sessions = []                                         # (kind, key-tuple, release, members) ; members = [(profile, rows)]
    out_groups = collections.defaultdict(list)
    model = []                                            # (release, nominal length, DRAM GiB, VMs) [계산]
    payload_rows = {}
    def arrivals(per_s):
        t, xs = rnd.expovariate(per_s), []
        while t < Tarr:
            xs.append(t); t += rnd.expovariate(per_s)
        return xs
    def coding_session(kind, i, release, repo, rows):
        blob, packed, out = bytearray(), {}, []
        for idx, (cmd, r, gap, turn) in enumerate(rows):
            if cmd not in packed:
                packed[cmd] = (len(blob), len(cmd)); blob.extend(cmd)
            out.append(dict(command=r['command'], source=r['source'], source_index=r['source_index'], gap_s=round(gap, 3),
                            recorded_gap_s=r.get('recorded_gap_s', 0), expected_rc=r.get('expected_rc'), heavy=r['heavy'],
                            heavy_source=r.get('heavy_source'), dram_cpu_s=r.get('dram_cpu_s'),
                            measured_vcpu_s=r.get('measured_vcpu_s'), packed=list(packed[cmd]), index=idx, turn=turn))
        name = f'mix-{kind}-{i}.bin'
        payload_rows[name] = bytes(blob)
        b = base[repo]; c = vcpu_of(b['name'])
        prof = {k: b[k] for k in ('cwd', 'argv', 'image', 'image_digest', 'rootfs', 'name', 'gap_scale') if k in b}
        prof.update(id=f'mix-{kind}-{i}', kind='coding', record_id=f'mix-{kind}-{i}', shell_blob=name, traces=[repo], start_s=0,
                    session_kind=kind)
        out_groups[('coding', c, CODING_MIB, 1, kind)].append([dict(profile=prof, commands=out, release_s=round(release, 3))])
        model.append((release, sum(x['gap_s'] + exe(x) for x in out), MEM_GIB[(kind, c)], 1))
    for i, rel in enumerate(arrivals(rate['human'])):
        repo = rnd.choice(repos); rows = human(repo, rnd.choice(sk))
        if rows:
            coding_session('human', i, rel, repo, rows)
    for i, rel in enumerate(arrivals(rate['auto'])):
        repo = rnd.choice(repos)
        coding_session('auto', i, rel, repo, auto(repo, rnd.randint(1, a.auto_max_tasks)))
    step, k = 0, 0
    while step*a.rl_step_s < Tarr:
        for _ in range(groups_per_step):
            g = rl_src[k % len(rl_src)]; k += 1
            c = vcpu_of(g[0][0]['name']); members = []
            for p, rows in g:
                p = {kk: vv for kk, vv in p.items() if kk not in lt.wide_mix_slot_fields()}
                p.update(record_id=f'mix-rl-{k}-{len(members)}', session_kind='rl')
                members.append(dict(profile=p, commands=rows, release_s=round(step*a.rl_step_s, 3)))
            out_groups[('rl', c, 2048, 8, 'rl')].append(members)
            model.append((step*a.rl_step_s, glen(g), 8*MEM_GIB[('rl', c)], 8))
        step += 1
    n_tb = 0
    for rel in arrivals(rate['terminal']):
        p, rows, c = tb[tbl[n_tb % len(tbl)]]; n_tb += 1
        out_groups[('terminal', c, p['mib'], 1, 'terminal')].append(
            [dict(profile=dict(p, record_id=f'mix-tb-{n_tb}', session_kind='terminal'), commands=rows, release_s=round(rel, 3))])
        model.append((rel, tlen(rows), MEM_GIB[('terminal', 8 if c == 8 else 1)], 1))

    # ---- nominal outcome [계산]
    fin_d, w_d = queue_model(model, cap_d)
    fin_p, w_p = queue_model(model, cap_d*a.pool_gain)
    count = collections.Counter(key[4] for key, gs in out_groups.items() for _ in gs)
    print('sessions', dict(count), '| RL groups', k, f'(distinct {len(rl_src)})', '| TB', n_tb)
    print(f'nominal finish [계산, no contention]: DRAM-only {fin_d/60:.0f} min (mean queue wait {st.mean(w_d)/60:.1f} min); '
          f'pool x{a.pool_gain} {fin_p/60:.0f} min (mean queue wait {st.mean(w_p)/60:.1f} min)')
    reuse = collections.Counter(r['source'] for gs in out_groups.values() for g in gs for m in g for r in m['commands'])
    print(f'distinct traces used {len(reuse)}; command rows {sum(reuse.values())}')

    # ---- nominal live VMs of each pool in the pool run -> slots
    live = collections.defaultdict(list)
    for key, gs in out_groups.items():
        for g in gs:
            L = max(sum(r['gap_s'] + exe(r) for r in m['commands']) for m in g)
            live[key] += [(g[0]['release_s'], 1), (g[0]['release_s'] + L, -1)]
    slots = {}
    scale = min(1.0, cap_d*a.pool_gain/(a.load*cap_d))      # the pool run cannot hold more than its capacity
    for key, e in live.items():
        e.sort(); c = pk = 0
        for _, d in e:
            c += d; pk = max(pk, c)
        slots[key] = max(2, round(a.slot_margin*pk*scale)) if key[3] == 1 else max(2, round(a.slot_margin*pk*scale))
    print('slots per pool (sessions at once):', {f'{k[4]}{k[1]}': v for k, v in sorted(slots.items())},
          'VM slots', sum(v*k[3] for k, v in slots.items()))
    if a.plan:
        return

    a.out.mkdir(parents=True, exist_ok=True); a.payload.mkdir(parents=True, exist_ok=True)
    for name, blob in payload_rows.items():
        (a.payload/name).write_bytes(blob)
    for shape in ('dram', 'pool'):
        profiles, extra = [], {}
        caps = {kk: round(a.cap_scale*v/128)*128 for kk, v in lt.BASE_CAP.items()}
        gid = 0
        for key in sorted(slots):
            kind, c, mib, size, cls = key
            pool_key = f'{cls}-{mib}-{c}-{size}'
            extra[pool_key] = out_groups[key]
            for f in range(slots[key]):
                proto = out_groups[key][0]
                for m in range(size):
                    w = proto[m]['profile']
                    n0 = min(caps[kind], mib-128) if shape == 'pool' else mib-128
                    exp = min(lt.CHARGE[kind], mib-128)
                    p = dict(w, kind=kind, vcpus=c, mib=mib, owner='AB'[len(profiles) % 2] if a.hosts == 2 else 'A', tier='pool',
                             n0=n0, n1=mib-n0, node0_mean_mib=min(n0, exp), expected_mib=exp, fixed_ratio=True, session_pool=pool_key,
                             group=f'{kind}-g{gid}' if size > 1 else None, start_s=0)
                    profiles.append(p)
                gid += 1
        _, used = fc_metadata_layout(profiles)
        counts = dict(collections.Counter(p['kind'] for p in profiles))
        data_mib = 65536 - 2048*len(used)
        hosts = ('A', 'B') if a.hosts == 2 else ('A',)
        plan = dict(src['admission'], pool_select=f'fixed-cap:{a.cap_scale:g}' if shape == 'pool' else 'fixed:1.00',
                    node0_cap_mib=dict({kk: 16384 for kk in src['admission']['node0_cap_mib']}, **(caps if shape == 'pool' else {})),
                    counts=counts, pool_counts=counts,
                    tier_rss_p75_mib=dict(src['admission']['tier_rss_p75_mib'], **{kk: min(v, CODING_MIB-128) for kk, v in lt.CHARGE.items()}),
                    data_mib=data_mib, pool_mib=data_mib + 2048*len(used),
                    initial_pool_mib=dict(A=data_mib//2, B=data_mib - data_mib//2) if a.hosts == 2 else dict(A=data_mib, B=0),
                    metadata_lanes=len(used), metadata_used_mib=used,
                    limits=dict(zip(hosts, fc_mixed_admission(profiles, 1, receiver='lazy'))))
        steady = dict(queue=True, duration_s=4*3600, dram_reserve_mib=int(a.reserve_gib*1024), planned_cycles={kk: 1 for kk in extra}, extra=extra)
        manifest = dict(format=src['format'], seed=a.seed, admission=plan, vms=profiles, commands=[], steady=steady,
                        workload=dict(hosts=a.hosts, load=a.load, arrive_minutes=a.arrive_minutes, shares=shares,
                                      sessions=dict(count), rl_groups=k, tb_sessions=n_tb,
                                      nominal_finish_min=dict(dram=round(fin_d/60, 1), pool=round(fin_p/60, 1))))
        (a.out/f'mix-{shape}.json').write_text(json.dumps(manifest)+'\n')
        print(shape, 'VM slots', len(profiles), counts, 'metadata lanes', len(used), 'CXL data GiB', data_mib/1024)


if __name__ == '__main__':
    main()
