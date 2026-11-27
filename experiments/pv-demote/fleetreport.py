#!/usr/bin/env python3
"""Summarize fleetvm manifests, host samples and unmodified tier results."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
import csv
import json
import math
from pathlib import Path

import pvmem
import pvreport as pv
from fleetvm import CONDITIONS, HANDOFF, workload_key


def manifest_paths(inputs):
    paths = set()
    for p in inputs:
        if p.is_dir():
            paths.update(p.rglob("manifest.json"))
        else:
            paths.add(p)
    return sorted(paths)


def reference_key(path, m, vm):
    campaign = path.parent.resolve() if m["options"].get("condition") else None
    if m["options"].get("dram_reference"):
        campaign = Path(m["dram_reference"]).resolve().parent.parent
    return (campaign, m["host"], m["tier_sha256"], workload_key(m["options"], m["vms"]), vm["slot"])


def sum_known(values):
    values = list(values)
    return sum(values) if values and all(x is not None for x in values) else None


def vcpu_cost(start, stop, count):
    if "vcpu_run_ns" not in start and "vcpu_run_ns" not in stop:
        return pv.vcpu_delta(start.get("vcpu"), stop.get("vcpu"))
    a, b = start.get("vcpu_run_ns") or {}, stop.get("vcpu_run_ns") or {}
    keys = [t for t in a if a[t] is not None and b.get(t) is not None and b[t] >= a[t]]
    if len(keys) != count:
        return None  # incomplete interval (a vCPU thread exited before the boundary was read)
    return sum(b[t] - a[t] for t in keys) / 1e9


def step_cpu(run):
    boundaries = {(r["idx"],r["phase"]):r for r in run["host_memory"]["boundaries"]}
    windows, vcpus = [], []
    for demote in run["demotions"]:
        idx = demote["idx"]
        phases = ("pre-handoff", "handoff-demoted") if "handoff" in run else ("end", "post-demote")
        start, stop = (boundaries.get((idx,phase),{}) for phase in phases)
        if "marker_ns" not in start or "marker_ns" not in stop:
            return None, None
        windows.append((start["marker_ns"],stop["marker_ns"]))
        vcpus.append(vcpu_cost(start, stop, run["vcpus"]))
    return windows, sum_known(vcpus) if windows else 0


def daemon_work(path, windows, mode, expected_engine=None):
    total, queue = {}, []
    service = step = engine = pop = punch = discarded = 0
    ends = [b for _,b in windows or []]
    if path.exists():
        with path.open() as stream:
            for line in stream:
                r = json.loads(line)
                if r["kind"] == "total":
                    total = r
                if r["kind"] not in ("request","discard","sync"):
                    continue
                service += r["cpu_ns"]
                engine += r.get("wait_ns", 0)  # devdax DISCARD can submit a DSA MEMFILL
                if r["kind"] == "request":
                    if expected_engine and (r["engine"] != expected_engine or r["fallback"] or r["status"]):
                        raise ValueError(f"{path}: unsuccessful {expected_engine} COPY")
                    pop += r.get("populate_ns",0)
                    if "queue_wait_ns" in r:
                        queue.append(r["queue_wait_ns"])
                if r["kind"] == "discard":
                    punch += r.get("discard_ns",0)
                    discarded += r["bytes"]
                t0, t1 = r["t0_ns"], r["t1_ns"]
                i = bisect_right(ends,t0)
                while windows and i < len(windows) and windows[i][0] < t1:
                    a,b = windows[i]
                    step += r["cpu_ns"] * max(0,min(b,t1)-max(a,t0)) / max(1,t1-t0)
                    i += 1
    queue.sort()
    stats_file = path.with_name("daemon-stats.json")
    stats = json.loads(stats_file.read_text()) if stats_file.exists() else {}
    if mode != "dram" and not total:
        raise ValueError(f"no drained daemon totals in {path}")
    return dict(daemon_service_core_s=service/1e9,
                step_daemon_core_s_est=step/1e9 if windows is not None else None,
                copy_requests=total.get("requests",0), copy_bytes=total.get("bytes",0), discard_bytes=discarded, dsa_wait_s=engine/1e9,
                copy_queue_s=sum(queue)/1e9 if mode=="shared" else None,
                copy_queue_p95_ms=queue[math.ceil(len(queue)*.95)-1]/1e6 if queue else None,
                copy_queue_max_ms=queue[-1]/1e6 if queue else None,
                populate_s=pop/1e9, punch_s=punch/1e9,
                populate_core_s=stats["populate_cpu_ns"]/1e9 if "populate_cpu_ns" in stats else None,
                punch_core_s=stats["punch_cpu_ns"]/1e9 if "punch_cpu_ns" in stats else None,
                reuse_bytes=stats.get("reuse_bytes"), populate_bytes=stats.get("populate_bytes"),
                mixed_rounds=stats.get("mixed_rounds"), urgent_quanta=stats.get("urgent_quanta"),
                private_daemon_core_s=(total["daemon_cpu_ns"]/1e9 if "daemon_cpu_ns" in total else None))


def guest_measurements(run, condition):
    out = Path(run["path"]) / "out"
    scan = condition in ("E2-scan", "E2-opt")
    batch = condition in ("E2-bp", "E2-opt")
    settings = (out / "guest-opt.txt").read_text().splitlines()
    if ((out / "guest-opt-boot.txt").read_text().split() != ["N", "0", "0"] or
            settings[0].split() != [condition, "Y" if scan else "N", str(int(batch))] or "account 1" not in settings):
        raise ValueError(f"{out}: guest boot defaults or selected knobs differ")
    fields = "faults queued skipped moved failed pending batches retries requests worker_ns fault_ns pgpromote".split()
    stats = {}
    for line in (out / "hint-stats.txt").read_text().splitlines():
        phase, *values = line.split()
        stats[phase] = dict(zip(fields, map(int, values), strict=True))
    delta = {k: stats["complete"][k] - stats["ready"][k] for k in fields}
    if (stats["ready"]["pending"] or stats["complete"]["pending"] or min(delta.values()) < 0 or
            delta["queued"] != delta["moved"] + delta["failed"] or (not batch and delta["queued"])):
        raise ValueError(f"{out}: promotion counters did not drain")
    demotions = [d["idx"] for d in run["demotions"]]
    counter = out / "demote-scan-work.txt"
    work = [tuple(map(int, line.split())) for line in counter.read_text().splitlines()] if counter.exists() else []
    indices = [c["idx"] for c in run["commands"]]
    if condition == "DRAM":
        indices = []
    elif condition in HANDOFF:
        indices = [e["idx"] for e in run["handoff"]["events"]]
    if demotions != indices or [i for i, _, _ in work] != indices:
        raise ValueError(f"{out}: demotions differ from the selected command boundaries")
    bounds = {(b["idx"], b["phase"]): b for b in run["host_memory"]["boundaries"]}
    issue = pvmem.replay_issue(run)
    if issue and " returned " not in issue:
        raise ValueError(f"{out}: {issue}")
    # An exit code that differs from the recording is open-loop divergence, not a broken run;
    # the tax pairing already skips commands whose rc differs from the DRAM fleet.
    return dict(replay_rc_issue=issue or None,guest_promotion_core_s=(delta["fault_ns"] + delta["worker_ns"])/1e9,
                hint_fault_core_s=delta["fault_ns"]/1e9, promotion_worker_core_s=delta["worker_ns"]/1e9,
                promotion_requests=delta["requests"], promotion_moved_pages=delta["moved"],
                pgpromote_pages=delta["pgpromote"], demote_pfn_probes=sum(p for _, p, _ in work),
                demote_list_visits=sum(v for _, _, v in work),
                vcpu_replay_core_s=vcpu_cost(bounds[-1, "ready"], bounds[-1, "complete"], run["vcpus"]))


def average(samples, key, window, scale):
    if window[1] <= window[0]:
        return None
    times = [s["t_ns"] for s in samples]
    left = bisect_right(times, window[0]) - 1
    right = bisect_left(times, window[1])
    if left < 0 or right >= len(samples):
        return None
    covered = samples[left:right + 1]
    if any(s.get(key) is None for s in covered):
        return None
    points = [(s["t_ns"], s[key]/scale) for s in covered]
    area = pv.integral(points,[window])
    return area/((window[1]-window[0])/1e9) if area is not None else None


def write_csv(path, rows, empty_fields):
    fields = list(dict.fromkeys(k for row in rows for k in row)) or empty_fields
    with path.open("w") as f:
        writer = csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


FLEET_METRICS = {
    "movement_core_s": "계측한 전체 이동 CPU (core-초)",
    "host_observed_core_s": "daemon·replay vCPU·host 이동 thread의 전체 CPU (core-초)",
    "daemon_total_core_s": "공유 daemon 전체 CPU (core-초)",
    "guest_demote_kernel_core_s": "guest demotion 호출자 CPU (core-초)",
    "guest_promotion_core_s": "guest hint fault와 승격 worker CPU (core-초)",
    "guest_handoff_core_s": "guest bitmap·slab 준비 CPU (core-초)",
    "host_move_thread_core_s": "host 출발·복귀 thread CPU (core-초)",
    "vcpu_replay_core_s": "replay 전체 vCPU CPU (core-초)",
    "vcpu_step_core_s": "demotion 경계 vCPU CPU (core-초)",
    "guest_system_core_s": "replay 전체 guest system CPU (core-초)",
    "heavy_tax_pct": "전체 DRAM CPU 가중 heavy tax (%)",
    "host_node0_avg_gib": "host node 0 평균 사용량 (GiB)",
    "host_node2_avg_gib": "host node 2 평균 사용량 (GiB)",
    "fleet_node0_mapped_avg_gib": "fleet memfd의 host DRAM 평균 상주량 (GiB)",
    "fleet_node2_mapped_avg_gib": "fleet memfd의 host CXL 평균 상주량 (GiB)",
    "dsa_wait_s": "DSA 제출부터 완료까지 누적 대기 (초)",
    "copy_queue_s": "COPY 서비스 순서 누적 대기 (초)",
}

HANDOFF_METRICS = {
    "used_mib": "bitmap에 남은 양 (MiB)", "home_chunks": "서로 다른 2 MiB GPA chunk 수 (개)",
    "depart_pages": "출발 때 이동한 backing (4 KiB page)", "pause_ms": "VM 정지 (ms)",
    "pause_core_s": "정지 중 host CPU (core-초)", "depart_total_core_s": "전체 출발 thread CPU (core-초)",
    "shrink_core_s": "guest slab 회수 CPU (core-초)", "scan_core_s": "guest bitmap 작성 CPU (core-초)",
    "return_pages": "도착 뒤 되돌린 backing (4 KiB page)", "return_ms": "복귀 위치 확인까지 (ms)",
    "return_total_core_s": "복귀 thread CPU (core-초)", "return_pf_fixed": "복귀 worker 구간 pf_fixed (건)",
    "resume_to_return_pf_fixed": "재개부터 복귀 완료까지 pf_fixed (건)", "command_pf_fixed": "대응 명령 pf_fixed (건)",
}


def comparison_report(out, fleets, guests, handoffs, cohorts):
    measured = [r for r in fleets if "movement_core_s" in r]
    if not measured:
        return
    lines = ["# 여러 VM 동시 재생 결과", "",
             "DRAM은 같은 총 RAM의 단일 DRAM node다. E2는 lazy memfd, node 1의 4 KiB 반납과 32 MiB headroom을 쓴다. "
             "E2-mov는 node 0을 Movable로 부팅한다. E2-hm1은 각 VM의 무거운 명령 직전에 잔여 page를 옮기고 "
             "E2-hm1s는 먼저 slab을 줄인다. E2-scan은 LRU scan, E2-bp는 묶은 승격, E2-opt는 두 기능과 "
             "8 MiB headroom·populate 재사용·우선순위를 켠다.", "",
             "CPU 단위는 core-초다. 이동 합계는 host daemon 생존 기간 CPU, demote_all 호출자 system CPU, "
             "slow-tier hint fault와 승격 worker CPU, guest slab·bitmap CPU, host 출발·복귀 thread CPU의 합이다. "
             "vCPU는 host schedstat의 ready–complete 차분이다. "
             "demotion 경계는 보통 명령 종료부터 post-demote, 방법 1은 명령 전 demote 호출 양끝이다. "
             "host thread 전체 CPU는 daemon과 replay vCPU, host 출발·복귀를 더한다. vCPU에는 workload와 guest kernel 실행이 "
             "모두 들어간다. guest system은 /proc/stat의 system tick이다.", "",
             "무거운 명령은 대응 DRAM VM에서 guest CPU 1초 이상인 명령이다. tax는 명령별 wall 증가율을 "
             "그 DRAM CPU로 가중한다. 전체 tax도 모든 VM의 명령에 같은 가중치를 적용한다. "
             "두 번 측정한 조건의 폭은 두 값의 절대 차이다. tax 폭과 차이 단위는 %p다. "
             "비교할 heavy 명령이나 계수가 없으면 NA로 표시한다.", "",
             "host 사용량은 fleet의 첫 ready–마지막 complete 동안 MemTotal − MemFree의 시간 평균이다. "
             "fleet 상주량은 같은 구간에 QEMU의 numa_maps에서 관측한 memfd PTE의 시간 평균이다. "
             "두 값은 1초 표본을 선형 보간한다. GiB는 2³⁰ 바이트다. DSA 대기는 혼합 batch를 바이트로 나눈 "
             "제출–완료 wall 시간의 합이다. COPY queue 대기는 요청이 실행 순서를 기다린 시간의 합이다.", "",
             "hand-off 한 행은 VM 한 대의 명령 직전 경계다. bitmap set bit 단위는 4 KiB이고 "
             "2 MiB chunk 수는 해당 GPA를 덮는 home의 수다. 실제 이동 page 수는 sparse hole을 제외한다. "
             "정지는 QMP stop 요청부터 cont 응답까지다. 복귀는 재개 뒤 background move_pages와 위치 재조회다. "
             "pf_fixed는 해당 VM의 KVM counter 차분이며 TCG에서는 NA다.", ""]
    noise, movable = [], []
    def fmt(x):
        return "NA" if x is None else f"{x:.5f}" if isinstance(x, float) else str(x)

    def table(title, header, data):
        lines.extend([f"### {title}", "", "| " + " | ".join(header) + " |",
                      "|" + "---|" * len(header)])
        lines.extend("| " + " | ".join(fmt(x) for x in row) + " |" for row in data)
        lines.append("")

    groups = defaultdict(list)
    for r in measured:
        groups[cohorts[r["run"]]].append(r)
    for cohort, rows in groups.items():
        lines.extend([f"## {cohort[0].name} · K={rows[0]['k']}", ""])
        by_run = {(r["condition"], r["rep"]): r for r in rows}
        names = [c for c in CONDITIONS if any(r["condition"] == c for r in rows)]
        for field, title in FLEET_METRICS.items():
            data = []
            for name in names:
                a, b = (by_run.get((name, rep), {}).get(field) for rep in (1, 2))
                spread = abs(b - a) if a is not None and b is not None else None
                if (name, 2) in by_run:
                    noise.append(dict(campaign=str(cohort[0]), condition=name, metric=field, rep1=a, rep2=b, spread=spread))
                data.append((name, a, b, spread))
            table(title, ("조건", "1회", "2회", "폭"), data)
        vm_rows = [v for v in guests if cohorts[v["run"]] == cohort]
        table("VM별 heavy tax (%)", ("조건", "회차", "VM", "trace", "tax (%)"),
              ((v["condition"], v["rep"], v["vm"], v["trace"], v["heavy_tax_pct"]) for v in vm_rows))
        base, mov = by_run.get(("E2", 1)), by_run.get(("E2-mov", 1))
        if base and mov:
            base_vms = {v["vm"]: v for v in vm_rows if v["run"] == base["run"]}
            deltas = []
            for v in [mov] + [v for v in vm_rows if v["run"] == mov["run"]]:
                slot = v.get("vm", "전체")
                ref = base if slot == "전체" else base_vms[slot]
                a, b = ref["heavy_tax_pct"], v["heavy_tax_pct"]
                deltas.append(dict(campaign=str(cohort[0]), vm=slot, trace=v.get("trace"), reference=base["run"],
                                   movable=mov["run"], tax_delta_pp=b-a if None not in (a,b) else None,
                                   guest_system_delta_core_s=v["guest_system_core_s"]-ref["guest_system_core_s"]))
            movable.extend(deltas)
            for key, title in (("tax_delta_pp", "방법 2의 heavy tax 차이 (%p)"),
                               ("guest_system_delta_core_s", "방법 2의 guest system CPU 차이 (core-초)")):
                table(title, ("VM", "trace", "E2-mov − E2 1회"), ((v["vm"], v["trace"], v[key]) for v in deltas))
        events = [e for e in handoffs if cohorts[e["run"]] == cohort]
        if events:
            for key, title in HANDOFF_METRICS.items():
                table(title, ("조건", "회차", "VM", "trace", "명령 index", title),
                      ((e["condition"], e["rep"], e["vm"], e["trace"], e["idx"], e[key]) for e in events))
    write_csv(out / "repeat-spread.csv", noise, ("campaign", "condition", "metric", "rep1", "rep2", "spread"))
    write_csv(out / "movable.csv", movable, ("campaign", "vm", "trace", "tax_delta_pp", "guest_system_delta_core_s"))
    (out / "summary.md").write_text("\n".join(lines) + "\n")


def report(inputs, out, threshold=1.0):
    manifests = []
    for path in manifest_paths(inputs):
        m = json.loads(path.read_text())
        if "vms" in m and "node2_required_kib" in m:
            manifests.append((path.parent,m))
    if not manifests:
        raise ValueError("no fleetvm manifests")
    refs = defaultdict(list)
    for path, m in manifests:
        if m["state"] == "complete" and m["options"]["mode"] == "dram":
            for v in m["vms"]:
                run, = pv.load([path/v["directory"]/"result.json"])
                refs[reference_key(path,m,v)].append({k:run.get(k) for k in (
                    "name","trace_sha256","image","vm_mib","gap_cap","kernel_sha256","kernel","completed",
                    "commands","node1_mib","pv_condition","qemu_rc","hz")})
    references = {k:pv.references(runs,threshold) for k,runs in refs.items()}
    fleets, guests, heavy, handoffs = [], [], [], []
    cohorts = {}
    for path, m in manifests:
        opts = m["options"]
        mode = opts["mode"]
        condition = opts.get("condition")
        tag = dict(condition=condition or mode, rep=opts.get("rep", 0))
        cohorts[str(path)] = (path.parent, m["host"], m["tier_sha256"], m["kernel_sha256"], workload_key(opts, m["vms"]))
        row = dict(run=str(path), **tag, mode=mode, k=len(m["vms"]), state=m["state"], error=m.get("error"),
                   tcg=opts["tcg"], tuned=opts.get("tuned"), headroom_mib=opts.get("headroom_mib"),
                   pressure_hold_ms=opts.get("pressure_hold_ms"), reuse_populated=opts.get("reuse_populated"),
                   priority=opts.get("priority"), all_replays_overlap_s=m.get("all_replays_overlap_s"))
        fleets.append(row)
        if m["state"] != "complete":
            continue
        vrows, starts, stops = [], [], []
        for v in m["vms"]:
            directory = path / v["directory"]
            run, = pv.load([directory/"result.json"])
            ref = references.get(reference_key(path,m,v),{}).get(pv.identity(run),{})
            summary, commands = pv.summarize(run,ref)
            for c in commands:
                if c["heavy"]:
                    heavy.append(dict(run=str(path),**tag,vm=v["directory"],idx=c["idx"],trace=v["name"],
                                      comparable=c["comparable"],tax_pct=c["tax_pct"],wall_s=c["wall_s"],
                                      reference_wall_s=ref[c["idx"]]["wall_ns"]/1e9,
                                      reference_cpu_s=ref[c["idx"]]["cpu_s"]))
            windows, vcpu = step_cpu(run)
            work = daemon_work(directory/"pvcopyd.jsonl",windows,mode,v["engine"] if condition else None)
            ops = [o for o in run["operations"] if o["operation"]=="demote_all"]
            kernel = (sum(o["guest_kernel_cpu_ns"] for o in ops)/1e9
                      if len(ops)==len(run["demotions"]) else None)
            guest = dict(run=str(path),**tag,vm=v["directory"],cid=v["cid"],trace=v["name"],engine=v["engine"],
                         heavy_tax_pct=summary["heavy_tax_pct"],heavy_commands=summary["heavy_expected"],
                         heavy_matched=summary["heavy_n"],tax_valid=summary["tax_valid"],
                         full_dram_match=bool(ref and len(ref) == len(commands) and all(c["comparable"] for c in commands)),
                         heavy_reference_cpu_s=sum(r["cpu_s"] for r in ref.values() if r["heavy"]),
                         guest_demote_kernel_core_s=kernel,vcpu_step_core_s=vcpu,
                         guest_system_core_s=summary["cpu_sys_s"],
                         demote_migrated_pages=sum(d["migrated"] for d in run["demotions"]),
                         demote_failed_pages=sum(d["failed"] for d in run["demotions"]),
                         vcpu_replay_core_s=summary["host_vcpu_s"], **work)
            guest["step_host_core_s_est"] = sum_known([vcpu,work["step_daemon_core_s_est"]])
            guest["accounted_move_core_s"] = sum_known([kernel,work["daemon_service_core_s"]])
            if condition:
                guest.update(guest_measurements(run, condition))
                events = run.get("handoff", {}).get("events", [])
                if condition in HANDOFF and (not run["handoff"]["valid"] or [e["idx"] for e in events] != v["heavy_idx"]):
                    raise ValueError(f"{directory}: failed or missing hand-off")
                per_cmd = {c["idx"]: c for c in commands}
                for event in events:
                    c = per_cmd[event["idx"]]
                    h = pvmem.handoff_metrics(run, event, dict(c, valid=c["comparable"]))
                    if ref and not h["heavy"]:
                        raise ValueError(f"{directory}: hand-off before a non-heavy command")
                    if not opts["tcg"] and any(h[k] is None for k in
                            ("return_pf_fixed", "resume_to_return_pf_fixed", "command_pf_fixed")):
                        raise ValueError(f"{directory}: missing per-VM KVM counter")
                    h["depart_total_core_s"] = event.get("depart_total_cpu_ns", event["pause_cpu_ns"]) / 1e9
                    handoffs.append(dict(h, run=str(path), vm=v["directory"], **tag))
                guest["handoffs"] = len(events)
                guest["guest_handoff_core_s"] = sum(e["guest"]["shrink_cpu_ns"] + e["guest"]["scan_cpu_ns"] for e in events) / 1e9
                guest["host_depart_core_s"] = sum(e.get("depart_total_cpu_ns", e["pause_cpu_ns"]) for e in events) / 1e9
                guest["host_return_core_s"] = sum(e["return_cpu_ns"] for e in events) / 1e9
            guests.append(guest)
            vrows.append(guest)
            starts.append(run["ready_ns"])
            stops.append(next(t for t,s in run["markers"] if s.startswith("SWE_COMPLETE")))
        for key in ("daemon_service_core_s","guest_demote_kernel_core_s","vcpu_step_core_s","vcpu_replay_core_s",
                    "step_host_core_s_est","accounted_move_core_s","dsa_wait_s","copy_queue_s","copy_requests","copy_bytes","discard_bytes",
                    "demote_migrated_pages","demote_failed_pages",
                    "populate_s","punch_s","populate_core_s","punch_core_s","reuse_bytes","populate_bytes"):
            row[key] = sum_known(v[key] for v in vrows)
        row["daemon_total_core_s"] = (sum_known(v["private_daemon_core_s"] for v in vrows) if mode=="legacy" else 0)
        if mode == "shared":
            with (path / "pvcopyd.jsonl").open("rb") as log:
                total = json.loads(deque(log,maxlen=1)[0])
            if total["kind"] != "daemon_total" or total["vms"]:
                raise ValueError(f"{path}: missing shared daemon drain")
            row.update(daemon_total_core_s=total["daemon_cpu_ns"]/1e9,max_waiting_vms=total["max_waiting_vms"],
                       mixed_rounds=total["mixed_rounds"],mixed_dsa_batches=total.get("mixed_dsa_batches"))
        weights = sum(v["heavy_reference_cpu_s"] for v in vrows)
        row["heavy_reference_cpu_s"] = weights
        row["heavy_tax_pct"] = None
        if weights and all(v["full_dram_match"] and (v["tax_valid"] or not v["heavy_commands"]) for v in vrows):
            row["heavy_tax_pct"] = sum(v["heavy_tax_pct"] * v["heavy_reference_cpu_s"] for v in vrows if v["heavy_commands"]) / weights
        if condition:
            for key in ("guest_promotion_core_s", "guest_handoff_core_s", "guest_system_core_s", "host_depart_core_s",
                        "host_return_core_s", "handoffs", "promotion_requests", "promotion_moved_pages"):
                row[key] = sum_known(v[key] for v in vrows)
            row["host_move_thread_core_s"] = row["host_depart_core_s"] + row["host_return_core_s"]
            row["host_observed_core_s"] = sum_known(row[k] for k in ("daemon_total_core_s", "vcpu_replay_core_s", "host_move_thread_core_s"))
            row["movement_core_s"] = sum_known(row[key] for key in (
                "daemon_total_core_s", "guest_demote_kernel_core_s", "guest_promotion_core_s",
                "guest_handoff_core_s", "host_move_thread_core_s"))
        window = min(starts),max(stops)
        with (path/"host.jsonl").open() as f:
            samples = [{k:v for k,v in json.loads(line).items() if k!="dsa"} for line in f]
        row.update(replay_wall_s=(window[1]-window[0])/1e9,
                   host_node0_avg_gib=average(samples,"node0_used_kib",window,1<<20),
                   host_node2_avg_gib=average(samples,"node2_used_kib",window,1<<20),
                   fleet_cxl_avg_gib=average(samples,"fleet_cxl_bytes",window,1<<30),
                   slow_memfd_avg_gib=average(samples,"n1_memfd_bytes",window,1<<30))
        if condition:
            for node in (0, 2):
                row[f"fleet_node{node}_mapped_avg_gib"] = average(samples, f"fleet_node{node}_mapped_bytes", window, 1<<30)
    out.mkdir(parents=True,exist_ok=True)
    write_csv(out/"fleet.csv", fleets, ("run", "mode", "k", "state"))
    write_csv(out/"vms.csv", guests, ("run", "vm", "cid", "trace", "engine", "heavy_tax_pct"))
    write_csv(out/"heavy-commands.csv", heavy, ("run", "vm", "idx", "trace", "comparable",
                                               "tax_pct", "wall_s", "reference_wall_s", "reference_cpu_s"))
    write_csv(out/"handoffs.csv", handoffs, ("run", "condition", "vm", "trace", "idx", "used_mib", "home_chunks"))
    comparison_report(out, fleets, guests, handoffs, cohorts)
    return fleets


def validate_campaign(path, rows):
    plan = json.loads(path.read_text())
    expected = {(p["directory"], p["condition"], p["rep"]) for p in plan["runs"]}
    actual = {(Path(r["run"]).name, r["condition"], r["rep"]) for r in rows}
    if len(rows) != len(plan["runs"]) or actual != expected:
        raise ValueError(f"{path}: missing or extra trials")
    for r in rows:
        if r["state"] != "complete" or r["k"] != plan["k"] or r["tcg"] != plan["tcg"]:
            raise ValueError(f"{r['run']}: incomplete fleet or wrong accelerator")
        required = [k for k in FLEET_METRICS if k != "copy_queue_s" or r["mode"] == "shared"]
        if any(r.get(k) is None for k in required) or not r["all_replays_overlap_s"]:
            raise ValueError(f"{r['run']}: missing required measurement, DRAM match or concurrency")
        if r["condition"] in HANDOFF and not r["handoffs"]:
            raise ValueError(f"{r['run']}: no heavy hand-off measured")
        if not plan["tcg"] and r["mode"] == "shared" and not (r["copy_requests"] and r["dsa_wait_s"]):
            raise ValueError(f"{r['run']}: no observed DSA completion")
        if plan["tcg"] and r["condition"] == "E2-hm1":
            manifest = json.loads((Path(r["run"]) / "manifest.json").read_text())
            if manifest["handoff_isolation"]["overlap_ns"] <= 0:
                raise ValueError("missing simultaneous hand-off validation")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("inputs",nargs="+",type=Path)
    ap.add_argument("--out",type=Path,required=True)
    ap.add_argument("--heavy-cpu-s",type=float,default=1.)
    ap.add_argument("--campaign-plan", type=Path, help="validate the measured 47m matrix against campaign.json")
    args = ap.parse_args()
    rows = report(args.inputs,args.out,args.heavy_cpu_s)
    if args.campaign_plan:
        validate_campaign(args.campaign_plan, rows)
    for row in rows:
        print(json.dumps(row))
