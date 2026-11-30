"""Run the 62 controller and both stdio agents with QEMU TCG as the VMM.

QMP snapshot-save/load carries RAM, CPU and device state on a private qcow2
node. Only that file's path travels in the normal agent-to-agent packet.
"""
import argparse
from contextlib import nullcontext
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'implementation/virtual_machine'), str(ROOT/'harness/trace-replay')]
import e2_host
import e2_start
import experiment

spec = importlib.util.spec_from_file_location('tcg57', ROOT/'.codex-runs/57/tcg.py')
tcg57 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tcg57)


class Guest(e2_host.Worker):
    qmp = tcg57.Console.qmp

    def __init__(self, host, ident, role, shape, legacy=False):
        super().__init__(host, ident, role, shape, legacy=True)
        self.sock = self.short/'qmp'
        self.snapshot_dir = Path(os.environ['TCG_OUTPUT'])

    def track_threads(self):
        super().track_threads()
        if self.host.steady:
            for cpu in self.qmp('query-cpus-fast'):
                self.vcpu_wait_ns[Path(f"/proc/{self.proc.pid}/task/{cpu['thread-id']}/schedstat")] = 0

    def transfer_template(self, root, restore):
        # Multiple guests may restore one immutable template concurrently.
        path = shlex.quote(str(root/'template.mig'))
        if restore:
            self.qmp('migrate-incoming', uri='exec:cat '+path)
        else:
            self.qmp('migrate', uri='exec:cat > '+path)
        end = time.monotonic()+180
        while time.monotonic() < end:
            status = self.qmp('query-migrate')
            if status.get('status') == 'completed':
                return
            if status.get('status') in ('cancelled', 'failed'):
                raise RuntimeError(status)
            time.sleep(.01)
        raise TimeoutError(root)

    def snapshot(self, op, path):
        if op == 'save':
            subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', path, '4M'], check=True)
        self.qmp('blockdev-add', driver='qcow2', file=dict(driver='file', filename=str(path)),
                 **{'node-name':'carrier'})
        try:
            self.qmp('snapshot-'+op, tag='vm', devices=['carrier'], vmstate='carrier', **{'job-id':'state'})
            end = time.monotonic()+180
            while time.monotonic() < end:
                job, = self.qmp('query-jobs')
                if job['status'] == 'concluded':
                    self.qmp('job-dismiss', id='state')
                    if 'error' in job:
                        raise RuntimeError(job['error'])
                    return
                time.sleep(.01)
            raise TimeoutError((op, path))
        finally:
            self.qmp('blockdev-del', **{'node-name':'carrier'})

    def start(self, ident, standby, template=False):
        pool = self.tier == 'pool'
        clone = getattr(self, 'clone_template', None)
        has_disk = bool(self.rootfs) if ident is not None else json.loads((clone/'shape.json').read_text())['rootfs']
        cmdline = 'console=ttyS0 rdinit=/init panic=1 nokaslr swiotlb=noforce nmi_watchdog=0'
        machine = 'q35,accel=tcg,max-ram-below-4g=3G'
        args = []
        if pool:
            # Scale the trace's virtual DIMMs to fit the TCG test machine.
            args += ['-object', 'memory-backend-ram,id=n0,size=256M', '-object', 'memory-backend-ram,id=n1,size=512M',
                     '-numa', f'node,nodeid=0,memdev=n0,cpus=0-{self.vcpus-1}', '-numa', 'node,nodeid=1,memdev=n1',
                     '-device', 'vmgenid,guid=auto']
        else:
            args += ['-object', 'memory-backend-memfd,id=n0,size=768M,prealloc=off']
            machine += ',memory-backend=n0'
            cmdline += ' fc_dram=1'
        if template or clone:
            cmdline += ' e2_template=1'
        if has_disk:
            cmdline += ' fc_rootfs=1'
            image = self.host.bundle/self.rootfs if ident is not None else self.host.blank
            args += ['-blockdev', f'driver=file,filename={image},node-name=lower,read-only=on',
                     '-blockdev', 'driver=raw,file=lower,node-name=data,read-only=on',
                     '-device', 'virtio-blk-pci,drive=data']
        if clone:
            args += ['-incoming', 'defer']
        args = ['qemu-system-x86_64', '-nodefaults', '-machine', machine, '-cpu', 'max', '-m', '768',
                '-smp', str(self.vcpus), '-serial', 'stdio', '-display', 'none', '-monitor', 'none', '-no-reboot',
                '-qmp', f'unix:{self.sock},server=on,wait=off', '-kernel', os.environ['TCG_KERNEL'],
                '-initrd', self.host.bundle/'initramfs.cpio', '-append', cmdline, *args]
        with (self.directory/'serial.log').open('wb') as log:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        self.host.processes.started(self)
        e2_host.wait_socket(self.proc, self.sock)
        self.track_threads()
        if clone:
            self.transfer_template(clone, True)
            return 'E2_STANDBY_READY' if standby else 'E2_CLONE_PAUSED'
        if template:
            return self.wait('E2_TEMPLATE_READY ', 180)
        ready = self.wait('E2_READY ' if pool else 'FC_DRAM ', 180)
        if pool:
            self.cpu_copy()
        return ready

    def cpu_copy(self):
        if self.serial('exec', 'echo 0 > /sys/kernel/mm/pv_copy/enabled'):
            raise RuntimeError('guest CPU demote selection failed')

    def bind_shell(self, ident, shape):
        self.vm, self.cid = f'vm-{ident}', ident+30
        self.rootfs = shape.get('rootfs')
        if self.rootfs:
            self.qmp('blockdev-add', driver='file', filename=str(self.host.bundle/self.rootfs),
                     **{'node-name':'assigned', 'read-only':True})
            self.qmp('blockdev-reopen', options=[dict(driver='raw', file='assigned',
                                                      **{'node-name':'data', 'read-only':True})])

    def action(self, name):
        # TCG has ordinary coherent RAM. There is no EPT or mapper operation.
        if name not in ('EptAdoptInit', 'EptAdoptRetire', 'EptAdoptClean', 'EptAdoptPreinvalidate', 'MemoryTier'):
            raise ValueError(name)
        return dict(status=204)

    def export_packet(self):
        self.qmp('stop')
        epoch = self.host.epochs.get(self.vm, 1)+1
        self.host.epochs[self.vm] = epoch
        path = self.snapshot_dir/f'{self.vm}-{epoch}.qcow2'
        self.snapshot('save', path)
        return json.dumps([str(path), self.seq, epoch]).encode()

    def import_packet(self, packet):
        path, self.seq, epoch = json.loads(packet)
        self.snapshot('load', Path(path))
        self.qmp('cont')
        self.phases.append(dict(event='E2_IMPORT', data=dict(epoch=epoch, resumed_ns=time.monotonic_ns())))
        self.host.epochs[self.vm] = epoch
        Path(path).unlink()


