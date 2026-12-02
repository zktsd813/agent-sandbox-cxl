"""Replay sandbox traces in Firecracker workers on one or two hosts."""

import argparse
import heapq
import importlib.util
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager

# File-based consumers load this runner outside the trace-replay directory too.
_start_spec = importlib.util.spec_from_file_location('fc_start', Path(__file__).with_name('fc_start.py'))
fc_start = importlib.util.module_from_spec(_start_spec)
_start_spec.loader.exec_module(fc_start)

_lanes_spec = importlib.util.spec_from_file_location('e2_lanes', Path(__file__).resolve().parents[1]/'runner/e2_lanes.py')
e2_lanes = importlib.util.module_from_spec(_lanes_spec)
_lanes_spec.loader.exec_module(e2_lanes)


class FCHost:
    """Multiplex independent VM requests over a single host process or SSH session."""
    def __init__(self, argv, log):
        self.lock = threading.Lock()
        self.pending = {}
        self.guest_mem = None
        self.host_event = None
        self.sequence = 0
        with log.open('w') as err:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=err, text=True, bufsize=1)
        try:
            if not json.loads(self.proc.stdout.readline()).get('ready'):
                raise RuntimeError(f'host startup failed, see {log}')
        except BaseException:
            self.proc.stdin.close()
            self.proc.wait(30)
            raise
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        failure = RuntimeError('FC host RPC closed')
        try:
            for line in self.proc.stdout:
                msg = json.loads(line)
                if 'guest_mem' in msg:
                    if self.guest_mem is not None:
                        self.guest_mem(msg['guest_mem'])
                    continue
                if 'host_event' in msg:
                    if self.host_event is not None:
                        self.host_event(msg['host_event'], msg['fields'])
                    continue
                with self.lock:
                    promise = self.pending.pop(msg['id'])
                if 'error' in msg:
                    promise.set_exception(RuntimeError(msg['error']))
                else:
                    promise.set_result(msg['result'])
        except Exception as err:
            failure = err
        finally:
            with self.lock:
                for promise in self.pending.values():
                    promise.set_exception(failure)
                self.pending.clear()

    def submit(self, op, **args):
        with self.lock:
            self.sequence += 1
            ident = self.sequence
            future = Future()
            self.pending[ident] = future
            line = json.dumps(dict(id=ident,request=dict(op=op,**args)))
            self.proc.stdin.write(line+'\n')
            self.proc.stdin.flush()
        return future

    def call(self, op, **args):
        return self.submit(op, **args).result(timeout=340 + args.get('command_timeout', 0))

    def close(self):
        self.proc.stdin.close()
        status = self.proc.wait(timeout=360)
        self.reader.join()
        self.proc.stdout.close()
        if status:
            raise RuntimeError(f'FC host exited with status {status}')


def fc_trace(rows, vms, relative=False):
    if rows is None:
        rows = [dict(vm=i,at_s=0,heavy=False,command='test -s /tmp/e2-data') for i in range(vms)]
        if vms >= 4:
            rows[0].update(command='sleep 4')
            rows[1].update(at_s=.75,heavy=True,command='cat /tmp/e2-data >/dev/null')
            for row in rows[2:]:
                row['at_s'] = 1
    if not isinstance(rows,list) or not rows:
        raise ValueError('trace must be a nonempty JSON array')
    field = 'gap_s' if relative else 'at_s'
    for row in rows:
        if (not isinstance(row,dict) or type(row.get('vm')) is not int or not 0 <= row['vm'] < vms or
            type(row.get(field)) not in (int,float) or not math.isfinite(row[field]) or row[field] < 0 or
            type(row.get('heavy')) is not bool or not isinstance(row.get('command'),str) or not row['command'] or
            (row.get('expected_rc',0) is not None and type(row.get('expected_rc',0)) is not int)):
            raise ValueError(f'invalid FC trace row {row}')
    return rows if relative else sorted(rows,key=lambda row:row[field])


AGENT_TIMEOUT_S = 60  # mini-swe-agent swebench.yaml environment timeout
LATEST_RESOURCE = {}  # host -> latest 1 s resource row (keep-alive snapshot pressure)


def fc_guest_command(profile, row):
    if 'packed' in row:
        offset,size=row['packed']
        argv=['/e2-replay/load','exec','/e2-replay/'+profile['shell_blob'],str(offset),str(size)]
        # The recorded agent timed this command out (rc -1) at its 60 s tool limit.
        if row.get('expected_rc')==-1: argv.append(str(AGENT_TIMEOUT_S))
        return shlex.join(argv)
    return 'cd '+shlex.quote(profile['cwd'])+' && exec '+shlex.join([*profile['argv'],row['command']])


def fc_series_file(profile):
    if 'series_file' in profile:
        return profile['series_file']
    # Old manifests stored the file identifier instead of its basename.
    if 'series_sha256' in profile:
        return 'sample-' + profile['series_sha256'][:20] + '.tsv'


def fc_prime_command(profile):
    name = fc_series_file(profile)
    if name:
        return shlex.join(['/e2-replay/load', '/e2-replay/' + name, '-1', '0'])


# Non-coherent CXL: 64 GiB as 32 DAX lanes of 2 GiB. Exactly one lane holds every VM's EPT and tables;
# the other 31 lanes (62 GiB) hold guest data. A fleet whose per-VM extents need more than this does not run.
CXL_POOL_MIB = 65536
METADATA_LANES = 1
CXL_DATA_MIB = CXL_POOL_MIB - 2048*METADATA_LANES


def fc_metadata_plan(profiles, *, queued=False, shared=True):
    """Plan fields for the CXL geometry; metadata_used_mib is None when the extents need more than one lane."""
    _, used = fc_metadata_layout(profiles, queued=queued, shared=shared)
    fits = len(used) <= METADATA_LANES
    return dict(data_mib=CXL_DATA_MIB, pool_mib=CXL_POOL_MIB, metadata_lanes=METADATA_LANES,
                metadata_used_mib=used if fits else None, metadata_need_lanes=len(used))


def fc_metadata_layout(profiles, *, queued=False, shared=True):
    """Byte-addressed VM extents and lane high-water marks rounded up to MiB."""
    slots, used = [], []
    sizes = [sum(e2_lanes.metadata_sizes(v['mib'], shared)) for v in profiles]
    for size in sizes:
        for lane, end in enumerate(used):
            if end + size <= e2_lanes.LANE:
                break
        else:
            lane = len(used)
            used.append(0)
        slots.append((lane, used[lane], size))
        used[lane] += size
    if queued and len(used) > METADATA_LANES:
        groups = {}
        for vm, (profile, size) in enumerate(zip(profiles, sizes)):
            key = profile.get('group') or vm
            groups[key] = groups.get(key, 0) + size
        if max(groups.values()) <= e2_lanes.LANE:
            # Empty logical slots hold no metadata. Scrub the whole lease lane.
            return [], [2048]
    return slots, [(end + (1 << 20) - 1) >> 20 for end in used]


def fc_dram_limit(guest_mib, count):
    guest_mib = round(guest_mib, 3)
    return dict(pool_mib=0, guest_mib=guest_mib, overhead_mib=64*count,
                dram_mib=math.ceil(guest_mib) + 64*count)


# Medians at READY on the physical fleet (MiB). The node 1 memmap is
# already resident at READY, so only the residual is additive to its charge.
FC_BOOT_MIB = dict(coding=255, rl=26, desktop=779, browser=61, terminal=40, android=845)


HEAVY_RSS_MIB = dict(coding=1957, rl=1125, desktop=3419, browser=1324, terminal=768, android=3624)


def fc_pool_charge(v):
    memmap = v['n1'] / 64
    if v.get('fixed_ratio'):
        return memmap + 32
    return v['expected_mib'] + memmap + max(32, FC_BOOT_MIB[v['kind']] - memmap)


def fc_resident_charge(v):
    if v['tier'] == 'dram':
        return v['expected_mib'] + v['mib'] / 64
    return v['node0_mean_mib']


def fc_worker_overhead(profiles, live, receiver):
    def charge(v):
        return 64 + math.ceil(v['mib']/1024) + math.ceil(v['n0']/512)
    if receiver == 'standby':
        return sum(map(charge, profiles))
    total = sum(map(charge, live))
    if receiver.startswith('pool:'):
        shapes = {(v.get('vcpus', 2), v['mib'], v['n0'], bool(v.get('rootfs'))):v for v in profiles}
        total += int(receiver.split(':')[1]) * sum(map(charge, shapes.values()))
    return total


def fc_mixed_admission(profiles, boot_jobs, template_images=None, receiver='standby', hosts=('A', 'B')):
    """Budget startup on each physical host for its owners and receiver mode."""
    pool = [v for v in profiles if v['tier'] == 'pool']
    images = {id(v): template_images[i] for i, v in enumerate(profiles)
              if template_images is not None and i in template_images}
    limits = []
    for host in hosts:
        live = [v for v in profiles if v['owner'] == host]
        local_pool = [v for v in live if v['tier'] == 'pool']
        guest = math.fsum(fc_resident_charge(v) for v in live)
        if template_images is None:
            # Cold boot can create an owner or a standby on this host.
            candidates = pool if receiver == 'standby' else local_pool
            startup = sorted((v['n0'] for v in candidates), reverse=True)
            standby = sorted((FC_BOOT_MIB[v['kind']] for v in pool if v['owner'] != host), reverse=True)
            boot_pool = sum(standby[:boot_jobs]) if receiver == 'standby' else 0
            resident = math.fsum(fc_pool_charge(v) for v in local_pool)
        else:
            # Only owners fill an image. Restored standbys start with empty RAM.
            startup = sorted((math.ceil(images[id(v)]['image_bytes'] / (1<<20))
                              for v in live if id(v) in images), reverse=True)
            boot_pool = 0
            resident = math.fsum(max(fc_pool_charge(v), images[id(v)]['node1_pages']/256)
                                 for v in local_pool)
        mapper_fc = fc_worker_overhead(pool, local_pool, receiver)
        overhead = 64 * (len(live) - len(local_pool)) + mapper_fc + sum(startup[:boot_jobs])
        # Keep space for a full node 0 transfer.
        staging = max((v['n0'] for v in pool), default=0) if len(hosts) > 1 else 0
        headroom = max(boot_pool, staging)
        need = math.ceil(resident + headroom)
        limits.append(dict(guest_mib=round(guest, 3), overhead_mib=overhead, dram_mib=math.ceil(guest)+overhead,
                           resident_pool_mib=round(resident, 3), boot_extra_mib=boot_pool,
                           staging_mib=staging, boot_pool_mib=need, pool_mib=need))
    return limits


def fc_tier(profile, memory):
    return profile.get('tier', 'dram' if memory == 'dram' else 'pool')


def fc_admission(profiles, stage, boot_jobs=1, *, expected=False, template_images=None, receiver='standby'):
    """MiB per physical host. Standby boots sequentially and releases its data."""
    if stage in ('merge','guest'):
        # Both standalone guest nodes are backed by ordinary host node 0 RAM.
        overhead=64*len(profiles)
        return [dict(pool_mib=0,dram_mib=sum(v['mib'] for v in profiles)+overhead,overhead_mib=overhead)]
    two = stage == 'two-host'
    split = (len(profiles)+1)//2
    sides = [[v for i,v in enumerate(profiles) if v.get('owner','A' if i<split else 'B')==h]
             for h in ('A','B')] if two else [profiles]
    paired = two or stage in ('method1','method2')
    workers = profiles if two or not paired else profiles*2
    # Private FC/VM allowance plus dense mapper table and node 0 page pointers.
    limits = []
    for i, live in enumerate(sides):
        overhead = fc_worker_overhead(workers, live, receiver)
        standby = []
        if receiver == 'standby' and paired:
            standby = sides[1-i] if two else live
        if template_images is not None:
            limits.append(fc_start.image_reservations(profiles, live, template_images, boot_jobs, overhead, paired, expected))
            continue
        if expected:
            # A disposable standby has no workload. Reserve 512 MiB per concurrent
            # first-touch boot on each host, bounded by the virtual node 1 size.
            slow = round(math.fsum(max(0, v['expected_mib'] - v['n0']) for v in live), 3)
            transient = sum(sorted((min(512, v['n1']) for v in (profiles if receiver=='standby' else live)), reverse=True)[:boot_jobs])
        else:
            slow = sum(v['mib']-v['n0'] for v in live)
            transient = sum(sorted((v['mib']-v['n0'] for v in standby),reverse=True)[:boot_jobs])
        staging = max((v['n0'] for v in profiles),default=0) if paired else 0
        pool = math.ceil(slow) + max(staging,transient)
        dram = overhead + sum(v['n0'] for v in live) + sum(sorted((v['n0'] for v in standby),reverse=True)[:boot_jobs])
        limits.append(dict(pool_mib=pool,dram_mib=dram,overhead_mib=overhead))
        if (two or expected) and any('owner' in v for v in profiles):
            limits[-1]['boot_pool_mib'] = math.ceil(slow + transient)
        if expected:
            limits[-1].update(guest_mib=sum(v['n0'] for v in live), spill_mib=slow, boot_extra_mib=transient)
    return limits


