"""Finite workloads with a deliberate imbalance between two hosts; real-image commands only.

usage: imbalance_trace.py --form count|cpu-count|cpu-memory --fixed78 F --azure DIR --width-run R --width-manifest M
                          --exec-runs R1,R2 --out DIR --payload DIR [--minutes 25 --seed 21]
Each host starts at its steady population (prefill) and keeps receiving sessions for --minutes.
Each host gets its own session stream (sessions are pinned to a host [가정: sticky placement by an upstream
scheduler, e.g. session affinity or image locality]). Writes <out>/<form>-A-dram.json and <out>/<form>-B-dram.json,
one-host manifests (owner A) for running each host's part alone; with pinning and DRAM only the hosts never
interact, so the two parts run one after the other on one machine show the same imbalance.

Forms (load = memory demand / one host's DRAM-only capacity while sessions arrive):
  count       same session mix on both hosts, A gets 65% of the sessions, B 35% (load 1.3 vs 0.7)
  cpu-count   same live VM count: A runs sessions without a user (auto + compile-heavy Terminal-Bench),
              B runs sessions with a user in the loop (human). A also needs ~1.9x the memory.
  cpu-memory  same memory: A auto, B human, both at load 0.95, so A holds fewer VMs that use far more CPU.
Session kinds, measured DRAM and CPU per VM, and the builders are those of mix_trace.py.
"""
import argparse, collections, json, random, statistics as st, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'harness/trace-replay'))
sys.path.insert(0, str(HERE))
from experiment import fc_metadata_layout, fc_mixed_admission
import long_trace as lt
import wide_mix
from mix_trace import MEM_GIB, CPU_CORES, CODING_MIB, measured_exec, queue_model

