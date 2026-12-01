"""Disk-tier counters per run (2026-12-02): disk suspends/restores, late starts,
image bytes, host DRAM / CXL held, VMs on disk, NVMe bytes and disk CPU.
usage: tierreport.py LABEL=RUN_DIR ..."""
import json, statistics, sys
from pathlib import Path


def events(path):
    p = Path(path)
    f = p / 'events.jsonl' if (p / 'events.jsonl').exists() else next(p.glob('*/events.jsonl'))
    return [json.loads(l) for l in open(f)]


def row(label, ev):
    steady = next((e['s'] for e in ev if e.get('event') == 'steady_start'), 0)
    sus = [e for e in ev if e.get('event') == 'boundary' and e.get('action') == 'disk-suspend']
    res = [e for e in ev if e.get('event') == 'boundary' and e.get('action') == 'disk-restore']
    guard = [e for e in ev if e.get('event') == 'boundary' and 'pool' in str(e.get('cause'))]
    rs = [e['hosts']['A'] for e in ev if e.get('event') == 'resource' and e['s'] >= steady]
    mean = lambda k: statistics.mean(r.get(k, 0) for r in rs) if rs else 0
    nv = (rs[-1]['nvme_write_bytes'] - rs[0]['nvme_write_bytes'], rs[-1]['nvme_read_bytes'] - rs[0]['nvme_read_bytes']) if rs else (0, 0)
    late = [e.get('late_start_s', 0) for e in res]
    read = [e.get('image_read_ns', 0) / 1e9 for e in res]
    img = [e.get('bytes_written', 0) / 2**20 for e in sus]
    cores = next((e['core_seconds']['A'] for e in ev if e.get('event') == 'pass'), {})
    cmds = sum(1 for e in ev if e.get('event') == 'command')
    print(f"{label:10s} cmds {cmds:5d}  disk-suspend {len(sus):4d} (pressure {len(guard):3d})  restore {len(res):4d}"
          f"  late mean {statistics.mean(late) if late else 0:5.2f}s sum {sum(late):6.1f}s  read {statistics.mean(read) if read else 0:4.2f}s"
          f"  image {statistics.mean(img) if img else 0:4.0f} MiB  DRAM {mean('host_dram_used_mib')/1024:5.2f}  CXL {mean('cxl_used_mib')/1024:5.2f} GiB"
          f"  on disk {mean('vms_on_disk'):4.1f} VMs {mean('image_bytes_on_disk')/2**30:5.2f} GiB"
          f"  NVMe w/r {nv[0]/2**30:5.1f}/{nv[1]/2**30:5.1f} GiB  disk CPU {cores.get('disk_cpu_s', 0):6.0f} s")


for arg in sys.argv[1:]:
    label, path = arg.split('=', 1)
    row(label, events(path))
