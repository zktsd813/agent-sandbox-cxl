"""Nominal timeline of a queue manifest: live VMs over time if every session started at its release time and
each command took its recorded gap plus EXEC_S seconds (no contention, no admission). [계산]
usage: python3 -I nominal.py MANIFEST [EXEC_S=3]"""
import json, sys, collections
m = json.load(open(sys.argv[1])); ex = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
T = m['steady']['duration_s']; ev = []; lens = collections.defaultdict(list); idle = collections.defaultdict(float); tot = collections.defaultdict(float)
for key, groups in m['steady']['extra'].items():
    kind = key.split('-')[0]
    for g in groups:
        for r in g:
            L = sum(c['gap_s'] + ex for c in r['commands']); s = r['release_s']
            ev += [(s, 1), (s+L, -1)]; lens[kind].append(L)
            idle[kind] += sum(c['gap_s'] for c in r['commands'] if c.get('turn', 0) and c['gap_s'] > 30); tot[kind] += L
ev.sort(); live = 0; prof = []; last = 0
for t, d in ev:
    live += d; prof.append((t, live))
peak = max(l for _, l in prof)
def at(x):
    cur = 0
    for t, l in prof:
        if t > x: break
        cur = l
    return cur
per = collections.defaultdict(list)
for key, groups in m['steady']['extra'].items():
    for g in groups:
        L = sum(c['gap_s'] + ex for c in g[0]['commands']); per[key] += [(g[0]['release_s'], 1), (g[0]['release_s']+L, -1)]
for key, e in per.items():
    e.sort(); c = pk = 0
    for _, d in e: c += d; pk = max(pk, c)
    print(f'  pool {key}: nominal peak live groups {pk}')
print('live VMs at minute:', {mm: at(mm*60) for mm in range(0, int(T/60)+30, 15)}, 'peak', peak)
for k in lens:
    v = sorted(lens[k]); print(f'{k}: sessions {len(v)}, length s median {v[len(v)//2]:.0f}, p90 {v[9*len(v)//10]:.0f}, max {v[-1]:.0f}; '
                              f'share of VM-time in user idle (>30 s turn gaps) {idle[k]/tot[k]:.2f}')
