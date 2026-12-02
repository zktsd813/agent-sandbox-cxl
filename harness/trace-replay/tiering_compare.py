"""Step vs kernel tiering: DRAM/CXL occupancy over the replay and paired command time."""
import json, statistics as st, sys
from pathlib import Path

def load(run):
    run = Path(run)
    ev = [json.loads(l) for l in (run / 'events.jsonl').read_text().splitlines()]
    res = json.loads((run / 'results.json').read_text())
    return ev, res

def occupancy(ev):
    samples = [e for e in ev if e['event'] == 'resource']
    out = {}
    for key in ('node0_used_mib', 'cxl_used_mib'):
        vals = [sum(e['hosts'][h][key] for h in e['hosts']) / 1024 for e in samples]
        out[key] = (round(st.mean(vals), 1), round(max(vals), 1)) if vals else (0, 0)
    return out

def cmds(ev):
    return {(e['vm'], e['index']): e['exec_s'] for e in ev if e['event'] == 'command'}

def heavy(res):
    return None

a_ev, a_res = load(sys.argv[1]); b_ev, b_res = load(sys.argv[2])
for name, ev, res in (('step', a_ev, a_res), ('kernel', b_ev, b_res)):
    occ = occupancy(ev)
    after = {h: res['after'][h]['memory'] for h in res['after']}
    print(name, 'node0 GiB mean/peak (both hosts)', occ['node0_used_mib'], 'cxl GiB mean/peak', occ['cxl_used_mib'],
          'guest local DRAM after replay GiB', round(sum(m.get('guest_local_dram_mib', 0) for m in after.values()) / 1024, 1),
          'failed', res.get('failed_vms'))
ca, cb = cmds(a_ev), cmds(b_ev)
common = [k for k in ca if k in cb]
print('paired commands', len(common), 'kernel/step', round(sum(cb[k] for k in common) / sum(ca[k] for k in common), 3))
dem = [e for e in a_ev if e['event'] == 'demote' and e.get('cause') == 'command']
print('step command-end demotions', len(dem), 'host CPU s', round(sum(e.get('host_cpu_ns', 0) for e in dem) / 1e9, 1),
      'guest wall s', round(sum(e.get('wall_ns', 0) for e in dem) / 1e9, 1))
