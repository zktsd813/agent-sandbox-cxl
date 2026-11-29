"""Build a reproducible main-bundle FC manifest and its read-only guest inputs."""
import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import random
import shlex
import statistics
import shutil
import sys

from trace2fc import session
from experiment import fc_admission, fc_guest_command

ROOT = Path(__file__).resolve().parents[2]
LATEST = Path('/home/ijkim/agent-sandbox-cxl-latest')
STORE = Path('/Serverless/agent-sandbox-cxl')
SHARES = dict(coding=45, rl=20, desktop=15, browser=10, terminal=8, android=2)
LABELS = dict(desktop='desk-slow', browser='web', android='android')
TIER_LABELS = dict(coding='chain', rl='swe4x4', terminal='tb2rec', **LABELS)
LANE_MIB = 2048


def counts(total, smoke):
    if smoke:
        return dict(coding=2, rl=2, desktop=1, browser=1, terminal=1, android=1)
    # Keep complete RL groups. Assign each remaining seat to the largest deficit.
    rl = min(max(8, 8 * int(total * .2 / 8 + .5)), (total-5)//8*8)
    sizes = {k: rl if k=='rl' else 1 for k in SHARES}
    for _ in range(total-sum(sizes.values())):
        k = max((k for k in sizes if k!='rl'), key=lambda k: total*SHARES[k]/100-sizes[k])
        sizes[k] += 1
    return sizes


def digest(data):
    return hashlib.sha256(data).hexdigest()


def directory_digest(path):
    sha=hashlib.sha256()
    for file in sorted(path.iterdir()):
        sha.update(file.name.encode()+b'\0'+hashlib.sha256(file.read_bytes()).digest())
    return sha.hexdigest()


def rng(seed, kind, index):
    return random.Random(f'{seed}/{kind}/{index}')


def measured_cpu(runs, inventory):
    """Interpolate the measured sum of vCPU thread times at logged command boundaries."""
    import numpy as np
    observations=defaultdict(list)
    hashes={}
    for name in ('code-v4','code-v4-rl'):
        run=runs/name
        if not (run/'vcpu.csv').is_file(): continue
        files=[run/f for f in ('run.json','vcpu.csv','sandboxes.jsonl')]
        hashes.update({str(p):digest(p.read_bytes()) for p in files})
        cfg=json.loads(files[0].read_text())
        old=json.loads(Path(cfg['candidates']).read_text())['traces']
        verified={t['name'] for t in old if t['name'] in inventory and t['trace_sha256']==inventory[t['name']]['trace_sha256']}
        t,vm,cpu=np.loadtxt(files[1],delimiter=',',dtype=np.int64,skiprows=1,usecols=(0,1,2),unpack=True)
        grid=np.unique(t)
        times=np.r_[grid[0]-int(cfg['sample_ms']*1e6),grid]
        order=np.lexsort((t,vm)); t,vm,cpu=t[order],vm[order],cpu[order]
        first=np.r_[0,np.flatnonzero((np.diff(vm)!=0)|(np.diff(t)!=0))+1]
        cpu=np.add.reduceat(cpu,first); t,vm=t[first],vm[first]
        with files[2].open() as stream:
            for line in stream:
                box=json.loads(line); trace=box['trace']
                if trace not in verified: continue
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
    return {k:round(float(statistics.median(v)),6) for k,v in observations.items()},hashes


class Inputs:
    def __init__(self, args):
        os.environ['OPENBLAS_NUM_THREADS'] = '1'
        import numpy as np
        self.a = args
        self.catalog = json.loads(args.catalog.read_text())
        all_swe = json.loads(args.inventory.read_text())['traces']
        self.swe = {e['name']:e for e in all_swe}
        self.names = sorted(self.catalog)
        self.cpu,self.pilot_hashes=measured_cpu(args.pilots,self.swe)
        # One decompression per field. Do not enable pickle for the metadata array.
        with np.load(args.library) as z:
            self.lib = {k:z[k] for k in ('wl','group','trace','names','offsets','cpu','rss')}
        self.library_sha = digest(args.library.read_bytes())
        self.ids = {k:np.flatnonzero(self.lib['wl']==label).tolist() for k,label in TIER_LABELS.items()}
        offsets=self.lib['offsets']; rss=self.lib['rss']
        self.rss75 = {k:round(float(np.percentile(np.concatenate([rss[offsets[i]:offsets[i+1]] for i in ids]),75)),3)
                      for k,ids in self.ids.items()}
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
                    if rec['completed'] and rec['commands'] and rec['image']==json.loads(img.read_text())['repo_digests']:
                        self.tb.append((task, img, result, raw))
        if not self.tb:
            raise ValueError('no Terminal-Bench image metadata with a matching trajectory and measured run')

    @lru_cache(None)
    def profile(self, kind, i):
        a = self.a
        group_index, sibling = divmod(i, 8)
        grouped = kind in ('rl','android')
        pick = rng(a.seed,kind,group_index if grouped else i)
        p = dict(id=f'{kind}-{i}', kind=kind, vcpus=4, cwd='/', argv=['/bin/sh','-c'],
                 group=f'{kind}-{group_index}' if grouped else None, start_s=0, rootfs=None)
        if kind in ('coding','rl'):
            name = pick.choice(self.names)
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
            task,img,result,raw = pick.choice(self.tb)
            original = json.loads(result.read_text())
            meta = json.loads(img.read_text())
            if not original['completed'] or meta['repo_digests']!=original['image']:
                raise ValueError(f'Terminal-Bench image/recording mismatch: {result}')
            root = img.with_name('rootfs.ext4')
            if not root.is_file(): root = a.tb_cache/img.parent.name/root.name
            p.update(name=task, image=str(root), rootfs=img.parent.name+'.ext4', image_digest=original['image'][0],
                     image_meta=str(img), result=str(result), trajectory=str(raw), model=original['model'],
                     cwd=meta.get('working_dir') or '/app', mib=original['meta']['memory_mib'],vcpus=original['meta']['cpus'])
        else:
            if kind=='android':
                members = self.android[pick.choice(sorted(self.android))]
                index = members[sibling]
            else:
                index = pick.choice(self.ids[kind])
            p.update(name=str(self.lib['names'][index]), library_row=index, replay='기록 재현',
                     mib=2048 if kind=='android' else 4096)
        return p

    @lru_cache(None)
    def swe_session(self, first, name):
        ref = self.swe[name]
        base = self.catalog[first]
        path = Path(base['trace']).with_name(name+'.traj.json')
        measured=self.catalog.get(name,{}).get('pv40_reference')
        return session(dict(base,trace=str(path),trace_sha256=ref['trace_sha256'],pv40_reference=measured), math.inf,1,None,0)

    def commands(self,p,payload):
        smoke = self.a.smoke
        kind = p['kind']
        if kind in ('coding','rl'):
            first=p['traces'][0]
            base,_=self.swe_session(first,first)
            p.update(cwd=base['cwd'],argv=base['argv'])
            p['traces']=p['traces'][:2 if smoke else None]
            for name in p['traces']:
                meta,rows = self.swe_session(first,name)
                for r in rows[:1 if smoke else None]:
                    pilot=self.cpu.get((name,r['index']))
                    if r['dram_cpu_s'] is None and pilot is not None:
                        r=dict(r,heavy=pilot>=1,heavy_source='measured_vcpu',measured_vcpu_s=pilot)
                    yield dict(r, source=meta['trace_sha256'], source_index=r['index'],
                               gap_s=round(r['recorded_gap_s']*p['gap_scale'],3))
        elif kind=='terminal':
            yield from self.tb_commands(p,payload)
        else:
            i=p['library_row']; lo,hi=map(int,self.lib['offsets'][i:i+2]); n=hi-lo
            if smoke: n=min(n,3)
            samples=zip(self.lib['cpu'][lo:lo+n],self.lib['rss'][lo:lo+n])
            raw=''.join(f'{c:.7f} {m:.4f}\n' for c,m in samples).encode()
            sha=digest(raw); file='sample-'+sha[:20]+'.tsv'; (payload/file).write_bytes(raw)
            p.update(series_sha256=sha, samples=n, original_samples=hi-lo)
            for start in range(0,n,self.a.record_block):
                end=min(start+self.a.record_block,n)
                yield dict(command=f'/e2-replay/load /e2-replay/{file} {start} {end}',source=sha,source_index=start,
                           gap_s=0,expected_rc=0,heavy=float(self.lib['cpu'][lo+start])>=1)

    def tb_commands(self,p,payload):
        if str(self.a.tb_tools) not in sys.path:
            sys.path.insert(0,str(self.a.tb_tools))
        from tb2_convert import chunks
        raw=Path(p['trajectory']).read_bytes(); sha=digest(raw); p['trace_sha256']=sha
        keys=chunks(json.loads(raw)); obs=json.loads(Path(p['result']).read_text())['commands']
        if len(keys)!=len(obs) or not keys: raise ValueError('incomplete Terminal-Bench observations')
        if self.a.smoke: keys,obs=keys[:2],obs[:2]
        directory='tb-'+sha[:20]+('-smoke' if self.a.smoke else '')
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
            if (k['step'],k['call'],k['raw'])!=(measured['step'],measured['call'],measured['raw']):
                raise ValueError(f'Terminal-Bench chunk mismatch {p["name"]}/{j}')
            (host/f'{j:03d}.keys').write_bytes(k['keys'].encode('utf8','surrogateescape'))
            (host/f'{j:03d}.allow').write_text(str(k['allow']))
            rc=measured['rc']
            yield dict(command=f'/e2-replay/tb {guest} {j}', source=sha,source_index=j,gap_s=gap+k['gap'],
                       expected_rc=rc if rc>=0 else None, heavy=measured['busy_ticks']>=100)
            last=j+1==len(keys) or keys[j+1]['step']!=k['step']
            gap=max(0,round(k['allow']-measured['wall_ns']/1e9)) if last else 0
        p['tb_payload_sha256']=directory_digest(host)


def layout(inputs,total):
    a=inputs.a; sizes=counts(total,a.smoke)
    metadata_lanes=(total+24)//25 if a.memory=='e2' else 0
    data_mib=a.pool_gib*1024-metadata_lanes*LANE_MIB if metadata_lanes else 0
    if metadata_lanes and data_mib<LANE_MIB: return None
    budget=int(a.dram_gib*1024)
    groups=[]
    for kind,n in sizes.items():
        width=8 if kind in ('rl','android') else 1
        for i in range(0,n,width):
            groups.append((i/SHARES[kind],kind,i,[inputs.profile(kind,j) for j in range(i,min(n,i+width))]))
    groups=[g for _,_,_,g in sorted(groups)]
    shapes=Counter((p['kind'],p['mib']) for g in groups for p in g)
    if sum(mib*n for (_,mib),n in shapes.items())>2*budget+data_mib: return None
    # Size the slow tier from previous runs of the whole material, without
    # using the selected session's future. Keep at least a quarter in DRAM.
    last=None
    for pct in (range(100,-1,-1) if data_mib else [0]):
        tier={}
        for kind,mib in shapes:
            if data_mib:
                demand=min(inputs.rss75[kind],mib)*pct/100
                limit=(mib*3//4)//128*128
                tier[kind,mib]=max(128,min(limit,round(demand/128)*128))
            else:
                tier[kind,mib]=0
        if tier==last: continue
        last=tier
        if sum(tier[s]*n for s,n in shapes.items())>data_mib: continue
        used=dict(A=0,B=0); profiles=[]
        for group in groups:
            # Placement observes current reservations only. All siblings get one owner.
            owner=min(used,key=used.get)
            for p in group:
                mib=p['mib']; slow=tier[p['kind'],mib]
                used[owner]+=mib-slow
                profiles.append(dict(p,owner=owner,n0=mib-slow,n1=slow))
        if a.memory=='dram':
            limits=[dict(dram_mib=used[h]+64*sum(v['owner']==h for v in profiles),pool_mib=0) for h in used]
        else:
            limits=fc_admission(profiles,'two-host',a.boot_jobs)
        spare=data_mib-sum(l.get('boot_pool_mib',0) for l in limits)
        if spare>=0 and all(l['dram_mib']<=budget for l in limits): break
    else: return None
    # At creation, grant each host its live node 1 commitment and boot transient.
    # Split the remaining slots equally. These disjoint ranges can cross a lane.
    first=limits[0].get('boot_pool_mib',0)+spare//2
    grants={'A':first,'B':data_mib-first}
    return profiles,dict(memory=a.memory,dram_mib_per_host=budget,pool_mib=a.pool_gib*1024 if metadata_lanes else 0,
                         data_mib=data_mib,initial_pool_mib=grants,metadata_lanes=metadata_lanes,boot_jobs=a.boot_jobs,
                         limits=dict(zip(used,limits)),counts=sizes,host_cores=32,
                         tier_rss_p75_mib=inputs.rss75 if data_mib else {},tier_percent=pct)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',type=Path,required=True); ap.add_argument('--payload',type=Path,required=True)
    ap.add_argument('--memory',choices=('e2','dram'),default='e2'); ap.add_argument('--dram-gib',type=float,default=128)
    ap.add_argument('--pool-gib',type=int,default=64); ap.add_argument('--seed',type=int,default=51)
    ap.add_argument('--boot-jobs',type=int,default=1); ap.add_argument('--record-block',type=int,default=30)
    ap.add_argument('--vms',type=int); ap.add_argument('--smoke',action='store_true',help='8 guests, two RL siblings, short excerpts')
    ap.add_argument('--smoke-handoff',action='store_true',help='mark just both coding-0 excerpts for a 16 GiB out-and-back with --policy alternate')
    ap.add_argument('--catalog',type=Path,default=STORE/'wt48/policy-20261128/catalog.json')
    ap.add_argument('--inventory',type=Path,default=ROOT/'experiments/contention/candidates-all.json')
    ap.add_argument('--pilots',type=Path,default=STORE/'core-trace/runs')
    ap.add_argument('--library',type=Path,default=LATEST/'experiments/core-trace/.local/bundle/lib4.npz')
    ap.add_argument('--tb-root',type=Path,default=STORE/'tb2'); ap.add_argument('--tb-cache',type=Path,default=STORE/'wt48/51/tb-images')
    ap.add_argument('--tb-tools',type=Path,default=LATEST/'experiments/tier-ratio'); ap.add_argument('--tb-traj',type=Path)
    a=ap.parse_args(); a.tb_traj=a.tb_traj or a.tb_tools/'.local/tb2/traj'
    if (not math.isfinite(a.dram_gib) or a.dram_gib<=0 or not 0<=a.pool_gib<=64 or a.pool_gib%2 or
        (a.memory=='e2' and a.pool_gib<4) or not 1<=a.boot_jobs<=32 or a.record_block<1 or
        (a.vms is not None and not 13<=a.vms<=512 and not (a.smoke and a.vms==8)) or (a.smoke and a.vms not in (8,None))):
        ap.error('invalid budget, group size, boot limit or recording block')
    if a.smoke_handoff and not a.smoke: ap.error('--smoke-handoff requires --smoke')
    inputs=Inputs(a)
    if a.smoke or a.vms: totals=[8 if a.smoke else a.vms]
    else:
        # Every non-RL seat is apportioned; 512 exceeds the current 64 GiB lab window at nominal shapes.
        upper=min(512, int((2*a.dram_gib+a.pool_gib)/6)+16)
        totals=range(upper,12,-1)
    chosen=next((plan for n in totals if (plan:=layout(inputs,n)) is not None),None)
    if chosen is None: ap.error('no complete mixed fleet fits these per-host and lane budgets')
    profiles,admission=chosen; rows=[]; a.payload.mkdir(parents=True,exist_ok=True)
    commands=bytearray(); packed={}
    for vm,p in enumerate(profiles):
        for idx,row in enumerate(inputs.commands(p,a.payload)):
            if p['kind'] in ('coding','rl'):
                cmd=fc_guest_command(p,row).encode()
                if len(cmd)>=131072: raise ValueError(f'command exceeds the Linux exec argument limit: {p["id"]}/{idx}')
                if cmd not in packed:
                    packed[cmd]=(len(commands),len(cmd))
                    commands.extend(cmd)
                row['packed']=packed[cmd]
            if a.smoke_handoff:
                row.update(workload_heavy=row['heavy'],heavy=p['id']=='coding-0',heavy_source='smoke_handoff')
            rows.append(dict(row,vm=vm,index=idx))
    blob='commands-'+digest(commands)+'.bin'
    (a.payload/blob).write_bytes(commands)
    for p in profiles:
        if p['kind'] in ('coding','rl'): p['shell_blob']=blob
    manifest=dict(format='fc-e2-bundle-v2',seed=a.seed,smoke=a.smoke,library_sha256=inputs.library_sha,
                  pilot_sha256=inputs.pilot_hashes,admission=admission,vms=profiles,commands=rows)
    if a.smoke_handoff: manifest['diagnostic']='16 GiB coding-0 out-and-back'
    a.out.parent.mkdir(parents=True,exist_ok=True); a.out.write_text(json.dumps(manifest,ensure_ascii=False)+'\n')
    print(json.dumps(dict(vms=len(profiles),commands=len(rows),**admission)))


def stage(bundle, payload, initrd, manifests):
    """Resolve content once, reusing a measured ext4 or rebuilding the pinned TB image."""
    import sandbox
    images,assets={},{}
    manifest_shas=[]
    for filename in manifests:
        source=Path(filename).read_bytes()
        manifest_shas.append(digest(source))
        for p in json.loads(source)['vms']:
            if p.get('shell_blob'):
                name=p['shell_blob']; assets[name]=name.removeprefix('commands-').removesuffix('.bin')
            elif p.get('series_sha256'):
                sha=p['series_sha256']; assets['sample-'+sha[:20]+'.tsv']=sha
            elif p.get('tb_payload'):
                assets[p['tb_payload']]=p['tb_payload_sha256']
            if not p['rootfs']: continue
            disk=Path(p['image'])
            if p['kind']=='terminal':
                if not disk.exists():
                    sandbox.IMAGES=disk.parent.parent
                    sandbox.IMAGES.mkdir(exist_ok=True,parents=True)
                    spec=dict(name=disk.parent.name,image=p['image_digest'])
                    sandbox.build_image(spec,keep_image=False,pin=p['image_digest'])
            meta=json.loads(disk.with_name('image.json').read_text())
            if p['image_digest'] not in meta['repo_digests']: raise ValueError(f'image digest mismatch: {disk}')
            path=disk.resolve(strict=True)
            if images.setdefault(p['rootfs'],path)!=path: raise ValueError(f'conflicting images for {p["rootfs"]}')
    for name,sha in assets.items():
        if Path(name).name!=name: raise ValueError(f'invalid guest asset name: {name}')
        file=payload/name
        actual=directory_digest(file) if file.is_dir() else digest(file.read_bytes())
        if sha!=actual: raise ValueError(f'guest input checksum mismatch: {file}')
        if file.is_dir(): shutil.copytree(file,initrd/name)
        else: shutil.copyfile(file,initrd/name)
    for name,source in images.items():
        dest=bundle/name
        if dest.exists() and not dest.samefile(source): raise ValueError(f'conflicting image: {dest}')
        if not dest.exists(): dest.symlink_to(source)
    (bundle/'bundle-manifests.json').write_text(json.dumps(dict(manifests=sorted(set(manifest_shas)),images=sorted(images)))+'\n')


if __name__=='__main__':
    if sys.argv[1:2]==['stage']:
        sys.path.insert(0,str(ROOT/'experiments/contention'))
        stage(*map(Path,sys.argv[2:5]),sys.argv[5:])
    else:
        main()
