"""Fixed slot lifetimes. Only completion of the last sibling releases a recording group."""
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_EXCEPTION
import threading
import time


class Admission:
    def __init__(self, hosts, stop, deadline, record, reserve_mib=0, metadata_lane=None):
        self.hosts = hosts
        self.stop = stop
        self.deadline = deadline
        self.record = record
        self.lock = threading.Lock()
        self.pending = {h:[0, 0] for h in hosts}
        self.metadata_lane = metadata_lane
        self.metadata_slots = {}
        # DRAM kept free on every host for the growth of guests already running.
        self.reserve_mib = reserve_mib

    def claim(self, members, dram, cxl, slots=()):
        began = time.monotonic()
        waiting = False
        pool = [(vm, p['meta_bytes']) for vm, p in zip(members, slots) if 'meta_bytes' in p]
        while not self.stop.is_set() and time.monotonic() < self.deadline:
            # Serialize admission decisions only. Restore RPCs run outside this lock.
            with self.lock:
                if self.stop.is_set() or time.monotonic() >= self.deadline:
                    break
                free = {}
                for h, agent in self.hosts.items():
                    sample = agent.call('capacity')
                    reserved_dram, reserved_cxl = self.pending[h]
                    free[h] = (sample['dram_free_mib']-reserved_dram,
                               sample['cxl_free_mib']-sample['cxl_reserved_mib']-reserved_cxl)
                fits = [h for h,(d,c) in free.items() if d >= dram+self.reserve_mib and (not cxl or c >= cxl)]
                leases = self.metadata_lane.claim(size for _, size in pool) if fits and pool else []
                if fits and leases is not None:
                    self.metadata_slots.update((vm, lease) for (vm, _), lease in zip(pool, leases))
                    h = max(fits, key=lambda h: free[h][0])
                    self.pending[h][0] += dram
                    self.pending[h][1] += cxl
                    self.record('session_placement', slots=members, host=h, free_mib=free,
                                required_mib=[dram,cxl], capacity_wait_s=time.monotonic()-began if waiting else 0)
                    return h
            if not waiting:
                self.record('capacity_wait', slots=members, free_mib=free, required_mib=[dram,cxl],
                            metadata_wait=leases is None)
                waiting = True
            self.stop.wait(min(.5, max(0, self.deadline-time.monotonic())))
        if waiting:
            self.record('capacity_wait_end', slots=members, wait_s=time.monotonic()-began)
        return None

    def release(self, host, dram, cxl):
        with self.lock:
            self.pending[host][0] -= dram
            self.pending[host][1] -= cxl

    def release_metadata(self, members):
        with self.lock:
            for vm in members:
                if vm in self.metadata_slots:
                    self.metadata_lane.release(self.metadata_slots.pop(vm))


# Placement, template geometry and the private metadata extent belong to the slot.
SLOT_FIELDS = ('kind','owner','tier','fixed_ratio','n0','n1','mib','vcpus','node0_mean_mib',
               'expected_mib','meta_slot','meta_bytes','group','session_pool')


