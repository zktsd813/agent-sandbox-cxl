"""TCG guest template/mount and A-B-A command replay smoke, using QEMU migration."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO/'implementation/virtual_machine'))
from e2_host import Worker, proc_seconds, stop


class QMP:
    def __init__(self, path, proc):
        self.sock = socket.socket(socket.AF_UNIX)
        end = time.monotonic()+30
        while True:
            try:
                self.sock.connect(str(path))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if proc.poll() is not None or time.monotonic() >= end: raise
                time.sleep(.01)
        self.file = self.sock.makefile('rwb', buffering=0)
        self.read()
        self.call('qmp_capabilities')

    def read(self):
        while True:
            line = self.file.readline()
            if not line: raise EOFError('QMP disconnected')
            row = json.loads(line)
            if 'event' not in row: return row

    def call(self, name, **arguments):
        self.file.write(json.dumps(dict(execute=name, arguments=arguments)).encode()+b'\n')
        row = self.read()
        if 'error' in row: raise RuntimeError(row)
        return row['return']

    def close(self):
        self.file.close()
        self.sock.close()


class Guest:
    def __init__(self, name, image, template=False, incoming=None, resume=True):
        self.directory = opt.out/name
        self.directory.mkdir()
        worker = object.__new__(Worker)
        worker.directory, worker.vm, worker.role = self.directory, name, 'TCG'
        worker.seq = worker.pos = 0
        worker.proc = None
        self.worker = worker
        self.qmp = None
        self.begin = time.monotonic()
        cmdline = ('console=ttyS0 rdinit=/init panic=1 nokaslr swiotlb=noforce '
                   'nmi_watchdog=0 fc_rootfs=1 e2_noscan=1')
        if template: cmdline += ' e2_template=1'
        command = ['qemu-system-x86_64', '-nodefaults', '-machine', 'q35,accel=tcg,max-ram-below-4g=3G',
                   '-cpu', 'max', '-smp', '1', '-m', '512', '-display', 'none', '-no-reboot',
                   '-serial', 'stdio', '-monitor', 'none', '-qmp', f'unix:{self.directory}/qmp,server=on,wait=off',
                   '-kernel', str(opt.kernel), '-initrd', str(opt.out/'initramfs.cpio'), '-append', cmdline,
                   '-object', 'memory-backend-ram,id=n0,size=192M,host-nodes=1,policy=bind',
                   '-object', 'memory-backend-ram,id=n1,size=320M,host-nodes=1,policy=bind',
                   '-numa', 'node,nodeid=0,memdev=n0,cpus=0', '-numa', 'node,nodeid=1,memdev=n1',
                   '-drive', f'id=data,if=none,format=raw,readonly=on,file={image}',
                   '-device', 'virtio-blk-pci,drive=data', '-device', 'vmgenid,guid=auto']
        if incoming: command += ['-incoming', 'defer']
        (self.directory/'command.json').write_text(json.dumps(command))
        with (self.directory/'serial.log').open('wb') as output:
            worker.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT)
        try:
            self.qmp = QMP(self.directory/'qmp', worker.proc)
            self.process_s = time.monotonic()-self.begin
            if incoming:
                self.qmp.call('migrate-incoming', uri=f'exec:cat {incoming}')
                end = time.monotonic()+90
                while self.qmp.call('query-status')['status'] == 'inmigrate':
                    if time.monotonic() >= end: raise TimeoutError('TCG incoming migration')
                    time.sleep(.01)
                if resume and self.qmp.call('query-status')['status'] == 'paused': self.qmp.call('cont')
            else:
                worker.wait('E2_TEMPLATE_READY ' if template else 'E2_READY ', 180)
            self.ready_s = time.monotonic()-self.begin
        except BaseException:
            self.close()
            raise

    def command(self, command):
        rc = self.worker.serial('exec', command, 120)
        if rc: raise RuntimeError(f'{self.worker.vm}: rc {rc}, command {command}')

    def mount(self, name):
        start = time.monotonic()
        if self.qmp.call('query-status')['status'] == 'paused': self.qmp.call('cont')
        if self.worker.serial('mount', name, 120): raise RuntimeError('mount command')
        self.worker.wait('E2_READY ', 120)
        return time.monotonic()-start

    def save(self, target):
        self.qmp.call('stop')
        self.qmp.call('migrate', uri=f'exec:cat > {target}')
        end = time.monotonic()+90
        while True:
            row = self.qmp.call('query-migrate')
            if row['status'] == 'completed': return row
            if row['status'] in ('failed', 'cancelled'): raise RuntimeError(row)
            if time.monotonic() >= end: raise TimeoutError('TCG outgoing migration')
            time.sleep(.02)

    def close(self):
        if self.qmp: self.qmp.close()
        if self.worker.proc:
            stop(self.worker.proc)
            self.worker.proc.stdin.close()


def prepare():
    initrd = opt.out/'initrd'
    for name in ('bin', 'dev', 'sys', 'proc', 'tmp'): (initrd/name).mkdir(parents=True)
    subprocess.run(['cp', '/bin/busybox', initrd/'bin/busybox'], check=True)
    subprocess.run(['cp', REPO/'implementation/virtual_machine/guest-e2-init.sh', initrd/'init'], check=True)
    with (opt.out/'initramfs.cpio').open('wb') as stream:
        files = subprocess.run(['find', '.', '-print0'], cwd=initrd, check=True, stdout=subprocess.PIPE)
        subprocess.run(['cpio', '--null', '-o', '-H', 'newc', '--quiet'], cwd=initrd, input=files.stdout, stdout=stream, check=True)
    for identity in ('alpha', 'beta'):
        root = opt.out/('root-'+identity)
        for name in ('bin', 'etc', 'tmp', 'dev', 'proc', 'sys'): (root/name).mkdir(parents=True)
        subprocess.run(['cp', '/bin/busybox', root/'bin/busybox'], check=True)
        (root/'bin/sh').symlink_to('busybox')
        (root/'etc/identity').write_text(identity+'\n')
        image = opt.out/(identity+'.ext4')
        with image.open('wb') as stream: stream.truncate(32<<20)
        subprocess.run(['mkfs.ext4', '-q', '-F', '-d', root, image], check=True)


def replay(mode, number, snapshot):
    identity = ('alpha', 'beta')[number%2]
    image = opt.out/(identity+'.ext4')
    guest = Guest(f'{mode}-{number}-A', image, template=mode=='restore', incoming=snapshot if mode=='restore' else None)
    try:
        mount_s = guest.mount(f'vm-{number}') if mode=='restore' else 0
        elapsed = time.monotonic()-guest.begin
        process_s = guest.process_s
        creation_cpu = proc_seconds(guest.worker.proc)
        guest.command('echo 0 > /sys/kernel/mm/pv_copy/enabled')
        if opt.vmgenid: guest.command('test -d /sys/bus/platform/drivers/vmgenid')
        guest.command(f'test "$(/bin/busybox cat /etc/identity)" = {identity} && echo {number} > /tmp/replayed')
        outgoing = opt.out/f'{mode}-{number}-AB.state'
        guest.save(outgoing)
    finally:
        guest.close()
    for side in ('B', 'A-return'):
        guest = Guest(f'{mode}-{number}-{side}', image, template=mode=='restore', incoming=outgoing)
        try:
            guest.command(f'test "$(/bin/busybox cat /etc/identity)" = {identity} && test "$(/bin/busybox cat /tmp/replayed)" = {number} && echo {side} >> /tmp/visits')
            if side == 'B':
                outgoing = opt.out/f'{mode}-{number}-BA.state'
                guest.save(outgoing)
        finally:
            guest.close()
    return dict(mode=mode, vm=number, ready_s=elapsed, process_s=process_s,
                mount_s=mount_s, creation_cpu_s=creation_cpu, handoffs=2)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--kernel', type=Path, default=Path('/Serverless/agent-sandbox-cxl/wt48/52/tcg-kernel/build-turnend/arch/x86/boot/bzImage'))
    parser.add_argument('--vms', type=int, default=2)
    parser.add_argument('--vmgenid', action='store_true')
    opt = parser.parse_args()
    if not os.sched_getaffinity(0) <= set(range(32,64)): raise RuntimeError('NUMA 1 CPUs required')
    opt.out.mkdir(parents=True)
    prepare()
    template = Guest('template', opt.out/'alpha.ext4', template=True)
    snapshot = opt.out/'template.state'
    try:
        template.save(snapshot)
        seed_s = time.monotonic()-template.begin
    finally:
        template.close()
    rows = [replay(mode, number, snapshot) for mode in ('boot', 'restore') for number in range(opt.vms)]
    warm = Guest('warm-restore',opt.out/'beta.ext4',template=True,incoming=snapshot,resume=False)
    try:
        warm_take_s = warm.mount('warm-vm')
        warm_cpu_s = proc_seconds(warm.worker.proc)
        warm.command('test "$(/bin/busybox cat /etc/identity)" = beta')
    finally:
        warm.close()
    result = dict(warm_take_s=warm_take_s,warm_creation_cpu_s=warm_cpu_s,vmgenid_driver=opt.vmgenid,backend='QEMU TCG migration', template_s=seed_s, template_bytes=snapshot.stat().st_size, vms=rows)
    (opt.out/'results.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result, indent=2))
