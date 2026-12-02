"""Build a reproducible main-bundle FC manifest and its read-only guest inputs."""
import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import random
import shlex
import statistics
import shutil
import sys
import tempfile

from trace2fc import session
from experiment import (METADATA_LANES, fc_admission, fc_dram_limit, fc_guest_command, fc_metadata_layout,
                        fc_mixed_admission, fc_series_file, HEAVY_RSS_MIB)

ROOT = Path(__file__).resolve().parents[2]
LATEST = Path('/home/ijkim/agent-sandbox-cxl-latest')
STORE = Path('/Serverless/agent-sandbox-cxl')
SHARES = dict(coding=45, rl=20, desktop=15, browser=10, terminal=8, android=2)
LABELS = dict(desktop='desk-slow', browser='web', android='android')
TIER_LABELS = dict(coding='chain', rl='swe4x4', terminal='tb2rec', **LABELS)
LANE_MIB = 2048


# Caps in MiB. Heavy-second RSS medians are 1957/1125/3419/1324/768/3624.
# Use the fleet's 2 GiB ceiling and leave half of a 2 GiB Android guest for tiering.
NODE0_MIB = dict(coding=2048, rl=1280, desktop=2048, browser=1280, terminal=768, android=1024)


def arrivals(smoke):
    """A budget-independent stream. Admit RL rollouts as an indivisible group."""
    served = Counter()
    for kind in SHARES:
        width = (2 if smoke else 8) if kind == 'rl' else 1
        yield kind, range(width)
        served[kind] = width
    if smoke:
        yield 'coding', range(1, 2)
        return
    # Choose the earliest midpoint in each material's target share of the stream.
    widths = {kind: 8 if kind == 'rl' else 1 for kind in SHARES}
    while True:
        kind = min(SHARES, key=lambda k: (served[k] + widths[k] / 2) / SHARES[k])
        start = served[kind]
        served[kind] += widths[kind]
        yield kind, range(start, served[kind])


def rng(seed, kind, index):
    return random.Random(int.from_bytes(f'{seed}/{kind}/{index}'.encode(), 'big'))


def measured_cpu(runs, inventory):
    """Interpolate the measured sum of vCPU thread times at logged command boundaries."""
    import numpy as np
    observations=defaultdict(list)
    for name in ('code-v4','code-v4-rl'):
        run=runs/name
        if not (run/'vcpu.csv').is_file(): continue
        files=[run/f for f in ('run.json','vcpu.csv','sandboxes.jsonl')]
        cfg=json.loads(files[0].read_text())
        t,vm,cpu=np.loadtxt(files[1],delimiter=',',dtype=np.int64,skiprows=1,usecols=(0,1,2),unpack=True)
        grid=np.unique(t)
        times=np.r_[grid[0]-int(cfg['sample_ms']*1e6),grid]
        order=np.lexsort((t,vm)); t,vm,cpu=t[order],vm[order],cpu[order]
        first=np.r_[0,np.flatnonzero((np.diff(vm)!=0)|(np.diff(t)!=0))+1]
        cpu=np.add.reduceat(cpu,first); t,vm=t[first],vm[first]
        with files[2].open() as stream:
            for line in stream:
                box=json.loads(line); trace=box['trace']
                if trace not in inventory: continue
                lo,hi=np.searchsorted(vm,[box['vm'],box['vm']+1])
                if hi==lo: continue
                # vcpu.csv contains only nonzero deltas. Preserve idle sampling intervals.
                used=np.zeros(len(times),dtype=np.int64)
                used[1+np.searchsorted(grid,t[lo:hi])]=cpu[lo:hi]
                used=np.cumsum(used)
                for row in box['commands']:
                    a,b=row['host_start_ns'],row['host_end_ns']
                    if a is not None and b is not None and times[0]<=a<=b<=times[-1] and row['rc']==row['expected']:
                        before,after=np.interp([a,b],times,used)
                        observations[trace,row['index']].append((after-before)/1e9)
    return {k:round(float(statistics.median(v)),6) for k,v in observations.items()}


