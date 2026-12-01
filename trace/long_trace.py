"""Long finite workload: production session shapes filled with real-image commands.

usage: long_trace.py --fixed78 F --azure DIR --width-run R --width-manifest M --out DIR --payload DIR
                     [--minutes 105 --arrive-minutes 90 --coding-concurrency 140 --seed 7]
Writes <out>/long-dram.json and <out>/long-pool.json (same sessions, two memory shapes) and the shell
blobs of the new coding sessions into --payload.

Coding sessions [가정: session timing from production]
  Skeleton = one GitHub Copilot agent session from the Azure trace (AzurePublicDataset ghcp-coding-agent-2026):
  its turns, the number of tool calls per turn and the user's idle time between turns.
  Content  = real commands of one SWE-bench Multilingual repo (the chain's image), traces in order; a turn runs
  as many commands as the turn had tool calls, with the recorded LLM waits between them; the first command
  of a later turn waits the session's idle gap. Sessions arrive as a Poisson process over --arrive-minutes
  and are cut at --minutes (turns that would start later are dropped).
RL groups      : 2 groups (16 VMs) released together every 10 minutes (synchronous RL steps), recorded gaps.
Terminal-Bench : network-free traces, Poisson, one per 3 minutes on average.
vCPU [가정]    : 8 if the repo's commands reached >= 3 cores at vCPU 8 (width run), else 2; TB: 8 if a recorded
                 command used >= 30 s CPU, else the declared cpus. Coding guests are 6 GiB (measured peak 4.7 GiB).
Memory shapes  : dram = guest node 0 is the whole guest; pool = node 0 capped at --cap-scale x the fixed-ratio
                 cap (coding 1.5 GiB, RL 0.875 GiB, TB 0.625 GiB at scale 1), the rest on the shared CXL node.
                 Pick the scale with capacity.py on a DRAM-only run of the same workload.
The harness runs it with steady.queue: slots start empty, a session starts after its release time once a
host has free DRAM above steady.dram_reserve_mib, and the run ends when every session has finished.
"""
import argparse, collections, gzip, json, math, random, sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'harness/trace-replay'))
sys.path.insert(0, str(HERE))
from experiment import fc_metadata_layout, fc_mixed_admission
import wide_mix

CODING_MIB = 6144
BASE_CAP = dict(coding=1536, rl=896, terminal=640)
CHARGE = dict(coding=1562.0, rl=465.0, terminal=215.0)   # measured mean DRAM per VM (149-VM run)