def fc_budget_spec(value):
    if re.fullmatch(r'auto(?::[0-9]+)?', value):
        return value
    if re.fullmatch(r'[0-9]+', value) and int(value) > 0:
        return int(value)
    raise argparse.ArgumentTypeError('expected a positive MiB total or auto[:RESERVE_MIB]')


def fc_host_memory(role, node):
    path = f'/sys/devices/system/node/node{node}/meminfo'
    if role == 'A':
        info = Path(path).read_text()
    else:
        ssh = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'bud04', 'cat', path]
        if os.geteuid() == 0:
            ssh[:0] = ['runuser', '-u', 'ijkim', '--']
        info = subprocess.check_output(ssh, text=True)
    return {fields[2].rstrip(':'): int(fields[3]) for fields in map(str.split, info.splitlines())}


def fc_budget_plan(spec, per_vm, count, overhead, node, meminfo):
    row = dict(vm_count=count, overhead_mib=overhead)
    if meminfo is not None:
        total = meminfo['MemTotal'] // 1024
        clean = max(0, meminfo['Inactive(file)'] - sum(meminfo.get(k, 0) for k in ('Dirty', 'Writeback', 'Shmem')))
        available = (meminfo['MemFree'] + clean) // 1024
        row.update(node=node, node_total_mib=total, node_free_kib=meminfo['MemFree'],
                   clean_inactive_kib=clean, non_vm_used_mib=total-available, node_available_mib=available)
    if isinstance(spec, str):
        _, _, override = spec.partition(':')
        reserve = int(override) if override else row['non_vm_used_mib'] + overhead
        return dict(row, mode='auto', reserve_mib=reserve, reserve_override_mib=int(override) if override else None,
                    budget_mib=total-reserve)
    if spec is not None:
        return dict(row, mode='total', budget_mib=spec)
    return dict(row, mode='per-vm' if per_vm else 'off', per_vm_mib=per_vm, budget_mib=per_vm*count)


def fc_existing_dir(path):
    path = path.resolve()
    while not path.is_dir():
        path = path.parent
    return path


def fc_budget_startup(limit, profiles, images, boot_jobs, overhead):
    # Shared-budget guests restore the populated image, not the entire virtual
    # node 0. The clone buffer can coexist with the new DRAM homes.
    node0 = math.ceil(math.fsum(image.get('node0_pages', min(profiles[i]['n0'] * 256,
                                                            image['image_bytes'] / 4096)) / 256
                               for i, image in images.items()))
    node1 = math.ceil(math.fsum(image['node1_pages'] / 256 for image in images.values()))
    buffers = sum(sorted((math.ceil(image['image_bytes'] / (1<<20)) for image in images.values()),
                         reverse=True)[:boot_jobs])
    node0 += math.ceil(math.fsum(v.get('prime_mib', 0) for v in profiles))
    return dict(limit, virtual_dram_mib=limit['dram_mib'], startup_guest_mib=node0,
                overhead_mib=overhead+buffers, template_image_mib=buffers, boot_pool_mib=node1,
                dram_mib=node0+buffers+overhead)


def fc_capacity_plan(profiles, images, dram_mib, cxl_mib, disk_mib, template_mib=0, pool_reserve_mib=0):
    """Pack steady-state RSS estimates, with the saved template as a floor."""
    expected = [math.ceil(max(v['expected_mib'],
                              images[i]['image_bytes'] / (1<<20))) for i, v in enumerate(profiles)]
    memory_left = dram_mib + max(0, cxl_mib-pool_reserve_mib)
    disk_slots = []
    for vm, size in enumerate(expected):
        if size <= memory_left:
            memory_left -= size
        else:
            disk_slots.append(vm)
    # Disk images pack resident pages without per-page headers. Allow one
    # MiB per spilled VM for its state and extent list. Startup is checked separately.
    disk_need = sum(expected[vm] + 1 for vm in disk_slots)
    return dict(vm_count=len(profiles), expected_mib_by_vm=expected, expected_mib=sum(expected), dram_mib=dram_mib,
                cxl_mib=cxl_mib, pool_reserve_mib=pool_reserve_mib, disk_free_mib=disk_mib,
                cold_template_mib=template_mib, disk_image_mib=disk_need, disk_vm_slots=disk_slots,
                fits=disk_need+template_mib<=disk_mib)


def fc_capacity_limits(a, images, cxl_mib):
    disk = fc_existing_dir(a.out)
    fs = os.statvfs(disk)
    disk_mib = fs.f_bavail * fs.f_frsize // (1<<20)
    template_mib = 0
    if disk.stat().st_dev == fc_existing_dir(a.templates).stat().st_dev:
        start = fc_start.start_module()
        cold = {start.shape_key(a.profiles[vm], a): image['image_bytes'] for vm, image in images.items()
                if image.get('estimated')}
        template_mib = math.ceil(sum(cold.values()) / (1<<20))
    budget = a.budget_plan['A']
    dram = min(budget['budget_mib'], max(0, budget['node_available_mib']-budget['overhead_mib']))
    return dict(fc_capacity_plan(a.profiles, images, dram, cxl_mib, disk_mib, template_mib,
                                 getattr(a, 'pool_reserve_mib', 0)), image_dir=str(a.out/'snap'))


def fc_capacity_error(plan):
    needed = plan['disk_image_mib'] + plan['cold_template_mib']
    return (f"{plan['vm_count']} VMs need {needed} MiB for images with "
            f"{plan['dram_mib']} MiB DRAM and {plan['cxl_mib']} MiB CXL, "
            f"only {plan['disk_free_mib']} MiB free at {plan['image_dir']}")


HEAVY_RULE = re.compile(r'\b(?:go\s+(?:test|build)|cargo\s+(?:build|test)|mvnw?|gradlew?|pytest|phpunit|rspec|'
                        r'rake\s+(?:test|spec)|composer\s+(?:install|update|dump-autoload)|make|ninja|ant|'
                        r'npm\s+(?:test|run\s+(?:build|test\S*)))\b')


class CommandHistory:
    """Online per-command CPU history. Nothing is trained offline; unseen commands fall back."""

    def __init__(self, rule_cpu_s):
        self.rule_cpu_s = rule_cpu_s
        self.same, self.family = {}, {}
        self.lock = threading.Lock()

    @staticmethod
    def keys(spec, command):
        name = spec.get('name') or spec.get('kind') or ''
        group = name.rsplit('-', 1)[0] if spec.get('kind') in ('coding', 'rl', None) else spec.get('kind')
        text = ' '.join(command.split())
        if text.startswith('/e2-replay/'):  # recorded-load VMs: key by the series, not the block range
            text = ' '.join(text.split()[:2])
        return (group, text[:200]), (group, ' '.join(text.split()[:2]))

    def predict(self, spec, command):
        same, family = self.keys(spec, command)
        with self.lock:
            for source, table, key in (('same', self.same, same), ('family', self.family, family)):
                if table.get(key):
                    seen = table[key]
                    return sum(seen) / len(seen), source
        if HEAVY_RULE.search(command):
            return self.rule_cpu_s, 'rule'
        return 0.0, 'none'

    def observe(self, spec, command, cpu_s):
        same, family = self.keys(spec, command)
        with self.lock:
            for table, key in ((self.same, same), (self.family, family)):
                seen = table.setdefault(key, [])
                seen.append(cpu_s)
                del seen[:-8]  # recent executions only


def fc_place(current, heavy, active, free, reserved, handoff_pages):
    # Only current observations and the worst-case capacity of this VM are used.
    if not heavy or free[current] - reserved[current] < handoff_pages:
        return current
    candidates = [h for h in active if h == current or free[h] - reserved[h] >= handoff_pages]
    return min(candidates,key=lambda h:(active[h], h != current, -(free[h]-reserved[h])))


