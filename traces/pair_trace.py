"""Fair and skewed two-host trace pair built from ONE session list; real-image commands only.

usage: pair_trace.py --fixed78 F --azure DIR --width-run R --width-manifest M --exec-runs R1,R2 --out DIR --payload DIR
                     [--tag wp --load 1.1 --human 0.55 --affinity 0.2 --count-slack 8 --minutes 150]
       pair_trace.py --predict A.json B.json --exec-runs R1,R2 [--windows 300-6300,8100-12600]

Sessions come from one arrival stream for both hosts. The trait that matters is the wait between commands:
  human    : a user in the loop. An Azure Copilot agent session skeleton (user idle between turns, tool calls per turn)
             filled with real commands of one SWE-bench Multilingual repo and their recorded model waits; cut at 30 min.
  auto     : no user. 1..6 SWE-bench trajectories of one repo back to back, recorded model waits.
  rl       : 8 DIFFERENT trajectories of one repo released together, recorded model waits x1. --rl-jobs jobs release
             groups every --rl-step-s from a random phase [가정: tasks of one repo stand in for one task's rollouts].
  terminal : Terminal-Bench 2.0 Terminus-2 trajectories without network installs.
Memory load = VM DRAM the sessions would hold if all were admitted / (2 x --capacity-gib), from measured per-VM means.

Host assignment is the only difference between the two traces:
  fair : every session (an RL group as one unit) goes to the host with fewer live VMs
         [가정: request-based spread with equal requests = spread by count].
  skew : the same, except a share --affinity of sessions go to their image's home host while the live-VM gap stays
         within --count-slack. Images whose commands spread over >= 3 cores in the vCPU-8 width run [실측] live on A,
         the rest on B [가정: image locality].
Each manifest is one host's part (owner A). Pinned and DRAM-only, the two parts never interact, so they can run one
after the other or on two machines at once. The plan records the two-host CXL geometry: 32 DAX lanes of 2 GiB, one
for metadata, 31 (62 GiB) for data.

Prediction [계산]: same pinned placement, three memory setups.
  dram     : --capacity-gib of VM DRAM per host (79 GiB measured at the admission limit, 12-01)
  expander : + 31 GiB CXL per host (the 62 GiB of data split in half)
  pool     : + 62 GiB CXL shared by both hosts
FIFO admission by measured mean DRAM per VM; no slowdown (CXL tax ignored); no moves. CPU per second = per-command
measured CPU time / exec time from --exec-runs, capped at the VM's vCPUs.
"""
import argparse, collections, heapq, json, random, statistics as st, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'harness'))
sys.path.insert(0, str(HERE))
from experiment import fc_metadata_plan, fc_mixed_admission
import long_trace as lt
import wide_mix
from input_paths import PAYLOAD
from mix_trace import MEM_GIB, CPU_CORES, CODING_MIB

DROP = {('fluent__fluentd-3616', 34)}   # never finishes without network (12-01)
CXL_DATA_GIB = 62
WAIT_BINS = (2, 30, 120, float('inf'))
WAIT_NAMES = ('<2 s', '2-30 s', '30 s-2 min', '>2 min')
HORIZON_S = 12*3600
# Host DRAM per live VM = MEM_GIB x MEM_SCALE. MEM_GIB came from long back-to-back sessions (11-30, 12-01) and is 1.4x
# what the 12-01 wi DRAM-only run held at the same live VMs. One factor fitted on both wi parts [계산 from 실측]; fitted on
# part A and tested on part B the window means were off +3% / +7%, fitted on B and tested on A +0% / -12%.
MEM_SCALE = 0.70


def memkey(kind, c):
    """Measured mean DRAM/CPU key; an RL sibling is one trajectory like the RL replicas measured before [가정]."""
    if kind == 'terminal':
        return ('terminal', 8 if c == 8 else 1)
    return (kind, c)


def mem_gib(kind, c):
    return MEM_GIB[memkey(kind, c)]*MEM_SCALE


def skey(source, index):
    """Command key; Terminal-Bench sources are paths whose prefix moved, keep the last two parts."""
    return ('/'.join(source.split('/')[-2:]) if '/' in source else source, index)


