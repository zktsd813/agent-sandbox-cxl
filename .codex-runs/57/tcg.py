"""Replay the mixed smoke on two logical TCG hosts, transferring guest state via QMP."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

repo = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(repo/'implementation/virtual_machine'), str(repo/'harness/trace-replay')]
from e2_host import Worker, stop, wait_socket
from experiment import fc_experiment, fc_options, fc_prime_command, fc_replay


class Console(Worker):
    """Use the deployed guest's serial protocol on QEMU stdio."""
    def __init__(self, role, vm, directory, sock, args):
        self.role, self.vm, self.directory = role, vm, directory
        self.seq = self.pos = 0
        self.sock = sock
        directory.mkdir()
        with (directory/'serial.log').open('wb') as stream:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=stream, stderr=subprocess.STDOUT)
        self.schedstat = dict.fromkeys(Path(f'/proc/{self.proc.pid}/task').glob('*/schedstat'), 0)

    def close(self):
        stop(self.proc)
        self.proc.stdin.close()

    def qmp(self, op, **options):
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(30)
            conn.connect(str(self.sock))
            with conn.makefile('rwb', buffering=0) as rpc:
                json.loads(rpc.readline())['QMP']
                for name, args in [('qmp_capabilities', {}), (op, options)]:
                    rpc.write(json.dumps(dict(execute=name, arguments=args)).encode()+b'\n')
                    while True:
                        msg = json.loads(rpc.readline())
                        if 'error' in msg:
                            raise RuntimeError(msg['error'])
                        if 'return' in msg:
                            break
        return msg['return']

    def transferred(self):
        until = time.monotonic()+240
        while time.monotonic() < until:
            status = self.qmp('query-migrate')
            if status.get('status') == 'completed':
                return
            if status.get('status') in ('cancelled', 'failed'):
                raise RuntimeError(status)
            time.sleep(.15)
        raise TimeoutError('TCG migration')