def replay(a, hosts, owner, start_clock, execute, create, destroy, reassign, record, median, vm_error,
           boundaries=None):
    start = deadline = None
    stop = threading.Event()
    families = defaultdict(list)
    commands = defaultdict(list)
    queue = bool(a.steady.get('queue'))
    if queue:
        # Pools are FIFO in release order; slots of a pool share one queue.
        available = {key:deque(sorted(groups, key=lambda g: g[0].get('release_s', 0)))
                     for key,groups in a.steady['extra'].items()}
        for vm in owner:
            available.setdefault(a.profiles[vm]['session_pool'], deque())
    else:
        available = {key:deque(groups) for key,groups in a.steady['extra'].items()}
    for row in a.commands:
        commands[row['vm']].append(row)
    for vm in owner:
        profile = a.profiles[vm]
        families[profile.get('group') or vm].append(vm)
    allocation = Admission(hosts, stop, deadline, record, reserve_mib=a.steady.get('dram_reserve_mib', 0) if queue else 0,
                           metadata_lane=getattr(a, 'metadata_lane', None))
    def live():
        return not stop.is_set() and time.monotonic() < deadline

    def wait_until(when, done=stop):
        done.wait(max(0, min(when, deadline)-time.monotonic()))
        return live() and not done.is_set()

    def session(vm, rows, began, finish, family_done):
        ended = began
        completed = False
        try:
            for i, row in enumerate(rows):
                due = ended+row['gap_s']
                if not wait_until(due):
                    return
                ended_s = execute(dict(row, vm=vm), due-start)
                if ended_s is None:
                    return
                ended = start+ended_s
                if boundaries is not None:
                    next_due = ended_s+rows[i+1]['gap_s'] if i+1 < len(rows) else None
                    boundaries(vm, ended_s, next_due, wait_until)
            completed = True
        except Exception as err:
            if not (not live() and str(err) == 'session duration elapsed'):
                vm_error(vm, 'dispatch', err, index=row.get('index'), generation=a.profiles[vm].get('generation',0))
                if owner[vm] is None:
                    raise
        finally:
            finish()
        # A finished group member stays live until its siblings finish.
        if completed and rows and not family_done.is_set() and live() and boundaries is not None:
            try:
                boundaries(vm, ended-start, None, lambda when: wait_until(when, family_done), tail=True)
            except Exception as err:
                if not (not live() and str(err) == 'session duration elapsed'):
                    vm_error(vm, 'boundary', err, generation=a.profiles[vm].get('generation',0))

    def complete(futures):
        # Drain every sibling before reusing its slot, also on a partial failure.
        wait(futures)
        for future in futures:
            future.result()

    def run_group(members, group, began):
        family_done = threading.Event()
        family_lock = threading.Lock()
        remaining = len(members)
        def finish():
            nonlocal remaining
            with family_lock:
                remaining -= 1
                if not remaining:
                    family_done.set()
        complete([workers.submit(session, vm, r['commands'], began, finish, family_done)
                  for vm,r in zip(members, group)])

    def release_initial_slots():
        nonlocal start, deadline
        start = start_clock()
        deadline = allocation.deadline = a.deadline = start+a.duration
        record('steady_start', duration_s=a.duration, slots=len(owner), start_monotonic_s=start)
    barrier = threading.Barrier(len(families)+1, action=release_initial_slots)
    def queued(members, key, slots, dram, cxl):
        """Finite workload: every session runs once, no earlier than its release time.
        A slot starts without a VM, takes the next session of its pool, waits for the release
        time and for memory, runs it on a new VM and destroys the VM. An empty pool ends the slot."""
        generation = -1
        while live():
            with allocation.lock:
                if not available[key]:
                    return
                group = available[key].popleft()
            release = group[0].get('release_s', 0)
            stop.wait(max(0, min(start+release, deadline)-time.monotonic()))
            if not live():
                return
            waited = time.monotonic()
            h = allocation.claim(members, dram, cxl, slots)
            if h is None:
                return
            generation += 1
            try:
                for vm,slot,r in zip(members,slots,group):
                    workload = {k:value for k,value in r['profile'].items() if k not in SLOT_FIELDS}
                    a.profiles[vm] = workload | slot | dict(owner=h, generation=generation)
                    if vm in allocation.metadata_slots:
                        a.profiles[vm]['meta_slot'] = allocation.metadata_slots[vm]
                reassign(members, h)
                decision = time.monotonic_ns()
                complete([builders.submit(create, vm, h, decision) for vm in members])
            finally:
                allocation.release(h, dram, cxl)
            began = time.monotonic()
            record('session_start', slots=members, generation=generation, start_s=began-start, release_s=release,
                   capacity_wait_s=began-waited, queue_wait_s=began-start-release,
                   records=[r['profile']['record_id'] for r in group], hosts=[owner[v] for v in members])
            run_group(members, group, began)
            if not live():
                return
            record('session_end', slots=members, generation=generation, end_s=time.monotonic()-start, release_s=release)
            complete([builders.submit(destroy, v, generation) for v in members])
            reassign(members, None)
            allocation.release_metadata(members)

    def cycle(members):
        barrier.wait()
        first = a.profiles[members[0]]
        key = first['session_pool']
        slots = [{k:a.profiles[v][k] for k in SLOT_FIELDS if k in a.profiles[v]} for v in members]
        group = [dict(profile={k:value for k,value in a.profiles[v].items() if k not in SLOT_FIELDS},
                      commands=commands[v]) for v in members]
        dram = 1.1*median[first['kind']]*len(members)
        cxl = 1.1*median[first['kind']]*sum(p.get('tier', 'dram' if a.memory=='dram' else 'pool')=='pool' for p in slots)
        if queue:
            return queued(members, key, slots, dram, cxl)
        generation = 0
        while live():
            began = time.monotonic() if generation else start
            record('session_start', slots=members, generation=generation, start_s=began-start,
                   records=[r['profile']['record_id'] for r in group], hosts=[owner[v] for v in members])
            run_group(members, group, began)
            if not live():
                break
            record('session_end', slots=members, generation=generation)
            complete([builders.submit(destroy, v, generation) for v in members])
            reassign(members, None)
            # Groups waiting in the queue are disjoint from every live lease.
            with allocation.lock:
                available[key].append(group)
                group = available[key].popleft()
            h = allocation.claim(members, dram, cxl)
            if h is None:
                break
            generation += 1
            try:
                for vm,slot,r in zip(members,slots,group):
                    workload = {k:value for k,value in r['profile'].items() if k not in SLOT_FIELDS}
                    a.profiles[vm] = workload | slot | dict(owner=h, generation=generation)
                reassign(members, h)
                decision = time.monotonic_ns()
                complete([builders.submit(create, vm, h, decision) for vm in members])
            finally:
                allocation.release(h, dram, cxl)

    try:
        with ThreadPoolExecutor(max_workers=len(owner)) as workers, \
             ThreadPoolExecutor(max_workers=a.boot_jobs) as builders, \
             ThreadPoolExecutor(max_workers=len(families)) as coordinators:
            try:
                tasks = [coordinators.submit(cycle, members) for members in families.values()]
                barrier.wait()
            except BaseException:
                barrier.abort()
                raise
            try:
                done, _ = wait(tasks, timeout=max(0, deadline-time.monotonic()), return_when=FIRST_EXCEPTION)
                for f in done:
                    f.result()
            finally:
                stop.set()
                record('session_cutoff', elapsed_s=time.monotonic()-start)
                interrupts = [agent.submit('end_sessions') for agent in hosts.values()]
                for f in interrupts:
                    f.result(timeout=60)
            complete(tasks)
    finally:
        # All command, hand-off and creation futures have drained. Owners may be
        # between generations if the deadline fell during teardown or capacity wait.
        with ThreadPoolExecutor(max_workers=a.boot_jobs) as cleanup:
            active = [vm for vm in owner if owner[vm] is not None]
            complete([cleanup.submit(destroy, vm, a.profiles[vm].get('generation',0))
                      for vm in active])
            allocation.release_metadata(active)
