#!/usr/bin/env python3
"""Check that guest kernel tiering (HMAT tiers, NUMA balancing mode 2, kswapd demotion) works.

Runs inside a pool VM (node 0 = DRAM, node 1 = CXL) as root. usage: tierprobe.py default|fast
default = Linux NUMA balancing defaults; fast = shorter scan delay and period (written to debugfs).
Each phase prints one JSON line prefixed E2_PROBE to the serial console (and stdout):
  promote-anon   256 MiB anon placed on node 1, then touched for 30 s: node-0 share over time
  demote-anon    node 0 overfilled, 64 MiB hot part touched for 20 s: where hot and cold pages end up
  file-read      file page cache placed on node 1, read() for 20 s: node-0 share after
  file-mmap-rw   same, private writable mmap read for 20 s
  file-mmap-ro   same, read-only mmap read for 20 s (the kernel skips read-only file mappings)
  short-procs    same, 30 processes that each mmap and read for 0.5 s
"""
import ctypes
import json
import mmap
import os
import subprocess
import sys
import time

PAGE = 4096
MB = 1 << 20
libc = ctypes.CDLL(None, use_errno=True)
SYS_MBIND, SYS_SET_MEMPOLICY, SYS_MOVE_PAGES = 237, 238, 279
MPOL_DEFAULT, MPOL_BIND = 0, 2
COUNTERS = ('pgpromote_success', 'pgpromote_candidate', 'numa_hint_faults', 'numa_pages_migrated',
            'pgdemote_kswapd', 'pgdemote_direct', 'allocstall_normal', 'allocstall_movable', 'numa_miss')
KNOBS = '/sys/kernel/debug/sched/numa_balancing'
FAST = dict(scan_delay_ms=100, scan_period_min_ms=100, scan_period_max_ms=2000, scan_size_mb=1024)
DEFAULT = dict(scan_delay_ms=1000, scan_period_min_ms=1000, scan_period_max_ms=60000, scan_size_mb=256)

try:
    console = open('/dev/ttyS0', 'w')
except OSError:
    console = None


def emit(phase, **fields):
    line = 'E2_PROBE ' + json.dumps(dict(phase=phase, **fields))
    print(line, flush=True)
    if console:
        console.write(line + '\n')
        console.flush()


def vmstat():
    out = {}
    with open('/proc/vmstat') as f:
        for line in f:
            k, v = line.split()
            if k in COUNTERS:
                out[k] = int(v)
    return out


def delta(before):
    after = vmstat()
    return {k: after.get(k, 0) - before.get(k, 0) for k in COUNTERS}


def node_free_mib(node):
    with open(f'/sys/devices/system/node/node{node}/meminfo') as f:
        for line in f:
            if 'MemFree:' in line:
                return int(line.split()[3]) // 1024
    return 0


def address(m):
    buf = (ctypes.c_char * len(m)).from_buffer(m)
    addr = ctypes.addressof(buf)
    del buf
    return addr


def span(m):
    return (m.addr, m.size) if isinstance(m, FileMap) else (address(m), len(m))


def residency(maps):
    """Pages of the given mappings on node 0 and node 1 (move_pages with no target nodes reports each page's node)."""
    n0 = n1 = 0
    for m in maps:
        base, size = span(m)
        count = size // PAGE
        for first in range(0, count, 16384):
            n = min(16384, count - first)
            pages = (ctypes.c_void_p * n)(*[base + (first + i) * PAGE for i in range(n)])
            status = (ctypes.c_int * n)()
            if libc.syscall(SYS_MOVE_PAGES, 0, ctypes.c_ulong(n), pages, None, status, 0) < 0:
                raise OSError(ctypes.get_errno(), 'move_pages')
            n0 += sum(1 for x in status if x == 0)
            n1 += sum(1 for x in status if x == 1)
    return n0, n1


