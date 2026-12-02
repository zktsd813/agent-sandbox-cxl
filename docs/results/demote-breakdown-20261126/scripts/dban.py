#!/usr/bin/env python3
"""Analyze dbd.py run directories: per-phase demote_all time from guest kprobe traces,
host KVM exit/EPT counters, vCPU and pvcopyd CPU. Usage: dban.py RUN_DIR... [--json OUT]"""
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

LINE = re.compile(r"^\s*(\S+)-(\d+)\s+\[(\d+)\]\s+\S+\s+(\d+):\s+([pr])_(\w+):")
KVM_KEYS = ["exits", "halt_exits", "irq_exits", "io_exits", "mmio_exits", "pf_taken", "pf_fixed",
            "pf_fast", "pf_spurious", "pf_emulate", "tlb_flush", "remote_tlb_flush", "hypercalls",
            "insn_emulation", "request_irq_exits", "irq_injections", "halt_wakeup", "invlpg"]


def serial_fields(text):
    out = defaultdict(dict)
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r"TSC .*Detected ([\d.]+) MHz", line)
        if m:
            out["tsc_mhz"] = float(m.group(1))
        m = re.match(r"DEMOTE_RESULT (\d+) (.*)", line)
        if m:
            v = list(map(int, m.group(2).split()))
            keys = "scanned isolated migrated failed dropped kernel_ns pv_requests pv_bytes pv_host_wall_ns pv_host_cpu_ns fallback_pages".split()
            out[int(m.group(1))]["demote"] = dict(zip(keys, v))
        m = re.match(r"PV_STATS (\d+) (.*)", line)
        if m:
            v = list(map(int, m.group(2).split()))
            keys = "requests entries bytes host_wall_ns host_cpu_ns guest_wait_ns fallback_batches fallback_pages".split()
            out[int(m.group(1))]["pv_stats"] = dict(zip(keys, v))
        m = re.match(r"VMSTAT (\d+) (\S+) (-?\d+)", line)
        if m:
            out[int(m.group(1))].setdefault("vmstat", {})[m.group(2)] = int(m.group(3))
        m = re.match(r"NODE0_BEFORE (\d+) (.*)", line)
        if m:
            out[int(m.group(1))]["node0_before"] = {k: int(v) for k, v in re.findall(r"Node 0 (\S+): (\d+) kB", m.group(2))}
        m = re.match(r"BULK_STATS (\d+) (.*)", line)
        if m:
            out[int(m.group(1))]["bulk_stats"] = m.group(2).strip()
        m = re.match(r"KNOB_(OK|FAIL) (\S+) ?(\S*)", line)
        if m:
            out.setdefault("knobs", {})[m.group(2)] = m.group(3) if m.group(1) == "OK" else "FAIL"
        m = re.match(r"TRACE_STATS (\d+) (.*)", line)
        if m:
            out[int(m.group(1))]["trace_stats"] = m.group(2)
        m = re.match(r"PROBE_(OK|FAIL) (\S+)", line)
        if m:
            out.setdefault("probes", {})[m.group(2)] = m.group(1)
    return out


def parse_all(path):
    ev = []
    for line in path.read_text(errors="replace").splitlines():
        m = LINE.match(line)
        if m:
            task, p, cpu, ts, kind, fn = m.groups()
            ev.append((int(ts), kind, fn, p))
    return ev


