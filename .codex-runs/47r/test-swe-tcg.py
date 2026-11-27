"""Boot two real SWE shapes with TCG, the reviewed initramfs and read-only QEMU images."""
import fcntl
import json
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import tempfile

repo=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(repo/'implementation/virtual_machine'))
from e2_host import Worker, stop

def srat(mib,n0,high):
    boundary=mib-n0 if high else n0
    cuts=sorted({0,boundary,3072,mib})
    entries=[struct.pack('<BBBBIB3sI',0,16,0,cpu,1,0,bytes(3),0) for cpu in (0,1)]
    for begin,end in zip(cuts,cuts[1:]):
        node=int((begin<boundary)==high)
        gpa=begin if begin<3072 else begin+1024
        entries.append(struct.pack('<BBIHQQIIQ',1,40,node,0,gpa<<20,(end-begin)<<20,0,3 if high and node==0 else 1,0))
    table=bytearray(struct.pack('<4sIBB6s8sI4sIIQ',b'SRAT',48+sum(map(len,entries)),3,0,b'FIRECK',b'FCVMSRAT',0,b'FCVM',1,1,0)+b''.join(entries))
    table[9]=(-sum(table))&255
    return table

area=Path(sys.argv[1])
manifest=json.loads((area/'swe-pair.json').read_text())
with open('/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock','rb') as lock:
    fcntl.flock(lock,fcntl.LOCK_SH)
    for vm,method in enumerate([1,2]):
        v=manifest['vms'][vm]
        mib,n0=v['mib'],v['n0']
        d=Path(tempfile.mkdtemp(dir=area/'checks',prefix=f'tcg-{mib}-'))
        table=d/'srat';table.write_bytes(srat(mib,n0,method==2))
        args=f'mem={mib+1024}M console=ttyS0 panic=1 loglevel=4 nokaslr rdinit=/init fc_rootfs=1'
        if method==2: args+=' movable_node'
        argv=['qemu-system-x86_64','-machine','pc,accel=tcg,max-ram-below-4g=3G','-cpu','max','-nodefaults',
              '-display','none','-monitor','none','-serial','stdio','-no-reboot','-smp','2','-m',str(mib+64),
              '-kernel',area/'base42e/build-turnend/arch/x86/boot/bzImage','-initrd',area/'bundle/initramfs.cpio',
              '-acpitable','file='+str(table),'-append',args,'-drive','id=swe,if=none,format=raw,readonly=on,file='+v['image'],
              '-device','virtio-blk-pci,drive=swe']
        w=object.__new__(Worker)
        w.directory,w.vm,w.role,w.seq,w.pos=d,v['name'],'tcg',0,0
        with (d/'serial.log').open('wb') as log:
            w.proc=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=log,stderr=subprocess.STDOUT)
        try:
            ready=w.wait('E2_READY ',45)
            assert w.serial('zones')==0
            command=next(r['command'] for r in manifest['commands'] if r['vm']==vm)
            run='cd '+shlex.quote(v['cwd'])+' && exec '+shlex.join([*v['argv'],command])
            assert w.serial('exec',run,35)==0
            disk=None
            if vm==0:
                base=w.disk_check('baseline',35)
                assert base['equal'] and base['files'] and not base['ext4_errors']
                disk=w.disk_check(base['content_sha256']+':'+base['metadata_sha256'],35)
                assert disk['first_ok'] and disk['equal'] and not disk['ext4_errors']
            assert w.serial('demote',timeout=20)['rc']==0
            w.seq+=1
            w.proc.stdin.write(f'{w.seq} bitmap 0\n'.encode()); w.proc.stdin.flush()
            row=w.wait('E2_BITMAP ',15)
            assert w.wait(f'E2_DONE {w.seq} ',5).endswith(' 0')
            log=(d/'serial.log').read_text(errors='replace')
            zone=next(l for l in log.splitlines() if l.startswith('E2_ZONES '))
            zones={k:int(x) for k,x in (f.split('=') for f in zone.split()[1:])}
            if method==2: assert zones['fixed']==0 and zones['movable']>0
            # POST-BIOS guest node 1+0 managed pages must include upper RAM.
            assert sum(zones.values())*4096>(mib-384)*(1<<20),zones
            print(json.dumps(dict(trace=v['name'],mib=mib,method=method,ready=ready,zones=zones,bitmap=row,first_command=command,rc=0,disk_proof=disk,log=str(d))),flush=True)
        finally:
            stop(w.proc)