class Inputs:
    def __init__(self, args):
        os.environ['OPENBLAS_NUM_THREADS'] = '1'
        import numpy as np
        self.a = args
        self.series_files = {}
        self.catalog = json.loads(args.catalog.read_text())
        all_swe = json.loads(args.inventory.read_text())['traces']
        self.swe = {e['name']:e for e in all_swe}
        self.names = sorted(self.catalog)
        self.cpu=measured_cpu(args.pilots,self.swe)
        # One decompression per field. Do not enable pickle for the metadata array.
        with np.load(args.library) as z:
            self.lib = {k:z[k] for k in ('wl','group','trace','names','offsets','cpu','rss')}
        self.ids = {k:np.flatnonzero(self.lib['wl']==label).tolist() for k,label in TIER_LABELS.items()}
        offsets = self.lib['offsets']
        self.rss75, self.mean_cpu = {}, {}
        self.active_fraction, self.cpu_std, self.recorded_hot_mib = {}, {}, {}
        for kind, ids in self.ids.items():
            slices = [slice(offsets[i], offsets[i+1]) for i in ids]
            rss = np.concatenate([self.lib['rss'][r] for r in slices])
            cpu = np.concatenate([self.lib['cpu'][r] for r in slices])
            self.rss75[kind] = round(float(np.percentile(rss, 75)), 3)
            self.mean_cpu[kind] = float(np.mean(cpu, dtype=np.float64))
            # Recorded-load VMs issue contiguous blocks. For interactive traces,
            # distinguish foreground work from background ticks in 1 s samples.
            self.active_fraction[kind] = 1.0 if kind in LABELS else float(np.mean(cpu >= .05))
            if kind in LABELS:
                # bundle-load.c revisits 1/64 of the resident arena per second
                # and faults in every new page on growth. Demotion resets the
                # local hot set at each record_block boundary.
                hot_sum = 0.
                for r in slices:
                    working = self.lib['rss'][r]
                    growth = np.maximum(np.diff(working, prepend=working[0]), 0)
                    touched = growth + working/64
                    for first in range(0, len(touched), args.record_block):
                        block = slice(first, first+args.record_block)
                        hot = np.minimum(working[block], np.cumsum(touched[block], dtype=np.float64))
                        hot_sum += np.minimum(NODE0_MIB[kind], hot).sum()
                self.recorded_hot_mib[kind] = hot_sum / len(rss)
            self.cpu_std[kind] = float(np.std(np.maximum(cpu, 0), dtype=np.float64))
        self.android = defaultdict(list)
        for i in self.ids['android']:
            self.android[int(self.lib['group'][i])].append(i)
        self.tb = []
        for img in sorted((args.tb_root/'images').glob('tb2-*/image.json')):
            task = img.parent.name[4:]
            for result in sorted((args.tb_root/'runs').glob('*/'+task+'/result.json')):
                raw = args.tb_traj/result.parent.parent.name/(task+'.json')
                if raw.is_file():
                    rec=json.loads(result.read_text())
                    if rec['completed'] and rec['commands']:
                        self.tb.append((task, img, result, raw))
        if not self.tb:
            raise ValueError('no Terminal-Bench image metadata with a matching trajectory and measured run')

    @lru_cache(None)
    def profile(self, kind, i, record=None):
        a = self.a
        group_index, sibling = divmod(i, 8)
        grouped = kind in ('rl','android')
        pick = rng(a.seed,kind,group_index if grouped else i)
        p = dict(id=f'{kind}-{i}', kind=kind, vcpus=4, cwd='/', argv=['/bin/sh','-c'],
                 group=f'{kind}-{group_index}' if grouped else None, start_s=0, rootfs=None)
        if kind in ('coding','rl'):
            name = pick.choice(self.names) if record is None else str(self.lib['trace'][record])
            repo = name.rsplit('-',1)[0]
            siblings = sorted(n for n in self.swe if n.rsplit('-',1)[0]==repo)
            pos = siblings.index(name)
            chain = (siblings[pos:]+siblings[:pos])[:8] if kind=='coding' else [name]
            e = self.catalog[name]
            p.update(name=name, image=e['image'], image_digest=self.swe[name]['repo_digest'], rootfs=e['name']+'.ext4', traces=chain,
                     mib=16384 if kind=='coding' else self.swe[name]['memory_mib'], gap_scale=1 if kind=='coding' else 4)
            if kind=='rl':
                p['start_s'] = round(rng(a.seed,'rl-start',i).uniform(0,120),3)
        elif kind=='terminal':
            task,img,result,raw = pick.choice(self.tb) if record is None else self.tb[record]
            original = json.loads(result.read_text())
            meta = json.loads(img.read_text())
            root = img.with_name('rootfs.ext4')
            if not root.is_file(): root = a.tb_cache/img.parent.name/root.name
            p.update(name=task, image=str(root), rootfs=img.parent.name+'.ext4', image_digest=original['image'][0],
                     image_meta=str(img), result=str(result), trajectory=str(raw), model=original['model'],
                     cwd=meta.get('working_dir') or '/app', mib=original['meta']['memory_mib'],vcpus=original['meta']['cpus'])
        else:
            if record is not None:
                index = record
            elif kind=='android':
                members = self.android[pick.choice(sorted(self.android))]
                index = members[sibling]
            else:
                index = pick.choice(self.ids[kind])
            p.update(name=str(self.lib['names'][index]), library_row=index, replay='기록 재현',
                     mib=2048 if kind=='android' else 4096)
        return p

    @lru_cache(None)
    def swe_session(self, first, name):
        base = self.catalog[first]
        path = Path(base['trace']).with_name(name+'.traj.json')
        measured=self.catalog.get(name,{}).get('pv40_reference')
        return session(dict(base,trace=str(path),pv40_reference=measured), math.inf,1,None,0)

    def commands(self,p,payload):
        smoke = self.a.smoke
        kind = p['kind']
        if kind in ('coding','rl'):
            first=p['traces'][0]
            base,_=self.swe_session(first,first)
            p.update(cwd=base['cwd'],argv=base['argv'])
            p['traces']=p['traces'][:2 if smoke else None]
            for name in p['traces']:
                _,rows = self.swe_session(first,name)
                for r in rows[:1 if smoke else None]:
                    pilot=self.cpu.get((name,r['index']))
                    if r['dram_cpu_s'] is None and pilot is not None:
                        r=dict(r,heavy=pilot>=1,heavy_source='measured_vcpu',measured_vcpu_s=pilot)
                    yield dict(r, source=name, source_index=r['index'],
                               gap_s=round(r['recorded_gap_s']*p['gap_scale'],3))
        elif kind=='terminal':
            yield from self.tb_commands(p,payload)
        else:
            i=p['library_row']; lo,hi=map(int,self.lib['offsets'][i:i+2]); n=hi-lo
            if smoke: n=min(n,3)
            samples=zip(self.lib['cpu'][lo:lo+n],self.lib['rss'][lo:lo+n])
            raw=''.join(f'{c:.7f} {m:.4f}\n' for c,m in samples).encode()
            key = (payload, i, n)
            if key not in self.series_files:
                with tempfile.NamedTemporaryFile(dir=payload, prefix=f'sample-{i}-', suffix='.tsv', delete=False) as stream:
                    stream.write(raw)
                    self.series_files[key] = Path(stream.name).name
            file = self.series_files[key]
            p.update(series_file=file, samples=n, original_samples=hi-lo)
            if getattr(self.a, 'sessions', 'once') == 'steady':
                p['prime_mib'] = round(float(self.lib['rss'][lo]))
            for start in range(0,n,self.a.record_block):
                end=min(start+self.a.record_block,n)
                yield dict(command=f'/e2-replay/load /e2-replay/{file} {start} {end}',source=file,source_index=start,
                           gap_s=0,expected_rc=0,heavy=float(self.lib['cpu'][lo+start])>=1)

    def tb_commands(self,p,payload):
        if str(self.a.tb_tools) not in sys.path:
            sys.path.insert(0,str(self.a.tb_tools))
        from tb2_convert import chunks
        trajectory=Path(p['trajectory'])
        raw=trajectory.read_bytes()
        keys=chunks(json.loads(raw)); obs=json.loads(Path(p['result']).read_text())['commands']
        if len(keys)!=len(obs) or not keys: raise ValueError('incomplete Terminal-Bench observations')
        if self.a.smoke: keys,obs=keys[:2],obs[:2]
        directory=f'tb-{trajectory.parent.name}-{trajectory.stem}' + ('-smoke' if self.a.smoke else '')
        host=payload/directory; host.mkdir(exist_ok=True); guest='/e2-replay/'+directory
        meta=json.loads(Path(p['image_meta']).read_text()); env=dict(v.split('=',1) for v in meta['env'])
        env.update(HOME='/root',TERM='xterm-256color',HOSTNAME='tb2-microvm')
        (host/'rc').write_text('[ ! -f /etc/bash.bashrc ] || . /etc/bash.bashrc\n[ ! -f ~/.bashrc ] || . ~/.bashrc\n'+
            '''PROMPT_COMMAND='__trx_rc=$?; echo $__trx_rc >&9'"${PROMPT_COMMAND:+;$PROMPT_COMMAND}"\n''')
        cmd=['/microvm/busybox','env','-i',*[f'{k}={v}' for k,v in env.items()],meta.get('shell') or '/bin/bash',
             '--rcfile',guest+'/rc','-i']
        (host/'shell').write_text('#!/microvm/busybox sh\nexec '+shlex.join(cmd)+'\n'); (host/'shell').chmod(0o755)
        (host/'count').write_text(str(len(keys))+'\n'); (host/'step-control').touch()
        p['tb_payload']=directory
        gap=0
        for j,(k,measured) in enumerate(zip(keys,obs)):
            (host/f'{j:03d}.keys').write_bytes(k['keys'].encode('utf8','surrogateescape'))
            (host/f'{j:03d}.allow').write_text(str(k['allow']))
            rc=measured['rc']
            yield dict(command=f'/e2-replay/tb {guest} {j}', source=str(trajectory),source_index=j,gap_s=gap+k['gap'],
                       expected_rc=rc if rc>=0 else None, heavy=measured['busy_ticks']>=100)
            last=j+1==len(keys) or keys[j+1]['step']!=k['step']
            gap=max(0,round(k['allow']-measured['wall_ns']/1e9)) if last else 0


