"""Compare two fc-e2 two-host runs of the same SWE manifest (e.g. static vs least-active).

Per command: wall = command finished_s - placement dispatch_s (includes any hand-off before it).
Only sandbox command time is compared (no LLM-wait gaps)."""
import json
import statistics as st
import sys
from pathlib import Path


def load(run):
    ev = [json.loads(l) for l in (Path(run)/'events.jsonl').read_text().splitlines()]
    res = json.loads((Path(run)/'results.json').read_text()) if (Path(run)/'results.json').exists() else {}
    cmds, pending = {}, {}
    for e in ev:
        vm = e.get('vm')
        if e['event'] == 'placement':
            pending[vm] = e
        elif e['event'] == 'command' and vm in pending:
            p = pending.pop(vm)
            cmds[(vm, e['index'])] = dict(wall=e['finished_s']-p['dispatch_s'], heavy=p['heavy'],
                                          moved=p['dest'] != p['source'], host=e['host'], rc=e['rc'],
                                          expected=e.get('expected_rc'), command=e['command'][:80])
    hand = [e for e in ev if e['event'] == 'handoff']
    div = [e for e in ev if e['event'] == 'diverged']
    failed = [e for e in ev if e['event'] == 'failed']
    return dict(cmds=cmds, hand=hand, div=div, failed=failed, res=res, events=ev)


def summary(name, r):
    c = r['cmds']
    heavy = [v['wall'] for v in c.values() if v['heavy']]
    allw = [v['wall'] for v in c.values()]
    print(f"[{name}] commands {len(c)}, heavy {len(heavy)}, hand-offs {len(r['hand'])}, diverged {len(r['div'])}, failed {len(r['failed'])}")
    print(f"  command wall sum {sum(allw):.1f} s, heavy sum {sum(heavy):.1f} s")
    if r['hand']:
        w = [h['wall_ns']/1e6 for h in r['hand']]
        print(f"  hand-off wall ms: median {st.median(w):.1f}, max {max(w):.1f}")
    cs = r['res'].get('core_seconds')
    if cs:
        print(f"  core-seconds: {json.dumps(cs)[:400]}")


def main(a, b):
    ra, rb = load(a), load(b)
    summary('A=' + Path(a).name, ra)
    summary('B=' + Path(b).name, rb)
    common = sorted(set(ra['cmds']) & set(rb['cmds']), key=lambda k: (k[0], k[1]))
    hv = [k for k in common if ra['cmds'][k]['heavy']]
    sa = sum(ra['cmds'][k]['wall'] for k in hv)
    sb = sum(rb['cmds'][k]['wall'] for k in hv)
    print(f"paired heavy commands {len(hv)}: A {sa:.1f} s, B {sb:.1f} s, B/A {sb/sa if sa else float('nan'):.3f}")
    ta = sum(ra['cmds'][k]['wall'] for k in common)
    tb = sum(rb['cmds'][k]['wall'] for k in common)
    print(f"paired all commands {len(common)}: A {ta:.1f} s, B {tb:.1f} s, B/A {tb/ta if ta else float('nan'):.3f}")
    rows = sorted(hv, key=lambda k: -(ra['cmds'][k]['wall']))[:15]
    for k in rows:
        x, y = ra['cmds'][k], rb['cmds'][k]
        print(f"  vm{k[0]:>2} #{k[1]:>3} A {x['wall']:7.1f}s@{x['host']} B {y['wall']:7.1f}s@{y['host']}{' moved' if y['moved'] else ''}  {x['command']}")


if __name__ == '__main__':
    main(*sys.argv[1:3])