MIX = dict(human=0.5, auto=0.32, rl=0.15, terminal=0.03)
FORMS = {
    'count':      dict(A=dict(load=1.3, shares=MIX), B=dict(load=0.7, shares=MIX)),
    'cpu-count':  None,     # set from equal VM counts below
    'cpu-memory': dict(A=dict(load=0.95, shares=dict(auto=0.95, terminal=0.05)), B=dict(load=0.95, shares=dict(human=1.0))),
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--form', choices=sorted(FORMS), required=True)
    for k in ('fixed78', 'azure', 'width_run', 'width_manifest', 'out', 'payload'):
        ap.add_argument('--'+k.replace('_', '-'), type=Path, required=True)
    ap.add_argument('--exec-runs', required=True)
    ap.add_argument('--payload-src', type=Path, default=Path('/Serverless/agent-sandbox-cxl/wt48/63/payload'))
    ap.add_argument('--capacity-gib', type=float, default=90, help='measured VM DRAM of one host at the admission limit')
    ap.add_argument('--minutes', type=float, default=30, help='arrival window')
    ap.add_argument('--prefill-s', type=float, default=60,
                    help='also release the steady population (load x capacity) over the first PREFILL_S seconds; 0 = off')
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

    streams, base = lt.coding_streams(src, a.payload_src)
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

    gby = collections.defaultdict(list)
    for i, v in enumerate(src['vms']):
        if v['kind'] == 'rl':
            gby[v['group']].append((dict(v), [r for r in src['commands'] if r['vm'] == i]))
    rl_src = list(gby.values())
    for key in ('rl-2048-4-8', 'rl-7168-4-8'):
        rl_src += [[(dict(r['profile']), r['commands']) for r in g] for g in src['steady']['extra'][key]]
    rl_src = [g for g in rl_src if g[0][0]['mib'] == 2048]
    glen = lambda g: max(sum(r.get('gap_s', 0) + exe(r) for r in rows) for _, rows in g)
    tb = {}
    for task in wide_mix.HEAVY_TB + wide_mix.LIGHT_TB:
        for model in wide_mix.MODELS:
            try:
                tb[(task, model)] = wide_mix.tb_profile(task, model, a.out/'payload-tb', a.out/'tb-images')
            except (ValueError, FileNotFoundError, AssertionError):
                pass
    tb_light = sorted(k for k in tb if tb[k][2] != 8); tb_heavy = sorted(k for k in tb if tb[k][2] == 8)
    tlen = lambda rows: sum(r['gap_s'] + 3.0 for r in rows)

    # mean length and DRAM per VM of each kind [계산 from 실측]
    hs = [human(rnd.choice(repos), rnd.choice(sk)) for _ in range(3000)]
    au = [(r, rnd.randint(1, a.auto_max_tasks)) for r in (rnd.choice(repos) for _ in range(2000))]
    probe = dict(
        human=(st.mean(length(x) for x in hs), st.mean(MEM_GIB[('human', vcpu_of(base[x[0][1]['source'].rsplit('-', 1)[0]]['name']))] for x in hs if x),
               st.mean(CPU_CORES[('human', vcpu_of(base[x[0][1]['source'].rsplit('-', 1)[0]]['name']))] for x in hs if x)),
        auto=(st.mean(length(auto(r, k)) for r, k in au), st.mean(MEM_GIB[('auto', vcpu_of(base[r]['name']))] for r, _ in au),
              st.mean(CPU_CORES[('auto', vcpu_of(base[r]['name']))] for r, _ in au)),
        rl=(st.mean(glen(g) for g in rl_src), st.mean(MEM_GIB[('rl', vcpu_of(g[0][0]['name']))] for g in rl_src),
            st.mean(CPU_CORES[('rl', vcpu_of(g[0][0]['name']))] for g in rl_src)))
    # 'terminal' in the cpu forms means the compile-heavy tasks only
    tbk = tb_heavy if a.form != 'count' else tb_light + tb_heavy
    probe['terminal'] = (st.mean(tlen(tb[k][1]) for k in tbk), st.mean(MEM_GIB[('terminal', 8 if tb[k][2] == 8 else 1)] for k in tbk),
                         st.mean(CPU_CORES[('terminal', 8 if tb[k][2] == 8 else 1)] for k in tbk))
    cursor.clear(); tcursor.clear()

    spec = FORMS[a.form]
    if a.form == 'cpu-count':
        # equal live VMs: B (human) at load 0.9; A (auto) gets the same VM count
        n = 0.9*a.capacity_gib/probe['human'][1]
        sa = dict(auto=0.95, terminal=0.05)
        la = n*sum(sa[k]*probe[k][1] for k in sa)/a.capacity_gib
        spec = dict(A=dict(load=la, shares=sa), B=dict(load=0.9, shares=dict(human=1.0)))

    print(f'form {a.form}: arrivals over {a.minutes:.0f} min, one host holds {a.capacity_gib:.0f} GiB of VM DRAM [실측 limit]')
    for k, (L, m, c) in probe.items():
        print(f'  {k}: mean length {L/60:.1f} min, DRAM {m:.2f} GiB/VM, CPU {c:.3f} cores/VM [실측 means]')
    a.out.mkdir(parents=True, exist_ok=True); a.payload.mkdir(parents=True, exist_ok=True)
    def build(host, shares, load, rseed):
        rnd = random.Random(rseed); cursor.clear(); tcursor.clear()
        mem_per_vm = sum(shares[k]*probe[k][1] for k in shares)
        n_star = load*a.capacity_gib/mem_per_vm
        rate = {k: shares[k]*n_star/probe[k][0] for k in shares}
        groups, model, blobs = collections.defaultdict(list), [], {}
        def arrivals(per_s, kind):
            t, xs = rnd.expovariate(per_s), []
            while t < Tarr:
                xs.append(t); t += rnd.expovariate(per_s)
            n0 = round(shares[kind]*n_star/(8 if kind == 'rl' else 1)) if a.prefill_s else 0
            return sorted([rnd.uniform(0, a.prefill_s) for _ in range(n0)] + xs)
        def coding(kind, i, release, repo, rows):
            blob, packed, out = bytearray(), {}, []
            for idx, (cmd, r, gap, turn) in enumerate(rows):
                if cmd not in packed:
                    packed[cmd] = (len(blob), len(cmd)); blob.extend(cmd)
                out.append(dict(command=r['command'], source=r['source'], source_index=r['source_index'], gap_s=round(gap, 3),
                                recorded_gap_s=r.get('recorded_gap_s', 0), expected_rc=r.get('expected_rc'), heavy=r['heavy'],
                                heavy_source=r.get('heavy_source'), dram_cpu_s=r.get('dram_cpu_s'),
                                measured_vcpu_s=r.get('measured_vcpu_s'), packed=list(packed[cmd]), index=idx, turn=turn))
            name = f'{a.form}-{host}-{kind}-{i}.bin'
            blobs[name] = bytes(blob)
            b = base[repo]; c = vcpu_of(b['name'])
            prof = {k: b[k] for k in ('cwd', 'argv', 'image', 'image_digest', 'rootfs', 'name', 'gap_scale') if k in b}
            prof.update(id=f'{a.form}-{host}-{kind}-{i}', kind='coding', record_id=f'{a.form}-{host}-{kind}-{i}', shell_blob=name,
                        traces=[repo], start_s=0, session_kind=kind, pinned_host=host)
            groups[('coding', c, CODING_MIB, 1, kind)].append([dict(profile=prof, commands=out, release_s=round(release, 3))])
            model.append((release, sum(x['gap_s'] + exe(x) for x in out), MEM_GIB[(kind, c)], 1, CPU_CORES[(kind, c)]))
        if 'human' in rate:
            for i, rel in enumerate(arrivals(rate['human'], 'human')):
                repo = rnd.choice(repos); rows = human(repo, rnd.choice(sk))
                if rows:
                    coding('human', i, rel, repo, rows)
        if 'auto' in rate:
            for i, rel in enumerate(arrivals(rate['auto'], 'auto')):
                repo = rnd.choice(repos); coding('auto', i, rel, repo, auto(repo, rnd.randint(1, a.auto_max_tasks)))
        if 'rl' in rate:
            per_step = max(1, round(rate['rl']/8*a.rl_step_s)); step = k = 0
            prefill = max(per_step, round(shares['rl']*n_star/8)) if a.prefill_s else per_step
            while step*a.rl_step_s < Tarr:
                for _ in range(prefill if step == 0 else per_step):
                    g = rl_src[k % len(rl_src)]; k += 1; c = vcpu_of(g[0][0]['name']); members = []
                    for p, rows in g:
                        p = {kk: vv for kk, vv in p.items() if kk not in lt.wide_mix_slot_fields()}
                        p.update(record_id=f'{a.form}-{host}-rl-{k}-{len(members)}', session_kind='rl', pinned_host=host)
                        members.append(dict(profile=p, commands=rows, release_s=round(step*a.rl_step_s, 3)))
                    groups[('rl', c, 2048, 8, 'rl')].append(members)
                    model.append((step*a.rl_step_s, glen(g), 8*MEM_GIB[('rl', c)], 8, 8*CPU_CORES[('rl', c)]))
                step += 1
        if 'terminal' in rate:
            for n_tb, rel in enumerate(arrivals(rate['terminal'], 'terminal')):
                p, rows, c = tb[tbk[n_tb % len(tbk)]]
                groups[('terminal', c, p['mib'], 1, 'terminal')].append(
                    [dict(profile=dict(p, record_id=f'{a.form}-{host}-tb-{n_tb}', session_kind='terminal', pinned_host=host),
                          commands=rows, release_s=round(rel, 3))])
                model.append((rel, tlen(rows), MEM_GIB[('terminal', 8 if c == 8 else 1)], 1, CPU_CORES[('terminal', 8 if c == 8 else 1)]))

        # nominal live VMs, memory and CPU while arrivals continue [계산, no contention, no queue]
        def at(t):
            live = [x for x in model if x[0] <= t < x[0]+x[1]]
            return sum(x[3] for x in live), sum(x[2] for x in live), sum(x[4] for x in live)
        mid = [at(t) for t in range(300, int(Tarr), 30)]
        return groups, model, blobs, mid, n_star

    # calibrate each host's load to its target over 5 min .. end of arrivals [계산, no queue]
    targets = dict(count=dict(A=('dram', 1.3*a.capacity_gib), B=('dram', 0.7*a.capacity_gib)),
                   **{'cpu-memory': dict(A=('dram', 0.95*a.capacity_gib), B=('dram', 0.95*a.capacity_gib)),
                      'cpu-count': dict(B=('dram', 0.9*a.capacity_gib), A=('vms', None))})[a.form]
    done = {}
    for host in sorted(spec, key=lambda h: targets[h][0] == 'vms'):
        shares, load = spec[host]['shares'], spec[host]['load']
        metric, target = targets[host]
        if target is None:
            target = st.mean(x[0] for x in done['B'][3])
        for _ in range(6):
            groups, model, blobs, mid, n_star = build(host, shares, load, a.seed*100 + ord(host))
            got = st.mean(x[1] if metric == 'dram' else x[0] for x in mid)
            if abs(got/target - 1) < 0.03:
                break
            load *= target/got
        done[host] = (groups, model, blobs, mid, load)
    for host in spec:
        groups, model, blobs, mid, load = done[host]; shares = spec[host]['shares']
        for name, blob in blobs.items():
            (a.payload/name).write_bytes(blob)
        fin, waits = queue_model([x[:4] for x in model], a.capacity_gib)
        print(f'host {host}: load {load:.2f}, sessions {dict(collections.Counter(k[4] for k, gs in groups.items() for _ in gs))}; '
              f'from 5 min to the end of arrivals: live VMs {st.mean(x[0] for x in mid):.0f}, DRAM wanted {st.mean(x[1] for x in mid):.0f} GiB, '
              f'busy cores {st.mean(x[2] for x in mid):.1f} [계산]; DRAM-only mean queue wait {st.mean(waits)/60:.1f} min, finish {fin/60:.0f} min')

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
        _, used = fc_metadata_layout(profiles)
        counts = dict(collections.Counter(p['kind'] for p in profiles))
        data_mib = 65536 - 2048*len(used)
        plan = dict(src['admission'], pool_select='fixed:1.00', node0_cap_mib={k: 16384 for k in src['admission']['node0_cap_mib']},
                    counts=counts, pool_counts=counts,
                    tier_rss_p75_mib=dict(src['admission']['tier_rss_p75_mib'], **{kk: min(v, CODING_MIB-128) for kk, v in lt.CHARGE.items()}),
                    data_mib=data_mib, pool_mib=data_mib + 2048*len(used), initial_pool_mib=dict(A=data_mib, B=0),
                    metadata_lanes=len(used), metadata_used_mib=used,
                    limits=dict(A=fc_mixed_admission(profiles, 1, receiver='lazy', hosts=('A',))[0]))
        steady = dict(queue=True, duration_s=4*3600, dram_reserve_mib=int(a.reserve_gib*1024), planned_cycles={kk: 1 for kk in extra}, extra=extra)
        manifest = dict(format=src['format'], seed=a.seed, admission=plan, vms=profiles, commands=[], steady=steady,
                        workload=dict(form=a.form, host=host, load=load, shares=shares, arrive_minutes=a.minutes))
        (a.out/f'{a.form}-{host}-dram.json').write_text(json.dumps(manifest)+'\n')
        print(f'  wrote {a.form}-{host}-dram.json: VM slots {len(profiles)} {counts}')


if __name__ == '__main__':
    main()