HEAVY_SHARE = dict(coding=.96, rl=.87)


def selection_rule(value):
    if value in ('ratio', 'cold', 'bursty'):
        return value
    kind, sep, count = value.partition(':')
    if kind == 'fixed' and sep:
        try:
            ratio = float(count)
        except ValueError:
            ratio = -1
        if 0 <= ratio <= 1:
            return f'fixed:{ratio:g}'
    if kind == 'reserve' and sep and count.isascii() and count.isdigit():
        return f'reserve:{int(count)}'
    raise argparse.ArgumentTypeError('use fixed:R (0..1), ratio, cold, bursty or reserve:K (K >= 0)')


def mixed_groups(inputs, total):
    """Use the DRAM baseline owner until its first rejection, then extend that prefix."""
    a = inputs.a
    expected = dict(A=0., B=0.)
    owners = {}
    baseline = True
    count = 0
    for kind, indices in arrivals(a.smoke):
        u = inputs.rss75[kind]
        group = [dict(inputs.profile(kind, i)) for i in indices]
        family = group[0]['group']
        hosts = [owners[family]] if family in owners else sorted(expected, key=expected.get)
        charge = round(u * len(group), 3)
        host = hosts[0]
        if baseline:
            fits = [h for h in hosts if expected[h] + charge <= int(a.dram_gib*1024)]
            if fits:
                host = fits[0]
            else:
                baseline = False
        if family is not None:
            owners[family] = host
        group = group[:total-count]
        for v in group:
            n0 = min(NODE0_MIB[kind], v['mib'] - 128)
            v.update(owner=host, tier='pool', expected_mib=u, n0=n0, n1=v['mib']-n0,
                     node0_mean_mib=min(n0, inputs.recorded_hot_mib[kind]) if kind in LABELS
                                    else inputs.active_fraction[kind]*min(n0, u))
        expected[host] = round(expected[host] + u*len(group), 3)
        if sum(expected.values()) > (2*a.dram_gib + a.pool_gib)*1024:
            break
        yield group
        count += len(group)
        if count == total:
            break


