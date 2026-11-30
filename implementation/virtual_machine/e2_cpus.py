"""Select online CPUs of the experiment NUMA node inside the caller's affinity, independently on each host."""
import os
from pathlib import Path
import sys


def cpu_ids(spec):
    ids = set()
    for item in spec.split(","):
        first, sep, last = item.partition("-")
        a, b = int(first), int(last if sep else first)
        if a < 0 or b < a:
            raise ValueError(f"invalid CPU range {item}")
        ids.update(range(a, b + 1))
    return ids


def select(node_cpus, online, allowed, request):
    usable = node_cpus & online & allowed
    if request:
        chosen = cpu_ids(request) & online
        if not chosen <= usable:
            raise ValueError(f"CPUs outside the experiment node or caller affinity: {sorted(chosen - usable)}")
        usable = chosen
    if not usable:
        raise ValueError("empty experiment CPU set")
    return ",".join(map(str, sorted(usable)))


def host_node():
    return int(os.environ.get('E2_HOST_NODE', '0'))


def cpus(request=None):
    sysfs = Path("/sys/devices/system")
    return select(cpu_ids((sysfs/f"node/node{host_node()}/cpulist").read_text().strip()),
                  cpu_ids((sysfs/"cpu/online").read_text().strip()), os.sched_getaffinity(0),
                  os.environ.get("E2_CPUS") if request is None else request)


if __name__ == "__main__":
    mask = cpus()
    if sys.argv[1:2] == ["--single-vm"]:
        # Compatibility runners need distinct vCPU, VMM and copy lists.
        ids = sorted(cpu_ids(mask))
        n = int(sys.argv[2])
        if n < 1:
            raise ValueError("a guest needs at least one vCPU")
        roles = (ids[:n], ids[n:n+2] or ids[-1:], ids[n+2:] or ids[-1:])
        print(mask, *[",".join(map(str, role)) for role in roles])
        sys.exit(0)
    if len(sys.argv) > 1:
        os.execvp("nice", ["nice", "-n", "19", "taskset", "-c", mask, "numactl", f"--membind={host_node()}", *sys.argv[1:]])
    print(mask)
