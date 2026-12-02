"""Two-host finite workload with an adjustable imbalance and a mix of short and long waits; real-image commands only.

usage: imbalance_trace.py --fixed78 F --azure DIR --width-run R --width-manifest M --exec-runs R1,R2 --out DIR --payload DIR
                          [--tag wi --load 1.1 --mem-skew 0.3 --hot-human 0.3 --cool-human 0.8
                           --no-user auto=0.57,rl=0.36,terminal=0.07 --minutes 210 --flip-minutes 105 --rl-gap-scale 1]
Memory load = VM DRAM the live sessions would hold if every one were admitted / --capacity-gib (the measured VM DRAM
of one host at the admission limit, 90 GiB on a 32-core / 128 GB NUMA node).
Imbalance parameters:
  --load        mean memory load of the two hosts
  --mem-skew    the hot host runs at load + skew, the cool host at load - skew (0 = equal memory)
  --hot-human, --cool-human
                share of live VMs with a user in the loop on each side (long waits, little CPU); the rest are
                sessions without a user (short waits, CPU bursts) split by --no-user. Equal values = no CPU skew.
  --flip-minutes at this time host A turns from hot to cool and host B from cool to hot (0 = A stays hot)
The 12-01 forms are points: count ~ --mem-skew 0.3 --hot-human 0.5 --cool-human 0.5;
cpu-memory ~ --load 0.95 --mem-skew 0 --hot-human 0 --cool-human 1.
Session kinds (the trait that matters is the wait between commands):
  human    : a user in the loop. Azure Copilot agent session skeleton (user idle between turns, tool calls per
             turn), real commands of one SWE-bench Multilingual repo with the recorded model waits inside a turn.
  auto     : no user. 1..6 SWE-bench trajectories of one repo back to back, recorded model waits.
  rl       : 8 siblings released together every --rl-step-s, recorded model waits x --rl-gap-scale.
  terminal : Terminal-Bench 2.0 Terminus-2 trajectories without network installs.
Each host gets its own session stream (pinned [가정: sticky placement, e.g. session affinity or image locality]).
Writes <out>/<tag>-A-dram.json and <out>/<tag>-B-dram.json, one-host manifests (owner A) for running each host's
part alone DRAM-only; with pinning and DRAM only the hosts never interact. The plan records the CXL geometry of
the two-host runs: 32 DAX lanes of 2 GiB, one for metadata, 31 for data.
"""
import argparse, collections, json, random, statistics as st, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'harness'))
sys.path.insert(0, str(HERE))
from experiment import fc_metadata_plan, fc_mixed_admission
import long_trace as lt
import wide_mix
from mix_trace import MEM_GIB, CPU_CORES, CODING_MIB, measured_exec, queue_model