def fixed_cap(kind, ratio):
    return max(128, round(HEAVY_RSS_MIB[kind]*ratio/128)*128)


class PoolSelection:
    """Select from creation-time profiles. Ranking never consults replay rows."""
    def __init__(self, inputs, fleet):
        self.inputs, self.fleet = inputs, fleet
        self.budget = int(inputs.a.dram_gib*1024)
        self.capacity = inputs.a.pool_gib*1024
        # A measured heavy-command share is the primary score. Materials without
        # that observation follow, ordered by standard deviation of past CPU.
        burst = {k: (k in HEAVY_SHARE, HEAVY_SHARE.get(k, 0), sd)
                 for k, sd in inputs.cpu_std.items()}
        self.arrival = list(range(len(fleet)))
        self.cold = sorted(self.arrival, key=lambda i:
                           inputs.mean_cpu[fleet[i]['kind']] / fleet[i]['expected_mib'])
        self.bursty = sorted(self.arrival, key=lambda i: burst[fleet[i]['kind']], reverse=True)
        self.by_host = [[i for i in self.bursty if fleet[i]['owner'] == h] for h in 'AB']

    def choose(self, rule):
        if rule.startswith('fixed:'):
            ratio = float(rule.split(':')[1])
            fleet = []
            for v in self.fleet:
                n0 = min(fixed_cap(v['kind'], ratio), v['mib'] - 128)
                fleet.append(dict(v, fixed_ratio=True, n0=n0, n1=v['mib']-n0, node0_mean_mib=n0))
            limits = fc_mixed_admission(fleet, self.inputs.a.boot_jobs)
            lanes = fc_metadata_layout(fleet)[1]
            if len(lanes) > METADATA_LANES or sum(l['pool_mib'] for l in limits) > self.capacity - LANE_MIB*METADATA_LANES:
                return None
            return fleet, limits, lanes
        forced = []
        if rule.startswith('reserve:'):
            k = int(rule.split(':')[1])
            if any(len(side) < k for side in self.by_host):
                return None
            forced = [i for pair in zip(*(side[:k] for side in self.by_host)) for i in pair]
        ranked = {'bursty': self.bursty, 'ratio': self.arrival}.get(rule, self.cold)
        mandatory = set(forced)
        # Start with DRAM residents. Each accepted pool VM changes only its
        # owner's guest charge but requires an FC/mapper on both hosts.
        fleet = [dict(v, tier='dram', n0=v['mib'], n1=0) for v in self.fleet]
        selected = []
        limits = fc_mixed_admission(fleet, self.inputs.a.boot_jobs)
        lanes = []
        for i in [*forced, *(i for i in ranked if i not in mandatory)]:
            v = self.fleet[i]
            side = 'AB'.index(v['owner'])
            data = self.capacity - LANE_MIB*len(lanes)
            local = limits[side]
            # Equal DRAM and shared-data utilization is the memory-ratio target.
            # Compare each owner with half the data window to avoid loading just
            # one host. Reserve:K has first claim even on a very small fleet.
            if selected and i not in mandatory and local['pool_mib']/(data/2) >= local['dram_mib']/self.budget:
                continue
            fleet[i] = v
            trial = fc_mixed_admission(fleet, self.inputs.a.boot_jobs)
            # Layout in VM creation order, also used by the physical runner.
            used = fc_metadata_layout([p for p in fleet if p['tier'] == 'pool'])[1]
            if len(used) > METADATA_LANES or sum(l['pool_mib'] for l in trial) > self.capacity - METADATA_LANES*LANE_MIB:
                fleet[i] = dict(v, tier='dram', n0=v['mib'], n1=0)
                if i in mandatory:
                    return None
                continue
            selected.append(i)
            lanes, limits = used, trial
        if not selected:
            return None
        return fleet, limits, lanes

    def common_prefix_fits(self):
        def fits(choice):
            return choice is not None and all(l['dram_mib'] <= self.budget for l in choice[1])
        if not all(fits(self.choose(rule)) for rule in ('ratio', 'bursty', 'cold')):
            return False
        # All attainable reserve counts share this cohort, including K supplied
        # on a subsequent invocation. Larger reservations cannot fit the CXL window.
        for k in range(1, min(map(len, self.by_host))+1):
            choice = self.choose(f'reserve:{k}')
            if choice is None:
                break
            if not fits(choice):
                return False
        return True


