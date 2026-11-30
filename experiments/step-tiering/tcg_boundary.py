"""Drive the replay timers and real guest serial protocol through QEMU TCG and a CPU fleet daemon."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/p) for p in ('harness/trace-replay', 'implementation/virtual_machine', 'experiments/pv-demote')]
from e2_host import Worker, rpc, stop, wait_socket
from experiment import fc_replay
from fleetvm import control

STEP = Path('/Serverless/agent-sandbox-cxl/wt48/step')


def run(out, bundle, kernel, policy):
    out.mkdir()
    sizes = [256, 512]
    cid, port = 64116, 29407
    opts = [
        'qemu-system-x86_64', '-machine', 'q35,accel=tcg,hmat=on,max-ram-below-4g=3G',
        '-cpu', 'max', '-smp', '2', '-m', '768M', '-nodefaults', '-display', 'none',
        '-monitor', 'none', '-serial', 'stdio', '-no-reboot', '-kernel', kernel,
        '-initrd', bundle/'initramfs.cpio',
        '-append', f'console=ttyS0 panic=1 rdinit=/init nokaslr swiotlb=noforce pv_copy.port={port}',
        '-device', f'vhost-vsock-pci,guest-cid={cid}',
    ]
    regions = []
    ctl = out/'ctl'
    with ExitStack() as stack:
        fds = []
        for node, size in enumerate(sizes):
            path = out/f'ram{node}'
            f = stack.enter_context(path.open('w+b'))
            f.truncate(size << 20)
            fds.append(f.fileno())
            opts += ['-object', f'memory-backend-file,id=m{node},mem-path={path},size={size}M,share=on,host-nodes=1,policy=bind',
                     '-numa', f'node,nodeid={node},memdev=m{node},initiator=0' + (',cpus=0-1' if node == 0 else '')]
            for kind, value in [('latency', f'{100+500*node}'), ('bandwidth', f'{100-90*node}G')]:
                opts += ['-numa', f'hmat-lb,initiator=0,target={node},hierarchy=memory,data-type=access-{kind},{kind}={value}']
            regions.append(dict(gpa=sum(sizes[:node]) << 20, size=size << 20, fd_offset=0,
                                node=node, fd=node, backing='memfd'))
        daemon = subprocess.Popen([bundle/'pvcopyd-fleet', '--control', ctl, '--engine', 'cpu',
                                   '--log', out/'pv.jsonl'])
        stack.callback(stop, daemon)
        wait_socket(daemon, ctl)
        control(ctl, dict(op='register', vm='vm-0', regions=regions,
                          guest=dict(transport='vsock', cid=cid, port=port),
                          policy=dict(headroom_pages=1000000)), fds)

        # Reuse the production serial transport against TCG's stdin and serial log.
        worker = Worker.__new__(Worker)
        worker.vm, worker.role, worker.directory, worker.pos, worker.seq = 'vm-0', 'A', out, 0, 0
        with (out/'serial.log').open('wb') as log:
            worker.proc = subprocess.Popen(opts, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        stack.callback(stop, worker.proc)
        worker.wait('E2_READY ', 120)
        rows = [dict(vm=0, command='test -r /proc/meminfo', gap_s=gap, heavy=False, index=i)
                for i, gap in enumerate((0, .85, .05, 1.1))]
        profiles = [dict(n0=256, n1=512, mib=768, kind='coding', tier='pool', start_s=0, cwd='/', argv=['sh', '-c'])]
        a = SimpleNamespace(commands=rows, profiles=profiles, memory='e2', mixed=False, tiering='kernel',
                            boundary=policy, boundary_t=.1, boundary_t2=.4, policy='static', vms=1,
                            swe=True, command_timeout=10, allow_diverged=False, heavy_cpu_s=1)

        def call(host, vm, op, **args):
            assert (host, vm, op) == ('A', 0, 'serial')
            return worker.serial(args['name'], args.get('command', ''), args['command_timeout'])

        def fail(vm, phase, err, **fields):
            raise err

        events = []
        def record(event, **fields):
            events.append(dict(event=event, **fields))

        try:
            fc_replay(a, {'A': None}, {0: 'A'}, {}, {}, call, None, record, fail)
        finally:
            with (out/'events.jsonl').open('w') as stream:
                for row in events:
                    print(json.dumps(row), file=stream)
        boundaries = [e for e in events if e['event'] == 'boundary']
        commands = [e for e in events if e['event'] == 'command']
        assert len(commands) == 4
        report = policy.endswith('-report')
        if report:
            # Page reporting runs 2 s after it is enabled; read its counters after that.
            time.sleep(4)
            last = worker.serial('demote', 'none 2', 30)['boundary']
            assert last['report_pages'] > 0 and last['report_errors'] == 0, last
            assert sum(e['pages_returned'] for e in boundaries) == 0, boundaries
            assert sum(e.get('deflate_pages', 0) for e in commands) == 0, commands
        else:
            last = {}
            assert sum(e['pages_returned'] for e in boundaries) > 0, boundaries
            assert sum(e.get('deflate_pages', 0) for e in commands) > 0, commands
        if not policy.startswith('step'):
            assert len([e for e in boundaries if e['cause'] == 'wait-T']) == 2, boundaries
            assert all(e['wait_so_far_s'] >= a.boundary_t for e in boundaries)
        stats = rpc(ctl, dict(op='stats', vm='vm-0'))['stats']
        assert stats['discard_bytes'] > 0 and stats['errors'] == 0, stats
        print(json.dumps(dict(report={k: v for k, v in last.items() if k.startswith('report_')},
                              pages_returned=[e['pages_returned'] for e in boundaries],
                              causes=[e['cause'] for e in boundaries],
                              pages_demoted=[e['pages_demoted'] for e in boundaries],
                              pages_kept=[e['pages_kept'] for e in boundaries],
                              deflate_pages=[e.get('deflate_pages', 0) for e in commands],
                              discard_bytes=stats['discard_bytes'])))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--kernel', type=Path, required=True)
    parser.add_argument('--bundle', type=Path, default=STEP/'bundle')
    parser.add_argument('--policy', choices=('kernel-return', 'idle-return', 'kernel-report', 'idle-report', 'step-report', 'kernel-count-report'),
                        default='kernel-return')
    args = parser.parse_args()
    run(args.out, args.bundle, args.kernel, args.policy)
