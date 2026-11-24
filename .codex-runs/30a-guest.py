#!/usr/bin/env python3
"""Boot the local patched Firecracker on stock KVM and retain serial/sysfs evidence."""
import base64
import hashlib
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / 'implementation/virtual_machine/.local'
GUEST = LOCAL / 'guest'
BINARY = LOCAL / 'fc/build/cargo_target/x86_64-unknown-linux-musl/release/firecracker'
RUNS = LOCAL / 'guest-runs'


PROBE_INIT = r'''#!/bin/busybox sh
/bin/busybox mount -t devtmpfs devtmpfs /dev
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sysfs /sys
/bin/busybox dmesg -n 1
echo NUMA_PROBE_BEGIN
for node in /sys/devices/system/node/node[0-9]*; do
    echo NODE "$node"
    for field in cpulist meminfo distance; do
        echo FIELD "$field"
        /bin/busybox cat "$node/$field"
    done
done
for name in SRAT SLIT XSDT FACP APIC MCFG DSDT; do
    table="/sys/firmware/acpi/tables/$name"
    if [ -f "$table" ]; then
        echo ACPI_TABLE "$name" "$(/bin/busybox sha256sum "$table")"
        echo ACPI_BASE64 "$name" "$(/bin/busybox base64 "$table" | /bin/busybox tr -d '\n')"
    fi
done
echo ACPI_REGION_BASE64 "$(/bin/busybox dd if=/dev/mem bs=1024 skip=639 count=258 2>/dev/null | /bin/busybox gzip -c | /bin/busybox base64 | /bin/busybox tr -d '\n')"
echo NUMA_PROBE_DONE
/bin/busybox reboot -f
'''

def prepare_probe():
    root = GUEST / 'root'
    for name in ('bin', 'proc', 'sys', 'dev'):
        (root / name).mkdir(parents=True, exist_ok=True)
    shutil.copy2('/usr/bin/busybox', root / 'bin/busybox')
    (root / 'init').write_text(PROBE_INIT)
    (root / 'init').chmod(0o755)
    entries = ['.'] + sorted(str(p.relative_to(root)) for p in root.rglob('*'))
    with (GUEST / 'numa.cpio').open('wb') as archive:
        subprocess.run(['cpio', '--null', '-o', '--format=newc'], cwd=root,
                       input=('\0'.join(entries) + '\0').encode(), stdout=archive, check=True)