def ts(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()


def skeletons(directory, limit=None):
    """Azure sessions as [(idle_before_s, tool_calls)] per turn, ordered by time."""
    out = []
    for shard in sorted(Path(directory).glob('shard-*.jsonl.gz')):
        for line in gzip.open(shard, 'rt'):
            s = json.loads(line); turns = []
            for t in s['turns']:
                iv = [(ts(c['timestamp']), ts(c['timestamp'])+(c.get('duration_ms') or 0)/1000) for c in t['llm_calls'] if c.get('timestamp')]
                iv += [(ts(b['timestamp']), ts(b['timestamp'])+(b.get('duration_ms') or 0)/1000) for b in t['tool_batches'] if b.get('timestamp')]
                calls = sum(len(b['function_calls']) for b in t['tool_batches'])
                if iv and calls:
                    turns.append((min(a for a, _ in iv), max(b for _, b in iv), calls))
            if not turns:
                continue
            turns.sort()
            out.append([(0.0 if i == 0 else max(0.0, t0 - turns[i-1][1]), n) for i, (t0, _, n) in enumerate(turns)])
            if limit and len(out) >= limit:
                return out
    return out


def coding_streams(src, payload_src):
    """Per repo: ordered list of (guest command bytes, row) over its distinct traces."""
    blobs = {}
    per_trace = collections.defaultdict(dict)
    base = {}
    sessions = [(v, [r for r in src['commands'] if r['vm'] == i]) for i, v in enumerate(src['vms']) if v['kind'] == 'coding']
    sessions += [(g[0]['profile'], g[0]['commands']) for g in src['steady']['extra']['coding-16384-4-1']]
    for p, rows in sessions:
        blob = blobs.setdefault(p['shell_blob'], (payload_src/p['shell_blob']).read_bytes())
        repo = p['name'].rsplit('-', 1)[0]
        base.setdefault(repo, p)
        for r in rows:
            off, size = r['packed']
            per_trace[r['source']].setdefault(r['source_index'], (blob[off:off+size], r))
    streams = collections.defaultdict(list)
    for trace in sorted(per_trace):
        repo = trace.rsplit('-', 1)[0]
        if repo not in base:
            continue
        streams[repo] += [per_trace[trace][i] for i in sorted(per_trace[trace])]
    return streams, base


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for k in ('fixed78', 'azure', 'width_run', 'width_manifest', 'out', 'payload'):
        ap.add_argument('--'+k.replace('_', '-'), type=Path, required=True)
    ap.add_argument('--payload-src', type=Path, default=Path('/Serverless/agent-sandbox-cxl/wt48/63/payload'))
    ap.add_argument('--minutes', type=float, default=105); ap.add_argument('--arrive-minutes', type=float, default=90)
    ap.add_argument('--coding-concurrency', type=float, default=140, help='target mean live coding sessions')
    ap.add_argument('--rl-step-s', type=float, default=600); ap.add_argument('--rl-groups-per-step', type=int, default=2)
    ap.add_argument('--tb-every-s', type=float, default=180); ap.add_argument('--seed', type=int, default=7)
    ap.add_argument('--reserve-gib', type=float, default=12)
    ap.add_argument('--cap-scale', type=float, default=2, help='pool node-0 cap = scale x fixed-ratio cap')
    ap.add_argument('--slots', default='coding8=100,coding2=80,rl=4,tb8=4,tb1=8', help='slots per pool (RL: groups of 8)')
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    src = json.loads(a.fixed78.read_text())
    a.out.mkdir(parents=True, exist_ok=True); a.payload.mkdir(parents=True, exist_ok=True)
    peak, _ = wide_mix.measured(a.width_run, json.loads(a.width_manifest.read_text()))
    vcpu_of = lambda name: 8 if peak.get(name.rsplit('-', 1)[0], 0) >= 3 else 2
    T, Tarr = a.minutes*60, a.arrive_minutes*60

    # ---- coding sessions
    streams, base = coding_streams(src, a.payload_src)
    repos = sorted(streams)
    sk = [s for s in skeletons(a.azure) if sum(n for _, n in s) >= 1]
    # Mean session length with recorded gaps: estimate per command from the streams.
    per_cmd = sum(r.get('gap_s', 0) for repo in repos for _, r in streams[repo]) / sum(len(streams[r]) for r in repos) + 3.0
    def length(s, room):
        t = 0.0
        for idle, n in s:
            if t + idle > room: break
            t += idle + n*per_cmd
        return min(t, room)
    mean_len = sum(length(rnd.choice(sk), T - rnd.uniform(0, Tarr)) for _ in range(4000)) / 4000
    rate = a.coding_concurrency / mean_len * (T / Tarr) if mean_len else 0
    arrivals, t = [], rnd.expovariate(rate)
    while t < Tarr:
        arrivals.append(t); t += rnd.expovariate(rate)
    cursor = collections.Counter(); reused = 0
    groups = collections.defaultdict(list)
    for i, release in enumerate(arrivals):
        s = rnd.choice(sk); repo = rnd.choice(repos); stream = streams[repo]
        rows, blob, packed, clock = [], bytearray(), {}, release
        for turn, (idle, n) in enumerate(s):
            if turn and clock + idle >= T:
                break
            clock += idle
            for j in range(min(n, 40)):
                if cursor[repo] >= len(stream):
                    cursor[repo] = 0; reused += 1
                cmd, r = stream[cursor[repo]]; cursor[repo] += 1
                if cmd not in packed:
                    packed[cmd] = (len(blob), len(cmd)); blob.extend(cmd)
                gap = (idle if turn else 0.0) if j == 0 else r.get('gap_s', 0)
                clock += gap + 3.0
                rows.append(dict(command=r['command'], source=r['source'], source_index=r['source_index'], gap_s=round(gap, 3),
                                 recorded_gap_s=r.get('recorded_gap_s', 0), expected_rc=r.get('expected_rc'), heavy=r['heavy'],
                                 heavy_source=r.get('heavy_source'), dram_cpu_s=r.get('dram_cpu_s'),
                                 measured_vcpu_s=r.get('measured_vcpu_s'), packed=list(packed[cmd]), index=len(rows), turn=turn))
        name = f'long-coding-{i}.bin'
        (a.payload/name).write_bytes(bytes(blob))
        b = base[repo]
        prof = {k: b[k] for k in ('cwd', 'argv', 'image', 'image_digest', 'rootfs', 'name', 'gap_scale') if k in b}
        prof.update(id=f'long-coding-{i}', kind='coding', record_id=f'long-coding-{i}', shell_blob=name, traces=[repo],
                    start_s=0, azure_turns=len(s))
        groups[('coding', vcpu_of(b['name']), CODING_MIB, 1)].append([dict(profile=prof, commands=rows, release_s=round(release, 3))])

    # ---- RL groups (synchronous steps)
    rl_src = []
    gby = collections.defaultdict(list)
    for i, v in enumerate(src['vms']):
        if v['kind'] == 'rl':
            gby[v['group']].append((dict(v), [r for r in src['commands'] if r['vm'] == i]))
    rl_src += list(gby.values())
    for key in ('rl-2048-4-8', 'rl-7168-4-8'):
        rl_src += [[(dict(r['profile']), r['commands']) for r in g] for g in src['steady']['extra'][key]]
    rl_src = [g for g in rl_src if g[0][0]['mib'] == 2048]          # one guest size for RL
    step, k = 0, 0
    while step*a.rl_step_s < Tarr:
        for _ in range(a.rl_groups_per_step):
            g = rl_src[k % len(rl_src)]; k += 1
            c = vcpu_of(g[0][0]['name'])
            members = []
            for p, rows in g:
                p = {kk: vv for kk, vv in p.items() if kk not in wide_mix_slot_fields()}
                p.update(record_id=f"long-rl-{k}-{len(members)}")
                members.append(dict(profile=p, commands=rows, release_s=round(step*a.rl_step_s, 3)))
            groups[('rl', c, 2048, 8)].append(members)
        step += 1
    rl_reused = max(0, k - len(rl_src))

    # ---- Terminal-Bench
    tb = {}
    for task in wide_mix.HEAVY_TB + wide_mix.LIGHT_TB:
        for model in wide_mix.MODELS:
            try:
                tb[(task, model)] = wide_mix.tb_profile(task, model, a.out/'payload-tb', a.out/'tb-images')
            except (ValueError, FileNotFoundError, AssertionError):
                pass
    tbl = sorted(tb)
    t, n = rnd.expovariate(1/a.tb_every_s), 0
    while t < Tarr:
        p, rows, c = tb[tbl[n % len(tbl)]]; n += 1
        groups[('terminal', c, p['mib'], 1)].append([dict(profile=dict(p, record_id=f'long-tb-{n}'), commands=rows, release_s=round(t, 3))])
        t += rnd.expovariate(1/a.tb_every_s)

    # ---- slots, two memory shapes
    want = dict(x.split('=') for x in a.slots.split(','))
    slot_spec = []   # (kind, vcpus, mib, size, count)
    for (kind, c, mib, size) in sorted(groups):
        tag = {'coding': f'coding{c}', 'rl': 'rl', 'terminal': f'tb{c}'}[kind]
        slot_spec.append((kind, c, mib, size, int(want.get(tag, 4))))
    for shape in ('dram', 'pool'):
        profiles, extra = [], {}
        caps = {k: round(a.cap_scale*v/128)*128 for k, v in BASE_CAP.items()}
        gid = 0
        for kind, c, mib, size, count in slot_spec:
            key = f'{kind}-{mib}-{c}-{size}'
            extra[key] = groups[(kind, c, mib, size)]
            for f in range(count):
                proto = groups[(kind, c, mib, size)][0]
                for m in range(size):
                    w = proto[m]['profile']
                    n0 = min(caps[kind], mib-128) if shape == 'pool' else mib-128
                    exp = min(CHARGE[kind], mib-128)
                    p = dict(w, kind=kind, vcpus=c, mib=mib, owner='AB'[(len(profiles)) % 2], tier='pool', n0=n0, n1=mib-n0,
                             node0_mean_mib=min(n0, exp), expected_mib=exp, fixed_ratio=True, session_pool=key,
                             group=f'{kind}-g{gid}' if size > 1 else None, start_s=0)
                    profiles.append(p)
                gid += 1
        _, used = fc_metadata_layout(profiles)
        counts = dict(collections.Counter(p['kind'] for p in profiles))
        data_mib = 65536 - 2048*len(used)
        plan = dict(src['admission'], pool_select=f'fixed-cap:{a.cap_scale:g}' if shape == 'pool' else 'fixed:1.00',
                    node0_cap_mib=dict({k: 16384 for k in src['admission']['node0_cap_mib']}, **(caps if shape == 'pool' else {})),
                    counts=counts, pool_counts=counts, tier_rss_p75_mib=dict(src['admission']['tier_rss_p75_mib'], **{k: min(v, CODING_MIB-128) for k, v in CHARGE.items()}),
                    data_mib=data_mib, pool_mib=data_mib + 2048*len(used),
                    initial_pool_mib=dict(A=data_mib//2, B=data_mib - data_mib//2), metadata_lanes=len(used), metadata_used_mib=used,
                    limits=dict(zip('AB', fc_mixed_admission(profiles, 1, receiver='lazy'))))
        steady = dict(queue=True, duration_s=T, dram_reserve_mib=int(a.reserve_gib*1024), planned_cycles={k: 1 for k in extra}, extra=extra)
        manifest = dict(format=src['format'], seed=a.seed, admission=plan, vms=profiles, commands=[], steady=steady,
                        workload=dict(minutes=a.minutes, arrive_minutes=a.arrive_minutes, coding_rate_per_min=rate*60,
                                      coding_sessions=len(arrivals), rl_groups=k, tb_sessions=n, coding_stream_wraps=reused,
                                      rl_groups_reused=rl_reused))
        (a.out/f'long-{shape}.json').write_text(json.dumps(manifest)+'\n')
        print(shape, 'slots', len(profiles), counts, 'lanes', len(used), 'CXL data GiB', data_mib/1024)
    print('coding sessions', len(arrivals), f'rate {rate*60:.2f}/min', 'stream wraps', reused, '| RL groups', k, 'reused', rl_reused, '| TB', n)
    lens = collections.Counter()
    for (kind, c, mib, size), gs in groups.items():
        lens[kind] += sum(len(m['commands']) for g in gs for m in g)
    print('commands', dict(lens))


def wide_mix_slot_fields():
    return ('kind', 'owner', 'tier', 'fixed_ratio', 'n0', 'n1', 'mib', 'vcpus', 'node0_mean_mib',
            'expected_mib', 'meta_slot', 'group', 'session_pool')


if __name__ == '__main__':
    main()