def rtt(ev, mhz):
    """Per pv request: caller -> worker dispatch, send, recv wait, worker -> caller wake."""
    c2ns = 1000.0 / mhz
    caller = next((e[3] for e in ev if e[2] == "demote_all_store"), None)
    acc = {"dispatch": [], "send": [], "recv_wait": [], "wake_back": [], "caller_total": []}
    q = None
    w0 = w1 = None
    send = 0
    rx0 = None
    for ts, kind, fn, pid in ev:
        if pid == caller and fn == "pv_copy_batch" and kind == "p":
            q = ts
        elif pid == caller and fn == "pv_copy_batch" and kind == "r" and q is not None:
            acc["caller_total"].append((ts - q) * c2ns)
            if w1 is not None:
                acc["wake_back"].append((ts - w1) * c2ns)
            q = w0 = w1 = None
        elif fn == "pv_copy_workfn" and kind == "p" and q is not None:
            w0 = ts
            acc["dispatch"].append((ts - q) * c2ns)
            send = 0
        elif fn == "kernel_sendmsg" and pid != caller:
            if kind == "p":
                s0 = ts
            else:
                send += ts - s0
        elif fn == "kernel_recvmsg" and pid != caller:
            if kind == "p":
                rx0 = ts
            elif rx0 is not None:
                acc["recv_wait"].append((ts - rx0) * c2ns)
                rx0 = None
        elif fn == "pv_copy_workfn" and kind == "r" and w0 is not None:
            w1 = ts
            acc["send"].append(send * c2ns)
    return {k: dict(n=len(v), sum_ns=sum(v), med_us=sorted(v)[len(v) // 2] / 1e3 if v else 0) for k, v in acc.items()}


def parse_trace(path):
    ev = []
    pid = None
    for line in path.read_text(errors="replace").splitlines():
        m = LINE.match(line)
        if not m:
            continue
        task, p, cpu, ts, kind, fn = m.groups()
        if fn == "demote_all_store" and kind == "p":
            pid = p
        ev.append((int(ts), kind, fn, p))
    return [e for e in ev if e[3] == pid]


def phases(ev, mhz):
    c2ns = 1000.0 / mhz
    out = defaultdict(float)
    cnt = defaultdict(int)
    stacks = defaultdict(list)
    dur = defaultdict(float)
    for ts, kind, fn, _ in ev:
        if kind == "p":
            stacks[fn].append(ts)
        elif stacks[fn]:
            t0 = stacks[fn].pop()
            dur[fn] += (ts - t0) * c2ns
            cnt[fn] += 1
    # Batch-level segmentation inside each migrate_pages_batch call.
    seg = defaultdict(float)
    cur = None
    for ts, kind, fn, _ in ev:
        if fn == "migrate_pages_batch" and kind == "p":
            cur = dict(start=ts, mark=ts, state="unmap")
        elif cur is None:
            continue
        elif fn == "try_to_unmap_flush" and kind == "p":
            if cur["state"] == "unmap":
                seg["unmap"] += (ts - cur["mark"]) * c2ns
            else:
                seg["move"] += (ts - cur["mark"]) * c2ns
            cur.update(mark=ts, state="flush")
        elif fn == "try_to_unmap_flush" and kind == "r" and cur["state"] == "flush":
            seg["tlb_flush"] += (ts - cur["mark"]) * c2ns
            cur.update(mark=ts, state="prep")
        elif fn == "pv_copy_batch" and kind == "p":
            seg["copy_prep"] += (ts - cur["mark"]) * c2ns
            cur.update(mark=ts, state="copy")
        elif fn == "pv_copy_batch" and kind == "r":
            seg["pv_copy_wait"] += (ts - cur["mark"]) * c2ns
            cur.update(mark=ts, state="move")
        elif fn == "migrate_pages_batch" and kind == "r":
            seg["move" if cur["state"] in ("move", "prep") else "unmap"] += (ts - cur["mark"]) * c2ns
            cur = None
    total = dur.get("demote_all_store", 0.0)
    res = dict(total_ns=total, func_ns=dict(dur), func_calls=dict(cnt), batch_seg_ns=dict(seg))
    mp = dur.get("migrate_pages", 0.0) + dur.get("migrate_pages_demote", 0.0)
    res["top_ns"] = dict(lru_drain=dur.get("lru_add_drain_all", 0.0),
                         scan_isolate=total - dur.get("lru_add_drain_all", 0.0) - mp - dur.get("putback_movable_pages", 0.0),
                         migrate_pages=mp, putback=dur.get("putback_movable_pages", 0.0),
                         migrate_outside_batch=mp - dur.get("migrate_pages_batch", 0.0))
    return res


def snap_diff(snaps, a, b):
    sa = next(s for s in snaps if s["marker"] == a)
    sb = next(s for s in snaps if s["marker"] == b)
    dt = sb["t_ns"] - sa["t_ns"]
    kvm = {k: sb["kvm"].get(k, 0) - sa["kvm"].get(k, 0) for k in KVM_KEYS}
    vcpu = {k: sb["threads"][k][0] - sa["threads"][k][0] for k in sb["threads"] if "/KVM" in k and k in sa["threads"]}
    other = sum(sb["threads"][k][0] - sa["threads"][k][0] for k in sb["threads"] if "/KVM" not in k and k in sa["threads"])
    pv = 0
    if "pvcopyd" in sb and "pvcopyd" in sa:
        pv = sum(sb["pvcopyd"][k][0] - sa["pvcopyd"][k][0] for k in sb["pvcopyd"] if k in sa["pvcopyd"])
    return dict(dt_ns=dt, kvm=kvm, vcpu_run_ns=vcpu, qemu_other_run_ns=other, pvcopyd_run_ns=pv)


def analyze(d):
    d = Path(d)
    res = json.loads((d / "result.json").read_text())
    ser = serial_fields((d / "serial.txt").read_text(errors="replace"))
    mhz = ser.get("tsc_mhz", 2500.0)
    out = dict(run=d.name, args=res["args"], ok=res["ok"], probes=ser.get("probes", {}), knobs=ser.get("knobs", {}), rounds={})
    idle = snap_diff(res["snaps"], "IDLE_BEGIN", "IDLE_END")
    out["idle"] = idle
    for r in range(1, int(res["args"]["rounds"]) + 1):
        if r not in ser:
            continue
        R = dict(ser[r])
        t = d / f"trace-{r}.txt"
        if t.exists():
            ev = parse_trace(t)
            if ev:
                R["trace"] = phases(ev, mhz)
            if res["args"]["probes"] == "rtt":
                R["rtt"] = rtt(parse_all(t), mhz)
        try:
            w = snap_diff(res["snaps"], f"DEMOTE_BEGIN {r}", f"DEMOTE_END {r}")
            scale = w["dt_ns"] / idle["dt_ns"]
            w["kvm_net"] = {k: w["kvm"][k] - idle["kvm"][k] * scale for k in KVM_KEYS}
            R["host"] = w
        except StopIteration:
            pass
        out["rounds"][r] = R
    return out


def gib(R):
    return R["demote"]["migrated"] * 4096 / 2**30


def show(a):
    args = a["args"]
    print(f"== {a['run']}  type={args['type']} engine={args['engine']} probes={args['probes']} node1=host{args['host_node1']} ok={a['ok']}")
    for r, R in a["rounds"].items():
        if "demote" not in R:
            continue
        g = gib(R)
        dm = R["demote"]
        line = f"  r{r} migrated {dm['migrated']} ({g:.3f} GiB) failed {dm['failed']} kernel {dm['kernel_ns']/1e6:.1f} ms = {dm['kernel_ns']/1e9/g:.3f} s/GiB"
        if dm["pv_requests"]:
            line += f" | pv req {dm['pv_requests']} host wall {dm['pv_host_wall_ns']/1e9/g:.3f} s/GiB host cpu {dm['pv_host_cpu_ns']/1e9/g:.3f}"
        print(line)
        tr = R.get("trace")
        if tr:
            per = lambda ns: ns / 1e9 / g
            top = tr["top_ns"]
            print("    top  s/GiB: " + "  ".join(f"{k} {per(v):.3f}" for k, v in top.items()) + f"  (total {per(tr['total_ns']):.3f})")
            if tr["batch_seg_ns"]:
                print("    batch s/GiB: " + "  ".join(f"{k} {per(v):.3f}" for k, v in sorted(tr["batch_seg_ns"].items())))
            f = {k: v for k, v in tr["func_ns"].items() if k not in ("demote_all_store", "lru_add_drain_all", "migrate_pages", "migrate_pages_demote", "migrate_pages_batch", "migrate_pages_sync", "try_to_unmap_flush", "pv_copy_batch", "putback_movable_pages")}
            if f:
                print("    func s/GiB: " + "  ".join(f"{k} {per(v):.3f}({tr['func_calls'][k]})" for k, v in sorted(f.items(), key=lambda x: -x[1])))
        if R.get("rtt"):
            print("    pv request: " + "  ".join(f"{k} n={v['n']} med {v['med_us']:.0f} us sum {v['sum_ns']/1e9/g:.3f} s/GiB" for k, v in R["rtt"].items()))
        h = R.get("host")
        if h:
            k = h["kvm_net"]
            vc = sum(h["vcpu_run_ns"].values())
            print(f"    host: window {h['dt_ns']/1e6:.0f} ms, vCPU run {vc/1e6:.0f} ms, pvcopyd run {h['pvcopyd_run_ns']/1e6:.0f} ms | net exits {k['exits']:.0f}: halt {k['halt_exits']:.0f} irq {k['irq_exits']:.0f} io {k['io_exits']:.0f} mmio {k['mmio_exits']:.0f} EPT faults {k['pf_taken']:.0f} (fixed {k['pf_fixed']:.0f}) tlb_flush {k['tlb_flush']:.0f} hypercalls {k['hypercalls']:.0f}")
        if R.get("vmstat"):
            print("    vmstat: " + " ".join(f"{k}={v}" for k, v in R["vmstat"].items()))


if __name__ == "__main__":
    args = sys.argv[1:]
    js = None
    if "--json" in args:
        i = args.index("--json")
        js = args[i + 1]
        args = args[:i] + args[i + 2:]
    all_ = [analyze(d) for d in args]
    for a in all_:
        show(a)
    if js:
        Path(js).write_text(json.dumps(all_, indent=1))