def mixed_layout(inputs, total):
    a = inputs.a
    groups = list(mixed_groups(inputs, total or 512))
    fleet = [v for group in groups for v in group]
    while fleet:
        selector = PoolSelection(inputs, fleet)
        if total is not None or selector.common_prefix_fits():
            if total is not None and len(fleet) != total:
                return None
            choice = selector.choose(a.pool_select)
            if choice is None:
                return None
            vms, limits, lanes = choice
            if any(l['dram_mib'] > selector.budget for l in limits):
                return None
            data = selector.capacity - METADATA_LANES*LANE_MIB
            spare = data - sum(l['pool_mib'] for l in limits)
            grant_a = limits[0]['pool_mib'] + spare//2
            return vms, dict(memory='e2', pool_select=a.pool_select,
                dram_mib_per_host=selector.budget, pool_mib=selector.capacity, data_mib=data,
                initial_pool_mib=dict(A=grant_a, B=data-grant_a), metadata_lanes=len(lanes), metadata_used_mib=lanes,
                boot_jobs=a.boot_jobs, limits=dict(zip('AB', limits)), host_cores=32,
                counts=dict(Counter(v['kind'] for v in vms)),
                pool_counts=dict(Counter(v['kind'] for v in vms if v['tier']=='pool')),
                tier_rss_p75_mib=inputs.rss75, node0_cap_mib=(
                    {k:fixed_cap(k, float(a.pool_select.split(':')[1])) for k in SHARES}
                    if a.pool_select.startswith('fixed:') else NODE0_MIB), material_mean_cpu=inputs.mean_cpu,
                active_fraction=inputs.active_fraction, recorded_hot_mib=inputs.recorded_hot_mib, cpu_std=inputs.cpu_std, heavy_cpu_share=HEAVY_SHARE,
                expected_mib={h:round(sum(v['expected_mib'] for v in vms if v['owner']==h), 3) for h in 'AB'},
                mean_cpu={h:sum(inputs.mean_cpu[v['kind']] for v in vms if v['owner']==h) for h in 'AB'})
        del fleet[-len(groups.pop()):]
    return None