def mbind(m, mode, node=None):
    mask = ctypes.c_ulong(1 << node) if node is not None else None
    rc = libc.syscall(SYS_MBIND, ctypes.c_void_p(address(m)), ctypes.c_ulong(len(m)), mode,
                      ctypes.byref(mask) if mask is not None else None, 64 if mask is not None else 0, 0)
    if rc:
        raise OSError(ctypes.get_errno(), 'mbind')


def set_policy(mode, node=None):
    mask = ctypes.c_ulong(1 << node) if node is not None else None
    rc = libc.syscall(SYS_SET_MEMPOLICY, mode, ctypes.byref(mask) if mask is not None else None,
                      64 if mask is not None else 0)
    if rc:
        raise OSError(ctypes.get_errno(), 'set_mempolicy')


class FileMap:
    """A file mapping made with libc mmap so its address is known even when read-only."""
    PROT_READ, PROT_WRITE, MAP_SHARED, MAP_PRIVATE = 1, 2, 1, 2

    def __init__(self, path, writable_private):
        self.size = os.path.getsize(path)
        fd = os.open(path, os.O_RDONLY)
        prot = self.PROT_READ | (self.PROT_WRITE if writable_private else 0)
        flags = self.MAP_PRIVATE if writable_private else self.MAP_SHARED
        libc.mmap.restype = ctypes.c_void_p
        libc.mmap.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long)
        self.addr = libc.mmap(None, self.size, prot, flags, fd, 0)
        os.close(fd)
        if self.addr in (None, ctypes.c_void_p(-1).value):
            raise OSError(ctypes.get_errno(), 'mmap ' + path)

    def touch(self):
        # read one byte per page without writing (no copy-on-write)
        for off in range(0, self.size, PAGE):
            ctypes.c_char.from_address(self.addr + off).value

    def close(self):
        libc.munmap(ctypes.c_void_p(self.addr), ctypes.c_size_t(self.size))


def anon(size):
    # private anonymous memory, like a process heap (Python's default anonymous mmap is shared)
    return mmap.mmap(-1, size, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)


def touch(m, write=True):
    for i in range(0, len(m), PAGE):
        if write:
            m[i] = (m[i] + 1) & 0xFF
        else:
            m[i]


def settings(kind):
    if not os.path.isdir(KNOBS):
        subprocess.run(['mount', '-t', 'debugfs', 'none', '/sys/kernel/debug'], check=False)
    values = FAST if kind == 'fast' else DEFAULT
    for k, v in values.items():
        try:
            with open(f'{KNOBS}/{k}', 'w') as f:
                f.write(str(v))
        except OSError as e:
            emit('settings-error', knob=k, error=str(e))
    now = {}
    for k in list(values) + ['hot_threshold_ms']:
        try:
            now[k] = int(open(f'{KNOBS}/{k}').read())
        except OSError:
            now[k] = None
    now['numa_balancing'] = int(open('/proc/sys/kernel/numa_balancing').read())
    now['demotion_enabled'] = open('/sys/kernel/mm/numa/demotion_enabled').read().strip()
    try:
        now['promote_rate_limit_MBps'] = int(open('/proc/sys/kernel/numa_balancing_promote_rate_limit_MBps').read())
    except OSError:
        now['promote_rate_limit_MBps'] = None
    emit('settings', kind=kind, node0_free_mib=node_free_mib(0), node1_free_mib=node_free_mib(1), **now)


def promote_anon(seconds=30):
    m = anon(256 * MB)
    mbind(m, MPOL_BIND, 1)
    touch(m)
    start_n0, start_n1 = residency([m])
    mbind(m, MPOL_DEFAULT)
    before, t0, series = vmstat(), time.monotonic(), []
    while time.monotonic() - t0 < seconds:
        touch(m)
        n0, n1 = residency([m])
        series.append([round(time.monotonic() - t0, 1), round(n0 / max(1, n0 + n1), 3)])
        time.sleep(0.5)
    first = lambda share: next((t for t, s in series if s >= share), None)
    emit('promote-anon', start_node0_pages=start_n0, start_node1_pages=start_n1,
         end_node0_share=series[-1][1] if series else None, t_to_50pct=first(0.5), t_to_90pct=first(0.9),
         series=series[::4], vmstat=delta(before))
    m.close()