# commands that never finish without network (12-01: fluentd-3616 #34 test_in_http hung 9 VMs)
DROP = {('fluent__fluentd-3616', 34)}
WAIT_BINS = (2, 30, 120, float('inf'))
WAIT_NAMES = ('<2 s', '2-30 s', '30 s-2 min', '>2 min')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for k in ('fixed78', 'azure', 'width_run', 'width_manifest', 'out', 'payload'):
        ap.add_argument('--'+k.replace('_', '-'), type=Path, required=True)
    ap.add_argument('--exec-runs', required=True)
    ap.add_argument('--payload-src', type=Path, default=Path('/Serverless/agent-sandbox-cxl/wt48/63/payload'))
    ap.add_argument('--tag', default='wi')
    ap.add_argument('--load', type=float, default=1.1, help='mean memory load of the two hosts')
    ap.add_argument('--mem-skew', type=float, default=0.3, help='hot host load + skew, cool host load - skew')
    ap.add_argument('--hot-human', type=float, default=0.3, help='live-VM share with a user in the loop, hot side')
    ap.add_argument('--cool-human', type=float, default=0.8, help='live-VM share with a user in the loop, cool side')
    ap.add_argument('--no-user', default='auto=0.57,rl=0.36,terminal=0.07', help='split of the sessions without a user')
    ap.add_argument('--minutes', type=float, default=210, help='arrival window')
    ap.add_argument('--flip-minutes', type=float, default=105, help='A hot before, B hot after; 0 = no flip')
    ap.add_argument('--rl-gap-scale', type=float, default=1.0, help='RL model waits = recorded waits x this')
    ap.add_argument('--capacity-gib', type=float, default=90, help='measured VM DRAM of one host at the admission limit')
    ap.add_argument('--prefill-s', type=float, default=60,
                    help='release each host\'s first-phase steady population over the first PREFILL_S seconds; 0 = off')
    ap.add_argument('--human-max-minutes', type=float, default=30)
    ap.add_argument('--auto-max-tasks', type=int, default=6)
    ap.add_argument('--rl-step-s', type=float, default=600)
    ap.add_argument('--reserve-gib', type=float, default=16)
    ap.add_argument('--slot-margin', type=float, default=1.3)
    ap.add_argument('--seed', type=int, default=21)
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    src = json.loads(a.fixed78.read_text())
    peak, _ = wide_mix.measured(a.width_run, json.loads(a.width_manifest.read_text()))
    vcpu_of = lambda name: 8 if peak.get(name.rsplit('-', 1)[0], 0) >= 3 else 2
    exm = measured_exec(a.exec_runs.split(','))
    exe = lambda r: exm.get((r['source'], r['source_index']), 3.0)
    Tarr = a.minutes*60
    flip = a.flip_minutes*60 if 0 < a.flip_minutes*60 < Tarr else Tarr
    no_user = {k: float(v) for k, v in (x.split('=') for x in a.no_user.split(','))}
    no_user = {k: v/sum(no_user.values()) for k, v in no_user.items()}
    def shares(human):
        out = dict(human=human, **{k: (1-human)*v for k, v in no_user.items()})
        return {k: v for k, v in out.items() if v > 0}
    side = dict(hot=dict(load=a.load+a.mem_skew, shares=shares(a.hot_human)),
                cool=dict(load=a.load-a.mem_skew, shares=shares(a.cool_human)))
    phases = dict(A=[(0, flip, 'hot'), (flip, Tarr, 'cool')], B=[(0, flip, 'cool'), (flip, Tarr, 'hot')])
    phases = {h: [p for p in ps if p[1] > p[0]] for h, ps in phases.items()}

    streams, base = lt.coding_streams(src, a.payload_src)
    dropped = 0
    for repo in streams:
        keep = [(c, r) for c, r in streams[repo] if (r['source'], r['source_index']) not in DROP]
        dropped += len(streams[repo]) - len(keep); streams[repo] = keep
    repos = sorted(streams)
    traces = {repo: [] for repo in repos}
    for repo in repos:
        cur = None
        for cmd, r in streams[repo]:
            if r['source'] != cur:
                traces[repo].append([]); cur = r['source']
            traces[repo][-1].append((cmd, r))
    sk = [s for s in lt.skeletons(a.azure) if sum(n for _, n in s) >= 1]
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
            rows += [(cmd, r, r.get('gap_s', 0), task) for cmd, r in tr]
        return rows
    length = lambda rows: sum(g + exe(r) for _, r, g, _ in rows)

    # RL groups: waits = recorded waits x --rl-gap-scale (the fixed78 source stored them x its own gap_scale)
    def rescale(p, rows):
        f = a.rl_gap_scale/p.get('gap_scale', 1)
        rows = [dict(r, gap_s=round(r.get('gap_s', 0)*f, 3)) for r in rows
                if (r['source'], r['source_index']) not in DROP]
        return dict(p, gap_scale=a.rl_gap_scale), rows
    gby = collections.defaultdict(list)
    for i, v in enumerate(src['vms']):
        if v['kind'] == 'rl':
            gby[v['group']].append(rescale(dict(v), [r for r in src['commands'] if r['vm'] == i]))
    rl_src = list(gby.values())
    for key in ('rl-2048-4-8', 'rl-7168-4-8'):
        rl_src += [[rescale(dict(r['profile']), r['commands']) for r in g] for g in src['steady']['extra'][key]]
    rl_src = [g for g in rl_src if g[0][0]['mib'] == 2048]
    glen = lambda g: max(sum(r.get('gap_s', 0) + exe(r) for r in rows) for _, rows in g)
    tb = {}
    for task in wide_mix.HEAVY_TB + wide_mix.LIGHT_TB:
        for model in wide_mix.MODELS:
            try:
                tb[(task, model)] = wide_mix.tb_profile(task, model, a.out/'payload-tb', a.out/'tb-images')
            except (ValueError, FileNotFoundError, AssertionError):
                pass
    tbk = sorted(tb)
    tlen = lambda rows: sum(r['gap_s'] + 3.0 for r in rows)
    tbclass = lambda k: 8 if tb[k][2] == 8 else 1

    # mean length, DRAM and CPU per VM of each kind [계산 from 실측 per-VM means]
    hs = [human(rnd.choice(repos), rnd.choice(sk)) for _ in range(3000)]
    au = [(r, rnd.randint(1, a.auto_max_tasks)) for r in (rnd.choice(repos) for _ in range(2000))]
    hv = lambda x: vcpu_of(base[x[0][1]['source'].rsplit('-', 1)[0]]['name'])
    probe = dict(
        human=(st.mean(length(x) for x in hs), st.mean(MEM_GIB[('human', hv(x))] for x in hs if x),
               st.mean(CPU_CORES[('human', hv(x))] for x in hs if x)),
        auto=(st.mean(length(auto(r, k)) for r, k in au), st.mean(MEM_GIB[('auto', vcpu_of(base[r]['name']))] for r, _ in au),
              st.mean(CPU_CORES[('auto', vcpu_of(base[r]['name']))] for r, _ in au)),
        rl=(st.mean(glen(g) for g in rl_src), st.mean(MEM_GIB[('rl', vcpu_of(g[0][0]['name']))] for g in rl_src),
            st.mean(CPU_CORES[('rl', vcpu_of(g[0][0]['name']))] for g in rl_src)),
        terminal=(st.mean(tlen(tb[k][1]) for k in tbk), st.mean(MEM_GIB[('terminal', tbclass(k))] for k in tbk),
                  st.mean(CPU_CORES[('terminal', tbclass(k))] for k in tbk)))
    cursor.clear(); tcursor.clear()
    print(f'{a.tag}: arrivals {a.minutes:.0f} min, flip at {flip/60:.0f} min, one host holds {a.capacity_gib:.0f} GiB of VM DRAM '
          f'[실측 limit]; dropped {dropped} never-ending command rows; RL waits x{a.rl_gap_scale:g}')
    for k, (L, m, c) in probe.items():
        print(f'  {k}: mean length {L/60:.1f} min, DRAM {m:.2f} GiB/VM, CPU {c:.3f} cores/VM [실측 means]')

    def binned(gaps, weight):
        out = [0.0]*len(WAIT_BINS)
        for g in gaps:
            out[next(i for i, b in enumerate(WAIT_BINS) if g < b)] += g*weight
        return out

    def build(host, plan, rseed, counters):
        """plan: [(t0, t1, shares, load)]; the first window starting at 0 is prefilled."""
        rnd = random.Random(rseed); cursor.clear(); tcursor.clear()
        groups, model, blobs = collections.defaultdict(list), [], {}
        n = counters
        def coding(kind, release, repo, rows):
            i = n[kind]; n[kind] += 1
            blob, packed, out = bytearray(), {}, []
            for idx, (cmd, r, gap, turn) in enumerate(rows):
                if cmd not in packed:
                    packed[cmd] = (len(blob), len(cmd)); blob.extend(cmd)
                out.append(dict(command=r['command'], source=r['source'], source_index=r['source_index'], gap_s=round(gap, 3),
                                recorded_gap_s=r.get('recorded_gap_s', 0), expected_rc=r.get('expected_rc'), heavy=r['heavy'],
                                heavy_source=r.get('heavy_source'), dram_cpu_s=r.get('dram_cpu_s'),
                                measured_vcpu_s=r.get('measured_vcpu_s'), packed=list(packed[cmd]), index=idx, turn=turn))
            name = f'{a.tag}-{host}-{kind}-{i}'
            blobs[name+'.bin'] = bytes(blob)
            b = base[repo]; c = vcpu_of(b['name'])
            prof = {k: b[k] for k in ('cwd', 'argv', 'image', 'image_digest', 'rootfs', 'name', 'gap_scale') if k in b}
            prof.update(id=name, kind='coding', record_id=name, shell_blob=name+'.bin',
                        traces=[repo], start_s=0, session_kind=kind, pinned_host=host)
            groups[('coding', c, CODING_MIB, 1, kind)].append([dict(profile=prof, commands=out, release_s=round(release, 3))])
            m = MEM_GIB[(kind, c)]
            model.append((release, sum(x['gap_s'] + exe(x) for x in out), m, 1, CPU_CORES[(kind, c)],
                          binned([x['gap_s'] for x in out[1:]], m)))
        for t0, t1, sh, load in plan:
            mem_per_vm = sum(sh[k]*probe[k][1] for k in sh)
            n_star = load*a.capacity_gib/mem_per_vm
            rate = {k: sh[k]*n_star/probe[k][0] for k in sh}
            pre = a.prefill_s if t0 == 0 else 0
            def arrivals(per_s, kind):
                t, xs = t0 + rnd.expovariate(per_s), []
                while t < t1:
                    xs.append(t); t += rnd.expovariate(per_s)
                n0 = round(sh[kind]*n_star) if pre else 0
                return sorted([t0 + rnd.uniform(0, pre) for _ in range(n0)] + xs)
            if 'human' in rate:
                for rel in arrivals(rate['human'], 'human'):
                    repo = rnd.choice(repos); rows = human(repo, rnd.choice(sk))
                    if rows:
                        coding('human', rel, repo, rows)
            if 'auto' in rate:
                for rel in arrivals(rate['auto'], 'auto'):
                    repo = rnd.choice(repos); coding('auto', rel, repo, auto(repo, rnd.randint(1, a.auto_max_tasks)))
            if 'rl' in rate:
                per_step = max(1, round(rate['rl']/8*a.rl_step_s))
                first = max(per_step, round(sh['rl']*n_star/8)) if pre else per_step
                step = 0
                while t0 + step*a.rl_step_s < t1:
                    rel = t0 + step*a.rl_step_s
                    for _ in range(first if step == 0 else per_step):
                        k = n['rl']; n['rl'] += 1
                        g = rl_src[k % len(rl_src)]; c = vcpu_of(g[0][0]['name']); members = []
                        for p, rows in g:
                            p = {kk: vv for kk, vv in p.items() if kk not in lt.wide_mix_slot_fields()}
                            p.update(record_id=f'{a.tag}-{host}-rl-{k}-{len(members)}', session_kind='rl', pinned_host=host)
                            members.append(dict(profile=p, commands=rows, release_s=round(rel, 3)))
                        groups[('rl', c, 2048, 8, 'rl')].append(members)
                        m = MEM_GIB[('rl', c)]
                        model.append((rel, glen(g), 8*m, 8, 8*CPU_CORES[('rl', c)],
                                      [8*x for x in binned([r.get('gap_s', 0) for r in g[0][1][1:]], m)]))
                    step += 1
            if 'terminal' in rate:
                for rel in arrivals(rate['terminal'], 'terminal'):
                    k = n['terminal']; n['terminal'] += 1
                    p, rows, c = tb[tbk[k % len(tbk)]]
                    groups[('terminal', c, p['mib'], 1, 'terminal')].append(
                        [dict(profile=dict(p, record_id=f'{a.tag}-{host}-tb-{k}', session_kind='terminal', pinned_host=host),
                              commands=rows, release_s=round(rel, 3))])
                    m = MEM_GIB[('terminal', 8 if c == 8 else 1)]
                    model.append((rel, tlen(rows), m, 1, CPU_CORES[('terminal', 8 if c == 8 else 1)],
                                  binned([r['gap_s'] for r in rows[1:]], m)))
        return groups, model, blobs

    # nominal live VMs, DRAM wanted and busy cores [계산, no contention, no queue]
    def at(model, t):
        live = [x for x in model if x[0] <= t < x[0]+x[1]]
        return sum(x[3] for x in live), sum(x[2] for x in live), sum(x[4] for x in live)
    def window(model, lo, hi):
        pts = [at(model, t) for t in range(int(lo), int(hi), 30)]
        return tuple(st.mean(p[i] for p in pts) for i in range(3))
    def waitmix(model, lo, hi):
        tot = [0.0]*len(WAIT_BINS)
        for x in model:
            if lo <= x[0] < hi:
                tot = [u+v for u, v in zip(tot, x[5])]
        return [v/max(1e-9, sum(tot)) for v in tot]

    # calibrate each side's load on a one-phase build (prefilled, from 5 min to the phase end) [계산]
    span = flip if flip < Tarr else Tarr
    calibrated = {}
    for name, spec in side.items():
        load = spec['load']; target = spec['load']*a.capacity_gib
        for _ in range(6):
            _, model, _ = build('cal', [(0, span, spec['shares'], load)], a.seed*100 + len(name), collections.Counter())
            got = window(model, 300, span)[1]
            if abs(got/target - 1) < 0.03:
                break
            load *= target/got
        calibrated[name] = load
    a.out.mkdir(parents=True, exist_ok=True); a.payload.mkdir(parents=True, exist_ok=True)
    print(f'| host | window min | side | live VMs | DRAM wanted GiB | memory load | busy cores | '
          + ' | '.join(f'wait {w}' for w in WAIT_NAMES) + ' |  [계산, no queue; wait = share of wait time weighted by VM DRAM]')
    for host in ('A', 'B'):
        plan = [(t0, t1, side[sd]['shares'], calibrated[sd]) for t0, t1, sd in phases[host]]
        groups, model, blobs = build(host, plan, a.seed*100 + ord(host), collections.Counter())
        for name, blob in blobs.items():
            (a.payload/name).write_bytes(blob)
        for t0, t1, sd in phases[host]:
            lo = t0 + (300 if t0 == 0 else 1800)
            live, dram, cpu = window(model, lo, t1)
            print(f'| {host} | {lo/60:.0f}-{t1/60:.0f} | {sd} | {live:.0f} | {dram:.0f} | {dram/a.capacity_gib:.2f} | {cpu:.1f} | '
                  + ' | '.join(f'{100*v:.0f}%' for v in waitmix(model, t0, t1)) + ' |')
        fin, waits = queue_model([x[:4] for x in model], a.capacity_gib, horizon_s=12*3600)
        sess = collections.Counter(k[4] for k, gs in groups.items() for _ in gs)
        cmds = sum(len(m['commands']) for gs in groups.values() for g in gs for m in g)
        print(f'host {host}: sessions {dict(sess)} (RL as groups of 8), command rows {cmds}; nominal finish no queue '
              f'{max(x[0]+x[1] for x in model)/60:.0f} min; DRAM-only queue model finish {fin/60:.0f} min, mean start wait {st.mean(waits)/60:.1f} min [계산]')

        # slots for this host's part (owner A: the part runs alone)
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
            cap_vms = a.capacity_gib*1.2/MEM_GIB[(key[4], key[1] if key[0] != 'terminal' else (8 if key[1] == 8 else 1))]
            slots[key] = max(2, round(min(a.slot_margin*pk, cap_vms/key[3])))
        profiles, extra, gid = [], {}, 0
        for key in sorted(slots):
            kind, c, mib, size, cls = key
            pool_key = f'{cls}-{mib}-{c}-{size}'
            extra[pool_key] = groups[key]
            for f in range(slots[key]):
                for m in range(size):
                    w = groups[key][0][m]['profile']
                    exp = min(lt.CHARGE[kind], mib-128)
                    profiles.append(dict(w, kind=kind, vcpus=c, mib=mib, owner='A', tier='pool', n0=mib-128, n1=128,
                                         node0_mean_mib=exp, expected_mib=exp, fixed_ratio=True, session_pool=pool_key,
                                         group=f'{kind}-g{gid}' if size > 1 else None, start_s=0))
                gid += 1
        meta = fc_metadata_plan(profiles, queued=True, shared=False)
        counts = dict(collections.Counter(p['kind'] for p in profiles))
        plan = dict(src['admission'], pool_select='fixed:1.00', node0_cap_mib={k: 16384 for k in src['admission']['node0_cap_mib']},
                    counts=counts, pool_counts=counts,
                    tier_rss_p75_mib=dict(src['admission']['tier_rss_p75_mib'], **{kk: min(v, CODING_MIB-128) for kk, v in lt.CHARGE.items()}),
                    **meta, initial_pool_mib=dict(A=meta['data_mib'], B=0),
                    limits=dict(A=fc_mixed_admission(profiles, 1, receiver='lazy', hosts=('A',))[0]))
        steady = dict(queue=True, duration_s=8*3600, dram_reserve_mib=int(a.reserve_gib*1024), planned_cycles={kk: 1 for kk in extra}, extra=extra)
        workload = dict(tag=a.tag, host=host, load=a.load, mem_skew=a.mem_skew, hot_human=a.hot_human, cool_human=a.cool_human,
                        no_user=no_user, arrive_minutes=a.minutes, flip_minutes=flip/60, rl_gap_scale=a.rl_gap_scale,
                        phases=[dict(start_min=t0/60, end_min=t1/60, side=sd, shares=side[sd]['shares'], load=side[sd]['load'],
                                     calibrated_load=calibrated[sd]) for t0, t1, sd in phases[host]])
        manifest = dict(format=src['format'], seed=a.seed, admission=plan, vms=profiles, commands=[], steady=steady, workload=workload)
        (a.out/f'{a.tag}-{host}-dram.json').write_text(json.dumps(manifest)+'\n')
        print(f'  wrote {a.tag}-{host}-dram.json: VM slots {len(profiles)} {counts}; CXL data {meta["data_mib"]/1024:.0f} GiB, '
              f'metadata extents of these slots need {meta["metadata_need_lanes"]} lane(s) of {meta["metadata_lanes"]}')


if __name__ == '__main__':
    main()
