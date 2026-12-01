"""Quick look at one day of the Azure GitHub Copilot agent trace: tool mix, terminal durations, LLM vs tool time.
usage: python3 -I ghcp_stats.py DIR"""
import gzip, json, sys, collections, statistics as st
from datetime import datetime
from pathlib import Path

def ts(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()

def q(xs, p):
    xs = sorted(xs); return xs[min(len(xs)-1, int(p*len(xs)))] if xs else float('nan')

n_sess = 0; cnt = collections.Counter(); dur = collections.defaultdict(float); per = collections.defaultdict(list)
llm_ms = tool_ms = 0.0; sess_llm, sess_tool, sess_span = [], [], []
batch_par = collections.Counter()
for shard in sorted(Path(sys.argv[1]).glob('shard-*.jsonl.gz')):
    with gzip.open(shard, 'rt') as f:
        for line in f:
            s = json.loads(line); n_sess += 1
            L = T = 0.0; t0 = []; t1 = []
            for turn in s['turns']:
                for c in turn['llm_calls']:
                    L += c.get('duration_ms') or 0
                    if c.get('timestamp'): t0.append(ts(c['timestamp'])); t1.append(ts(c['timestamp']) + (c.get('duration_ms') or 0)/1000)
                for b in turn['tool_batches']:
                    T += b.get('duration_ms') or 0
                    batch_par[min(len(b['function_calls']), 5)] += 1
                    if b.get('timestamp'): t0.append(ts(b['timestamp'])); t1.append(ts(b['timestamp']) + (b.get('duration_ms') or 0)/1000)
                    for fc in b['function_calls']:
                        cnt[fc['name']] += 1; d = fc.get('duration_ms') or 0
                        dur[fc['name']] += d; per[fc['name']].append(d)
            llm_ms += L; tool_ms += T
            if t0:
                sess_llm.append(L/1000); sess_tool.append(T/1000); sess_span.append(max(t1)-min(t0))
print(f'sessions {n_sess}, tool calls {sum(cnt.values())}, LLM time {llm_ms/3.6e6:.0f} h, tool-batch time {tool_ms/3.6e6:.0f} h')
tot = sum(dur.values())
print('top tools by total duration: name, calls, share of tool time %, median s, p90 s, max s')
for name, d in sorted(dur.items(), key=lambda x: -x[1])[:15]:
    xs = per[name]; print(f'  {name:32s} {cnt[name]:7d} {100*d/tot:5.1f} {q(xs,.5)/1000:7.2f} {q(xs,.9)/1000:7.1f} {max(xs)/1000:8.0f}')
print('top tools by count:', [(k, v) for k, v in cnt.most_common(12)])
print('tool calls per batch (5 = 5+):', dict(sorted(batch_par.items())))
share = [t/(l+t) for l, t in zip(sess_llm, sess_tool) if l+t > 0]
print(f'per session tool share of (LLM+tool) time: median {q(share,.5):.2f}, p90 {q(share,.9):.2f}')
print(f'session span s: median {q(sess_span,.5):.0f}, p90 {q(sess_span,.9):.0f}')