def demote_anon(seconds=20):
    free0 = node_free_mib(0)
    cold = anon((free0 + 256) * MB)
    hot = anon(64 * MB)
    before = vmstat()
    touch(cold)
    touch(hot)
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        touch(hot)
        time.sleep(0.05)
    h0, h1 = residency([hot])
    c0, c1 = residency([cold])
    emit('demote-anon', node0_free_before_mib=free0, cold_mib=len(cold) // MB, hot_node0_share=round(h0 / max(1, h0 + h1), 3),
         cold_node0_share=round(c0 / max(1, c0 + c1), 3), node0_free_after_mib=node_free_mib(0), vmstat=delta(before))
    cold.close()
    hot.close()


def probe_files(limit_mib=128):
    files, total = [], 0
    for root in ('/testbed', '/usr/lib', '/usr/local/lib', '/opt'):
        for d, _, names in os.walk(root):
            for n in names:
                path = os.path.join(d, n)
                try:
                    if not os.path.islink(path) and os.path.getsize(path) >= 4 * MB:
                        files.append(path)
                        total += os.path.getsize(path)
                except OSError:
                    pass
                if total >= limit_mib * MB:
                    return files
    return files


def place_files_on_node1(files):
    subprocess.run(['sync'])
    with open('/proc/sys/vm/drop_caches', 'w') as f:
        f.write('3')
    set_policy(MPOL_BIND, 1)
    for p in files:
        with open(p, 'rb') as f:
            while f.read(1 << 20):
                pass
    set_policy(MPOL_DEFAULT)


def file_residency(files):
    maps = []
    for p in files:
        m = FileMap(p, writable_private=False)
        m.touch()
        maps.append(m)
    n0, n1 = residency(maps)
    for m in maps:
        m.close()
    return round(n0 / max(1, n0 + n1), 3), n0 + n1


def file_phase(name, files, access, seconds=20):
    place_files_on_node1(files)
    share0, pages0 = file_residency(files)
    before, t0 = vmstat(), time.monotonic()
    if access == 'read':
        while time.monotonic() - t0 < seconds:
            for p in files:
                with open(p, 'rb') as f:
                    while f.read(1 << 20):
                        pass
    elif access == 'procs':
        code = ('import mmap,sys,time\n'
                't=time.monotonic()\n'
                'fs=[open(p,"rb") for p in sys.argv[1:]]\n'
                'ms=[mmap.mmap(f.fileno(),0,access=mmap.ACCESS_COPY) for f in fs]\n'
                'while time.monotonic()-t<0.5:\n'
                '    for m in ms:\n'
                '        for i in range(0,len(m),4096): m[i]\n')
        for _ in range(30):
            subprocess.run([sys.executable, '-c', code, *files])
    else:
        maps = [FileMap(p, writable_private=(access == 'mmap-rw')) for p in files]
        while time.monotonic() - t0 < seconds:
            for m in maps:
                m.touch()
        for m in maps:
            m.close()
    share, pages = file_residency(files)
    emit(name, files=len(files), cached_pages=pages, start_node0_share=share0, end_node0_share=share,
         seconds=round(time.monotonic() - t0, 1), vmstat=delta(before))


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else 'default'
    settings(kind)
    promote_anon()
    demote_anon()
    files = probe_files()
    if files:
        file_phase('file-read', files, 'read')
        file_phase('file-mmap-rw', files, 'mmap-rw')
        file_phase('file-mmap-ro', files, 'mmap-ro')
        file_phase('short-procs', files, 'procs')
    else:
        emit('file-skip', reason='no file >= 4 MiB')
    emit('done', kind=kind)


if __name__ == '__main__':
    main()
