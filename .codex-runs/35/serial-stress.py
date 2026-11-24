#!/usr/bin/env python3
"""Stock-KVM FIFO serial request/reply traffic during real API pause/resume.

Run under nice19 + numactl --physcpubind=24-31 --membind=0. The minimal
initramfs echoes `seq payload` as `REPLY seq payload`, with tty echo disabled.
All durations use host monotonic time. Dwell starts after each API ACK;
the duty phase targets 30ms from the start of a pause, including API time.
Only the Popen-owned PID is terminated and reaped.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'implementation/virtual_machine'))
import metal


def stats(values):
    ordered = sorted(values)
    return {'count': len(values), 'min': min(values), 'max': max(values),
            'p50': ordered[len(ordered)//2], 'p99': ordered[int((len(ordered)-1)*.99)]} if values else {'count': 0}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--kernel', type=Path, required=True)
    parser.add_argument('--initrd', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cycles', type=int, default=4000)
    parser.add_argument('--duty-cycles', type=int, default=2000)
    parser.add_argument('--payload-bytes', type=int, default=512)
    parser.add_argument('--worker-drain', action='store_true')
    parser.add_argument('--controller-disk', type=Path, help='Use the archived SWE initramfs controller and ping protocol')
    args = parser.parse_args()
    assert 1 <= args.payload_bytes <= 3500
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    sock = Path(f'/tmp/fc35-{os.getpid()}.sock')
    (out/'api.sock').symlink_to(sock)
    os.mkfifo(out/'input')
    keeper = os.open(out/'input', os.O_RDWR | os.O_NONBLOCK)
    config = {'drives': [], 'boot-source': {'kernel_image_path': str(args.kernel.resolve()),
                             'initrd_path': str(args.initrd.resolve()),
                             'boot_args': 'console=ttyS0 reboot=k panic=1 pci=off loglevel=4 rdinit=/init'},
              'machine-config': {'vcpu_count': 2, 'mem_size_mib': 256, 'smt': False}}
    if args.controller_disk:
        config['drives'] = [{'drive_id': 'data', 'path_on_host': str(args.controller_disk.resolve()),
                             'is_root_device': False, 'is_read_only': True}]
        config['machine-config']['mem_size_mib'] = 512
    (out/'config.json').write_text(json.dumps(config, indent=2)+'\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith('FC_')}
    if args.worker_drain:
        env['FC_EPT_ADOPT'] = '1'  # enables the same IO drain; no adoption/device open
    result = {'binary': str(args.binary.resolve()), 'binary_sha256': sha(args.binary),
              'kernel_sha256': sha(args.kernel), 'initrd_sha256': sha(args.initrd),
              'worker_drain': args.worker_drain, 'payload_bytes': args.payload_bytes,
              'protocol': 'archived SWE controller ping (canonical tty)' if args.controller_disk else 'exact payload echo (raw tty)',
              'planned_cycles': {'fast': args.cycles, 'duty': args.duty_cycles},
              'clock': 'host CLOCK_MONOTONIC; dwell after ACK; duty start-to-start target 30ms',
              'started_utc': time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}
    result['stock_modules'] = {}
    for module in ['kvm', 'kvm_intel']:
        loaded = Path('/sys/module', module, 'srcversion').read_text().strip()
        installed = subprocess.check_output(['modinfo', '-F', 'srcversion', module], text=True).strip()
        assert loaded == installed, (module, loaded, installed)
        result['stock_modules'][module] = loaded
    stop = threading.Event()
    errors, latencies, cycles = [], [], []
    process = worker = None
    start = time.monotonic()
    try:
        with (out/'fc.log').open('wb') as log, (out/'stderr.log').open('wb') as err:
            process = subprocess.Popen([str(args.binary.resolve()), '--no-seccomp', '--api-sock', str(sock),
                                        '--log-path', str(out/'vmm.log'), '--config-file', str(out/'config.json')],
                                       stdin=keeper, stdout=log, stderr=err, env=env)
            result['pid'] = process.pid
            stat = Path(f'/proc/{process.pid}/stat').read_text()
            (out/'fc.pid').write_text(f'{process.pid} '+stat[stat.rfind(')')+2:].split()[19]+'\n')
            ready = '"event":"trace_ready"' if args.controller_disk else 'SERIAL_READY\n'
            while ready not in (out/'fc.log').read_text(errors='replace'):
                assert process.poll() is None, 'FC exited during boot'
                assert time.monotonic()-start < 60, 'boot timeout'
                time.sleep(.01)
            result['threads'] = {}
            for task in Path(f'/proc/{process.pid}/task').iterdir():
                status = (task/'status').read_text()
                assert re.search(r'Cpus_allowed_list:\s*24-31\s', status), status
                assert re.search(r'NoNewPrivs:\s*1\s', status), status
                taskstat = (task/'stat').read_text()
                assert int(taskstat[taskstat.rfind(')')+2:].split()[16]) == 19
                result['threads'][task.name] = (task/'comm').read_text().strip()
            nm = Path(f'/proc/{process.pid}/numa_maps').read_text()
            (out/'numa_maps.txt').write_text(nm)
            anon = [line for line in nm.splitlines() if 'anon=' in line]
            assert anon and all('bind:0' in line and not re.search(r' N[1-9]\d*=\d+', line) for line in anon)
            result['resources_verified'] = 'all threads CPU24-31/nice19/no_new_privs1; anonymous bind0/N0'

            def commands():
                try:
                    with (out/'fc.log').open('rb') as stream, (out/'commands.jsonl').open('w') as receipt:
                        stream.seek(0, 2)
                        seq = 0
                        while not stop.is_set():
                            token = f'Q{seq:08d}'
                            payload = (token * ((args.payload_bytes+len(token)-1)//len(token)))[:args.payload_bytes]
                            command = (f'ping {token}\n' if args.controller_disk else f'{token} {payload}\n').encode()
                            expected = b'REPLY '+command
                            sent = time.monotonic()
                            assert os.write(keeper, command) == len(command)
                            response = bytearray()
                            while not response.endswith(b'\n'):
                                chunk = stream.readline()
                                response.extend(chunk)
                                assert process.poll() is None, 'FC exited during command'
                                if time.monotonic()-sent >= 30:
                                    raise TimeoutError(f'serial timeout {token}; received={bytes(response[:80])!r}')
                                if not chunk:
                                    time.sleep(.0005)
                            if args.controller_disk:
                                row = json.loads(response)
                                assert row['event'] == 'trace_ping' and row['label'] == token, row
                            else:
                                assert bytes(response) == expected, (token, bytes(response[:100]))
                            elapsed = time.monotonic()-sent
                            latencies.append(elapsed)
                            receipt.write(json.dumps({'seq': seq, 'sent_mono': sent, 'latency_s': elapsed})+'\n')
                            receipt.flush()
                            seq += 1
                except Exception as error:
                    errors.append(repr(error))
                    stop.set()

            worker = threading.Thread(target=commands)
            worker.start()
            for phase, count in [('fast', args.cycles), ('duty', args.duty_cycles)]:
                for i in range(count):
                    if stop.is_set():
                        break
                    before = time.monotonic()
                    metal.api(out, '/vm', 'PATCH', {'state': 'Paused'}, timeout=10)
                    paused = time.monotonic()
                    # Vary 1..5ms deterministically; duty = 23ms paused per 30ms target.
                    dwell = (.001*(1+i % 5)) if phase == 'fast' else .023
                    time.sleep(dwell)
                    metal.api(out, '/vm', 'PATCH', {'state': 'Resumed'}, timeout=10)
                    resumed = time.monotonic()
                    if phase == 'fast':
                        time.sleep(.001*(1+(i*3) % 5))
                    else:
                        time.sleep(max(0, before+.030-time.monotonic()))
                    cycles.append({'phase': phase, 'start': before, 'pause_api_s': paused-before,
                                   'paused_s': resumed-paused, 'cycle_s': time.monotonic()-before})
                print(json.dumps({'phase': phase, 'cycles': sum(c['phase'] == phase for c in cycles),
                                  'commands': len(latencies), 'errors': errors}), flush=True)
            stop.set()
            worker.join(35)
            assert not worker.is_alive(), 'serial thread did not finish'
            # Exercise the production timeout collector/action after the stress, also on success.
            agent = metal.Agent(out, 'serial35')
            agent.diagnose_timeout('end-of-stress snapshot' if not errors else errors[0])
            result['diagnostics'] = json.loads((out/'timeout-diagnostics.json').read_text()).get('uart', [])
            assert not errors, errors
            assert latencies, 'no serial round trips completed'
            result['result'] = 'passed'
    except Exception as error:
        result.update(result='failed', error=repr(error))
    finally:
        stop.set()
        if process is not None:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            result.update(returncode=process.returncode, pid_gone=not Path(f'/proc/{process.pid}').exists())
        if worker is not None:
            worker.join(2)
        os.close(keeper)
        sock.unlink(missing_ok=True)
        (out/'cycles.json').write_text(json.dumps(cycles)+'\n')
        result['elapsed_s'] = time.monotonic()-start
        result['serial_round_trips'] = stats(latencies)
        result['serial_errors'] = errors
        result['cycles'] = {phase: {field: stats([c[field] for c in cycles if c['phase'] == phase])
                                   for field in ['pause_api_s', 'paused_s', 'cycle_s']} for phase in ['fast', 'duty']}
        (out/'result.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result, indent=2))
    return 0 if result.get('result') == 'passed' else 1


if __name__ == '__main__':
    sys.exit(main())