def layout(inputs, total=None):
    """Admit one prefix using material priors and the state at each arrival."""
    a = inputs.a
    if getattr(a, 'pool_select', None):
        return mixed_layout(inputs, total)
    e2 = a.memory == 'e2'
    budget = int(a.dram_gib * 1024)
    pool = a.pool_gib * 1024 if e2 else 0
    target = total if total is not None else 512
    fleet = []
    expected = dict(A=0., B=0.)
    charged = dict(A=0., B=0.)
    owners = {}
    stopped = None
    for kind, indices in arrivals(a.smoke):
        if len(fleet) + len(indices) > target:
            stopped = dict(kind=kind, width=len(indices), reason='VM limit')
            break
        group = [dict(inputs.profile(kind, i)) for i in indices]
        u = inputs.rss75[kind]
        for v in group:
            n0 = min(NODE0_MIB[kind], v['mib'] - 128) if e2 else v['mib']
            v.update(n0=n0, n1=v['mib'] - n0, expected_mib=u)
        charge = sum(v['n0'] for v in group) if e2 else round(u * len(group), 3)
        family = group[0]['group']
        candidates = [owners[family]] if family in owners else sorted(expected, key=expected.get)
        host = next((h for h in candidates if charged[h] + charge <= budget), None)
        if host is None:
            stopped = dict(kind=kind, width=len(indices), reason='host DRAM', charge_mib=charge,
                           available_mib={h: round(budget - charged[h], 3) for h in candidates})
            break
        for v in group:
            v['owner'] = host
        if e2:
            trial = fleet + group
            _, lanes = fc_metadata_layout(trial)
            data = pool - METADATA_LANES * LANE_MIB
            limits = fc_admission(trial, 'two-host', a.boot_jobs, expected=True)
            needed = sum(l['boot_pool_mib'] for l in limits)
            if len(lanes) > METADATA_LANES or data < LANE_MIB or needed > data:
                stopped = dict(kind=kind, width=len(indices), reason='shared CXL', required_mib=needed, data_mib=data)
                break
        if family is not None:
            owners[family] = host
        charged[host] = round(charged[host] + charge, 3)
        expected[host] = round(expected[host] + u * len(group), 3)
        fleet.extend(group)
    sizes = Counter(v['kind'] for v in fleet)
    if set(sizes) != set(SHARES) or (total is not None and len(fleet) != total):
        return None
    lanes = fc_metadata_layout(fleet)[1] if e2 else []
    data = pool - (METADATA_LANES if e2 else 0) * LANE_MIB
    if e2:
        limits = fc_admission(fleet, 'two-host', a.boot_jobs, expected=True)
        spare = data - sum(l['boot_pool_mib'] for l in limits)
        first = limits[0]['boot_pool_mib'] + spare // 2
    else:
        limits = [fc_dram_limit(expected[h], sum(v['owner']==h for v in fleet)) for h in expected]
        first = 0
    plan = dict(memory=a.memory, dram_mib_per_host=budget, pool_mib=pool, data_mib=data,
                initial_pool_mib=dict(A=first, B=data-first), metadata_lanes=len(lanes), metadata_used_mib=lanes,
                boot_jobs=a.boot_jobs, limits=dict(zip(expected, limits)), counts=dict(sizes), host_cores=32,
                tier_rss_p75_mib=inputs.rss75, node0_cap_mib=NODE0_MIB, material_mean_cpu=inputs.mean_cpu,
                expected_mib={h: round(v, 3) for h, v in expected.items()},
                mean_cpu={h: sum(inputs.mean_cpu[v['kind']] for v in fleet if v['owner']==h) for h in expected},
                next_group=stopped)
    return fleet, plan


def pack_session(inputs, p, vm):
    a = inputs.a
    rows = []
    commands=bytearray(); packed={}
    for idx,row in enumerate(inputs.commands(p,a.payload)):
        if p['kind'] in ('coding','rl'):
            cmd=fc_guest_command(p,row).encode()
            if len(cmd)>=131072: raise ValueError(f'command exceeds the Linux exec argument limit: {p["id"]}/{idx}')
            if cmd not in packed:
                packed[cmd]=(len(commands),len(cmd))
                commands.extend(cmd)
            row['packed']=packed[cmd]
        if a.smoke_handoff:
            heavy = p['id']=='coding-0' or p.get('tier')=='dram'
            row.update(workload_heavy=row['heavy'], heavy=heavy, heavy_source='smoke_handoff')
        rows.append(dict(row,vm=vm,index=idx))
    if commands:
        with tempfile.NamedTemporaryFile(dir=a.payload, prefix=f"commands-{p['id']}-", suffix=".bin", delete=False) as blob:
            blob.write(commands)
        p['shell_blob'] = Path(blob.name).name
    return rows