def measured(runs):
    ex, cpu = collections.defaultdict(list), collections.defaultdict(list)
    for run in runs:
        for line in open(Path(run)/'events.jsonl'):
            if '"command"' not in line:
                continue
            e = json.loads(line)
            if e['event'] == 'command' and 'exec_s' in e:
                k = skey(e['source'], e['source_index'])
                ex[k].append(e['exec_s'])
                if e.get('cpu_s') is not None:
                    cpu[k].append(e['cpu_s'])
    return {k: st.median(v) for k, v in ex.items()}, {k: st.median(v) for k, v in cpu.items()}


# ---------------------------------------------------------------- sessions

def make_sessions(a, ex):
    rnd = random.Random(a.seed)
    src = json.loads(a.fixed78.read_text())
    peak, _ = wide_mix.measured(a.width_run, json.loads(a.width_manifest.read_text()))
    is_wide = lambda name: peak.get(name.rsplit('-', 1)[0], 0) >= 3
    exe = lambda r: ex.get(skey(r['source'], r['source_index']), 3.0)
    streams, base = lt.coding_streams(src, a.payload_src)
    for repo in streams:
        streams[repo] = [(c, r) for c, r in streams[repo] if (r['source'], r['source_index']) not in DROP]
    repos = sorted(streams)
    traces = {repo: [] for repo in repos}
    for repo in repos:
        cur = None
        for cmd, r in streams[repo]:
            if r['source'] != cur:
                traces[repo].append([]); cur = r['source']
            traces[repo][-1].append((cmd, r))
    rl_repos = [r for r in repos if len(traces[r]) >= 8]
    sk = [s for s in lt.skeletons(a.azure) if sum(n for _, n in s) >= 1]
    cursor, tcursor = collections.Counter(), collections.Counter()

    def human(repo, s):
        rows, clock, limit = [], 0.0, a.human_max_minutes*60
        for turn, (idle, n) in enumerate(s):
            if turn and clock + idle >= limit:
                break
            clock += idle if turn else 0.0
            for j in range(min(n, 40)):
                if cursor[repo] >= len(streams[repo]):
                    cursor[repo] = 0
                cmd, r = streams[repo][cursor[repo]]; cursor[repo] += 1
                gap = (idle if turn else 0.0) if j == 0 else r.get('gap_s', 0)
                clock += (r.get('gap_s', 0) if j else 0) + exe(r)
                rows.append((cmd, r, gap, turn))
        return rows

    def auto(repo, k):
        rows = []
        for task in range(k):
            tr = traces[repo][tcursor[repo] % len(traces[repo])]; tcursor[repo] += 1
            rows += [(cmd, r, r.get('gap_s', 0), task) for cmd, r in tr]
        return rows

    def rl(repo):
        return [[(cmd, r, r.get('gap_s', 0), 0) for cmd, r in tr] for tr in rnd.sample(traces[repo], 8)]

    tb = {}
    for task in wide_mix.HEAVY_TB + wide_mix.LIGHT_TB:
        for model in wide_mix.MODELS:
            try:
                tb[(task, model)] = wide_mix.tb_profile(task, model, a.out/'payload-tb')
            except (ValueError, FileNotFoundError, AssertionError):
                pass
    tbk = sorted(tb)
    vcpu = lambda name: 8 if is_wide(name) else 2
    length = lambda rows: sum(g + exe(r) for _, r, g, _ in rows)
    tlen = lambda rows: sum(r['gap_s'] + exe(r) for r in rows)

    # mean length and DRAM per VM of each kind [계산 from 실측 per-VM means]
    hs = [(rp, human(rp, rnd.choice(sk))) for rp in (rnd.choice(repos) for _ in range(3000))]
    au = [(rp, auto(rp, rnd.randint(1, a.auto_max_tasks))) for rp in (rnd.choice(repos) for _ in range(2000))]
    rg = [(rp, rl(rp)) for rp in (rnd.choice(rl_repos) for _ in range(300))]
    v = lambda rp: vcpu(base[rp]['name'])
    probe = dict(
        human=(st.mean(length(x) for _, x in hs if x), st.mean(mem_gib('human', v(rp)) for rp, x in hs if x)),
        auto=(st.mean(length(x) for _, x in au), st.mean(mem_gib('auto', v(rp)) for rp, _ in au)),
        rl=(st.mean(max(length(m) for m in g) for _, g in rg), st.mean(mem_gib('rl', v(rp)) for rp, _ in rg)),
        terminal=(st.mean(tlen(tb[k][1]) for k in tbk), st.mean(mem_gib('terminal', tb[k][2]) for k in tbk)))
    cursor.clear(); tcursor.clear()

    nu = {k: float(x) for k, x in (y.split('=') for y in a.no_user.split(','))}
    shares = dict(human=a.human, **{k: (1-a.human)*x/sum(nu.values()) for k, x in nu.items()})
    shares = {k: x for k, x in shares.items() if x > 0}
    mem_per_vm = sum(shares[k]*probe[k][1] for k in shares)
    n_star = a.load*2*a.capacity_gib/mem_per_vm      # live VMs on both hosts if all were admitted
    T = a.minutes*60
    rate = {k: shares[k]*n_star/probe[k][0] for k in shares}   # VMs per second

    out = []
    def add(kind, release, c, wide, members, mem):
        out.append(dict(id=f'{a.tag}-{kind}-{sum(s["kind"] == kind for s in out)}', kind=kind, release=round(release, 3),
                        c=c, wide=wide, members=members, n=len(members), mem=mem,
                        length=max((sum(x['gap_s'] + exe(x) for x in m['commands']) for m in members))))

    def coding_member(name, repo, rows, kind):
        blob, packed, cmds = bytearray(), {}, []
        for idx, (cmd, r, gap, turn) in enumerate(rows):
            if cmd not in packed:
                packed[cmd] = (len(blob), len(cmd)); blob.extend(cmd)
            cmds.append(dict(command=r['command'], source=r['source'], source_index=r['source_index'], gap_s=round(gap, 3),
                             recorded_gap_s=r.get('recorded_gap_s', 0), expected_rc=r.get('expected_rc'), heavy=r['heavy'],
                             heavy_source=r.get('heavy_source'), dram_cpu_s=r.get('dram_cpu_s'),
                             measured_vcpu_s=r.get('measured_vcpu_s'), packed=list(packed[cmd]), index=idx, turn=turn))
        b = base[repo]
        prof = {k: b[k] for k in ('cwd', 'argv', 'image', 'image_digest', 'rootfs', 'name', 'gap_scale') if k in b}
        prof.update(id=name, kind='coding', record_id=name, shell_blob=name+'.bin', traces=[repo], start_s=0, session_kind=kind)
        return dict(profile=prof, commands=cmds, blob=bytes(blob))

    def poisson(per_s, kind):
        t, xs = rnd.expovariate(per_s), []
        while t < T:
            xs.append(t); t += rnd.expovariate(per_s)
        return sorted([rnd.uniform(0, a.prefill_s) for _ in range(round(shares[kind]*n_star))] + xs)

    if 'human' in rate:
        for rel in poisson(rate['human'], 'human'):
            repo = rnd.choice(repos); rows = human(repo, rnd.choice(sk))
            if rows:
                c = vcpu(base[repo]['name']); i = sum(s['kind'] == 'human' for s in out)
                add('human', rel, c, c == 8, [coding_member(f'{a.tag}-human-{i}', repo, rows, 'human')], mem_gib('human', c))
    if 'auto' in rate:
        for rel in poisson(rate['auto'], 'auto'):
            repo = rnd.choice(repos); c = vcpu(base[repo]['name']); i = sum(s['kind'] == 'auto' for s in out)
            add('auto', rel, c, c == 8,
                [coding_member(f'{a.tag}-auto-{i}', repo, auto(repo, rnd.randint(1, a.auto_max_tasks)), 'auto')],
                mem_gib('auto', c))
    if 'rl' in rate:
        pop = shares['rl']*n_star/8                                  # live groups wanted
        per_step = rate['rl']/8*a.rl_step_s/a.rl_jobs                 # groups per job and step
        for j in range(a.rl_jobs):
            phase, step, carry = rnd.uniform(0, a.rl_step_s), 0, 0.0
            first = max(1, round(pop/a.rl_jobs))
            while True:
                rel = 0.0 if step == 0 else phase + (step-1)*a.rl_step_s
                if rel >= T:
                    break
                carry += first if step == 0 else per_step
                for _ in range(int(carry)):
                    repo = rnd.choice(rl_repos); c = vcpu(base[repo]['name']); i = sum(s['kind'] == 'rl' for s in out)
                    members = [coding_member(f'{a.tag}-rl-{i}-{m}', repo, rows, 'rl') for m, rows in enumerate(rl(repo))]
                    add('rl', rel, c, c == 8, members, mem_gib('rl', c))
                carry -= int(carry); step += 1
    if 'terminal' in rate:
        for rel in poisson(rate['terminal'], 'terminal'):
            k = tbk[sum(s['kind'] == 'terminal' for s in out) % len(tbk)]
            p, rows, c = tb[k]; i = sum(s['kind'] == 'terminal' for s in out)
            prof = dict(p, record_id=f'{a.tag}-terminal-{i}', session_kind='terminal', mib=p['mib'])
            add('terminal', rel, c, c == 8, [dict(profile=prof, commands=rows, blob=None)], mem_gib('terminal', c))
    out.sort(key=lambda s: s['release'])
    info = dict(shares=shares, n_star=n_star, probe=probe, rl_repos=rl_repos,
                wide=sorted(rp for rp in repos if is_wide(base[rp]['name'])), tb=tb)
    return out, info


