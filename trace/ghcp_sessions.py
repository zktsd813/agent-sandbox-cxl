"""Session structure in the Azure GitHub Copilot agent trace: turns, active time, idle between turns, span.
usage: python3 -I ghcp_sessions.py DIR
active(turn) = union of LLM-call and tool-batch intervals in the turn; idle = gap from one turn's last activity
to the next turn's first activity (the user's think/away time); span = first to last activity."""
import gzip, json, sys
from datetime import datetime
from pathlib import Path

def ts(s): return datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()
def q(xs, p): xs = sorted(xs); return xs[min(len(xs)-1, int(p*len(xs)))] if xs else float('nan')
turns_n, span, active_share, idle, turn_active, sess_active, tool_s = [], [], [], [], [], [], []
long_span = 0
for shard in sorted(Path(sys.argv[1]).glob('shard-*.jsonl.gz')):
    for line in gzip.open(shard, 'rt'):
        s = json.loads(line); ivs = []
        for t in s['turns']:
            iv = [(ts(c['timestamp']), ts(c['timestamp'])+(c.get('duration_ms') or 0)/1000) for c in t['llm_calls'] if c.get('timestamp')]
            iv += [(ts(b['timestamp']), ts(b['timestamp'])+(b.get('duration_ms') or 0)/1000) for b in t['tool_batches'] if b.get('timestamp')]
            if iv: ivs.append(sorted(iv))
        if not ivs: continue
        ivs.sort(key=lambda x: x[0][0])
        act = 0.0
        for iv in ivs:
            cur_s, cur_e, a = iv[0][0], iv[0][1], 0.0
            for s0, e0 in iv[1:]:
                if s0 > cur_e: a += cur_e-cur_s; cur_s, cur_e = s0, e0
                else: cur_e = max(cur_e, e0)
            a += cur_e-cur_s; turn_active.append(a); act += a
        sp = max(e for iv in ivs for _, e in iv) - ivs[0][0][0]
        for prev, nxt in zip(ivs, ivs[1:]):
            idle.append(max(0.0, nxt[0][0] - max(e for _, e in prev)))
        tool_s.append(sum(e0-s0 for iv in ivs for s0, e0 in iv) )
        turns_n.append(len(ivs)); span.append(sp); sess_active.append(act)
        if sp > 0: active_share.append(act/sp)
        long_span += sp >= 3600
n = len(span)
print(f'sessions {n}; turns per session median {q(turns_n,.5)}, p90 {q(turns_n,.9)}')
print(f'span s: median {q(span,.5):.0f}, p75 {q(span,.75):.0f}, p90 {q(span,.9):.0f}; sessions >= 1 h: {100*long_span/n:.1f}%')
print(f'span-weighted: share of session-time in sessions >= 1 h: {100*sum(x for x in span if x>=3600)/sum(span):.0f}%')
print(f'active (LLM or tool running) share of span: median {q(active_share,.5):.2f}; time-weighted {sum(sess_active)/sum(span):.2f}')
print(f'turn active s: median {q(turn_active,.5):.0f}, p90 {q(turn_active,.9):.0f}')
print(f'idle between turns s: median {q(idle,.5):.0f}, p75 {q(idle,.75):.0f}, p90 {q(idle,.9):.0f}')