def steady_library(inputs, slots):
    """Lease real recording groups. Materialize payloads once, then cycle on completion."""
    a = inputs.a
    families = defaultdict(list)
    for vm, slot in enumerate(slots):
        families[slot['group'] or slot['id']].append(vm)
    pools = defaultdict(list)
    for members in families.values():
        slot = slots[members[0]]
        pools[slot['kind'], slot['mib'], slot['vcpus'], len(members)].append(members)
    extra, cycles, first_rows = {}, {}, []
    assigned = set()
    for (kind, mib, cpus, width), families in pools.items():
        key = f'{kind}-{mib}-{cpus}-{width}'
        if kind == 'terminal':
            candidates = [[i] for i in range(len(inputs.tb))]
        elif kind in ('android','rl'):
            groups = defaultdict(list)
            for i in inputs.ids[kind]:
                groups[int(inputs.lib['group'][i])].append(i)
            candidates = [g[:width] for g in groups.values() if len(g) >= width]
        else:
            candidates = [[i] for i in inputs.ids[kind]]
        rng(a.seed, key, 0).shuffle(candidates)
        # Prefer locally staged terminal images. Missing images use the regular pack path.
        if kind == 'terminal':
            candidates.sort(key=lambda g: not Path(inputs.profile(kind, 0, g[0])['image']).is_file())
        extra[key] = []
        covered = count = 0
        for group in candidates:
            if any((kind, i) in assigned for i in group):
                continue
            if kind in ('rl','coding') and str(inputs.lib['trace'][group[0]]) not in inputs.catalog:
                continue
            profiles = [dict(inputs.profile(kind, sibling, i)) for sibling,i in enumerate(group)]
            if any((p['mib'],p['vcpus']) != (mib,cpus) for p in profiles):
                continue
            members = families[count] if count < len(families) else None
            records, spans = [], []
            for sibling,(i,p) in enumerate(zip(group, profiles)):
                record = str(p['result']) if kind == 'terminal' else i
                p.update(id=f'{kind}-record-{i}', record_id=record, start_s=0)
                p.pop('group', None)
                vm = members[sibling] if members else sibling
                rows = pack_session(inputs, p, vm)
                if kind == 'terminal':
                    span = sum(r['gap_s'] for r in rows) + sum(c['wall_ns']/1e9 for c in json.loads(Path(p['result']).read_text())['commands'])
                else:
                    off = inputs.lib['offsets']
                    span = int(off[i+1]-off[i])
                spans.append(span)
                if members:
                    slots[vm].update(p, session_pool=key)
                    first_rows.extend(rows)
                else:
                    records.append(dict(profile=p, commands=rows))
                assigned.add((kind,i))
            if records:
                extra[key].append(records)
            covered += max(spans)
            count += 1
            if count > len(families) and covered >= a.duration*len(families):
                break
        if count < len(families):
            raise ValueError(f'{key} needs {len(families)} simultaneous recording groups, found {count}')
        cycles[key] = max(1, math.ceil(a.duration*len(families)/max(covered, 1)))
    return slots, first_rows, dict(steady=dict(duration_s=a.duration, planned_cycles=cycles, extra=extra))


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',type=Path,required=True); ap.add_argument('--payload',type=Path,required=True)
    ap.add_argument('--memory',choices=('e2','dram'),default='e2'); ap.add_argument('--dram-gib',type=float,default=128)
    ap.add_argument('--pool-gib',type=int,default=64); ap.add_argument('--seed',type=int,default=51)
    ap.add_argument('--boot-jobs',type=int,default=1); ap.add_argument('--record-block',type=int,default=30)
    ap.add_argument('--sessions', choices=('once','steady'), default='once')
    ap.add_argument('--duration', type=float)
    ap.add_argument('--pool-select', type=selection_rule, help='mix sparse DRAM and pool VMs using a material prior')
    ap.add_argument('--vms','--population',type=int); ap.add_argument('--smoke',action='store_true',help='8 guests, two RL siblings, short excerpts')
    ap.add_argument('--smoke-handoff',action='store_true',help='mark just both coding-0 excerpts for a 16 GiB out-and-back with --policy alternate')
    ap.add_argument('--catalog',type=Path,default=STORE/'wt48/policy-20261128/catalog.json')
    ap.add_argument('--inventory',type=Path,default=ROOT/'experiments/contention/candidates-all.json')
    ap.add_argument('--pilots',type=Path,default=STORE/'core-trace/runs')
    ap.add_argument('--library',type=Path,default=LATEST/'experiments/core-trace/.local/bundle/lib4.npz')
    ap.add_argument('--tb-root',type=Path,default=STORE/'tb2'); ap.add_argument('--tb-cache',type=Path,help='private cache for missing pinned TB images (default: build root or output directory)')
    ap.add_argument('--tb-tools',type=Path,default=LATEST/'experiments/tier-ratio'); ap.add_argument('--tb-traj',type=Path)
    a=ap.parse_args(); a.tb_traj=a.tb_traj or a.tb_tools/'.local/tb2/traj'
    a.tb_cache = a.tb_cache or Path(os.environ.get('E2_BUILD_ROOT', a.out.parent))/'tb-images'
    if (not math.isfinite(a.dram_gib) or a.dram_gib<=0 or not 0<=a.pool_gib<=64 or a.pool_gib%2 or
        (a.memory=='e2' and a.pool_gib<4) or not 1<=a.boot_jobs<=32 or a.record_block<1 or
        (a.vms is not None and not (2 if a.pool_select else 13)<=a.vms<=512 and not (a.smoke and a.vms==8)) or (a.smoke and a.vms not in (8,None))):
        ap.error('invalid budget, group size, boot limit or recording block')
    if a.pool_select and a.memory != 'e2': ap.error('--pool-select requires --memory e2')
    if a.smoke_handoff and not a.smoke: ap.error('--smoke-handoff requires --smoke')
    if a.sessions == 'steady' and not (a.duration and math.isfinite(a.duration) and a.duration > 0):
        ap.error('steady sessions require a positive --duration in seconds')
    inputs=Inputs(a)
    chosen = layout(inputs, 8 if a.smoke else a.vms)
    if chosen is None: ap.error('no feasible fleet for the requested population, reservation and budgets')
    profiles,admission=chosen; rows=[]; a.payload.mkdir(parents=True,exist_ok=True)
    extra = {}
    if a.sessions == 'steady':
        profiles, rows, extra = steady_library(inputs, profiles)
    else:
        for vm,p in enumerate(profiles):
            rows.extend(pack_session(inputs, p, vm))
    manifest=dict(format='fc-e2-bundle-v3',seed=a.seed,smoke=a.smoke,library=str(a.library),
                  admission=admission,vms=profiles,commands=rows,**extra)
    if a.smoke_handoff: manifest['diagnostic']='16 GiB coding-0 out-and-back'
    a.out.parent.mkdir(parents=True,exist_ok=True); a.out.write_text(json.dumps(manifest,ensure_ascii=False)+'\n')
    print(json.dumps(dict(vms=len(profiles),commands=len(rows),**admission)))