def assign(sessions, mode, a):
    """Host of every session. Live VMs are counted with nominal lengths (no queue) [계산]."""
    rnd = random.Random(a.seed*7 + (mode == 'skew'))
    ends, cnt, host = [], dict(A=0, B=0), {}
    for s in sessions:
        while ends and ends[0][0] <= s['release']:
            _, h, n = heapq.heappop(ends); cnt[h] -= n
        h = 'A' if cnt['A'] < cnt['B'] else 'B' if cnt['B'] < cnt['A'] else rnd.choice('AB')
        if mode == 'skew' and rnd.random() < a.affinity:
            home = 'A' if s['wide'] else 'B'
            if cnt[home] + s['n'] - cnt['B' if home == 'A' else 'A'] <= a.count_slack:
                h = home
        host[s['id']] = h; cnt[h] += s['n']
        heapq.heappush(ends, (s['release'] + s['length'], h, s['n']))
    return host


# ---------------------------------------------------------------- manifests

def write_part(a, src, sessions, host, mode, h, exe):
    groups = collections.defaultdict(list)
    for s in sessions:
        if host[s['id']] != h:
            continue
        if s['kind'] == 'terminal':
            key = ('terminal', s['c'], s['members'][0]['profile']['mib'], 1, 'terminal')
        else:
            key = ('coding', s['c'], CODING_MIB, s['n'], s['kind'])
        groups[key].append([dict(profile=dict(m['profile'], pinned_host=h), commands=m['commands'], release_s=s['release'])
                            for m in s['members']])
    live = collections.defaultdict(list)
    for key, gs in groups.items():
        for g in gs:
            L = max(sum(r['gap_s'] + exe(r) for r in m['commands']) for m in g)
            live[key] += [(g[0]['release_s'], 1), (g[0]['release_s'] + L, -1)]
    slots = {}
    for key, e in live.items():
        e.sort(); c = pk = 0
        for _, d in e:
            c += d; pk = max(pk, c)
        cap_vms = a.capacity_gib*1.2/mem_gib(key[4], key[1])
        slots[key] = max(2, round(min(a.slot_margin*pk, cap_vms/key[3])))
    profiles, extra, gid = [], {}, 0
    for key in sorted(slots):
        kind, c, mib, size, cls = key
        pool_key = f'{cls}-{mib}-{c}-{size}'
        extra[pool_key] = groups[key]
        for _ in range(slots[key]):
            for m in range(size):
                w = {k: v for k, v in groups[key][0][m]['profile'].items() if k not in lt.wide_mix_slot_fields()}
                exp = min(lt.CHARGE[kind], mib-128)
                profiles.append(dict(w, kind=kind, vcpus=c, mib=mib, owner='A', tier='pool', n0=mib-128, n1=128,
                                     node0_mean_mib=exp, expected_mib=exp, fixed_ratio=True, session_pool=pool_key,
                                     group=f'{kind}-g{gid}' if size > 1 else None, start_s=0))
            gid += 1
    meta = fc_metadata_plan(profiles, queued=True, shared=False)
    counts = dict(collections.Counter(p['kind'] for p in profiles))
    plan = dict(src['admission'], pool_select='fixed:1.00', node0_cap_mib={k: 16384 for k in src['admission']['node0_cap_mib']},
                counts=counts, pool_counts=counts,
                tier_rss_p75_mib=dict(src['admission']['tier_rss_p75_mib'], **{k: min(v, CODING_MIB-128) for k, v in lt.CHARGE.items()}),
                **meta, initial_pool_mib=dict(A=meta['data_mib'], B=0),
                limits=dict(A=fc_mixed_admission(profiles, 1, receiver='lazy', hosts=('A',))[0]))
    steady = dict(queue=True, duration_s=8*3600, dram_reserve_mib=int(a.reserve_gib*1024),
                  planned_cycles={k: 1 for k in extra}, extra=extra)
    workload = dict(tag=a.tag, trace=mode, host=h, load=a.load, human=a.human, no_user=a.no_user, affinity=a.affinity if mode == 'skew' else 0,
                    count_slack=a.count_slack, arrive_minutes=a.minutes, rl_jobs=a.rl_jobs, rl_step_s=a.rl_step_s,
                    capacity_gib=a.capacity_gib, phases=[dict(start_min=0, end_min=a.minutes, side=mode, load=a.load)])
    manifest = dict(format=src['format'], seed=a.seed, admission=plan, vms=profiles, commands=[], steady=steady, workload=workload)
    path = a.out/f'{a.tag}-{mode}-{h}-dram.json'
    path.write_text(json.dumps(manifest)+'\n')
    return path, len(profiles), counts, meta


