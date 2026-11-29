"""Boot one unchanged main64 session in single-node DRAM under TCG."""
from contextlib import ExitStack
import fcntl
import json
from pathlib import Path
import shlex
import subprocess
import sys

repo=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(repo/'implementation/virtual_machine'))
from e2_host import Worker, stop

area,manifest=map(Path,sys.argv[1:])
data=json.loads(manifest.read_text())
spec=data['vms'][0]
dir=area/'checks/dram-tcg'
dir.mkdir(exist_ok=True)
w=object.__new__(Worker)
w.directory,w.vm,w.role,w.seq,w.pos=dir,0,'A',0,0
with ExitStack() as close:
    lock=close.enter_context(open('/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock','rb'))
    fcntl.flock(lock,fcntl.LOCK_SH)
    log=close.enter_context((dir/'serial.log').open('wb'))
    w.proc=subprocess.Popen(['qemu-system-x86_64','-machine','pc,accel=tcg','-m',str(spec['mib']),'-smp','2',
        '-cpu','max','-display','none','-nodefaults','-no-reboot','-serial','stdio','-monitor','none',
        '-kernel','/Serverless/agent-sandbox-cxl/wt48/48/out/bzImage','-initrd',area/'bundle/initramfs.cpio',
        '-drive','id=swe,if=none,format=raw,readonly=on,file='+spec['image'],'-device','virtio-blk-pci,drive=swe',
        '-append','console=ttyS0 panic=1 rdinit=/init loglevel=3 fc_rootfs=1 fc_dram=1 swiotlb=noforce'],
        stdin=subprocess.PIPE,stdout=log,stderr=subprocess.STDOUT)
    close.callback(w.proc.stdin.close)
    close.callback(stop,w.proc)
    ready=w.wait('FC_DRAM ',90)
    assert ready=='FC_DRAM 6.12.119 nodes=1 srat=0'
    baseline=w.disk_check('baseline',120)
    commands=[r for r in data['commands'] if r['vm']==0][:3]
    for row in commands:
        cmd='cd '+shlex.quote(spec['cwd'])+' && exec '+shlex.join([*spec['argv'],row['command']])
        assert w.serial('exec',cmd,90)==row['expected_rc']
    proof=w.disk_check(baseline['content_sha256']+':'+baseline['metadata_sha256'],120)
    assert proof['equal'] and proof['first_ok'] and not proof['ext4_errors']
    summary=dict(guest=ready,session=spec['name'],mib=spec['mib'],commands=[r['index'] for r in commands],disk=proof)
    (dir/'result.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary))