def stage(bundle, payload, initrd, manifests):
    """Resolve content once, reusing a measured ext4 or rebuilding the pinned TB image."""
    import sandbox
    images,assets={},set()
    for filename in manifests:
        source=Path(filename).read_bytes()
        manifest = json.loads(source)
        profiles = list(manifest['vms'])
        for groups in manifest.get('steady', {}).get('extra', {}).values():
            profiles.extend(r['profile'] for group in groups for r in group)
        for p in profiles:
            if p.get('shell_blob'):
                assets.add(p['shell_blob'])
            elif series := fc_series_file(p):
                assets.add(series)
            elif p.get('tb_payload'):
                assets.add(p['tb_payload'])
            if not p['rootfs']: continue
            disk=Path(p['image'])
            if p.get('kind')=='terminal':
                if not disk.exists():
                    sandbox.IMAGES=disk.parent.parent
                    sandbox.IMAGES.mkdir(exist_ok=True,parents=True)
                    spec=dict(name=disk.parent.name,image=p['image_digest'])
                    sandbox.build_image(spec,keep_image=False,pin=p['image_digest'])
            path=disk.resolve(strict=True)
            if images.setdefault(p['rootfs'],path)!=path: raise ValueError(f'conflicting images for {p["rootfs"]}')
    for name in sorted(assets):
        if Path(name).name!=name: raise ValueError(f'invalid guest asset name: {name}')
        file=payload/name
        if file.is_dir(): shutil.copytree(file,initrd/name)
        else: shutil.copyfile(file,initrd/name)
    for name,source in images.items():
        dest=bundle/name
        if dest.exists() and not dest.samefile(source): raise ValueError(f'conflicting image: {dest}')
        if not dest.exists(): dest.symlink_to(source)
    (bundle/'bundle-manifests.json').write_text(json.dumps(dict(manifests=sorted({Path(name).name for name in manifests}),images=sorted(images)))+'\n')


if __name__=='__main__':
    if sys.argv[1:2]==['stage']:
        sys.path.insert(0,str(ROOT/'experiments/contention'))
        stage(*map(Path,sys.argv[2:5]),sys.argv[5:])
    else:
        main()