def run(name, node0=None, remote=None, ram_mib=2048, binary=BINARY, rejected=False):
    directory = RUNS / name
    directory.mkdir(parents=True, exist_ok=False)
    config = {
        'drives': [],
        'boot-source': {
            'kernel_image_path': str(GUEST / 'vmlinux'),
            'initrd_path': str(GUEST / 'numa.cpio'),
            'boot_args': 'console=ttyS0 reboot=k panic=1 pci=off loglevel=7',
        },
        'machine-config': {'vcpu_count': 2, 'mem_size_mib': ram_mib, 'smt': False},
    }
    config_path = directory / 'config.json'
    config_path.write_text(json.dumps(config, indent=2) + '\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith('FC_')}
    if node0 is not None:
        env['FC_GUEST_NODE0_BYTES'] = str(node0)
    if remote is not None:
        env['FC_GUEST_SLIT_REMOTE'] = str(remote)
    command = ['nice', '-n', '19', 'numactl', '--cpunodebind=0', '--membind=0',
               'taskset', '-c', '24-31', str(binary), '--no-api', '--no-seccomp',
               '--config-file', str(config_path)]
    started = time.monotonic()
    snapshots = []
    timed_out = False
    with (directory / 'serial.log').open('wb') as serial:
        process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                                   stdout=serial, stderr=subprocess.STDOUT, cwd=directory)
        (directory / 'pid').write_text(str(process.pid) + '\n')
        try:
            while process.poll() is None:
                if time.monotonic() - started > 60:
                    timed_out = True
                    raise TimeoutError(name)
                if len(snapshots) < 10:
                    try:
                        threads = {}
                        for task in Path(f'/proc/{process.pid}/task').iterdir():
                            status = (task / 'status').read_text()
                            threads[task.name] = [line for line in status.splitlines()
                                                  if line.startswith(('Name:', 'Cpus_allowed_list:', 'Mems_allowed_list:'))]
                        snapshots.append({'threads': threads,
                                          'numa_maps': Path(f'/proc/{process.pid}/numa_maps').read_text()})
                    except FileNotFoundError:
                        pass
                time.sleep(0.1)
            process.wait()
        finally:
            # Only the PID created above is signalled, including on timeout/failure.
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    serial = (directory / 'serial.log').read_text(errors='replace')
    tables = {}
    for table_name, encoded in re.findall(r'ACPI_BASE64 (\w+) (\S+)', serial):
        data = base64.b64decode(encoded)
        (directory / f'{table_name}.bin').write_bytes(data)
        assert len(data) == int.from_bytes(data[4:8], 'little')
        assert sum(data) % 256 == 0
        tables[table_name] = {'length': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    if not rejected:
        # Linux omits RSDP/XSDT from ACPI sysfs. Read only the guest's reserved
        # ACPI region through guest /dev/mem to verify the actual root pointers.
        encoded = re.search(r'ACPI_REGION_BASE64 (\S+)', serial).group(1)
        region = gzip.decompress(base64.b64decode(encoded))
        assert len(region) == 258 * 1024
        region_base = 639 * 1024
        rsdp = region[0xe0000 - region_base:0xe0000 - region_base + 36]
        assert rsdp[:8] == b'RSD PTR '
        assert sum(rsdp[:20]) % 256 == sum(rsdp) % 256 == 0
        xsdt_offset = int.from_bytes(rsdp[24:32], 'little') - region_base
        xsdt_length = int.from_bytes(region[xsdt_offset + 4:xsdt_offset + 8], 'little')
        xsdt = region[xsdt_offset:xsdt_offset + xsdt_length]
        assert xsdt[:4] == b'XSDT' and sum(xsdt) % 256 == 0
        expected = (['FACP', 'APIC', 'MCFG', 'SRAT', 'SLIT']
                    if node0 is not None and int(node0) else ['FACP', 'APIC', 'MCFG'])
        assert len(xsdt) == 36 + 8 * len(expected)
        for signature, offset in zip(expected, range(36, len(xsdt), 8)):
            address = int.from_bytes(xsdt[offset:offset + 8], 'little')
            logged_address = int(re.search(rf'ACPI: {signature} 0x([0-9A-Fa-f]+)', serial).group(1), 16)
            assert address == logged_address
            # STRICT_DEVMEM returns zeros for the partial RAM page below 640 KiB.
            # Sysfs supplies those table bytes; higher reserved pages are readable.
            if address >= 640 * 1024:
                entry = address - region_base
                length = int.from_bytes(region[entry + 4:entry + 8], 'little')
                assert (directory / f'{signature}.bin').read_bytes() == region[entry:entry + length]
        for table_name, data in [('RSDP', rsdp), ('XSDT', xsdt)]:
            (directory / f'{table_name}.bin').write_bytes(data)
            tables[table_name] = {'length': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    result = {'name': name, 'pid': process.pid, 'returncode': process.returncode,
              'elapsed_seconds': time.monotonic() - started, 'timed_out': timed_out,
              'command': command, 'env': {k: v for k, v in env.items() if k.startswith('FC_')},
              'tables': tables, 'snapshots': snapshots, 'pid_reaped': process.poll() is not None}
    (directory / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    if rejected:
        assert process.returncode != 0 and 'Invalid guest NUMA configuration' in serial, serial[-4000:]
        assert 'Linux version' not in serial
    else:
        assert process.returncode == 0 and 'NUMA_PROBE_DONE' in serial, serial[-4000:]
        enabled = node0 is not None and int(node0) != 0
        assert ('SRAT' in tables) == enabled
        assert ('SLIT' in tables) == enabled
        if enabled:
            srat = (directory / 'SRAT.bin').read_bytes()
            assert len(srat) == 160
            assert srat[48:80] == bytes([0, 16, 0, 0, 1, 0, 0, 0] + [0]*8 + [0, 16, 0, 1, 1, 0, 0, 0] + [0]*8)
            first, second = srat[80:120], srat[120:160]
            assert int.from_bytes(first[8:16], 'little') == 0
            assert int.from_bytes(first[16:24], 'little') == int(node0)
            assert int.from_bytes(second[8:16], 'little') == int(node0)
            assert int.from_bytes(second[16:24], 'little') == ram_mib * 1024**2 - int(node0)
            slit = (directory / 'SLIT.bin').read_bytes()
            assert slit[44:] == bytes([10, int(remote or 14), int(remote or 14), 10])
    print(json.dumps({k: result[k] for k in ('name', 'pid', 'returncode', 'elapsed_seconds', 'pid_reaped', 'tables')}), flush=True)
    return result


def main():
    prepare_probe()
    RUNS.mkdir(exist_ok=True)
    results = [run('n0-1g', 1 << 30), run('n0-256m', 256 << 20), run('absent'),
               run('zero', 0, 'ignored-invalid'),
               run('before', binary=GUEST / 'firecracker-before'),
               run('remote20', 256 << 20, 20)]
    assert results[2]['tables'] == results[3]['tables'] == results[4]['tables']
    for name, node0, ram in [('unaligned', 4194305, 2048), ('too-small', 2 << 20, 2048),
                             ('equals-ram', 2 << 30, 2048), ('ram-over-3g', 1 << 30, 3074)]:
        results.append(run(name, node0, ram_mib=ram, rejected=True))
    results.append(run('remote-invalid', 256 << 20, 10, rejected=True))
    (RUNS / 'summary.json').write_text(json.dumps(results, indent=2) + '\n')


if __name__ == '__main__':
    main()
