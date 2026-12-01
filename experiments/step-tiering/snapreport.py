#!/usr/bin/env python3
"""Snapshot-condition details for steady E2 runs (one metric per table).

usage: snapreport.py LABEL=RUN [LABEL=RUN ...]
Steady window = steady_start + 10 s .. session_cutoff (same as measured.py).
Tables:
  host DRAM charged against the cap (running VM memfd pages + snapshot page cache), time mean / max (GiB)
  snapshot page cache, time mean / max (GiB)
  NVMe bytes read and written over the window (GiB) and mean rate (GiB/s); busy share of the window
  suspends and restores per second
  suspend wall (ms, median / p90) and its parts; restore wall (ms) and its parts; room wait
  bytes written per suspend, bytes read per restore (MiB, median / mean)
  share of the image found in page cache at restore
  CPU: suspend and restore core-seconds (runner thread + Firecracker process)
"""
import statistics
import sys

from measured import load, window

GIB = 1 << 30


def q(xs, p):
    xs = sorted(xs)
    return xs[int(p * (len(xs) - 1))] if xs else float('nan')


def run(path):
    _, ev, _ = load(path)
    t0, cut = window(ev)
    rows = [e for e in ev if e['event'] == 'resource' and t0 <= e['s'] <= cut]
    host = [next(iter(e['hosts'].values())) for e in rows]
    charged = [h.get('charged_dram_bytes') or 0 for h in host]
    cache = [h.get('snapshot_cache_bytes') or 0 for h in host]
    nv = [(h.get('nvme_read_bytes'), h.get('nvme_write_bytes'), h.get('nvme_busy_ms')) for h in host if h.get('nvme_read_bytes') is not None]
    span = (rows[-1]['s'] - rows[0]['s']) if len(rows) > 1 else float('nan')
    ops = [e for e in ev if e['event'] == 'boundary' and e.get('action') in ('suspend', 'restore') and t0 <= e['s'] <= cut]
    sus = [e for e in ops if e['action'] == 'suspend']
    res = [e for e in ops if e['action'] == 'restore']
    out = dict(charged=charged, cache=cache, span=span, sus=sus, res=res)
    if len(nv) > 1:
        out['nvme'] = [(nv[-1][i] - nv[0][i]) for i in range(3)]
    return out


def main(argv):
    runs = [(a.split('=', 1)[0], run(a.split('=', 1)[1])) for a in argv]
    print('## host DRAM charged against the cap (running VMs + snapshot page cache), GiB: time mean / max')
    for lab, r in runs:
        print(f"  {lab:12s} {statistics.mean(r['charged'])/GIB:6.2f} {max(r['charged'])/GIB:6.2f}")
    print('\n## snapshot page cache, GiB: time mean / max')
    for lab, r in runs:
        print(f"  {lab:12s} {statistics.mean(r['cache'])/GIB:6.2f} {max(r['cache'])/GIB:6.2f}")
    print('\n## NVMe over the window: read GiB, write GiB, read+write GiB/s, busy share')
    for lab, r in runs:
        if 'nvme' in r:
            rd, wr, busy = r['nvme']
            print(f"  {lab:12s} {rd/GIB:8.1f} {wr/GIB:8.1f} {(rd+wr)/GIB/r['span']:6.2f} {busy/1000/r['span']:5.2f}")
    print('\n## suspends and restores per second')
    for lab, r in runs:
        print(f"  {lab:12s} {len(r['sus'])/r['span']:6.2f} {len(r['res'])/r['span']:6.2f}   (counts {len(r['sus'])} / {len(r['res'])})")
    ms = lambda xs: f"{q(xs,.5)/1e6:7.1f} {q(xs,.9)/1e6:7.1f}"
    print('\n## suspend wall ms (median p90): total, pause, state, memory write, sync, process exit')
    for lab, r in runs:
        s = r['sus']
        tot = [(e['finished_s'] - e['started_s']) * 1e9 for e in s]
        print(f"  {lab:12s} total {ms(tot)} | pause {ms([e['pause_ns'] for e in s])} | state {ms([e['state_ns'] for e in s])}"
              f" | write {ms([e['memory_write_ns'] for e in s])} | sync {ms([e['sync_ns'] for e in s])} | exit {ms([e['process_exit_ns'] for e in s])}")
    print('\n## restore wall ms (median p90): total, room wait, process start, image read, state load, resume')
    for lab, r in runs:
        s = r['res']
        tot = [(e['finished_s'] - e['started_s']) * 1e9 for e in s]
        print(f"  {lab:12s} total {ms(tot)} | room {ms([e.get('room_wait_ns', 0) for e in s])} | start {ms([e['process_start_ns'] for e in s])}"
              f" | read {ms([e['image_read_ns'] for e in s])} | load {ms([e['state_load_ns'] for e in s])} | resume {ms([e['resume_ns'] for e in s])}")
    print('\n## image MiB: written per suspend (median mean), read per restore (median mean)')
    for lab, r in runs:
        w = [e['bytes_written'] / (1 << 20) for e in r['sus']]
        rd = [e['bytes_read'] / (1 << 20) for e in r['res']]
        print(f"  {lab:12s} {q(w,.5):7.0f} {statistics.mean(w) if w else 0:7.0f} | {q(rd,.5):7.0f} {statistics.mean(rd) if rd else 0:7.0f}")
    print('\n## share of the image in page cache at restore: mean, share of restores with >= 90%')
    for lab, r in runs:
        c = [e.get('cache_share', 0) for e in r['res']]
        print(f"  {lab:12s} {statistics.mean(c) if c else 0:5.2f} {sum(x >= .9 for x in c)/len(c) if c else 0:5.2f}")
    print('\n## CPU core-seconds in suspend / restore (runner thread + Firecracker process)')
    for lab, r in runs:
        print(f"  {lab:12s} {sum(e['cpu_ns'] for e in r['sus'])/1e9:7.1f} {sum(e['cpu_ns'] for e in r['res'])/1e9:7.1f}")


if __name__ == '__main__':
    main(sys.argv[1:])
