"""Boot the eight manifest excerpts on TCG and replay both logical host groups concurrently."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time

repo=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(repo/'implementation/virtual_machine'))
from e2_host import Worker, stop, GUEST_ERROR, proc_seconds
sys.path.insert(0,str(repo/'harness/trace-replay'))
from experiment import fc_guest_command, fc_prime_command


def boot(item):
    vm,v=item
    run=out/f'vm-{vm}'; run.mkdir()
    w=object.__new__(Worker); w.directory=run; w.vm=v['id']; w.role='TCG'; w.seq=w.pos=0; w.proc=None
    cpus=v['vcpus']; mask='0' if cpus==1 else f'0-{cpus-1}'
    args=['taskset','-c','8-11' if v['owner']=='A' else '12-15','qemu-system-x86_64','-nodefaults',
          '-machine','q35,accel=tcg,max-ram-below-4g=3G','-cpu','max','-smp',str(cpus),'-m',str(v['mib']),
          '-display','none','-serial','stdio','-monitor','none','-no-reboot','-kernel',opt.kernel,'-initrd',opt.bundle/'initramfs.cpio']
    opts='console=ttyS0 rdinit=/init panic=1 nokaslr swiotlb=noforce nmi_watchdog=0'
    if dram:
        opts+=' fc_dram=1'
        args[args.index('-machine')+1] += ',memory-backend=n0'
    else:
        args+=['-numa',f'node,nodeid=0,memdev=n0,cpus={mask}', '-numa','node,nodeid=1,memdev=n1']
    if v['rootfs']:
        opts+=' fc_rootfs=1'
        args+=['-drive',f'id=lower,if=none,format=raw,readonly=on,file={opt.bundle/v["rootfs"]}',
               '-device','virtio-blk-pci,drive=lower']
    args+=['-append',opts]
    log=run/'serial.log'
    results=[]; baseline=None
    ram = []
    try:
        for node, mib in enumerate([v['mib']] if dram else [v['n0'], v['n1']]):
            fd = os.memfd_create(f'tcg-vm{vm}-node{node}')
            ram.append(fd)
            os.ftruncate(fd, mib << 20)
            if os.fstat(fd).st_blocks: raise RuntimeError("TCG memfd allocated before boot")
            args += ['-object', f'memory-backend-file,id=n{node},size={mib}M,mem-path=/proc/self/fd/{fd},'
                                'share=on,prealloc=off,host-nodes=0,policy=bind']
        (run/'qemu.cmd').write_text(shlex.join(list(map(str,args)))+'\n')
        with boot_slots:
            if all_ready.broken: raise threading.BrokenBarrierError
            with log.open('wb') as stream:
                w.proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=stream,stderr=subprocess.STDOUT,pass_fds=tuple(ram))
            expected='FC_DRAM 6.12.119 nodes=1 srat=0' if dram else f'E2_READY 6.12.119 {mask}'
            ready=w.wait(expected.split()[0]+' ',180)
            if ready!=expected: raise RuntimeError(f'{ready}, expected {expected}')
            ready_ram = [os.fstat(fd).st_blocks / 2048 for fd in ram]
            if not 0 < sum(ready_ram) < v['mib']:
                raise RuntimeError(f"unexpected resident RAM at guest READY: {ready_ram}")
            maps = Path(f'/proc/{w.proc.pid}/numa_maps').read_text().splitlines()
            mappings = [l for l in maps if f'tcg-vm{vm}-node' in l]
            if (any(not any(f'tcg-vm{vm}-node{n}' in l for l in mappings) for n in range(len(ram))) or
                    any('bind:0' not in l or ' N1=' in l for l in mappings)):
                raise RuntimeError(f'unexpected TCG RAM binding: {mappings}')
            (run/'boot-ram.json').write_text(json.dumps(dict(ready_mib=ready_ram, mappings=mappings))+'\n')
            if not dram and w.serial('exec','echo 0 > /sys/kernel/mm/pv_copy/enabled',30):
                raise RuntimeError('guest pv_copy knob')
            if v['rootfs']: baseline=w.disk_check('baseline',120)
            prime=fc_prime_command(v)
            if prime and w.serial('exec',prime,180): raise RuntimeError('initial recorded working set')
            processes[vm]=w.proc
        all_ready.wait()
        ended=origin[0]+v['start_s']
        for row in (r for r in manifest['commands'] if r['vm']==vm):
            time.sleep(max(0,ended+row['gap_s']-time.monotonic()))
            started=time.monotonic()
            rc=w.serial('exec',fc_guest_command(v,row),180)
            ended=time.monotonic()
            if row['expected_rc'] is not None and rc!=row['expected_rc']:
                raise RuntimeError(f'{v["id"]}/{row["index"]}: rc {rc}, expected {row["expected_rc"]}')
            if rc==254 and v['kind']=='terminal': raise RuntimeError('PTY replay failed')
            if not dram and w.serial('demote',timeout=180)['rc']: raise RuntimeError('demotion fence')
            results.append(dict(index=row['index'],source=row['source'],rc=rc,expected=row['expected_rc'],
                                start_s=started-origin[0],wall_s=ended-started))
        with finished_lock:
            finished.add(vm)
            if len(finished)==len(manifest['vms']): end.set()
        observed.wait()
        if baseline:
            check=w.disk_check(baseline['content_sha256']+':'+baseline['metadata_sha256'],120)
            if not check['files'] or not check['first_ok'] or not check['equal'] or check['ext4_errors']: raise RuntimeError(check)
    except BaseException:
        all_ready.abort(); end.set(); observed.set()
        raise
    finally:
        if w.proc:
            stop(w.proc); w.proc.stdin.close()
        for fd in ram: os.close(fd)
    serial=log.read_text(errors='replace')
    if GUEST_ERROR.search(serial): raise RuntimeError(f'guest error in {log}')
    samples=[l.split() for l in serial.splitlines() if l.startswith('E2_SAMPLE ')]
    if len(samples)!=v.get('samples',0): raise RuntimeError(f'missing measured seconds in {log}')
    result=dict(vm=vm,id=v['id'],kind=v['kind'],owner=v['owner'],vcpus=cpus,mib=v['mib'],
                ready=ready,ready_ram_mib=ready_ram,commands=results,samples=samples)
    (run/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


def snapshot():
    row={h:dict(core_s=0.,anon_mib=0.,shmem_mib=0.) for h in ('A','B')}
    for vm,proc in processes.items():
        host = row[manifest['vms'][vm]['owner']]
        host['core_s'] += proc_seconds(proc)
        fields=Path(f'/proc/{proc.pid}/status').read_text().splitlines()
        for name, key in [('RssAnon:', 'anon_mib'), ('RssShmem:', 'shmem_mib')]:
            host[key] += int(next(l.split()[1] for l in fields if l.startswith(name))) / 1024
    return dict(s=time.monotonic()-origin[0],hosts=row)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('manifest','bundle','kernel','out'): parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--jobs',type=int,default=2,help='maximum simultaneous boots')
    opt=parser.parse_args(); out=opt.out
    if os.sched_getaffinity(0)!=set(range(8,16)): parser.error('run on assigned CPUs 8-15')
    manifest=json.loads(opt.manifest.read_text())
    if not manifest['smoke'] or not 1<=opt.jobs<=8: parser.error('use the short smoke manifest and 1..8 boot slots')
    dram=manifest['admission']['memory']=='dram'
    out.mkdir(parents=True,exist_ok=False)
    origin=[]; processes={}; finished=set(); samples=[]
    boot_slots=threading.Semaphore(opt.jobs); finished_lock=threading.Lock()
    all_ready=threading.Barrier(len(manifest['vms'])+1,action=lambda:origin.append(time.monotonic()))
    end=threading.Event(); observed=threading.Event()
    with open('/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock','rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_SH)
        with ThreadPoolExecutor(max_workers=len(manifest['vms'])) as pool:
            futures=[pool.submit(boot,item) for item in enumerate(manifest['vms'])]
            try:
                all_ready.wait()
                samples.append(snapshot())
                while not end.wait(1): samples.append(snapshot())
                samples.append(snapshot())
            except threading.BrokenBarrierError:
                pass
            finally:
                observed.set()
            rows = []
            for future in futures:
                try:
                    rows.append(future.result())
                except threading.BrokenBarrierError:
                    # Another guest failed to boot. Report that guest's original error.
                    continue
    (out/'results.json').write_text(json.dumps(rows,indent=2)+'\n')
    with (out/'roles.jsonl').open('w') as log:
        for sample in samples: log.write(json.dumps(sample)+'\n')
    joint=0.
    for s,t in zip(samples,samples[1:]):
        dt=t['s']-s['s']
        cpu=[(t['hosts'][h]['core_s']-s['hosts'][h]['core_s'])/dt for h in ('A','B')]
        mem=[t['hosts'][h]['anon_mib']+t['hosts'][h]['shmem_mib'] for h in ('A','B')]
        if abs(cpu[0]-cpu[1])>=1 and abs(mem[0]-mem[1])>=1024: joint+=dt
    print(f'TCG {manifest["admission"]["memory"]}: {len(rows)} simultaneous guests, {sum(len(v["commands"]) for v in rows)} commands, '
          f'{len(samples)} process samples, {joint:.2f}s joint skew (>=1 core and >=1 GiB)')
