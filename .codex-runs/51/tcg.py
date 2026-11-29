"""Run the eight manifest excerpts on TCG using the production serial protocol and image."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

repo=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(repo/'implementation/virtual_machine'))
from e2_host import Worker, stop, GUEST_ERROR
sys.path.insert(0,str(repo/'harness/trace-replay'))
from experiment import fc_guest_command, fc_prime_command


def boot(item):
    vm,v=item
    run=out/f'vm-{vm}'; run.mkdir()
    w=object.__new__(Worker); w.directory=run; w.vm=v['id']; w.role='TCG'; w.seq=w.pos=0
    cpus=v['vcpus']; mask='0' if cpus==1 else f'0-{cpus-1}'
    args=['qemu-system-x86_64','-nodefaults','-machine','q35,accel=tcg,max-ram-below-4g=3G',
          '-cpu','max','-smp',str(cpus),'-m',str(v['mib']),'-display','none','-serial','stdio','-monitor','none','-no-reboot',
          '-object',f'memory-backend-ram,id=n0,size={v["n0"]}M','-numa',f'node,nodeid=0,memdev=n0,cpus={mask}',
          '-object',f'memory-backend-ram,id=n1,size={v["n1"]}M','-numa','node,nodeid=1,memdev=n1',
          '-kernel',opt.kernel,'-initrd',opt.bundle/'initramfs.cpio']
    opts='console=ttyS0 rdinit=/init panic=1 nokaslr swiotlb=noforce nmi_watchdog=0'
    if v['rootfs']:
        opts+=' fc_rootfs=1'
        args+=['-drive',f'id=lower,if=none,format=raw,readonly=on,file={opt.bundle/v["rootfs"]}',
               '-device','virtio-blk-pci,drive=lower']
    args+=['-append',opts]
    log=run/'serial.log'; (run/'qemu.cmd').write_text(shlex.join(list(map(str,args)))+'\n')
    results=[]
    with log.open('wb') as stream:
        w.proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=stream,stderr=subprocess.STDOUT)
    try:
        ready=w.wait('E2_READY ',180)
        if ready!=f'E2_READY 6.12.119 {mask}': raise RuntimeError(ready)
        # No vsock or PV daemon in this TCG fixture. Guest CPU copies still exercise the demotion fence.
        off='echo 0 > /sys/kernel/mm/pv_copy/enabled'
        if w.serial('exec',off,30): raise RuntimeError('guest pv_copy knob')
        prime=fc_prime_command(v)
        if prime and w.serial('exec',prime,180): raise RuntimeError('initial recorded working set')
        for row in (r for r in manifest['commands'] if r['vm']==vm):
            cmd=fc_guest_command(v,row)
            started=time.monotonic(); rc=w.serial('exec',cmd,180); wall=time.monotonic()-started
            if rc not in (row['expected_rc'],) and row['expected_rc'] is not None:
                raise RuntimeError(f'{v["id"]}/{row["index"]}: rc {rc}, expected {row["expected_rc"]}')
            if rc==254 and v['kind']=='terminal': raise RuntimeError('PTY replay failed')
            fence=w.serial('demote',timeout=180)
            if fence['rc']: raise RuntimeError(fence)
            results.append(dict(index=row['index'],source=row['source'],rc=rc,expected=row['expected_rc'],wall_s=wall))
        if v['rootfs']:
            baseline=w.disk_check('baseline',120)
            check=w.disk_check(baseline['content_sha256']+':'+baseline['metadata_sha256'],120)
            if not check['files'] or not check['equal'] or check['ext4_errors']: raise RuntimeError(check)
    finally:
        stop(w.proc); w.proc.stdin.close()
    text=log.read_text(errors='replace')
    if GUEST_ERROR.search(text): raise RuntimeError(f'guest error in {log}')
    samples=[l.split() for l in text.splitlines() if l.startswith('E2_SAMPLE ')]
    if len(samples)!=v.get('samples',0): raise RuntimeError(f'missing measured seconds in {log}')
    result=dict(vm=vm,id=v['id'],kind=v['kind'],vcpus=cpus,mib=v['mib'],ready=ready,commands=results,samples=samples)
    (run/'result.json').write_text(json.dumps(result,indent=2)+'\n'); return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('manifest','bundle','kernel','out'): parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--jobs',type=int,default=2)
    opt=parser.parse_args(); out=opt.out
    if not os.sched_getaffinity(0)<=set(range(8,16)): parser.error('run on assigned CPUs 8-15')
    manifest=json.loads(opt.manifest.read_text()); out.mkdir(parents=True,exist_ok=False)
    if not manifest['smoke']: parser.error('use the short smoke manifest')
    with open('/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock','rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_SH)
        with ThreadPoolExecutor(max_workers=opt.jobs) as pool:
            rows=list(pool.map(boot,enumerate(manifest['vms'])))
    (out/'results.json').write_text(json.dumps(rows,indent=2)+'\n')
    print(f'TCG passed {len(rows)} guests and {sum(len(v["commands"]) for v in rows)} commands')