# ---------------------------------------------------------------- prediction [계산]

def load_units(path, ex, cpu):
    m = json.loads(Path(path).read_text())
    units, have = [], [0, 0]
    for key, gs in m['steady']['extra'].items():
        cls, _, c, _ = key.rsplit('-', 3)
        c = int(c)
        for g in gs:
            replica = cls == 'rl' and g[0]['profile'].get('kind') != 'coding'    # imbalance_trace.py RL groups
            mk = ('rl', c) if replica else memkey(cls, c)
            members = []
            for mem in g:
                cmds = []
                for r in mem['commands']:
                    k = skey(r['source'], r['source_index'])
                    e = ex.get(k, 3.0); cs = cpu.get(k)
                    have[cs is not None] += 1
                    cmds.append((r['gap_s'], e, None if cs is None else min(c, cs/max(e, 1e-3))))
                members.append(cmds)
            units.append(dict(release=g[0]['release_s'], n=len(g), mem=MEM_GIB[mk]*MEM_SCALE, c=c, members=members,
                              fallback=CPU_CORES[mk]))
    return units, have[1]/max(1, sum(have))


def units_from_events(path, ex, cpu, vcpus_of):
    """A measured run's own sessions as prediction units: release time, kind and per-member command list with the
    measured gaps; command time and CPU come from ex/cpu (another run), so the check is not circular."""
    starts, cmds = [], collections.defaultdict(list)
    for line in open(path):
        if '"session_start"' in line:
            starts.append(json.loads(line))
        elif '"event": "command"' in line:
            e = json.loads(line)
            cmds[e['vm']].append((e['s'], e['index'], e['finished_s'], e['exec_s'], e['source'], e['source_index']))
    runs = {}
    for vm, cs in cmds.items():
        cs.sort(); runs[vm] = []
        for c in cs:
            if c[1] == 0 or not runs[vm]:
                runs[vm].append([])
            runs[vm][-1].append(c)
    nth = collections.Counter(); units = []
    for e in sorted(starts, key=lambda e: e['s']):
        kind = e['records'][0].split('-')[2]
        kind = 'terminal' if kind == 'tb' else kind
        members, c = [], 2
        for vm in e['slots']:
            k = nth[vm]; nth[vm] += 1
            seq = runs.get(vm, [])[k] if k < len(runs.get(vm, [])) else []
            out, prev = [], e['start_s']          # finished_s and start_s are on the run clock
            for _, _, fin, exs, src, idx in seq:
                key = skey(src, idx)
                c = vcpus_of.get(key[0], c)
                e_ = ex.get(key, exs); cs = cpu.get(key)
                out.append((max(0.0, fin - exs - prev), e_, None if cs is None else min(c, cs/max(e_, 1e-3))))
                prev = fin
            members.append(out)
        mk = memkey(kind, c)
        units.append(dict(release=e['release_s'], n=len(members), mem=MEM_GIB[mk]*MEM_SCALE, c=c, members=members,
                          fallback=CPU_CORES[mk]))
    return units