def fc_options(argv):
    p = argparse.ArgumentParser(prog='experiment.py fc-e2',allow_abbrev=False)
    p.add_argument('--handoff-link',choices=('direct','controller'),default='direct',
                   help='two-host packet path (the controller always coordinates PRE)')
    p.add_argument('--handoff-address-a',default='143.248.188.122',help='direct link address on host A')
    p.add_argument('--handoff-address-b',default='143.248.188.22',help='direct link address on host B')
    fc_start.add_options(p)
    p.set_defaults(templates=None)
    p.add_argument('--sessions', choices=('once','steady'), default='once')
    p.add_argument('--duration', type=float)
    p.add_argument('--templates-only', action='store_true')
    p.add_argument('--stage',choices=['merge','guest','pool','method1','method2','two-host'],required=True)
    p.add_argument('--one-host',action='store_true',help='Run the fleet stage on host A alone')
    p.add_argument('--bundle',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--peer-bundle',type=Path)
    p.add_argument('--peer-out',type=Path)
    p.add_argument('--vms',type=int)
    p.add_argument('--boot-jobs',type=int,help='maximum concurrent VM pairs during boot (default 1)')
    p.add_argument('--mib',type=int,default=512)
    p.add_argument('--n0',type=int)
    p.add_argument('--pool-mib',type=int)
    p.add_argument('--data-mib',type=int,help='shrink the CXL data share of a one-host pool manifest')
    p.add_argument('--pool-reserve-mib',type=int,default=1024,help='free CXL headroom to keep at admission (0 disables the guard)')
    p.add_argument('--memory',choices=('e2','dram'),default='e2')
    p.add_argument('--dram-budget-gib',type=float,help='Maximum guest RAM per host in DRAM mode')
    caps = p.add_mutually_exclusive_group()
    caps.add_argument('--dram-budget-per-vm-mib',type=int,default=0,
                      help='Shared node-0 DRAM budget in MiB per VM slot (0 disables budgeting)')
    caps.add_argument('--dram-budget-mib',dest='dram_budget_spec',type=fc_budget_spec,
                      help='Shared node-0 MiB per host, or auto[:RESERVE_MIB] for node total minus reserve')
    p.add_argument('--admission',choices=('startup', 'capacity'),default='startup',
                   help='capacity admits a steady pool fleet using expected RSS and DRAM, CXL and image disk space')
    p.add_argument('--dram-overcommit', action='store_true',
                   help='use the main bundle material RSS p75 for DRAM admission and first-touch memfd RAM')
    p.add_argument('--idle-seconds',type=float,default=5)
    p.add_argument('--io-engine',choices=('Async','Sync'),default='Async')
    p.add_argument('--method',type=int,choices=(1,2))
    p.add_argument('--engine',choices=('cpu','dsa'),default='dsa')
    for name in ('noscan','batch-promotion','remote-memmap','tuned'):
        p.add_argument('--'+name,action='store_true')
    p.add_argument('--numa-fast',action='store_true',help='guest NUMA balancing scans sooner and more often (scan delay and minimum period 100 ms)')
    p.add_argument('--trace',type=Path)
    p.add_argument('--command-timeout',type=int,default=300,help='Seconds allowed for one guest command and its demote')
    p.add_argument('--policy',choices=('least-active','static','overload','alternate','adaptive'),default=None,
                   help='two-host placement at heavy commands: least-active = host with fewer running commands; '
                        'overload = move only if running heavy vCPUs exceed --host-cores and the peer has room; '
                        'static = never; alternate = force a hand-off at each heavy command (stress); '
                        'adaptive = measured overload + history-predicted heavy command (see --heavy-cpu-s etc.)')
    p.add_argument('--host-cores',type=int,help='physical cores per host for --policy overload')
    p.add_argument('--pool-overcommit',action='store_true',
                   help='allow --pool-mib below the worst-case sum; slots are allocated on first touch')
    p.add_argument('--allow-diverged',action='store_true',
                   help='record a command whose exit code differs from the trace and continue (demote failures stay fatal)')
    p.add_argument('--keep-going',action='store_true',help='finish the other VMs and report every failed VM')
    # adaptive policy: hand off only the VM starting a predicted-heavy command, only when its host is
    # measured to be overloaded now and the peer is not. Prediction = same command's history,
    # then the same command family's history, then the command-string rule (all present information).
    p.add_argument('--heavy-cpu-s',type=float,default=5.0,help='adaptive: predicted command CPU (core-s) that counts as heavy')
    p.add_argument('--src-wait-cores',type=float,default=1.0,help='adaptive: run-queue waiting cores that mean the source is overloaded')
    p.add_argument('--dst-wait-cores',type=float,default=0.25,help='adaptive: the destination must wait less than this')
    p.add_argument('--dst-busy-frac',type=float,default=0.8,help='adaptive: destination busy cores + the VM vCPUs must stay below this share of cores')
    p.add_argument('--move-cooldown-s',type=float,default=60.0,help='adaptive: do not move the same VM again within this many seconds')
    p.add_argument('--tiering', choices=('step','kernel'), help='Legacy spelling for --boundary step or kernel')
    p.add_argument('--boundary', choices=('kernel','step','step-budget','idle-budget','tiers','snapshot-cache','snapshot-direct'),
                   help='VM policy at command end and during waits (default step)')
    p.add_argument('--boundary-t', type=float, default=2, metavar='SECONDS')
    p.add_argument('--snapshot-after-s', type=float, default=0.0, metavar='SECONDS',
                   help='snapshot-* boundaries: suspend only after this many seconds of idle (0 = at every wait start)')
    p.add_argument('--boundary-t2', type=float, default=30, metavar='SECONDS', help='Idle full demotion timer; inf disables it')
    p.add_argument('--tier-disk-s',type=float,default=60,metavar='SECONDS',help='idle time before suspending pool memory to disk (inf disables the timer)')
    p.add_argument('--tier-restore',choices=('cxl','dram'),default='cxl')
    p.add_argument('--promote-after-handoff',action='store_true',
                   help='copy node 0 residual homes back to destination DRAM after arrival (default: keep them on CXL)')
    p.add_argument('--rootfs',help='ext4 filename in each bundle, e.g. swe-{vm}.raw')
    p.add_argument('--describe',action='store_true')
    a = p.parse_args(argv)
    if a.one_host and (a.stage != 'two-host' or a.peer_bundle or a.peer_out):
        p.error('--one-host requires the fleet stage and local paths only')
    a.physical = ('A', 'B') if a.stage == 'two-host' and not a.one_host else ('A',)
    a.admission_stage = 'pool' if a.one_host else a.stage
    if a.tiering and a.boundary and a.tiering != a.boundary:
        p.error('--tiering and --boundary specify different policies')
    a.boundary = a.boundary or a.tiering or 'step'
    a.snapshot = a.boundary in ('snapshot-cache', 'snapshot-direct')
    a.tiering = a.tiering or ('step' if a.boundary in ('step', 'step-budget') else 'kernel')
    if not math.isfinite(a.boundary_t) or a.boundary_t < 0 or not a.boundary_t2 >= a.boundary_t:
        p.error('boundary timers require 0 <= T <= T2 and finite T')
    if not a.tier_disk_s >= 0 or a.pool_reserve_mib < 0:
        p.error('disk timer and pool reserve must be nonnegative')
    if a.boundary == 'tiers' and (a.memory != 'e2' or a.stage not in ('pool', 'method1', 'method2', 'two-host')):
        p.error('tiers requires sparse E2 pool workers')
    if a.dram_budget_per_vm_mib < 0:
        p.error('--dram-budget-per-vm-mib must be nonnegative')
    has_budget = a.dram_budget_per_vm_mib > 0 or a.dram_budget_spec is not None
    if a.snapshot:
        if not a.one_host or a.sessions != 'steady' or not has_budget:
            p.error('snapshot boundaries require one host, steady sessions and a positive DRAM cap')
        # The E2 DRAM reference reserves a minimal node 1 for the pool mapper.
        # Use the same workload and RAM sizes on single-node memfd workers.
        a.memory = 'dram'
        a.dram_overcommit = True
        a.guest_balloon = 'off'  # pv_balloon reporting requires the E2 mapper.
    a.guest_budget = has_budget and not a.snapshot
    if (a.boundary.endswith('-budget') or a.boundary == 'tiers') and not a.guest_budget:
        p.error('budget policies require a positive shared DRAM budget')
    if a.guest_budget and (a.guest_balloon != 'on' or a.memory != 'e2' or a.stage == 'merge'):
        p.error('DRAM budgeting requires pool guests with --guest-balloon on')
    if a.templates is None:
        a.templates = fc_start.start_module().DEFAULT_TEMPLATES
        release = a.bundle/'template-release'
        if release.is_file():
            a.templates = a.templates/release.read_text().strip()
    if a.sessions == 'steady':
        if not a.trace or a.stage != 'two-host' or not a.duration or not math.isfinite(a.duration) or a.duration <= 0:
            p.error('steady sessions need a fleet trace and positive --duration')
        if a.create_at_arrival:
            p.error('all steady slots start together')
        a.start = 'restore'
    elif a.duration is not None:
        p.error('--duration applies to steady sessions')
    if a.templates_only:
        a.start = 'restore'
    if a.one_host or a.memory == 'dram' or a.stage not in ('method1','method2','two-host'):
        if a.receiver.startswith('pool:'):
            p.error('receiver pools need hand-off workers')
        if a.stage != 'two-host':
            a.receiver = 'standby'
    if a.warm_pool < 0 or (a.warm_pool and a.start != 'restore'):
        p.error('warm pool needs restore and a nonnegative count')
    if a.start == 'restore' and a.stage not in ('method1','method2','two-host'):
        p.error('restore needs a hand-off or two-host stage')
    if a.create_at_arrival and (a.start != 'restore' or a.stage != 'two-host' or not a.trace):
        p.error('arrival creation needs a two-host restore trace')
    a.policy = a.policy or ('static' if a.one_host or a.memory=='dram' or a.boundary=='tiers' else 'least-active')
    if a.boundary == 'tiers' and (a.policy != 'static' or a.stage in ('method1', 'method2')):
        p.error('tiers requires static placement so the disk image stays with its VM')
    if a.one_host and a.policy != 'static':
        p.error('--one-host uses static placement')
    if a.memory=='dram' and (a.stage!='two-host' or a.policy!='static'):
        p.error('DRAM requires static placement in the fleet stage')
    if a.dram_budget_gib is not None and (a.memory!='dram' or not math.isfinite(a.dram_budget_gib) or a.dram_budget_gib<0):
        p.error('DRAM budget must be a finite nonnegative number in DRAM mode')
    if a.stage in ('merge','guest'):
        a.engine = 'cpu'  # DRAM smoke runs without a WQ.
    if a.n0 is None:
        a.n0 = 0 if a.stage=='merge' else 192
    if a.command_timeout <= 0:
        p.error('command timeout must be positive')
    source = a.trace.read_bytes() if a.trace else None
    data = json.loads(source) if source is not None else None
    a.steady = data.get('steady') if isinstance(data,dict) else None
    if a.sessions=='steady' and not a.steady:
        p.error('generate the session library with bundle2fc.py --sessions steady')
    # Finite workload: slots start empty and take released sessions while memory allows.
    a.queue = bool(a.sessions=='steady' and a.steady.get('queue'))
    a.deadline = None
    a.swe = isinstance(data,dict)
    a.expected_bundle = a.swe and data.get('format') == 'fc-e2-bundle-v3'
    a.main_bundle = a.expected_bundle or (a.swe and data.get('format')=='fc-e2-bundle-v2')
    if a.admission == 'capacity' and not (a.one_host and a.sessions == 'steady' and a.guest_budget and a.expected_bundle):
        p.error('capacity admission requires a one-host steady pool manifest and shared DRAM budget')
    if a.admission == 'capacity':
        a.pool_overcommit = True
    if a.dram_overcommit and (a.memory != 'dram' or not a.expected_bundle):
        p.error('--dram-overcommit requires a DRAM manifest with material RSS priors')
    plan = data['admission'] if a.main_bundle else {}
    if a.expected_bundle and a.memory == 'e2':
        # The data grants in recorded traces are workload inputs. Metadata
        # placement is derived from the current layout and receiver topology.
        delta = 2048*(METADATA_LANES-plan['metadata_lanes'])
        plan.update(metadata_lanes=METADATA_LANES, pool_mib=plan['pool_mib']+delta)
    if a.data_mib is not None:
        if (not a.one_host or a.memory != 'e2' or plan.get('memory') != 'e2' or
                not 0 < a.data_mib <= plan['data_mib'] or a.data_mib % 2048):
            p.error('--data-mib requires a one-host pool manifest and a data share in 2048 MiB lanes')
        plan.update(data_mib=a.data_mib, pool_mib=a.data_mib+2048*plan['metadata_lanes'],
                    initial_pool_mib={'A': a.data_mib, 'B': 0})
    if a.snapshot and (not a.expected_bundle or
                       (plan['memory'] == 'e2' and plan.get('pool_select') != 'fixed:1.00')):
        p.error('snapshot boundaries require the DRAM reference manifest')
    # For the local DRAM reference, reuse the fleet workload and RAM sizes with one NUMA node per guest.
    dram_reference = a.one_host and a.expected_bundle and a.memory == 'dram' and plan['memory'] == 'e2'
    a.mixed = 'pool_select' in plan and not dram_reference
    a.bundle_plan=plan
    if a.main_bundle:
        plan.update(seed=data['seed'], manifest=a.trace.name)
    if a.host_cores is None: a.host_cores=plan.get('host_cores',8)
    if a.host_cores<1: p.error('host cores must be positive')
    if a.boot_jobs is None: a.boot_jobs=plan.get('boot_jobs',1)
    if not 1<=a.boot_jobs<=32 or (a.start=='boot' and a.boot_jobs>plan.get('boot_jobs',32)):
        p.error('boot limit exceeds planned headroom')
    if a.main_bundle and plan['memory'] != a.memory and not dram_reference:
        p.error('manifest and runner memory mode differ')
    if a.create_at_arrival and not a.swe:
        p.error('arrival creation requires session start_s in a session trace')
    if a.swe:
        if data.get('format') not in ('fc-e2-swe-v1','fc-e2-bundle-v2','fc-e2-bundle-v3') or not isinstance(data.get('vms'),list):
            p.error('unknown SWE trace format')
        if a.stage!='two-host' or a.rootfs or a.vms not in (None,len(data['vms'])):
            p.error('SWE trace supplies the VM count and rootfs for the two-host stage')
        a.vms = len(data['vms'])
    if a.vms is None:
        a.vms = {'pool':2,'two-host':16}.get(a.stage,1)
    if not 1 <= a.vms <= (512 if a.main_bundle else 64) or (len(a.physical)==2 and (a.vms<2 or not a.peer_bundle or not a.peer_out)):
        p.error('two hosts require peer paths and at least two VMs')
    if a.stage in ('merge','guest') and a.vms!=1:
        p.error('standalone smoke uses one VM')
    method = 2 if a.stage=='method2' else 1
    if a.method and a.stage!='two-host' and a.method!=method:
        p.error('method conflicts with the smoke stage')
    a.method = a.method or method
    if not math.isfinite(a.idle_seconds) or a.idle_seconds < 0:
        p.error('idle sample must be finite and nonnegative')
    a.profiles = data['vms'] if a.swe else [
        dict(mib=a.mib,n0=a.n0,rootfs=a.rootfs.format(vm=i) if a.rootfs else None)
        for i in range(a.vms)]
    if a.one_host and any(v.get('owner', 'A') != 'A' for v in a.profiles):
        p.error('--one-host requires all VM slots on host A')
    if dram_reference:
        a.profiles = [dict(v, n0=v['mib'], n1=0, tier='dram') for v in a.profiles]
    for v in a.profiles:
        mib,n0 = v['mib'],v['n0']
        tier = fc_tier(v, a.memory)
        if a.admission == 'capacity' and tier != 'pool':
            p.error('capacity admission requires all VMs to be pool guests')
        if a.mixed and v.get('tier') not in ('pool', 'dram'):
            p.error('mixed manifest requires a tier on each VM')
        if not a.mixed and tier != ('dram' if a.memory == 'dram' else 'pool'):
            p.error('VM tier differs from fleet mode')
        legacy=a.stage=='merge' and n0==0
        if not 128<=mib<=16384 or mib%2 or (tier=='pool' and ((not legacy and not 4<=n0<mib) or n0%2 or mib-n0<128)):
            p.error('guest needs aligned NUMA regions with >=128 MiB on node 1, <=16 GiB total')
        if a.main_bundle and (v.get('owner') not in ('A','B') or type(v.get('vcpus'))!=int or not 1<=v['vcpus']<=8
                              or not math.isfinite(v['start_s']) or v['start_s']<0):
            p.error('invalid bundle owner, vCPU count or start offset')
        if a.expected_bundle:
            u = v.get('expected_mib')
            if (type(u) not in (int, float) or not math.isfinite(u) or u <= 0 or
                u != plan['tier_rss_p75_mib'].get(v['kind']) or v['n1'] != mib - n0):
                p.error('invalid material RSS prior or guest NUMA shape')
            cap = plan['node0_cap_mib'][v['kind']]
            # node0_per_vm: node 0 sized per VM (e.g. from its working set); the kind cap is the largest
            if n0 != (mib if tier=='dram' else min(cap, mib-128)) and not (plan.get('node0_per_vm') and tier=='pool' and n0 <= cap):
                p.error('guest node 0 differs from the material cap')
        recorded = a.main_bundle and v['kind'] in ('desktop','browser','android')
        if a.swe and ((not v.get('rootfs') and not recorded) or not v.get('argv') or not Path(v['cwd']).is_absolute()):
            p.error('SWE session requires an ext4 image, cwd and interpreter')
    split=(a.vms+1)//2
    a.skipped={}
    a.admitted=[]
    a.initial_owner={}
    guest_mib=[0,0]
    counts=[0,0]
    physical = a.physical
    for vm,profile in enumerate(a.profiles):
        role = profile.get('owner', 'B' if vm >= split else 'A') if len(physical) == 2 else 'A'
        side = physical.index(role)
        charge = profile['expected_mib'] if a.dram_overcommit else profile['mib']
        if a.dram_budget_gib is not None and guest_mib[side]+charge > a.dram_budget_gib*1024:
            if a.sessions == 'steady':
                p.error(f'steady requires all {a.vms} slots; host {role} exceeds --dram-budget-gib at slot {vm}')
            a.skipped[vm]=dict(host=role,mib=profile['mib'],admitted_mib=guest_mib[side],reason='dram_budget')
        else:
            a.admitted.append(vm)
            a.initial_owner[vm] = role
            guest_mib[side]=round(guest_mib[side]+charge, 3)
            counts[side]+=1
    a.budget_plan = {}
    a.dram_budget_mib = {}
    a.capacity_plan = None
    node = int(os.environ.get('E2_HOST_NODE', '0'))
    for side, role in enumerate(physical):
        live = [a.profiles[vm] for vm, host in a.initial_owner.items() if host == role]
        if a.memory == 'dram':
            overhead = fc_dram_limit(0, len(live))['overhead_mib']
        else:
            pool = [v for v in a.profiles if fc_tier(v, a.memory) == 'pool']
            local = [v for v in live if fc_tier(v, a.memory) == 'pool']
            workers = pool*2 if a.admission_stage in ('method1', 'method2') else pool
            overhead = fc_worker_overhead(workers, local, a.receiver) + 64*(len(live)-len(local))
        info = fc_host_memory(role, node) if isinstance(a.dram_budget_spec, str) or a.admission == 'capacity' else None
        budget = fc_budget_plan(a.dram_budget_spec, a.dram_budget_per_vm_mib, counts[side], overhead, node, info)
        if has_budget and budget['budget_mib'] <= 0:
            p.error(f'host {role} has no positive DRAM budget: {budget}')
        a.budget_plan[role] = budget
        a.dram_budget_mib[role] = budget['budget_mib']
    images={a.profiles[v]['rootfs'] for v in a.admitted if a.profiles[v].get('rootfs')}
    for name in images:
        if Path(name).name != name or not (a.bundle/name).is_file():
            p.error(f'rootfs missing from bundle: {name}')
    a.commands=[] if a.queue and not data['commands'] else fc_trace(data['commands'] if a.swe else data,a.vms,a.swe)
    if a.memory=='dram':
        a.limits=[fc_dram_limit(guest_mib[i], counts[i]) for i in range(len(physical))]
        budget_field = 'guest_mib' if a.expected_bundle else 'dram_mib'
        if a.main_bundle and not a.queue and (a.skipped or any(l[budget_field]>plan['dram_mib_per_host'] for l in a.limits)):
            p.error('complete mixed fleet exceeds DRAM budget (use --dram-overcommit for material RSS p75)')
        a.pool_mib=a.pool_need_mib=0
        return a
    template_images = fc_start.cached_images(a) if a.start=='restore' else None
    pool_ids = [vm for vm, v in enumerate(a.profiles) if fc_tier(v, a.memory) == 'pool']
    pool_profiles = [a.profiles[vm] for vm in pool_ids]
    if a.mixed:
        a.limits = fc_mixed_admission(a.profiles, a.boot_jobs, template_images, a.receiver, physical)
    else:
        a.limits = fc_admission(a.profiles,a.admission_stage,a.boot_jobs,expected=a.expected_bundle,template_images=template_images,receiver=a.receiver)
    if a.guest_budget and a.one_host and template_images is not None:
        a.limits[0] = fc_budget_startup(a.limits[0], a.profiles, template_images, a.boot_jobs,
                                       a.budget_plan['A']['overhead_mib'])
    pool_images = {i: template_images[vm] for i, vm in enumerate(pool_ids)} if template_images is not None else None
    strict = fc_admission(pool_profiles, a.admission_stage, a.boot_jobs, template_images=pool_images, receiver=a.receiver) if a.expected_bundle else a.limits
    need = max(l['pool_mib'] for l in strict) * len(strict)
    if a.main_bundle and plan['memory']=='e2':
        if a.pool_mib not in (None,plan['data_mib']): p.error('pool size differs from the planned data lanes')
        a.pool_mib=plan['data_mib']
        grants=plan['initial_pool_mib']
        if a.expected_bundle:
            slots, used = fc_metadata_layout(pool_profiles, queued=a.queue, shared=not a.one_host)
            if len(used) > METADATA_LANES:
                p.error(f'{len(pool_profiles)} pool VMs need {len(used)} metadata lanes; only {METADATA_LANES} lane holds metadata')
            plan.update(metadata_used_mib=used, metadata_need_lanes=len(used))
            for v, slot in zip(pool_profiles, slots):
                v['meta_slot'] = slot
            if used and not slots:
                if a.warm_pool:
                    p.error('metadata leases are assigned at session admission; use --warm-pool 0')
                a.metadata_lane = e2_lanes.MetadataLane()
                for v in pool_profiles:
                    v['meta_bytes'] = sum(e2_lanes.metadata_sizes(v['mib'], shared=not a.one_host))
            lanes = len(used)
        else:
            lanes = (a.vms+24)//25
        window_mib = a.pool_mib if a.one_host and not a.expected_bundle else plan['pool_mib']
        valid_grants = (grants.get('A') == a.pool_mib and grants.get('B', 0) == 0
                        if a.one_host else set(grants) == {'A', 'B'})
        if (plan['metadata_lanes']!=lanes or plan['pool_mib']!=a.pool_mib+2048*lanes or
                window_mib>65536 or a.pool_mib%2048 or not valid_grants):
            p.error('invalid data or metadata lane geometry')
        budget_field = 'guest_mib' if a.expected_bundle and not a.mixed else 'dram_mib'
        if sum(grants.values())!=a.pool_mib or any(not a.queue and a.admission == 'startup' and l[budget_field]>plan['dram_mib_per_host'] or
                (a.start=='boot' and l['boot_pool_mib']>grants[h]) for h,l in zip(a.physical,a.limits)):
            p.error('bundle exceeds startup budget')
        if a.expected_bundle:
            need = sum(l['pool_mib'] for l in strict)
            if not a.pool_overcommit and any(l['pool_mib'] > grants[h] for h,l in zip(physical, strict)):
                p.error('nominal node 1 and staging exceed a host pool grant; use --pool-overcommit for first touch')
        else:
            a.pool_overcommit=True  # v2 bundles implicitly opted in
    if a.pool_mib is None:
        a.pool_mib=max(2048,(need+3)//4*4)
    a.pool_need_mib=need
    if a.pool_mib<=0 or a.pool_mib%4 or a.pool_mib>1<<20 or (a.pool_mib<need and not a.pool_overcommit):
        p.error(f'pool needs at least {need} MiB including staged node 0 and standby boot; use --pool-overcommit for first touch')
    if a.admission == 'capacity':
        a.capacity_plan = fc_capacity_limits(a, template_images, grants['A'])
        if a.describe and not a.capacity_plan['fits']:
            p.error(fc_capacity_error(a.capacity_plan))
    return a


def fc_replay(a, hosts, owner, dram_budget, failures, call, handoff, record, vm_error, create_session=None, destroy_session=None):
    """Replay arrivals against live guests. The transport owns boot and state transfer."""
    steady = getattr(a, 'sessions', 'once') == 'steady'
    def expired():
        return steady and time.monotonic() >= a.deadline
    families = {}
    for vm in owner:
        group = a.profiles[vm].get('group')
        if steady and group:
            families.setdefault(group, []).append(vm)
    grouped = {vm for members in families.values() if len(members)>1 for vm in members}
    physical = list(hosts)
    trace = a.commands
    active={p:0 for p in physical}
    heavy_active={p:0 for p in physical}  # vCPUs claimed by dispatched heavy commands
    moving={p:0 for p in physical}  # adaptive: hand-offs in flight per source host
    last_move={}
    history=CommandHistory(rule_cpu_s=a.heavy_cpu_s)
    reserved={p:0 for p in physical}
    def resident(vm):
        v = a.profiles[vm]
        return fc_resident_charge(v) if a.mixed else v['n0']
    committed={p:sum(resident(v) for v,h in owner.items() if h==p) for p in physical}
    capacity_lock=threading.Lock()
    command_lock=threading.Lock()
    start=time.monotonic()
    a.replay_clock = start
    messages=Queue()
    boundary = getattr(a, 'boundary', a.tiering)
    snapshot = getattr(a, 'snapshot', False)
    suspended_late = {}
    snap_lock = threading.Lock()
    idle = {}          # resident VMs between commands: vm -> (ended_s, next due_s)
    suspending = set()

    def suspend_once(vm, cause, due):
        with snap_lock:
            # Claim the VM only while it is still idle. execute() pops idle[vm] before it waits for
            # `suspending`, so a suspend picked earlier cannot close a VM whose next command started.
            if vm not in idle or vm in suspended_late or vm in suspending:
                return
            idle.pop(vm)
            suspending.add(vm)
        try:
            suspended_late[vm] = snapshot_boundary(vm, 'suspend', cause, due)
        finally:
            with snap_lock:
                suspending.discard(vm)

    def pressure():
        # Keep-alive under the same DRAM cap: when charged DRAM exceeds the cap, suspend the
        # longest-idle resident VMs (a present-state rule), one 1 s sample at a time.
        seen = None
        while getattr(a, 'deadline', None) is None or not expired():  # the deadline is set at steady start
            time.sleep(.2)
            row = LATEST_RESOURCE.get('A')
            if not row or row['s'] == seen or not row.get('dram_cap_bytes'):
                continue
            seen = row['s']
            over = row['charged_dram_bytes'] - row['dram_cap_bytes']
            if over <= 0:
                continue
            vms = row.get('vms') or {}
            with snap_lock:
                order = sorted((ended, vm, due) for vm, (ended, due) in idle.items()
                               if vm not in suspended_late and vm not in suspending)
            picks = []
            for ended, vm, due in order:
                if over <= 0:
                    break
                picks.append((vm, due))
                over -= (vms.get(f'vm-{vm}') or {}).get('dram_bytes', 512 << 20)
            if picks:
                record('pressure', over_bytes=row['charged_dram_bytes']-row['dram_cap_bytes'], vms=[vm for vm, _ in picks])
            threads = [threading.Thread(target=suspend_once, args=(vm, 'pressure', due), daemon=True) for vm, due in picks]
            for t in threads: t.start()
            for t in threads: t.join()

    if snapshot and getattr(a, 'snapshot_after_s', 0.0) > 0:
        threading.Thread(target=pressure, daemon=True, name='snap-pressure').start()
    tier_late = {}

    def disk_tier(vm):
        return boundary == 'tiers' and fc_tier(a.profiles[vm], a.memory) == 'pool'

    def wait_until(when):
        time.sleep(max(0, when-time.monotonic()))
        return True

    def boundaries(vm, ended, due, wait, tail=False):
        if snapshot:
            if due is None:
                if not tail:
                    destroy_session(vm, a.profiles[vm].get('generation', 0))
            elif not expired():
                after = getattr(a, 'snapshot_after_s', 0.0)
                if after <= 0:
                    suspended_late[vm] = snapshot_boundary(vm, 'suspend', 'command-end', due)
                    return
                # Keep-alive: stay resident for `after` s of idle, then snapshot (none if the next command
                # comes first). The pressure thread may suspend it earlier when DRAM is over the cap.
                with snap_lock:
                    idle[vm] = (ended, due)
                when = ended + after
                if due <= when or not wait(start+when) or time.monotonic()-start >= due or expired():
                    return
                suspend_once(vm, 'wait-T', due)
            return
        if fc_tier(a.profiles[vm], a.memory) != 'pool':
            return
        if disk_tier(vm) and not tail and not expired():
            call(owner[vm], vm, 'pool_idle')
        if boundary in ('step', 'step-budget') and not tail:
            ops = [(0, 'command-end', 'all', 3 if boundary == 'step-budget' else 0)]
        elif boundary == 'idle-budget':
            ops = [(a.boundary_t, 'wait-T', 'idle', 3), (a.boundary_t2, 'wait-T2', 'all', 3)]
        elif boundary == 'tiers':
            ops = sorted([(a.boundary_t, 'wait-T', 'idle', 3), (a.boundary_t2, 'wait-T2', 'all', 3),
                          (a.tier_disk_s, 'wait-disk', 'disk-suspend', 0)], key=lambda op: op[0])
        else:
            return
        for delay, cause, action, give_back in ops:
            when = ended + delay
            if cause != 'command-end':
                if not math.isfinite(when) or (due is None and not tail) or (due is not None and due <= when):
                    break
                if not wait(start+when):
                    break
                decided = time.monotonic()
                if due is not None and decided-start >= due:
                    break
            else:
                decided = time.monotonic()
            if expired():
                break
            host = owner[vm]
            issued = time.monotonic()-start
            if action == 'disk-suspend':
                # The host skips the suspend if the next command activated the VM after `decided`.
                stats = call(host, vm, 'pool_suspend', decided=decided)
                if stats:
                    record('boundary', vm=vm, host=host, generation=a.profiles[vm].get('generation', 0),
                           policy=boundary, cause=cause, action=action, started_s=issued, issued_s=issued,
                           finished_s=time.monotonic()-start, wait_so_far_s=max(0, issued-ended),
                           next_due_s=due, late_start_s=0, **stats)
                break
            args = {} if boundary == 'step' else dict(command=f'{action} {int(give_back)}')
            fence = call(host, vm, 'serial', name='demote', command_timeout=a.command_timeout, **args)
            if boundary == 'tiers' and fence is None:
                continue
            finished = time.monotonic()-start
            if fence['rc']:
                raise RuntimeError(f'vm {vm} boundary {cause} failed, rc={fence["rc"]}')
            all_stats, idle_stats = fence.get('demote', {}), fence.get('idle', {})
            if action == 'idle' and not {'demoted','kept'} <= idle_stats.keys():
                raise RuntimeError(f'vm {vm} did not report demote_idle counters')
            stats = fence.get('boundary', {})
            late = max(0, finished-max(issued, due)) if due is not None else None
            if late and boundary == 'tiers':
                tier_late[vm] = tier_late.get(vm, 0) + late
            event = dict(stats)
            event.update(vm=vm, host=host, generation=a.profiles[vm].get('generation', 0),
                         policy=boundary, cause=cause, action=action,
                         started_s=issued, finished_s=finished, wait_so_far_s=max(0, issued-ended),
                         pages_demoted=all_stats.get('migrated', idle_stats.get('demoted', 0)),
                         pages_kept=all_stats.get('remaining', idle_stats.get('kept', 0)),
                         pages_returned=stats.get('pages_returned', 0),
                         guest_wall_ns=stats.get('guest_wall_ns', all_stats.get('wall_ns')),
                         next_due_s=due, late_start_s=late,
                         demote=all_stats, idle=idle_stats)
            record('boundary', **event)
            if boundary == 'step':
                record('demote', vm=vm, host=host, cause='command', **all_stats)

    def snapshot_boundary(vm, action, cause, due):
        source = owner[vm]
        issued = time.monotonic()-start
        stats = call(source, vm, 'snapshot_'+action)
        finished = time.monotonic()-start
        late = max(0, finished-max(issued, due))
        record('boundary', vm=vm, host=source, generation=a.profiles[vm].get('generation', 0),
               action=action, cause=cause, policy=boundary, issued_s=issued, started_s=issued,
               finished_s=finished, next_due_s=due, late_start_s=late, **stats)
        return late

    def release_demand(ticket):
        with capacity_lock:
            if ticket:
                h,vcpus=ticket.pop()
                heavy_active[h]-=vcpus

    def execute(row,due,following=None):
        ticket=[]
        try:
            if expired():
                return
            vm = row['vm']
            late = 0
            if snapshot:
                with snap_lock:
                    idle.pop(vm, None)
                while True:  # a pressure suspend of this VM may still be running
                    with snap_lock:
                        if vm not in suspending:
                            break
                    time.sleep(.01)
            if disk_tier(vm):
                late = tier_late.pop(vm, 0)
                issued = time.monotonic()-start
                stats = call(owner[vm], vm, 'pool_activate')
                if stats:
                    ready = time.monotonic()-start
                    delay = max(0, ready-due-late)
                    record('boundary', vm=vm, host=owner[vm], generation=a.profiles[vm].get('generation', 0),
                           policy=boundary, cause='next-command', action='disk-restore', issued_s=issued,
                           started_s=issued, finished_s=ready, next_due_s=due, late_start_s=delay, **stats)
                    late += delay
            if vm in suspended_late:
                late = suspended_late.pop(vm) + snapshot_boundary(vm, 'restore', 'next-command', due)
            ended = dispatch(row,due,ticket,late)
            if ended is not None and not steady:
                next_due = None
                if following is not None:
                    next_due = ended+following['gap_s'] if a.swe else following['at_s']
                boundaries(row['vm'], ended, next_due, wait_until)
            return ended
        except RuntimeError as err:
            if not (expired() and str(err) == 'session duration elapsed'):
                raise
        finally:
            release_demand(ticket)

    def dispatch(row,due,ticket,boundary_late=0):
        vm=row['vm']
        spec=a.profiles[vm]
        n0=spec['n0']
        source=owner[vm]
        begin,cpu=time.monotonic_ns(),time.thread_time_ns()
        peer='B' if source=='A' else 'A'
        predicted,predicted_from=history.predict(spec,row['command'])
        if a.policy=='adaptive':
            compare=predicted>=a.heavy_cpu_s and len(physical)>1
        else:
            compare=row['heavy'] and len(physical)>1 and a.policy!='static'
        tier = fc_tier(spec, a.memory)
        compare = compare and tier == 'pool' and vm not in grouped
        loads={p:hosts[p].call('load') for p in physical} if compare and a.policy=='adaptive' else {}
        decision=None
        # RPC may sleep behind this VM's mapper lock. Only local decisions
        # and accounting belong in the shared placement critical section.
        free={p:hosts[p].call('free') for p in physical} if compare else {}
        with command_lock:
            running=active.copy()
        dest=source
        with capacity_lock:
            running_heavy=heavy_active.copy()
            vcpus=spec.get('vcpus',2)
            previous_reserved=reserved.copy()
            if compare:
                if a.policy=='adaptive':
                    dest=source
                    vcpus_needed=spec.get('vcpus',2)
                    if loads[source]['wait']<a.src_wait_cores:
                        decision='source_not_overloaded'
                    elif loads[peer]['wait']>=a.dst_wait_cores or loads[peer]['busy']+vcpus_needed>a.dst_busy_frac*a.host_cores:
                        decision='peer_busy'
                    elif time.monotonic()-last_move.get(vm,-1e9)<a.move_cooldown_s:
                        decision='cooldown'
                    elif moving[source]:
                        decision='source_moving'
                    elif free[peer]-reserved[peer]<n0*256:
                        decision='peer_pool'
                    else:
                        dest,decision=peer,'move'
                elif a.policy=='overload':
                    dest=source
                    if (running_heavy[source]+vcpus>a.host_cores and running_heavy[peer]+vcpus<=a.host_cores
                            and free[peer]-reserved[peer]>=n0*256):
                        dest=peer
                elif a.policy=='alternate':
                    if any(free[h]-reserved[h]<n0*256 for h in physical):
                        raise RuntimeError('forced hand-off lacks pool headroom')
                    dest=peer
                else:
                    dest=fc_place(source,True,running,free,reserved,n0*256)
                if dest!=source and not a.queue and committed[dest]+n0>dram_budget[dest]:
                    dest=source
            if row['heavy'] and a.policy=='overload':
                heavy_active[dest]+=vcpus
                ticket.append((dest,vcpus))
            if dest!=source:
                reserved[dest]+=n0*256
                committed[dest]+=n0
                moving[source]+=1
                last_move[vm]=time.monotonic()
        claimed_dest=dest
        try:
            reserve_mib = a.steady.get('dram_reserve_mib', 0) if a.queue else 0
            if dest!=source and (hosts[dest].call('dram')<n0+reserve_mib or not call(source,vm,'reserve')):
                if ticket:
                    with capacity_lock:
                        heavy_active[dest]-=vcpus
                        heavy_active[source]+=vcpus
                        ticket[0]=(source,vcpus)
                dest=source
            if compare and a.policy=='alternate' and dest==source:
                raise RuntimeError('forced hand-off reservation failed')
            decision_ns = time.monotonic_ns()
            record('placement',decision_ns=decision_ns,vm=vm,tier=tier,source=source,dest=dest,active=running,free_pages=free,issued_s=begin/1e9-start,
                   predicted_cpu_s=predicted,predicted_from=predicted_from,loads=loads,decision=decision,
                   reserved_pages=previous_reserved,heavy=row['heavy'],heavy_vcpus=running_heavy,due_s=due,
                   dispatch_s=time.monotonic()-start,decision_wall_ns=time.monotonic_ns()-begin,
                   decision_cpu_ns=time.thread_time_ns()-cpu)
            if dest!=source:
                # A successful source reservation must be consumed or released by teardown.
                if expired():
                    return
                handoff(vm,source,dest,claimed=True)
        finally:
            if claimed_dest!=source:
                with capacity_lock:
                    moving[source]-=1
                    reserved[claimed_dest]-=n0*256
                    # An unacknowledged transfer retains both DRAM budgets
                    # until teardown. A successful receive frees the source.
                    if owner[vm]==claimed_dest:
                        committed[source]-=resident(vm)
                        committed[claimed_dest]-=n0-resident(vm)
                    elif owner[vm]==source:
                        committed[claimed_dest]-=n0
        if expired():
            return
        cmd=row['command']
        if a.swe:
            cmd=fc_guest_command(spec,row)
        op='exec'
        if len(cmd.encode())>576:  # >768 bytes of serial base64
            call(dest,vm,'serial',name='upload',command=cmd,command_timeout=a.command_timeout)
            op,cmd='execfile',''
        if expired():
            return
        with command_lock:
            active[dest]+=1
        try:
            exec_start=time.monotonic()-start
            measured=call(dest,vm,'serial',name=op,command=cmd,command_timeout=a.command_timeout,measure_cpu=True)
            if isinstance(measured,dict) and 'cpu_ns' in measured:
                rc,cmd_cpu_s=measured['result'],measured['cpu_ns']/1e9
            else:  # agents without per-command CPU (older bundles, unit-test fakes)
                rc,cmd_cpu_s=measured,0.0
            ended=time.monotonic()-start
        finally:
            with command_lock:
                active[dest]-=1
            release_demand(ticket)
        history.observe(spec,row['command'],cmd_cpu_s)
        deflate = {}
        if isinstance(rc, dict):
            deflate = rc.get('deflate', {})
            rc = rc['rc']
        if not steady: messages.put(('ended',vm,ended))
        record('command',vm=vm,host=dest,tier=tier,command=row['command'],index=row.get('index'),
               session_id=spec.get('id'),source=row.get('source'),source_index=row.get('source_index'),
               generation=spec.get('generation', 0), due_s=due, started_s=exec_start, finished_s=ended,
               late_start_s=max(0, exec_start-due-boundary_late), exec_s=ended-exec_start, rc=rc, expected_rc=row.get('expected_rc',0),
               **deflate,
               cpu_s=cmd_cpu_s,predicted_cpu_s=predicted,predicted_from=predicted_from)
        expected=row.get('expected_rc',0)
        if (spec.get('kind') in ('desktop','browser','android') and rc) or (spec.get('kind')=='terminal' and rc==254):
            raise RuntimeError(f'vm {vm} guest replay helper failed, rc={rc}')
        if a.allow_diverged and expected is not None and rc!=expected:
            record('diverged',vm=vm,index=row.get('index'),rc=rc,expected_rc=expected)
        elif expected is not None and rc!=expected:
            raise RuntimeError(f'vm {vm} command rc {rc}, expected {expected}')

        return ended

    if steady:
        import fc_steady
        def reassign(members, dest):
            with capacity_lock:
                for vm in members:
                    if owner[vm] is not None:
                        committed[owner[vm]] -= resident(vm)
                    owner[vm] = dest
                    if dest is not None:
                        committed[dest] += resident(vm)
                    last_move.pop(vm, None)
        def start_clock():
            nonlocal start
            start = time.monotonic()
            a.replay_clock = start
            return start
        return fc_steady.replay(a, hosts, owner, start_clock, execute, create_session, destroy_session,
                                reassign, record, HEAVY_RSS_MIB, vm_error, boundaries)

    # Absolute arrivals remain independent. SWE gaps start at the preceding
    # command exit while demotion may still be running on the same guest.
    waiting={vm:deque() for vm in owner}
    successors={}
    previous={}
    ordered = trace if a.swe else sorted(trace, key=lambda row: row['at_s'])
    for row in ordered:
        vm = row['vm']
        if vm in previous:
            successors[id(previous[vm])] = row
        previous[vm] = row
    timed=[]
    serial_number=0
    def schedule(row,due):
        nonlocal serial_number
        heapq.heappush(timed,(due,serial_number,row))
        serial_number+=1
    if create_session is not None:
        for vm in owner:
            schedule(dict(vm=vm, create=True), a.profiles[vm].get('start_s', 0))
    for row in trace:
        if row['vm'] not in owner or row['vm'] in failures:
            continue
        if a.swe:
            waiting[row['vm']].append(row)
        else:
            schedule(row,row['at_s'])
    def next_swe(vm,ended):
        if waiting[vm]:
            row=waiting[vm].popleft()
            schedule(row,ended+row['gap_s'])
    if a.swe:
        for vm in owner:
            next_swe(vm,a.profiles[vm].get('start_s',0))
    ready={vm:deque() for vm in owner}
    busy=set()
    runnable={}
    with ThreadPoolExecutor(max_workers=a.vms) as pool:
        while timed or busy or runnable:
            now=time.monotonic()-start
            while timed and timed[0][0]<=now:
                due,_,row=heapq.heappop(timed)
                vm=row['vm']
                if row.get('create'):
                    busy.add(vm)
                    future = pool.submit(create_session, vm)
                    future.add_done_callback(lambda f,v=vm: messages.put(('done',v,(f,None))))
                    record('session_arrival',vm=vm,due_s=due,actual_s=now)
                    continue
                ready[vm].append((row,due))
                if vm not in busy: runnable[vm]=None
                record('arrival',vm=vm,index=row.get('index'),due_s=due,actual_s=now)
            for vm in runnable:
                busy.add(vm)
                row,due=ready[vm].popleft()
                future=pool.submit(execute,row,due,successors.get(id(row)))
                future.add_done_callback(lambda f,v=vm,i=row.get('index'):messages.put(('done',v,(f,i))))
            runnable.clear()
            timeout=max(0,start+timed[0][0]-time.monotonic()) if timed else None
            if not busy and not timed: break
            try:
                kind,vm,value=messages.get(timeout=timeout)
            except Empty:
                continue
            if kind=='ended':
                if a.swe: next_swe(vm,value)
            else:
                busy.remove(vm)
                future,index=value
                try:
                    future.result()
                    if ready[vm]: runnable[vm]=None
                except Exception as err:
                    vm_error(vm,'dispatch',err,index=index)
                    waiting[vm].clear()
                    ready[vm].clear()
                    timed=[job for job in timed if job[2]['vm']!=vm]
                    heapq.heapify(timed)


def fc_budget_args(a, role):
    if a.snapshot:
        direct = ['--snapshot-direct'] if a.boundary == 'snapshot-direct' else []
        return ['--snapshot-cap-mib', str(a.dram_budget_mib[role]), *direct]
    return ['--guest-budget', '--dram-budget-mib', str(a.dram_budget_mib[role])] if a.guest_budget else []


def fc_pool_args(a):
    if a.memory != 'e2' or a.stage in ('merge', 'guest'):
        return []
    args = ['--pool-reserve-mib', str(a.pool_reserve_mib)]
    if a.boundary == 'tiers':
        args.extend(['--disk-tiers', '--tier-restore', a.tier_restore])
    return args


def fc_experiment(argv):
    a = fc_options(argv)
    if a.describe:
        # Consumed by root-lab before it touches either host. Trace is validated above.
        if a.one_host:
            meta_used = a.bundle_plan.get('metadata_used_mib', []) if a.pool_mib else []
            host_plan = dict(dram_mib=a.limits[0]['dram_mib'], host_agent_args=fc_budget_args(a, 'A')+fc_pool_args(a))
            if a.budget_plan['A']['mode'] != 'off':
                host_plan['budget_plan'] = a.budget_plan['A']
            if a.capacity_plan is not None:
                host_plan['capacity_plan'] = a.capacity_plan
            if a.snapshot:
                host_plan.update(dram_cap_mib=a.dram_budget_mib['A'], free_page_reporting=False)
            tiers = dict(boundary_t=a.boundary_t, boundary_t2=a.boundary_t2 if math.isfinite(a.boundary_t2) else 'inf',
                         tier_disk_s=a.tier_disk_s if math.isfinite(a.tier_disk_s) else 'inf',
                         tier_restore=a.tier_restore) if a.boundary == 'tiers' else {}
            print(json.dumps(dict(vms=a.vms, memory=a.memory, boundary=a.boundary, pool_mib=a.pool_mib,
                                  pool_reserve_mib=a.pool_reserve_mib if a.memory == 'e2' else 0, **tiers,
                                  metadata_used_mib=meta_used, hosts={'A': host_plan})))
            return
        split = [a.bundle_plan["initial_pool_mib"]["A"]] if a.main_bundle else []
        if a.expected_bundle and a.memory == 'e2':
            split.append(','.join(map(str, a.bundle_plan['metadata_used_mib'])))
        print(a.vms,a.pool_mib,*(v["dram_mib"] for v in a.limits),*split)
        return
    if os.geteuid()==0:
        os.setpriority(os.PRIO_PROCESS, 0, int(os.environ.get('E2_NICE', '-20')))
    a.out.mkdir(parents=True,exist_ok=True)
    generation = time.time_ns()
    physical = a.physical
    hops = not a.one_host and a.memory=='e2' and a.stage in ('method1','method2','two-host')
    owner = a.initial_owner.copy()
    budget = dict(dram_budget_per_vm_mib=a.dram_budget_per_vm_mib, dram_budget_mib=a.dram_budget_mib,
                  budget_plan=a.budget_plan)
    if a.capacity_plan is not None:
        budget['capacity_plan'] = a.capacity_plan
    failures = {}
    hosts = {}
    hop_count = 0
    snapshot_cpu_ns = 0
    disk_cpu_ns = 0
    decisions = {}
    transfers = []
    mutex = threading.Lock()
    origin = time.monotonic()
    monitor=None
    journal = (a.out/'events.jsonl').open('x')
    def record(kind, **fields):
        nonlocal hop_count, snapshot_cpu_ns, disk_cpu_ns
        row = dict(event=kind,s=time.monotonic()-origin,**fields)
        if kind == 'resource':
            for h, hrow in (fields.get('hosts') or {}).items():
                LATEST_RESOURCE[h] = dict(hrow, s=row['s'])
        with mutex:
            journal.write(json.dumps(row)+'\n')
            journal.flush()
            if kind == 'placement' and fields['source'] != fields['dest']:
                decisions[fields['vm']] = fields['decision_ns']
            if kind=='handoff':
                hop_count += 1
                transfers.append(fields)
            if kind == 'boundary' and fields['action'] in ('suspend', 'restore'):
                snapshot_cpu_ns += fields['cpu_ns']
            if kind == 'boundary' and fields['action'] in ('disk-suspend', 'disk-restore'):
                disk_cpu_ns += fields['cpu_ns']

    def host_event(role, kind, fields):
        fields.pop('role', None)
        if kind == 'boundary':
            finished = time.monotonic()-getattr(a, 'replay_clock', origin)
            began = finished-fields['wall_ns']/1e9
            fields.update(started_s=began, issued_s=began, finished_s=finished, next_due_s=None)
        record(kind, host=role, **fields)
    def host(role):
        return hosts[role if a.one_host or role in physical else 'A']
    def call(role, vm, op, **args):
        if a.deadline is not None and time.monotonic() >= a.deadline:
            if op in ('boot','snapshot_suspend','snapshot_restore','pool_idle','pool_activate','pool_suspend') or (op=='serial' and args.get('name') in ('exec','execfile','run','upload','demote')):
                raise RuntimeError('session duration elapsed')
        if op in ('boot', 'warm'):
            args['command_timeout'] = a.command_timeout
        if op in ('snapshot_restore', 'pool_activate') and a.deadline is not None:
            # The room queue can legitimately wait until the steady cutoff.
            args['command_timeout'] = math.ceil(max(0, a.deadline-time.monotonic()))
        return host(role).call(op,role=role,vm=vm,**args)
    def vm_error(vm, phase, err, **fields):
        failure = dict(phase=phase,host=owner[vm],error=str(err),**fields)
        failures.setdefault(vm,[]).append(failure)
        record('vm_failed',vm=vm,**failure)
        if not a.keep_going:
            raise err

    @contextmanager
    def vm_step(vm, phase):
        try:
            yield
        except Exception as err:
            vm_error(vm,phase,err)

    epochs = {}
    def handoff(vm,source,dest,claimed=False):
        epoch = epochs[vm] = epochs.get(vm,1)+1
        def timed(role, name):
            return dict(handoff_phase=(epoch,'source' if role==source else 'dest',name))
        start = decisions.pop(vm, time.monotonic_ns())
        if not claimed and not call(source,vm,'reserve'):
            raise RuntimeError(f'vm {vm} has insufficient node 0 staging capacity')
        preparing = None
        if a.receiver != 'standby':
            preparing = host(dest).submit('prepare_receiver', role=dest, vm=vm, shape=a.profiles[vm], epoch=epoch)
        try:
            fence=call(source,vm,'serial',name='demote',command_timeout=a.command_timeout,**timed(source,'demote_all'))
            record('demote',vm=vm,host=source,cause='handoff',**fence['demote'])
            if fence['rc'] != 0:
                raise RuntimeError('guest demote_all failed')
            call(source,vm,'action',name='EptAdoptClean',**timed(source,'arm'))
            bitmap = call(source,vm,'bitmap',**timed(source,'bitmap'))
            call(source,vm,'action',name='EptAdoptClean',**timed(source,'precopy'))
        except BaseException:
            if preparing is not None:
                preparing.result(timeout=340)
                call(dest,vm,'discard_receiver',epoch=epoch)
            raise
        # The destination invalidates what the running source has published so far.
        wait_start = time.monotonic_ns()
        wait_cpu = time.thread_time_ns()
        prep = preparing.result(timeout=340) if preparing is not None else None
        wait_end = time.monotonic_ns()
        waited = wait_end-wait_start if preparing is not None else 0
        wait_cpu = time.thread_time_ns()-wait_cpu if preparing is not None else 0
        if prep is None:
            record('E2_HOST_PHASE', vm=vm, epoch=epoch, side='dest', name='prepare_receiver',
                   start_ns=start, end_ns=start, wall_ns=0, cpu_ns=0, clock='controller')
        else:
            record('E2_HOST_PHASE', vm=vm, **prep)
        record('E2_HOST_PHASE', vm=vm, epoch=epoch, side='controller', name='wait_receiver',
               start_ns=wait_start, end_ns=wait_start+waited, wall_ns=waited, cpu_ns=wait_cpu)
        # This existing live-phase RPC also brackets the destination's clock.
        pre_sent = time.monotonic_ns()
        pre = call(dest,vm,'action',name='EptAdoptPreinvalidate',**timed(dest,'preinvalidate'))
        pre_ack = time.monotonic_ns()
        direct = a.handoff_link=='direct' and len(physical)==2
        link = {}
        if direct:
            address = a.handoff_address_a if dest=='A' else a.handoff_address_b
            endpoint = call(dest,vm,'listen',address=address)
            importing = host(dest).submit('receive_from_peer', vm=vm,role=dest,**timed(dest,'import'))
        send_start=time.monotonic_ns()
        owner[vm] = None  # An ambiguous export/import has no automatic retry.
        controller_cpu=time.thread_time_ns()
        if direct:
            outgoing=call(source,vm,'send_to_peer',endpoint=endpoint,**timed(source,'export'))
            try:
                incoming=importing.result(timeout=340)
            except BaseException:
                if preparing is not None:
                    call(source,vm,'release_receiver',epoch=epoch)
                raise
            link['direct_link']={**outgoing, **incoming}
            rpc_ns=time.monotonic_ns()-send_start
        else:
            packet=call(source,vm,'send',**timed(source,'export'))
            send_ns=time.monotonic_ns()-send_start
            receive_start=time.monotonic_ns()
            try:
                call(dest,vm,'receive',packet=packet,**timed(dest,'import'))
            except BaseException:
                if preparing is not None:
                    call(source,vm,'release_receiver',epoch=epoch)
                raise
            rpc_ns=send_ns+time.monotonic_ns()-receive_start
        receive_end=time.monotonic_ns()
        rpc_cpu=time.thread_time_ns()-controller_cpu
        owner[vm] = dest
        envelope=receive_end-send_start
        if pre and 'agent_begin_ns' in pre:
            link['dest_offset_low_ns'] = pre['agent_end_ns']-pre_ack
            link['dest_offset_high_ns'] = pre['agent_begin_ns']-pre_sent
        record('handoff',vm=vm,session_generation=a.profiles[vm].get('generation',0),source=source,dest=dest,bitmap=bitmap,epoch=epoch,stop_envelope_ns=envelope,
               rpc_controller_cpu_ns=rpc_cpu,rpc_ns=rpc_ns,wall_ns=receive_end-start,
               export_to_import_ns=envelope,ready_ns=receive_end-start,decision_ns=start,
               prepare_receiver_wall_ns=prep['wall_ns'] if prep else 0,
               prepare_receiver_cpu_ns=prep['cpu_ns'] if prep else 0,
               receiver_total_cpu_ns=prep['cpu_ns'] if prep else 0,
               shell_build_cpu_ns=prep['shell_cpu_ns'] if prep else 0, wait_receiver_ns=waited, **link)
        if preparing is not None:
            call(source,vm,'release_receiver',epoch=epoch)

    try:
        (a.out/'run.json').write_text(json.dumps(budget,indent=2)+'\n')
        for role, plan in a.budget_plan.items():
            if plan['mode'] != 'off':
                record('budget_plan',host=role,**plan)
        if a.capacity_plan is not None:
            record('capacity_plan',host='A',**a.capacity_plan)
            if not a.capacity_plan['fits']:
                raise RuntimeError(fc_capacity_error(a.capacity_plan))
        for vm,reason in a.skipped.items(): record('not_admitted',vm=vm,**reason)
        for role in physical:
            bundle = a.bundle.resolve() if role=='A' else a.peer_bundle
            out = (a.out if role=='A' else a.peer_out) / ('agent-'+role)
            argv = ['env', 'E2_CPUS='+os.environ.get('E2_CPUS',''),
                    'E2_HOST_NODE='+os.environ.get('E2_HOST_NODE','0'), 'python3','-B',bundle/'e2_cpus.py',
                    'python3','-B',bundle/'e2_host.py','--bundle',bundle,'--out',out,
                    '--method',a.method,'--generation',generation,'--capacity',a.pool_mib<<20,
                    '--vms',a.vms,'--receiver',a.receiver,'--start',a.start,'--templates',a.templates,
                    '--warm-pool',a.warm_pool,'--boot-jobs',a.boot_jobs,'--io-engine',a.io_engine,'--engine',a.engine,'--memory',a.memory]
            if a.guest_memlog:
                argv.extend(['--guest-memlog', a.guest_memlog])
            if a.guest_hmat == 'on':
                argv.extend(['--guest-hmat', 'on'])
            if a.guest_balloon == 'off':
                argv.extend(['--guest-balloon', 'off'])
            argv.extend(fc_budget_args(a, role))
            argv.extend(fc_pool_args(a))
            if a.sessions == 'steady':
                argv.append('--steady')
            if hops and len(physical)==2:
                argv.append('--separate-daemon')
            if a.dram_overcommit:
                argv.append('--dram-overcommit')
            if a.memory=='e2' and a.stage not in ('merge','guest'):
                argv.append('--sparse')
            for flag in ('noscan','batch_promotion','remote_memmap','tuned','promote_after_handoff','numa_fast'):
                if getattr(a, flag): argv.append('--'+flag.replace('_','-'))
            if a.memory=='e2':
                prefix='E2_PEER_' if role=='B' else 'E2_'
                data=os.environ.get(prefix+'DATA_DEVICES',os.environ.get('E2_DATA_DEVICES','dax62.0')).split(',')
                meta=os.environ.get(prefix+'EPT_DEVICES',os.environ.get('E2_EPT_DEVICES','dax63.0')).split(',')
                argv.extend(['--data','/dev/'+data[0],'--ept',','.join('/dev/'+name for name in meta)])
            for name in ('FC_E2_FULL_INVALIDATE', 'FC_E2_SYNC_RETIRE', 'E2_NICE'):
                if name in os.environ:
                    argv.insert(1, name+'='+os.environ[name])
            argv = list(map(str,argv))
            if role=='B':
                argv=['runuser','-u','ijkim','--','ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=10','bud04',
                      shlex.join(['sudo','-n',*argv])]
            hosts[role] = FCHost(argv,a.out/f'agent-{role}.stderr')
            hosts[role].host_event = lambda kind, row, side=role: host_event(side, kind, row)
            if a.guest_memlog:
                hosts[role].guest_mem = lambda row, side=role: record('guest_mem', host=side, **row)
        if a.stage=='merge':
            ready=call('A',0,'boot',standby=False,legacy=True,shape=a.profiles[0])
            if ready!='FC_LEGACY 6.12.119 nodes=1 srat=0' or call('A',0,'serial',name='baseline'):
                raise RuntimeError(f'legacy FC boot failed {ready}')
            result=dict(stage=a.stage,guest=ready,stats=hosts['A'].call('stats'),**budget)
            (a.out/'results.json').write_text(json.dumps(result,indent=2)+'\n')
            record('pass',vm_count=1,hops=0,guest=ready)
            print(ready)
            return
        initial_free = {p:hosts[p].call('free') for p in physical} if a.stage!='guest' and a.memory=='e2' else {}
        if a.stage=='pool':
            record('reuse',**host('A').call('pool'))
        if a.start == 'restore' or a.receiver != 'standby':
            images = {}
            stock = {}
            shapes = fc_start.start_module()
            cached = {}
            def template(vm, side):
                key = shapes.shape_key(a.profiles[vm], a), side
                if key not in cached:
                    cached[key] = call(side,vm,'template',shape=a.profiles[vm])
                    record('template',vm=vm,host=side,**cached[key])
                return cached[key]
            for vm, source in owner.items():
                tier = fc_tier(a.profiles[vm], a.memory)
                if tier == 'dram' and a.start != 'restore':
                    continue
                images[vm] = template(vm, source)
                if (hops and tier=='pool') or (len(physical) == 2 and a.sessions=='steady'):
                    peer = 'B' if source=='A' else 'A'
                    template(vm, peer)
                if tier=='pool' and a.receiver.startswith('pool:'):
                    key = shapes.shape_key(a.profiles[vm], a)
                    stock.setdefault(key, vm)
        if a.templates_only:
            record('templates_ready', host_shapes=len(cached))
            return
        if a.start == 'restore' and a.memory != 'dram':
            if a.mixed:
                a.limits = fc_mixed_admission(a.profiles, a.boot_jobs, images, a.receiver, physical)
            else:
                a.limits = fc_admission(a.profiles,a.admission_stage,a.boot_jobs,expected=a.expected_bundle,
                                        template_images=images, receiver=a.receiver)
            if a.one_host and a.guest_budget:
                a.limits[0] = fc_budget_startup(a.limits[0], a.profiles, images, a.boot_jobs,
                                               a.budget_plan['A']['overhead_mib'])
            if a.capacity_plan is not None:
                free_pool_mib = initial_free['A'] // 256
                live_plan = fc_capacity_limits(a, images, free_pool_mib)
                record('capacity_plan',host='A',phase='templates_ready',**live_plan)
                if not live_plan['fits']:
                    raise RuntimeError(fc_capacity_error(live_plan))
                if a.limits[0]['boot_pool_mib'] + live_plan['pool_reserve_mib'] > free_pool_mib:
                    raise RuntimeError('template node-1 pages and pool reserve exceed the initial CXL share')
        if a.sessions == 'steady' and a.dram_overcommit:
            # Owners first touch the sparse image and the recorded prime before t=0.
            # The steady command working set is allocated on demand.
            for role, limit in zip(physical, a.limits):
                startup = sum(images[v]['image_bytes']/(1<<20) + a.profiles[v].get('prime_mib',0)
                              for v,h in owner.items() if h==role)
                limit.update(expected_dram_mib=limit['dram_mib'], startup_guest_mib=math.ceil(startup),
                             dram_mib=limit['overhead_mib']+math.ceil(startup))
        dram_budget={}
        for i,role in enumerate(physical):
            free_mib=hosts[role].call('dram')
            limit=a.limits[i]
            record('admission',host=role,free_dram_mib=free_mib,**limit)
            if a.main_bundle and initial_free and initial_free[role]!=a.bundle_plan['initial_pool_mib'][role]*256:
                raise RuntimeError(f'{role} initial slot grant differs from bundle manifest')
            if not a.queue and (free_mib<limit['dram_mib'] or (initial_free and not a.pool_overcommit and initial_free[role]<limit['pool_mib']*256)):
                raise RuntimeError(f'{role} lacks local DRAM or free pool for startup')
            guest_budget = a.bundle_plan.get('dram_mib_per_host', free_mib)
            if a.expected_bundle and not a.mixed:
                dram_budget[role] = min(guest_budget, free_mib - limit['overhead_mib'])
            else:
                dram_budget[role] = min(free_mib, guest_budget) - limit['overhead_mib']
        if a.receiver.startswith('pool:'):
            for vm in stock.values():
                for side in physical:
                    call(side,vm,'stock_shells',shape=a.profiles[vm])
        if a.main_bundle or a.boundary == 'tiers':
            from bundle_monitor import BundleMonitor
        if a.expected_bundle and hops:
            # Priming and first-touch boot may need free pages from the peer.
            # Boot samples have their own event names to keep replay timing intact.
            def boot_record(event, **fields):
                record('boot_' + event, **fields)
            monitor = BundleMonitor(hosts, origin, a.pool_mib, boot_record)
            monitor.start()
        def boot_owner(vm,source,decision=None):
            if a.deadline and time.monotonic() >= a.deadline:
                return
            decision = decision or time.monotonic_ns()
            tier = fc_tier(a.profiles[vm], a.memory)
            if hops and tier == 'pool' and a.receiver == 'standby':
                dest='B' if source=='A' else 'A'
                call(dest,vm,'boot',standby=True,shape=a.profiles[vm])
                if a.start == 'boot':
                    call(dest,vm,'pause')
                    call(dest,vm,'action',name='EptAdoptInit')
            ready=call(source,vm,'boot',standby=False,shape=a.profiles[vm], metrics=True)
            ready_ns = time.monotonic_ns()
            create_cpu_ns = None
            if isinstance(ready, dict):
                create_cpu_ns, ready = ready['cpu_ns'], ready['ready']
            vcpus=a.profiles[vm].get('vcpus',2)
            cpulist='0' if vcpus==1 else f'0-{vcpus-1}'
            expected='FC_DRAM 6.12.119 nodes=1 srat=0' if tier=='dram' else f'E2_READY 6.12.119 {cpulist}'
            if ready!=expected:
                raise RuntimeError(f'unexpected guest {ready}')
            record('boot',vm=vm,host=source,tier=tier,start=a.start, generation=a.profiles[vm].get('generation',0),
                   decision_to_ready_ns=ready_ns-decision, decision_ns=decision, create_cpu_ns=create_cpu_ns)
            if (hops or a.one_host or a.boundary == 'tiers') and tier == 'pool' and a.start == 'boot':
                call(source,vm,'pause')
                call(source,vm,'action',name='MemoryTier')
                call(source,vm,'resume')
            prime=fc_prime_command(a.profiles[vm])
            if a.deadline and time.monotonic() >= a.deadline:
                return
            if prime and call(source,vm,'serial',name='exec',command=prime,command_timeout=a.command_timeout):
                raise RuntimeError('cannot initialize the recorded working set')
            if (prime and a.mixed and tier == 'pool' and a.tiering == 'step'
                    and (a.deadline is None or time.monotonic() < a.deadline)):
                fence = call(source, vm, 'serial', name='demote', command_timeout=a.command_timeout)
                record('demote', vm=vm, host=source, cause='prime', **fence['demote'])
                if fence['rc']:
                    raise RuntimeError('guest demotion after working set initialization failed')
            if a.boundary == 'tiers' and tier == 'pool' and (a.deadline is None or time.monotonic() < a.deadline):
                call(source, vm, 'pool_idle')
        def boot_pair(item):
            vm,source,decision=item
            with vm_step(vm,'boot'):
                boot_owner(vm,source,decision)
        creation_slots = threading.BoundedSemaphore(a.boot_jobs)
        def warm_pair(vm, source):
            if hops and a.receiver == 'standby':
                dest='B' if source=='A' else 'A'
                call(dest,vm,'warm',standby=True,shape=a.profiles[vm])
            call(source,vm,'warm',standby=False,shape=a.profiles[vm])
            record('warm_ready',vm=vm,host=source)
        if a.warm_pool:
            fc_start.prewarm([(vm, role) for vm, role in owner.items()
                              if fc_tier(a.profiles[vm], a.memory) == 'pool'],
                             a.profiles,a.warm_pool,a.boot_jobs,warm_pair)
        if a.queue:
            # Templates exist on both hosts; every session creates its VM after admission.
            owner.update({vm: None for vm in owner})
        elif not a.create_at_arrival:
            items = [(v,h,time.monotonic_ns()) for v,h in owner.items()]
            if a.boot_jobs==1:
                for item in items: boot_pair(item)
            else:
                with ThreadPoolExecutor(max_workers=a.boot_jobs) as boots:
                    for _ in boots.map(boot_pair,items): pass
        if monitor:
            monitor.finish()
            monitor = None
        if a.idle_seconds:
            idle_before={p:hosts[p].call('cpu') for p in physical}
            idle_start=time.monotonic()
            time.sleep(a.idle_seconds)
            idle_after={p:hosts[p].call('cpu') for p in physical}
            record('idle',seconds=time.monotonic()-idle_start,core_seconds={p:{
                k:idle_after[p][k]-idle_before[p][k] for k in ('fc_cpu_s','daemon_cpu_s','host_runner_cpu_s')
            } for p in physical},sync_requests={p:idle_after[p]['sync_requests']-idle_before[p]['sync_requests']
                for p in physical if 'sync_requests' in idle_before[p]})
        before={p:hosts[p].call('stats') for p in physical}
        replay_start=time.monotonic()
        controller_cpu=time.process_time()
        if a.stage in ('method1','method2'):
            for vm in owner:
                if vm not in failures:
                    with vm_step(vm,'round_trip'):
                        handoff(vm,'A','B')
                        handoff(vm,'B','A')
        if a.main_bundle or a.boundary == 'tiers':
            monitor=BundleMonitor(hosts,origin,a.pool_mib,record)
            monitor.start()
        def create_session(vm):
            with creation_slots:
                boot_owner(vm, owner[vm])

        def destroy_session(vm, generation):
            source = owner[vm]
            tier = fc_tier(a.profiles[vm], a.memory)
            if source is None:
                raise RuntimeError(f'VM {vm} ownership is ambiguous')
            pool = tier == 'pool'
            peer = 'B' if source=='A' else 'A'
            if pool and hops:
                call(peer, vm, 'end_worker', active=False, generation=generation)
            worker = call(source, vm, 'end_worker', active=True, generation=generation, mapper_stats=True)
            if pool:
                slot = a.profiles[vm]['meta_slot']
                if hops:
                    call(peer, vm, 'metadata', slot=slot, operation='invalidate')
                call(source, vm, 'metadata', slot=slot, operation='clear')
            epochs.pop(vm, None)
            if worker is not None:
                info = worker if isinstance(worker, dict) else dict(pid=worker)
                record('vm_destroyed', vm=vm, generation=generation, host=source, tier=tier, **info)

        def restore_session(vm, source, decision):
            try:
                boot_owner(vm, source, decision)
            except RuntimeError as err:
                if str(err) != 'session duration elapsed':
                    raise

        if a.sessions == 'steady' and failures:
            raise RuntimeError('initial steady slots failed to start')
        fc_replay(a, hosts, owner, dram_budget, failures, call, handoff, record, vm_error,
                  restore_session if a.sessions=='steady' else create_session if a.create_at_arrival else None,
                  destroy_session)
        if monitor: monitor.finish()
        replay_wall_s=time.monotonic()-replay_start
        after={p:hosts[p].call('stats') for p in physical}
        controller_cpu=time.process_time()-controller_cpu
        for vm,p in owner.items():
            if vm not in failures: record('vm_complete',vm=vm,host=p)
        last_intervals={p:hosts[p].call('seal') for p in physical}
        receipts={p:hosts[p].call('evidence') for p in physical}
        cpu={p:{k:after[p][k]-before[p][k] for k in ('fc_cpu_s','daemon_cpu_s','host_runner_cpu_s','allocated_core_busy_s')} for p in physical}
        cpu['A']['controller_cpu_s']=controller_cpu
        if a.snapshot:
            cpu['A']['snapshot_cpu_s'] = snapshot_cpu_ns/1e9
        if a.boundary == 'tiers':
            cpu['A']['disk_cpu_s'] = disk_cpu_ns/1e9
        counters={'copy_bytes':0,'discard_bytes':0,'errors':0}
        arrivals = {(f"{h['vm']}-{h['dest']}", h['epoch'], h['session_generation']): h for h in transfers}
        for p in physical:
            intervals=list(last_intervals[p].values())
            for name,detail in receipts[p].get('serial_errors',{}).items():
                vm_error(int(name.split('-')[0]),'console',RuntimeError(detail),worker=name)
            for name,events in receipts[p].items():
                if name in ('engine_bytes','serial_errors','recorded_samples'):
                    continue
                for event in events:
                    data = event['data']
                    if event['event'] == 'E2_DAEMON' and data['op'] == 'unregister':
                        intervals.append(data['reply']['stats'])
                    elif event['event'] == 'E2_HOST_PHASE' and data['name'] == 'refill_receiver':
                        hop = arrivals.get((name, data['epoch'], data.get('session_generation',0)))
                        if hop is not None:
                            hop['refill_receiver_cpu_ns'] = data['cpu_ns']
                            hop['receiver_total_cpu_ns'] = hop['prepare_receiver_cpu_ns'] + data['cpu_ns']
                    elif event['event'] == 'E2_IMPORT' and 'resumed_ns' in data:
                        hop = arrivals.get((name, data['epoch'], data.get('session_generation',0)))
                        if hop is not None and 'dest_offset_low_ns' in hop:
                            elapsed = data['resumed_ns']-hop['decision_ns']
                            low = elapsed-hop['dest_offset_high_ns']
                            high = elapsed-hop['dest_offset_low_ns']
                            hop.update(decision_to_resume_ns=(low+high)//2,
                                       decision_to_resume_low_ns=low, decision_to_resume_high_ns=high)
            for interval in intervals:
                for key in counters: counters[key]+=interval[key]
        engine_bytes=sum(receipts[p].get('engine_bytes',{}).get(a.engine,0) for p in physical)
        final_free, process_events = {}, {}
        for p in physical:
            final = hosts[p].call('finish',timeline=True)
            if isinstance(final, dict):
                final_free[p] = final['free']
                process_events[p] = final['process_events']
            else:
                final_free[p] = final
        report=dict(sessions=a.sessions,duration=a.duration,receiver=a.receiver,one_host=a.one_host,
                    boundary=a.boundary,boundary_t=a.boundary_t,boundary_t2=a.boundary_t2 if math.isfinite(a.boundary_t2) else 'inf',
                    tier_disk_s=a.tier_disk_s if math.isfinite(a.tier_disk_s) else 'inf',
                    tier_restore=a.tier_restore,pool_reserve_mib=a.pool_reserve_mib,
                    guest_memlog=a.guest_memlog,guest_hmat=a.guest_hmat,guest_balloon=a.guest_balloon,handoffs=transfers,fc_process_events=process_events,start=a.start,tiering=a.tiering,warm_pool=a.warm_pool,boot_jobs=a.boot_jobs,create_at_arrival=a.create_at_arrival,bundle_plan=a.bundle_plan,memory=a.memory,admitted_vms=a.admitted,skipped_vms=a.skipped,dram_budget_gib=a.dram_budget_gib,
                    dram_overcommit=a.dram_overcommit, pool_overcommit=a.pool_overcommit,
                    method=a.method,stage=a.stage,generation=generation,owners=owner,profiles=a.profiles,admission=a.limits,before=before,after=after,
                    core_seconds=cpu,replay_wall_s=replay_wall_s,pv=counters,engine=a.engine if a.memory=='e2' else None,engine_copy_bytes=engine_bytes,
                    receipts=receipts,initial_free=initial_free,final_free=final_free,
                    failed_vms=sorted(failures),vm_errors=failures,policy=a.policy,keep_going=a.keep_going,**budget)
        (a.out/'results.json').write_text(json.dumps(report,indent=2)+'\n')
        if failures:
            raise RuntimeError(f'failed VMs {sorted(failures)}; see results.json vm_errors')
        record('pass',vm_count=len(owner),hops=hop_count,pv=counters,core_seconds=cpu)
        print(f'{a.stage} {a.memory} PASS, {len(owner)}/{a.vms} VMs, {hop_count} hand-offs, {a.out}/results.json')
    except BaseException as error:
        record('failed',error=str(error),failed_vms=sorted(failures))
        raise
    finally:
        if monitor: monitor.close()
        with ExitStack() as close:
            close.callback(journal.close)
            for h in hosts.values(): close.callback(h.close)


if __name__ == "__main__":
    def interrupt(signum, frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, interrupt)
    fc_experiment(sys.argv[2:] if sys.argv[1:2] == ['fc-e2'] else sys.argv[1:])