class Templates:
    def __init__(self, host):
        self.host = host

    def get(self, shape, ident, role):
        key = e2_start.shape_key(shape, self.host)
        root = e2_start.template_path(self.host.templates, key)
        if not (root/'template.mig').exists():
            root.mkdir(parents=True, exist_ok=True)
            worker = Guest(self.host, ident, role, shape)
            try:
                worker.start(ident, False, template=True)
                worker.qmp('stop')
                worker.transfer_template(root, False)
                (root/'shape.json').write_text(key)
                (root/'image.json').write_text(json.dumps(dict(image_bytes=(root/'template.mig').stat().st_size,
                                                               node1_pages=0)))
            finally:
                worker.close()
                worker.directory.rename(worker.directory.with_name(worker.directory.name+'-template'))
                shutil.rmtree(worker.short)
        return root


class Starts(e2_start.Starts):
    def mount(self, worker):
        worker.qmp('cont')
        if worker.serial('mount', worker.vm):
            raise RuntimeError('guest mount')
        ready = worker.wait('FC_DRAM ' if worker.tier=='dram' else 'E2_READY ', 180)
        if worker.tier == 'pool':
            worker.cpu_copy()
        return ready


class Host(e2_host.Host):
    def __init__(self, args, short):
        # Use the host's normal registry, pool, stats, receipts and retirement.
        # Exclude the native daemon, EPT, mapper and host realtime scheduling.
        memory = args.memory
        args.memory, args.sparse = 'dram', False
        super().__init__(args, short)
        self.memory = memory
        self.epochs = {}
        self.starts = Starts(self)
        self.starts.templates = Templates(self)
        self.blank = self.short/'unassigned.raw'
        with self.blank.open('wb') as disk:
            disk.truncate(1<<20)
        (self.out/'pv.jsonl').touch()

    def call(self, op, vm=0, role='A', **args):
        plan = json.loads(os.environ['TCG_GRANTS'])
        if op == 'free':
            return plan[self.out.name[-1]]*256
        if op in ('capacity','sample'):
            row = dict(cxl_free_mib=self.call('free')//256, cxl_reserved_mib=0, dram_free_mib=65536)
            if op=='sample' and self.steady:
                row.update(self.session_sample())
            return row
        if op == 'dram':
            return 65536
        if op == 'reserve':
            return True
        if op in ('pause','resume'):
            self.workers[vm,role].qmp('stop' if op=='pause' else 'cont')
            return
        return super().call(op, vm, role, **args)


class Agent(experiment.FCHost):
    def __init__(self, argv, log):
        argv = shlex.split(argv[-1]) if 'ssh' in argv else argv
        start = next(i for i,x in enumerate(argv) if x.endswith('/e2_host.py'))
        cpus = sorted(os.sched_getaffinity(0))
        mask = cpus[:4] if log.stem.endswith('A') else cpus[-4:]
        super().__init__(['taskset','-c',','.join(map(str,mask)),sys.executable,'-B',__file__,
                          '--agent',*argv[start+1:]],log)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--agent']:
        del sys.argv[1]
        with patch.object(e2_host, 'Host', Host), patch.object(e2_host, 'Worker', Guest), \
             patch.object(e2_host.os, 'setpriority'), patch.object(e2_host, 'realtime', lambda _: nullcontext()), \
             patch.object(e2_start, 'fill_image', lambda worker, root: dict(image_bytes=(root/'template.mig').stat().st_size)):
            e2_host.serve()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        for field in ('out','trace','kernel','bundle','templates'):
            parser.add_argument('--'+field, type=Path, required=True)
        parser.add_argument('--receiver', required=True, type=e2_start.receiver_mode)
        parser.add_argument('--start', choices=('boot','restore'), default='restore')
        parser.add_argument('--duration', type=float)
        parser.add_argument('--boot-jobs', type=int, default=1)
        args = parser.parse_args()
        manifest = json.loads(args.trace.read_text())
        options = ['--memory',manifest['admission']['memory'],'--boot-jobs',str(args.boot_jobs)]
        if manifest['admission']['memory']=='dram':
            options += ['--dram-overcommit']
        if args.duration is not None:
            options += ['--sessions','steady','--duration',str(args.duration)]
        os.environ.update(TCG_KERNEL=str(args.kernel), TCG_OUTPUT=str(args.out),
                          TCG_GRANTS=json.dumps(json.loads(args.trace.read_text())['admission']['initial_pool_mib']))
        with patch.object(experiment, 'FCHost', Agent):
            experiment.fc_experiment(['--stage','two-host','--trace',str(args.trace),'--bundle',str(args.bundle),
                '--peer-bundle',str(args.bundle),'--out',str(args.out),'--peer-out',str(args.out),'--engine','cpu',
                '--policy','static' if args.duration or 'dram' in options else 'alternate','--pool-overcommit','--tiering','kernel','--idle-seconds','0',
                '--templates',str(args.templates),'--start',args.start,'--receiver',args.receiver,
                '--handoff-address-a','127.0.0.1','--handoff-address-b','127.0.0.1',*options])