def simulate(units, setup, cap):
    """units: {host: [unit]}; pinned FIFO admission per host; returns per-second series and per-unit waits."""
    hosts = sorted(units)
    per_host = CXL_DATA_GIB/len(hosts) if setup == 'expander' else 0
    shared = CXL_DATA_GIB if setup == 'pool' else 0
    n = HORIZON_S + 1
    live = {h: np.zeros(n) for h in hosts}; mem = {h: np.zeros(n) for h in hosts}
    cpu = {h: np.zeros(n) for h in hosts}; dcpu = {h: np.zeros(n+1) for h in hosts}
    blocked = {h: 0.0 for h in hosts}           # seconds with a queue while the other host had room for its head [dram]
    pending = sorted(((u['release'], i, h) for h in hosts for i, u in enumerate(units[h])), reverse=True)
    queue = {h: collections.deque() for h in hosts}
    used = {h: 0.0 for h in hosts}; ends = []; waits = {h: [] for h in hosts}
    t = 0.0

    def fits(h, need):
        if setup != 'pool':
            return used[h] + need <= cap + per_host
        cxl = sum(max(0.0, used[x] - cap) for x in hosts)
        grow = max(0.0, used[h] + need - cap) - max(0.0, used[h] - cap)
        return cxl + grow <= shared

    def add_cpu(h, s0, s1, c):
        if s1 <= s0 or s0 >= HORIZON_S:
            return
        s1 = min(s1, HORIZON_S - 1e-6)
        i0, i1 = int(s0), int(s1)
        if i0 == i1:
            cpu[h][i0] += c*(s1 - s0); return
        cpu[h][i0] += c*(i0 + 1 - s0); cpu[h][i1] += c*(s1 - i1)
        dcpu[h][i0+1] += c; dcpu[h][i1] -= c

    def admit(h, u):
        used[h] += u['n']*u['mem']
        waits[h].append((u['release'], t - u['release']))
        for cmds in u['members']:
            clock = t
            for gap, e, c in cmds:
                clock += gap
                if c is not None:
                    add_cpu(h, clock, clock + e, c)
                clock += e
            if any(c is None for _, _, c in cmds):
                add_cpu(h, t, clock, u['fallback'])
            a0, a1 = int(t), min(int(clock), HORIZON_S)
            live[h][a0:a1] += 1; mem[h][a0:a1] += u['mem']
            heapq.heappush(ends, (clock, h, u['mem']))

    while pending or ends or any(queue.values()):
        nxt = min(pending[-1][0] if pending else float('inf'), ends[0][0] if ends else float('inf'))
        if nxt == float('inf') or nxt > HORIZON_S:
            break
        if setup == 'dram':
            for h in hosts:
                o = [x for x in hosts if x != h][0]
                if queue[h] and used[o] + queue[h][0]['n']*queue[h][0]['mem'] <= cap:
                    blocked[h] += nxt - t
        t = nxt
        while ends and ends[0][0] <= t:
            _, h, m_ = heapq.heappop(ends); used[h] -= m_
        while pending and pending[-1][0] <= t:
            _, i, h = pending.pop(); queue[h].append(units[h][i])
        progressed = True
        while progressed:
            progressed = False
            for h in sorted(hosts, key=lambda x: queue[x][0]['release'] if queue[x] else float('inf')):
                if queue[h] and fits(h, queue[h][0]['n']*queue[h][0]['mem']):
                    admit(h, queue[h].popleft()); progressed = True
    for h in hosts:
        cpu[h] += np.cumsum(dcpu[h])[:n]
    return dict(live=live, mem=mem, cpu=cpu, waits=waits, blocked=blocked, cap=cap, per_host=per_host)