class TCGHost:
    def __init__(self, role, cpus, opt, configs, sockets, close):
        self.role, self.cpus, self.opt = role, cpus, opt
        self.configs, self.sockets, self.close = configs, sockets, close
        self.guests = {}
        self.incarnations = {}

    def open(self, vm, state=None, template=False):
        v = dict(self.configs[vm], mib=768)
        if v['tier'] == 'pool':
            v.update(n0=256, n1=512)
        restore = self.opt.start == 'restore' and v['tier'] == 'pool'
        clone = restore and state is None and not template
        if clone:
            seed = self.open(vm, template=True)
            state = self.opt.out/f'{vm}-template.state'
            seed.qmp('stop')
            seed.qmp('migrate', uri='exec:cat > '+shlex.quote(str(state)))
            seed.transferred()
            seed.close()
        epoch = self.incarnations.get(vm, 0)+1
        self.incarnations[vm] = epoch
        key = f'{vm}-{self.role}-{epoch}'
        sock = self.sockets/key
        machine = 'q35,accel=tcg,max-ram-below-4g=3G'
        cmdline = 'console=ttyS0 rdinit=/init panic=1 nokaslr swiotlb=noforce nmi_watchdog=0'
        extra = []
        if v['tier'] == 'dram':
            machine += ',memory-backend=n0'
            cmdline += ' fc_dram=1'
            extra += ['-object', f'memory-backend-memfd,id=n0,size={v["mib"]}M,prealloc=off']
        else:
            for node in (0, 1):
                extra += ['-object', f'memory-backend-ram,id=n{node},size={v[f"n{node}"]}M,prealloc=off']
                cpus = f',cpus=0-{v["vcpus"]-1}' if node == 0 else ''
                extra += ['-numa', f'node,nodeid={node},memdev=n{node}{cpus}']
        if restore:
            cmdline += ' e2_template=1'
            extra += ['-device', 'vmgenid,guid=auto']
        if v.get('rootfs'):
            cmdline += ' fc_rootfs=1'
            extra += ['-drive', f'id=lower,if=none,format=raw,readonly=on,file={self.opt.bundle/v["rootfs"]}',
                      '-device', 'virtio-blk-pci,drive=lower']
        if state:
            extra += ['-incoming', 'defer']
        args = ['taskset', '-c', self.cpus, 'qemu-system-x86_64', '-nodefaults', '-machine', machine,
                '-cpu', 'max', '-smp', str(v['vcpus']), '-m', str(v['mib']), '-display', 'none',
                '-serial', 'stdio', '-monitor', 'none', '-no-reboot', '-qmp', f'unix:{sock},server=on,wait=off',
                '-kernel', self.opt.kernel, '-initrd', self.opt.bundle/'initramfs.cpio', '-append', cmdline, *extra]
        w = Console(self.role, vm, self.opt.out/key, sock, args)
        self.close.callback(w.close)
        wait_socket(w.proc, sock)
        if state:
            w.qmp('migrate-incoming', uri='exec:cat '+shlex.quote(str(state)))
            w.transferred()
            w.qmp('cont')
        if template:
            w.wait('E2_TEMPLATE_READY ', 180)
            return w
        if clone:
            if w.serial('mount', f'vm-{vm}'):
                raise RuntimeError('template mount failed')
        if state is None or clone:
            marker = 'FC_DRAM ' if v['tier']=='dram' else 'E2_READY '
            ready = w.wait(marker, 180)
            if v['tier']=='pool' and w.serial('exec', 'echo 0 > /sys/kernel/mm/pv_copy/enabled', 60):
                raise RuntimeError('could not select guest CPU page copy')
            prime = fc_prime_command(v)
            if prime and w.serial('exec', prime, 180):
                raise RuntimeError('working set initialization failed')
            if prime and v['tier']=='pool' and self.opt.tiering=='step' and w.serial('demote', timeout=180)['rc']:
                raise RuntimeError('working set demotion failed')
            print(v['id'], self.role, ready, flush=True)
        self.guests[vm] = w
        return w

    def call(self, op):
        if op == 'free':
            # File-backed QEMU state transfer uses free filesystem pages.
            return shutil.disk_usage(self.opt.out).free//4096
        if op == 'dram':
            fields = Path('/sys/devices/system/node/node1/meminfo').read_text().splitlines()
            return int(next(row.split()[3] for row in fields if 'MemFree:' in row))//1024
        raise ValueError(op)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('manifest', 'out', 'bundle', 'kernel'):
        parser.add_argument('--'+key, type=Path, required=True)
    parser.add_argument('--start', choices=('boot','restore'), default='boot')
    parser.add_argument('--tiering', choices=('step','kernel'), default='step')
    opt = parser.parse_args()
    opts = ['--stage', 'two-host', '--bundle', str(opt.bundle), '--peer-bundle', str(opt.bundle),
            '--out', str(opt.out), '--peer-out', str(opt.out), '--trace', str(opt.manifest),
            '--start', opt.start, '--templates', str(opt.out/'templates'), '--tiering', opt.tiering,
            '--policy', 'alternate', '--pool-overcommit', '--host-cores', '32', '--engine', 'cpu']
    fc_experiment([*opts, '--describe'])
    a = fc_options(opts)
    if not a.mixed or not json.loads(opt.manifest.read_text())['smoke']:
        parser.error('use the mixed --smoke --smoke-handoff manifest')
    opt.out.mkdir(parents=True, exist_ok=False)
    cpus = sorted(os.sched_getaffinity(0))
    half = len(cpus)//2
    owner = {i:v['owner'] for i,v in enumerate(a.profiles)}
    initial = owner.copy()
    events = []
    lock = threading.Lock()
    with ExitStack() as close, (opt.out/'events.jsonl').open('w') as log:
        sockets = Path(close.enter_context(tempfile.TemporaryDirectory()))
        hosts = {h:TCGHost(h, ','.join(map(str, mask[:4])), opt, a.profiles, sockets, close)
                 for h,mask in zip('AB', (cpus[:half], cpus[half:]))}
        def record(event, **fields):
            with lock:
                row = dict(event=event, **fields)
                events.append(row)
                print(json.dumps(row), file=log, flush=True)

        def call(role, vm, op, **args):
            w = hosts[role].guests[vm]
            if op == 'reserve':
                # Reserve source staging capacity in the actual checkpoint file.
                state = opt.out/f'{vm}.state'
                state.touch()
                close.callback(state.unlink, missing_ok=True)
                size = 256
                subprocess.run(['fallocate', '--keep-size', '--length', f'{size}MiB', state], check=True)
                return True
            if op != 'serial':
                raise ValueError(op)
            before = w.scheduled_cpu_ns()
            result = w.serial(args['name'], args.get('command', ''), args['command_timeout'])
            if args.get('measure_cpu'):
                return dict(result=result, cpu_ns=w.scheduled_cpu_ns()-before)
            return result

        def transfer(vm, source, dest, claimed):
            src = hosts[source].guests[vm]
            state = opt.out/f'{vm}.state'
            fence = src.serial('demote', timeout=180)
            if fence['rc']:
                raise RuntimeError('handoff demote failed')
            record('demote', vm=vm, host=source, cause='handoff', **fence['demote'])
            src.qmp('stop')
            src.qmp('migrate', uri='exec:dd bs=1M status=none conv=notrunc of='+shlex.quote(str(state)))
            src.transferred()
            saved = state.stat().st_size
            src.close()
            del hosts[source].guests[vm]
            dst = hosts[dest].open(vm, state)
            dst.seq = src.seq
            state.unlink()
            owner[vm] = dest
            record('handoff', vm=vm, source=source, dest=dest, state_bytes=saved)

        def error(vm, phase, err, **fields):
            raise err

        for vm,h in owner.items():
            hosts[h].open(vm)
        budget = {h:a.bundle_plan['dram_mib_per_host']-l['overhead_mib'] for h,l in zip('AB', a.limits)}
        fc_replay(a, hosts, owner, budget, {}, call, transfer, record, error)

    def count(kind, tier):
        return sum(e['event']==kind and a.profiles[e['vm']]['tier']==tier
                   and (kind!='demote' or e['cause']=='command') for e in events)
    moves = [(e['vm'], e['source'], e['dest']) for e in events if e['event']=='handoff']
    assert moves == [(0, initial[0], 'B' if initial[0]=='A' else 'A'), (0, moves[0][2], initial[0])]
    assert count('demote','pool') == (count('command','pool') if opt.tiering=='step' else 0)
    assert count('demote','dram') == 0
    assert count('command','pool')+count('command','dram') == len(a.commands)
    dram_placements = [e for e in events if e['event']=='placement' and e['tier']=='dram' and e['heavy']]
    assert dram_placements and all(e['dest']==e['source'] and not e['free_pages'] for e in dram_placements)
    print(f"{len(owner)} VMs, {len(a.commands)} commands, {count('demote','pool')} command demotes, "
          f"{len(dram_placements)} heavy DRAM placements, QMP moves {moves}")


if __name__ == '__main__':
    main()