def episodes(flag):
    """Lengths (s) of runs of True."""
    out, run = [], 0
    for f in flag:
        if f:
            run += 1
        elif run:
            out.append(run); run = 0
    if run:
        out.append(run)
    return out


def report(name, units, cap, windows, cores=32, room=8):
    print(f'\n### {name}  [계산 예측: pinned FIFO admission by measured mean DRAM per VM, no slowdown, no moves]')
    sims = {s: simulate(units, s, cap) for s in ('dram', 'expander', 'pool')}
    hdr = ('| setup | host | window min | live VMs | VM memory GiB | of which CXL GiB | waited > 5 s | mean start wait s | '
           'CPU demand cores | demand > 32 | other host has 8 idle cores when > 32 |')
    print(hdr); print('|' + '---|'*(hdr.count('|') - 1))
    for s, r in sims.items():
        for lo, hi in windows:
            for h in sorted(units):
                o = [x for x in units if x != h][0]
                sl = slice(lo, hi)
                cpu, ocpu = r['cpu'][h][sl], r['cpu'][o][sl]
                over = cpu > cores
                helpable = over & (ocpu <= cores - room)
                w = [x for rel, x in r['waits'][h] if lo <= rel < hi]
                cxl = np.maximum(0, r['mem'][h][sl] - cap).mean() if s != 'dram' else 0.0
                print(f'| {s} | {h} | {lo//60}-{hi//60} | {r["live"][h][sl].mean():.0f} | {r["mem"][h][sl].mean():.1f} | {cxl:.1f} | '
                      f'{sum(x > 5 for x in w)} / {len(w)} ({100*sum(x > 5 for x in w)/max(1, len(w)):.0f}%) | '
                      f'{st.mean(w) if w else 0:.0f} | {cpu.mean():.1f} | {100*over.mean():.1f}% | '
                      f'{100*helpable.sum()/max(1, over.sum()):.0f}% |')
    print('\nCross-host CPU episodes [계산]: a second where one host demands > 32 cores while the other has >= 8 idle cores; '
          'an episode is a run of such seconds in one direction.')
    print('| setup | window min | such seconds | episodes | median s | p90 s | longest s | direction changes per 10 min |')
    print('|---|---|---|---|---|---|---|---|')
    for s, r in sims.items():
        for lo, hi in windows:
            sl = slice(lo, hi)
            A, B = r['cpu']['A'][sl], r['cpu']['B'][sl]
            ab = (A > cores) & (B <= cores - room); ba = (B > cores) & (A <= cores - room)
            eps = episodes(ab) + episodes(ba)
            d = [1 if x else (-1 if y else 0) for x, y in zip(ab, ba)]
            seq = [x for x in d if x]
            changes = sum(1 for x, y in zip(seq, seq[1:]) if x != y)
            q = sorted(eps)
            print(f'| {s} | {lo//60}-{hi//60} | {100*(ab | ba).mean():.1f}% | {len(eps)} | '
                  f'{q[len(q)//2] if q else 0} | {q[int(0.9*(len(q)-1))] if q else 0} | {q[-1] if q else 0} | '
                  f'{changes/((hi-lo)/600):.1f} |')
    r = sims['dram']
    lo, hi = windows[0][0], windows[-1][1]
    print(f'DRAM only: seconds a host had sessions waiting while the other host had room for the first one [계산]: '
          + ', '.join(f'{h} {r["blocked"][h]/60:.0f} min' for h in sorted(units)))
    return sims


def predict_files(a, files, ex, cpu):
    units, cov = {}, []
    for h, f in zip('AB', files):
        units[h], c = load_units(f, ex, cpu); cov.append(c)
    print(f'commands with measured CPU time: {", ".join(f"{100*c:.0f}%" for c in cov)} (others: per-kind mean cores over the VM life)')
    report(' + '.join(Path(f).name for f in files), units, a.capacity_gib, a.windows)


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for k in ('fixed78', 'azure', 'width_run', 'width_manifest', 'out', 'payload'):
        ap.add_argument('--'+k.replace('_', '-'), type=Path)
    ap.add_argument('--exec-runs', required=True, help='comma-separated run dirs with measured command times and CPU')
    ap.add_argument('--predict', nargs=2, metavar=('A', 'B'), help='only predict an existing pair of one-host manifests')
    ap.add_argument('--check-events', nargs=2, metavar=('A', 'B'),
                    help='predict the sessions of a measured DRAM-only pair (events.jsonl); --predict gives the vCPU map')
    ap.add_argument('--windows', default=None, help='comma-separated lo-hi seconds; default 300 s to the arrival end')
    ap.add_argument('--payload-src', type=Path, default=PAYLOAD)
    ap.add_argument('--tag', default='wp')
    ap.add_argument('--load', type=float, default=1.1, help='VM DRAM wanted by both hosts / (2 x capacity)')
    ap.add_argument('--human', type=float, default=0.55, help='live-VM share with a user in the loop')
    ap.add_argument('--no-user', default='auto=0.57,rl=0.36,terminal=0.07', help='split of the sessions without a user')
    ap.add_argument('--affinity', type=float, default=0.2, help='skew trace: share of sessions sent to their image home')
    ap.add_argument('--count-slack', type=int, default=8, help='skew trace: max live-VM gap an affinity choice may create')
    ap.add_argument('--minutes', type=float, default=150, help='arrival window')
    ap.add_argument('--capacity-gib', type=float, default=79, help='measured VM DRAM of one host at the admission limit')
    ap.add_argument('--prefill-s', type=float, default=60)
    ap.add_argument('--human-max-minutes', type=float, default=30)
    ap.add_argument('--auto-max-tasks', type=int, default=6)
    ap.add_argument('--rl-jobs', type=int, default=2)
    ap.add_argument('--rl-step-s', type=float, default=600)
    ap.add_argument('--reserve-gib', type=float, default=16)
    ap.add_argument('--slot-margin', type=float, default=1.3)
    ap.add_argument('--seed', type=int, default=21)
    a = ap.parse_args()
    ex, cpu = measured(a.exec_runs.split(','))
    if a.windows:
        a.windows = [tuple(int(float(x)) for x in w.split('-')) for w in a.windows.split(',')]
    if a.check_events:
        vc = {}
        for f in a.predict:
            for key, gs in json.loads(Path(f).read_text())['steady']['extra'].items():
                for g in gs:
                    for m in g:
                        for r in m['commands']:
                            vc[skey(r['source'], 0)[0]] = int(key.rsplit('-', 3)[2])
        units = {h: units_from_events(f, ex, cpu, vc) for h, f in zip('AB', a.check_events)}
        return report('measured sessions of ' + ' + '.join(a.check_events), units, a.capacity_gib, a.windows)
    if a.predict:
        a.windows = a.windows or [(300, int(a.minutes*60))]
        return predict_files(a, a.predict, ex, cpu)
    a.windows = a.windows or [(300, int(a.minutes*60))]
    a.out.mkdir(parents=True, exist_ok=True); a.payload.mkdir(parents=True, exist_ok=True)
    src = json.loads(a.fixed78.read_text())
    sessions, info = make_sessions(a, ex)
    for s in sessions:
        for m in s['members']:
            if m['blob'] is not None:
                (a.payload/m['profile']['shell_blob']).write_bytes(m['blob'])
    kinds = collections.Counter(s['kind'] for s in sessions)
    print(f'{a.tag}: arrivals {a.minutes:.0f} min, memory load {a.load} of 2 x {a.capacity_gib:.0f} GiB [실측 limit], '
          f'{info["n_star"]:.0f} live VMs wanted on both hosts; shares {", ".join(f"{k} {v:.2f}" for k, v in info["shares"].items())}')
    for k, (L, m) in info['probe'].items():
        print(f'  {k}: mean length {L/60:.1f} min, DRAM {m:.2f} GiB/VM [실측 means x MEM_SCALE {MEM_SCALE}]')
    print(f'  sessions {dict(kinds)} (RL = groups of 8); RL repos {len(info["rl_repos"])}; image home A (wide) = {info["wide"]}')
    exe = lambda r: ex.get(skey(r['source'], r['source_index']), 3.0)
    files = {}
    for mode in ('fair', 'skew'):
        host = assign(sessions, mode, a)
        for h in 'AB':
            path, nvm, counts, meta = write_part(a, src, sessions, host, mode, h, exe)
            files[(mode, h)] = path
            mine = [s for s in sessions if host[s['id']] == h]
            print(f'  wrote {path.name}: sessions {len(mine)}, VMs {sum(s["n"] for s in mine)}, wide-image VMs '
                  f'{sum(s["n"] for s in mine if s["wide"])}, VM slots {nvm} {counts}, metadata lanes needed {meta["metadata_need_lanes"]}')
    for mode in ('fair', 'skew'):
        units, cov = {}, []
        for h in 'AB':
            units[h], c = load_units(files[(mode, h)], ex, cpu); cov.append(c)
        print(f'\n{mode}: commands with measured CPU time A {100*cov[0]:.0f}%, B {100*cov[1]:.0f}%')
        report(f'{a.tag} {mode}', units, a.capacity_gib, a.windows)


if __name__ == '__main__':
    main()
