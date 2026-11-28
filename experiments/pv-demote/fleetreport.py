#!/usr/bin/env python3
"""Summarize fleetvm manifests, host samples and unmodified tier results."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
import csv
import json
import math
from pathlib import Path

import pvmem
import pvreport as pv
from fleetvm import CONDITIONS, workload_key

# Read 47p historical runs alongside current manifests.
HANDOFF = ("E2-hm1", "E2-hm1s")


def manifest_paths(inputs):
    paths = set()
    for p in inputs:
        if (p / "campaign.json").is_file():
            paths.update(p.glob("*/manifest.json"))  # active trials are immediate children
        elif p.is_dir():
            paths.update(p.rglob("manifest.json"))
        else:
            paths.add(p)
    return sorted(paths)


def reference_key(path, m, vm):
    campaign = path.parent.resolve() if m["options"].get("condition") else None
    if m["options"].get("dram_reference"):
        campaign = Path(m["dram_reference"]).resolve().parent.parent
    return (campaign, m["host"], m["tier_sha256"], m.get("kernel_sha256"),
            workload_key(m["options"], m["vms"]), vm["slot"])


def sum_known(values):
    values = list(values)
    return sum(values) if values and all(x is not None for x in values) else None


def vcpu_cost(start, stop, count):
    a, b = start.get("vcpu_run_ns") or {}, stop.get("vcpu_run_ns") or {}
    if len(a) == count and a.keys() == b.keys() and all(
            a[t] is not None and b[t] is not None and a[t] <= b[t] for t in a):
        return sum(b[t] - a[t] for t in a) / 1e9
    first, last = start.get("vcpu") or {}, stop.get("vcpu") or {}
    if len(first.get("threads", {})) == count:
        return pv.vcpu_delta(first, last)
    return None


def replay_cpu(run, boundaries):
    first = boundaries.get((-1, "ready"), {})
    idx = run["commands"][-1]["idx"]
    for phase in ("end", "post-demote"):
        stop = boundaries.get((idx, phase), {})
        cost = vcpu_cost(first, stop, run["vcpus"])
        if cost is not None:
            return dict(vcpu_replay_core_s=cost, vcpu_replay_endpoint=phase,
                        vcpu_replay_core_s_est=None, vcpu_tick_offset_ms=None)
    # Separate a nearby, measured /proc/stat sample from an exact boundary delta.
    marker = boundaries.get((idx, "end"), {}).get("marker_ns")
    estimate = offset = None
    for sample in run.get("host", {}).get("vcpu_events", {}).get(str(idx), {}).values():
        if marker is None or not sample.get("hz"):
            continue
        lag = sample["t_ns"] - marker
        ticks = first.get("vcpu") or {}
        if abs(lag) <= 1e9 / sample["hz"] and len(ticks.get("threads", {})) == run["vcpus"]:
            cost = pv.vcpu_delta(ticks, sample)
            if cost is not None and (offset is None or abs(lag / 1e6) < abs(offset)):
                estimate, offset = cost, lag / 1e6
    return dict(vcpu_replay_core_s=None, vcpu_replay_endpoint=None,
                vcpu_replay_core_s_est=estimate, vcpu_tick_offset_ms=offset)


def step_cpu(run, end_at_last_command=False):
    boundaries = {(r["idx"],r["phase"]):r for r in run["host_memory"]["boundaries"]}
    windows, replay_costs, all_costs = [], [], []
    final_idx = run["commands"][-1]["idx"] if end_at_last_command else None
    for demote in run["demotions"]:
        idx = demote["idx"]
        phases = ("pre-handoff", "handoff-demoted") if "handoff" in run else ("end", "post-demote")
        start, stop = (boundaries.get((idx,phase),{}) for phase in phases)
        cost = None
        if "marker_ns" in start and "marker_ns" in stop:
            windows.append((start["marker_ns"], stop["marker_ns"]))
            cost = vcpu_cost(start, stop, run["vcpus"])
        all_costs.append(cost)
        if idx != final_idx or phases[0] != "end":
            replay_costs.append(cost)
    sampled = [x for x in all_costs if x is not None]
    full = sum_known(all_costs) if all_costs else 0
    return (windows if len(windows) == len(all_costs) else None,
            dict(vcpu_step_core_s=sum(sampled) if end_at_last_command and sampled else full,
                 vcpu_step_all_core_s=full, vcpu_step_sampled_intervals=len(sampled),
                 vcpu_step_replay_core_s=sum_known(replay_costs) if replay_costs else 0,
                 vcpu_step_replay_intervals=len(replay_costs),
                 demote_steps=len(all_costs)))


def daemon_work(path, windows, mode, expected_engine=None):
    total, queue = {}, []
    copy_bytes = requests = 0
    populated = reused = 0
    service = step = engine = pop = punch = discarded = 0
    ends = [b for _,b in windows or []]
    if path.exists():
        with path.open() as stream:
            for line in stream:
                r = json.loads(line)
                if r["kind"] == "total":
                    if total:
                        raise ValueError(f"{path}: duplicate VM totals")
                    total = r
                if r["kind"] == "populate":
                    populated += r["bytes"]
                    reused += r.get("reuse_bytes", 0)
                if r["kind"] not in ("request","discard","sync"):
                    continue
                service += r["cpu_ns"]
                engine += r.get("wait_ns", 0)  # devdax DISCARD can submit a DSA MEMFILL
                if r["kind"] == "request":
                    requests += 1
                    copy_bytes += r["bytes"]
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
    if total and (requests, copy_bytes) != (total["requests"], total["bytes"]):
        raise ValueError(f"{path}: COPY requests disagree with drained VM totals")
    for key, logged in (("populate_bytes", populated), ("reuse_bytes", reused)):
        if key in stats and logged != stats[key]:
            raise ValueError(f"{path}: populate records sum to {logged} for {key}, drained stats give {stats[key]}")
    return dict(daemon_service_core_s=service/1e9,
                step_daemon_core_s_est=step/1e9 if windows is not None else None,
                copy_requests=requests, copy_bytes=copy_bytes, copy_total_bytes=total.get("bytes",0),
                discard_bytes=discarded, dsa_wait_s=engine/1e9,
                copy_queue_s=sum(queue)/1e9 if mode=="shared" else None,
                copy_queue_p95_ms=queue[math.ceil(len(queue)*.95)-1]/1e6 if queue else None,
                copy_queue_max_ms=queue[-1]/1e6 if queue else None,
                populate_s=pop/1e9, punch_s=punch/1e9,
                populate_core_s=stats["populate_cpu_ns"]/1e9 if "populate_cpu_ns" in stats else None,
                punch_core_s=stats["punch_cpu_ns"]/1e9 if "punch_cpu_ns" in stats else None,
                reuse_bytes=stats.get("reuse_bytes"), populate_bytes=stats.get("populate_bytes"),
                mixed_rounds=stats.get("mixed_rounds"), urgent_quanta=stats.get("urgent_quanta"),
                private_daemon_core_s=(total["daemon_cpu_ns"]/1e9 if "daemon_cpu_ns" in total else None))


def guest_measurements(run, condition, options):
    out = Path(run["path"]) / "out"
    scan = condition in ("E2-scan", "E2-opt")
    batch = condition in ("E2-bp", "E2-opt")
    if "batch_promotion" in options:
        scan = condition not in ("DRAM", "E2-noscan")
        batch = options["batch_promotion"]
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
    raw = pv.table(out / "demote-all.tsv")
    if len(raw) != len(demotions) or any(any(d.get(k) != value for k, value in line.items())
                                         for d, line in zip(run["demotions"], raw)):
        raise ValueError(f"{out}: demotion counters disagree with demote-all.tsv")
    bounds = {(b["idx"], b["phase"]): b for b in run["host_memory"]["boundaries"]}
    issue = pvmem.replay_issue(run, check_rc=False)
    if issue:
        raise ValueError(f"{out}: {issue}")
    divergence = [str(c["idx"]) for c in run["commands"] if c.get("expected_rc") not in (None, c["rc"])]
    return dict(recording_rc_diverged=len(divergence), replay_rc_issue=",".join(divergence) or None,
                recording_rc_unknown=sum(c.get("expected_rc") is None for c in run["commands"]),
                guest_promotion_core_s=(delta["fault_ns"] + delta["worker_ns"])/1e9,
                hint_fault_core_s=delta["fault_ns"]/1e9, promotion_worker_core_s=delta["worker_ns"]/1e9,
                promotion_requests=delta["requests"], promotion_moved_pages=delta["moved"],
                pgpromote_pages=delta["pgpromote"], demote_pfn_probes=sum(p for _, p, _ in work),
                demote_list_visits=sum(v for _, _, v in work),
                **replay_cpu(run, bounds))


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
    "vcpu_step_core_s": "계측된 demotion 구간의 vCPU CPU 합 (core-초)",
    "vcpu_step_replay_core_s": "마지막 명령 end까지의 demotion 경계 vCPU CPU (core-초)",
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


def comparison_report(out, fleets, guests, handoffs, cohorts, write_markdown=True):
    measured = [r for r in fleets if "movement_core_s" in r]
    if not measured:
        return
    lines = ["# 여러 VM 동시 재생 결과", "",
             "DRAM은 같은 총 RAM의 단일 DRAM node다. E2는 lazy memfd, node 1의 4 KiB 반납과 32 MiB headroom을 쓴다. "
             "E2-mov는 node 0을 Movable로 부팅한다. E2-hm1은 각 VM의 무거운 명령 직전에 잔여 page를 옮긴다. "
             "현재 E2는 LRU scan을 쓰고 E2-noscan은 PFN을 순회한다.", "",
             "CPU 단위는 core-초다. 이동 합계는 host daemon 생존 기간 CPU, demote_all 호출자 system CPU, "
             "slow-tier hint fault와 승격 worker CPU, guest slab·bitmap CPU, host 출발·복귀 thread CPU의 합이다. "
             "vCPU는 ready부터 마지막 명령 end까지의 host thread CPU다. end가 비면 같은 명령의 post-demote를 쓴다. "
             "두 경계가 다 비면 정확한 값은 NA다. CSV의 별도 추정 열은 end marker에서 한 tick 이내의 표본을 쓴다. "
             "demotion 경계는 명령 종료부터 post-demote, 방법 1은 명령 전 demote 호출 양끝이다. "
             "vcpu_step_core_s는 양끝이 측정된 구간의 합이다. 부분합에는 측정한 구간 수를 붙인다. "
             "vcpu_step_replay_core_s는 마지막 명령 end까지 끝난 모든 demotion을 비교한다. "
             "host thread 전체 CPU는 daemon과 replay vCPU, host 출발·복귀를 더한다. vCPU에는 workload와 guest kernel 실행이 "
             "모두 들어간다. guest system은 /proc/stat의 system tick이다.", "",
             "무거운 명령은 대응 DRAM VM에서 guest CPU 1초 이상인 명령이다. tax는 명령별 wall 증가율을 "
             "그 DRAM CPU로 가중한다. 명령과 실측 종료 코드가 같은 짝만 분자와 분모에 넣는다. "
             "전체 tax도 모든 VM의 명령에 같은 가중치를 적용한다. "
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
        by_run = {(r["variant"], r["rep"]): r for r in rows}
        names = sorted({r["variant"] for r in rows}, key=lambda c: (c not in CONDITIONS, c))
        for field, title in FLEET_METRICS.items():
            data = []
            for name in names:
                a, b = (by_run.get((name, rep), {}).get(field) for rep in (1, 2))
                spread = abs(b - a) if a is not None and b is not None else None
                display = [a, b]
                if field == "vcpu_step_core_s":
                    for i, rep in enumerate((1, 2)):
                        trial = by_run.get((name, rep))
                        if trial and trial["vcpu_step_sampled_intervals"] < trial["demote_steps"]:
                            display[i] = f"{fmt(display[i])} ({trial['vcpu_step_sampled_intervals']}/{trial['demote_steps']})"
                            spread = None
                if (name, 2) in by_run:
                    noise.append(dict(campaign=str(cohort[0]), condition=name, metric=field, rep1=a, rep2=b, spread=spread))
                data.append((name, *display, spread))
            table(title, ("조건", "1회", "2회", "폭"), data)
        vm_rows = [v for v in guests if cohorts[v["run"]] == cohort]
        table("DRAM과 종료 코드가 달라 제외한 무거운 명령 수", ("조건", "회차", "개"),
              ((r["variant"], r["rep"], r["heavy_rc_excluded"]) for r in rows))
        table("VM별 heavy tax (%)", ("조건", "회차", "VM", "trace", "tax (%)"),
              ((v["variant"], v["rep"], v["vm"], v["trace"], v["heavy_tax_pct"]) for v in vm_rows))
        base, mov = by_run.get(("E2", 1)), by_run.get(("E2-mov", 1))
        if base and mov:
            base_vms = {v["vm"]: v for v in vm_rows if v["run"] == base["run"]}
            deltas = []
            for v in [mov] + [v for v in vm_rows if v["run"] == mov["run"]]:
                slot = v.get("vm", "전체")
                ref = base if slot == "전체" else base_vms[slot]
                a, b = ref["heavy_tax_pct"], v["heavy_tax_pct"]
                system, base_system = v["guest_system_core_s"], ref["guest_system_core_s"]
                deltas.append(dict(campaign=str(cohort[0]), vm=slot, trace=v.get("trace"), reference=base["run"],
                                   movable=mov["run"], tax_delta_pp=b-a if None not in (a,b) else None,
                                   guest_system_delta_core_s=system-base_system if None not in (system, base_system) else None))
                if slot == "전체":
                    for key, delta in (("fleet_node2_mapped_avg_gib", "fleet_cxl_delta_gib"),
                                       ("host_node2_avg_gib", "host_cxl_delta_gib")):
                        deltas[-1][delta] = mov[key] - base[key] if None not in (mov[key], base[key]) else None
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
    if write_markdown:
        (out / "summary.md").write_text("\n".join(lines) + "\n")


def report(inputs, out, threshold=1.0, *, write_markdown=True):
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
                refs[reference_key(path,m,v)].append({k:run[k] for k in (
                    "name","trace_sha256","image","vm_mib","gap_cap","kernel_sha256","kernel","completed",
                    "commands","condition","node0_mib","node1_mib","pv_condition","qemu_rc","hz") if k in run})
    references = {k:pv.references(runs, threshold, open_loop=k[0] is not None) for k,runs in refs.items()}
    fleets, guests, heavy, handoffs = [], [], [], []
    cohorts = {}
    for path, m in manifests:
        opts = m["options"]
        mode = opts["mode"]
        condition = opts.get("condition")
        variant = " ".join([condition or mode, *["--" + key.replace("_", "-") for key in
                          ("batch_promotion","tuned","remote_memmap") if opts.get(key)]])
        tag = dict(condition=condition or mode, rep=opts.get("rep", 0), variant=variant)
        cohorts[str(path)] = (path.parent, m["host"], m["tier_sha256"], m["kernel_sha256"], workload_key(opts, m["vms"]))
        row = dict(run=str(path), **tag, mode=mode, k=len(m["vms"]), state=m["state"], error=m.get("error"),
                   tcg=opts["tcg"], tuned=opts.get("tuned"), batch_promotion=opts.get("batch_promotion"),
                   remote_memmap=opts.get("remote_memmap"), headroom_mib=opts.get("headroom_mib"),
                   pressure_hold_ms=opts.get("pressure_hold_ms"), reuse_populated=opts.get("reuse_populated"),
                   priority=opts.get("priority"), all_replays_overlap_s=m.get("all_replays_overlap_s"))
        fleets.append(row)
        if condition in HANDOFF:
            row["planned_handoffs"] = sum(len(v.get("heavy_idx", [])) for v in m["vms"])
        vrows, starts, stops = [], [], []
        for v in m["vms"]:
            if m["state"] != "complete" and not (m["state"] == "failed" and condition in HANDOFF and v.get("valid")):
                continue
            directory = path / v["directory"]
            run, = pv.load([directory/"result.json"])
            ref = references.get(reference_key(path,m,v),{}).get(pv.identity(run),{})
            summary, commands = pv.summarize(run, ref, open_loop=bool(condition))
            for actual, c in zip(run["commands"], commands, strict=True):
                if c["heavy"]:
                    heavy.append(dict(run=str(path),**tag,fleet_state=m["state"],vm=v["directory"],idx=c["idx"],trace=v["name"],
                                      comparable=c["comparable"],tax_pct=c["tax_pct"],wall_s=c["wall_s"],
                                      rc=c["rc"], reference_rc=ref[c["idx"]]["rc"], recorded_rc=actual.get("expected_rc"),
                                      reference_wall_s=ref[c["idx"]]["wall_ns"]/1e9,
                                      reference_cpu_s=ref[c["idx"]]["cpu_s"]))
            windows, cpu = step_cpu(run, end_at_last_command=bool(condition))
            work = daemon_work(directory/"pvcopyd.jsonl",windows,mode,v["engine"] if condition else None)
            ops = [o for o in run["operations"] if o["operation"]=="demote_all"]
            kernel = (sum(o["guest_kernel_cpu_ns"] for o in ops)/1e9
                      if [o["idx"] for o in ops] == [d["idx"] for d in run["demotions"]] else None)
            guest = dict(run=str(path),**tag,fleet_state=m["state"],vm=v["directory"],cid=v["cid"],trace=v["name"],engine=v["engine"],
                         heavy_tax_pct=summary["heavy_tax_pct"],heavy_commands=summary["heavy_expected"],
                         heavy_matched=summary["heavy_n"],tax_valid=summary["tax_valid"],
                         full_dram_match=summary["full_dram_pair"] and (bool(condition) or all(c["comparable"] for c in commands)),
                         commands=len(commands),
                         dram_rc_diverged=sum(c["paired"] and c["rc"] != ref[c["idx"]]["rc"] for c in commands),
                         heavy_rc_excluded=sum(c["heavy"] and c["paired"] and c["rc"] != ref[c["idx"]]["rc"] for c in commands),
                         heavy_matched_cpu_s=summary["heavy_matched_cpu_s"],
                         heavy_reference_cpu_s=sum(r["cpu_s"] for r in ref.values() if r["heavy"]),
                         guest_demote_kernel_core_s=kernel, **cpu,
                         guest_system_core_s=summary["cpu_sys_s"],
                         demote_migrated_pages=sum(d["migrated"] for d in run["demotions"]),
                         demote_failed_pages=sum(d["failed"] for d in run["demotions"]),
                         vcpu_replay_core_s=summary["host_vcpu_s"], **work)
            guest["step_host_core_s_est"] = sum_known([cpu["vcpu_step_all_core_s"],work["step_daemon_core_s_est"]])
            guest["accounted_move_core_s"] = sum_known([kernel,work["daemon_service_core_s"]])
            if condition:
                guest["full_dram_match"] &= len(commands) == min(v["command_count"], opts.get("max_commands") or v["command_count"])
                guest.update(guest_measurements(run, condition, opts))
                for field, key in (("demote_pv_bytes", "pv_bytes"), ("demote_dropped_pages", "dropped"),
                                   ("demote_fallback_pages", "fallback_pages")):
                    guest[field] = sum(d[key] for d in run["demotions"])
                guest["guest_copy_bytes"] = run["pv_stats"]["bytes"]
                tail = run.get("pvcopyd_after_guest_stats") or {}
                if guest["guest_copy_bytes"] + tail.get("bytes", 0) != guest["copy_bytes"]:
                    raise ValueError(f"{directory}: guest PV snapshot and trailing COPY bytes disagree with the VM total")
                for key in ("pgdemote_kswapd", "pgdemote_direct", "pgdemote_khugepaged"):
                    guest[key] = summary[key]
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
                    handoffs.append(dict(h, run=str(path), fleet_state=m["state"], vm=v["directory"], **tag))
                guest["handoffs"] = len(events)
                guest["guest_handoff_core_s"] = sum(e["guest"].get("shrink_cpu_ns", 0) + e["guest"]["scan_cpu_ns"] for e in events) / 1e9
                guest["host_depart_core_s"] = sum(e.get("depart_total_cpu_ns", e["pause_cpu_ns"]) for e in events) / 1e9
                guest["host_return_core_s"] = sum(e["return_cpu_ns"] for e in events) / 1e9
            guests.append(guest)
            vrows.append(guest)
            starts.append(run["ready_ns"])
            stops.append(next(t for t,s in run["markers"] if s.startswith("SWE_COMPLETE")))
        row["measured_vms"] = len(vrows)
        if m["state"] != "complete":
            continue  # individually complete VMs contribute no fleet totals for an aborted trial
        for key in ("daemon_service_core_s","guest_demote_kernel_core_s","vcpu_step_core_s","vcpu_replay_core_s",
                    "step_host_core_s_est","accounted_move_core_s","dsa_wait_s","copy_queue_s","copy_requests","copy_bytes","discard_bytes",
                    "demote_migrated_pages","demote_failed_pages","copy_total_bytes","vcpu_step_all_core_s",
                    "vcpu_step_replay_intervals","vcpu_step_replay_core_s","vcpu_step_sampled_intervals","demote_steps",
                    "populate_s","punch_s","populate_core_s","punch_core_s","reuse_bytes","populate_bytes"):
            row[key] = sum_known(v[key] for v in vrows)
        row["daemon_total_core_s"] = (sum_known(v["private_daemon_core_s"] for v in vrows) if mode=="legacy" else 0)
        if mode == "shared":
            totals, total = {}, {}
            with (path / "pvcopyd.jsonl").open() as log:
                for total in map(json.loads, log):
                    if total["kind"] == "total":
                        cid = total["cid"]
                        if cid in totals:
                            raise ValueError(f"{path}: duplicate drained total for CID {cid}")
                        totals[cid] = total["requests"], total["bytes"]
            if total.get("kind") != "daemon_total" or total["vms"]:
                raise ValueError(f"{path}: missing shared daemon drain")
            if condition and totals != {v["cid"]: (v["copy_requests"], v["copy_bytes"]) for v in vrows}:
                raise ValueError(f"{path}: per-VM COPY sums disagree with shared daemon totals")
            row.update(daemon_total_core_s=total["daemon_cpu_ns"]/1e9,max_waiting_vms=total["max_waiting_vms"],
                       mixed_rounds=total["mixed_rounds"],mixed_dsa_batches=total.get("mixed_dsa_batches"))
        for key in ("commands", "heavy_reference_cpu_s", "heavy_matched_cpu_s", "heavy_commands",
                    "heavy_matched", "heavy_rc_excluded", "dram_rc_diverged"):
            row[key] = sum(v[key] for v in vrows)
        weights = row["heavy_matched_cpu_s"]
        row["full_dram_match"] = all(v["full_dram_match"] for v in vrows)
        row["heavy_tax_pct"] = None
        if weights and row["full_dram_match"] and all(v["tax_valid"] or not (
                v["heavy_matched"] if condition else v["heavy_commands"]) for v in vrows):
            row["heavy_tax_pct"] = sum(v["heavy_tax_pct"] * v["heavy_matched_cpu_s"]
                                       for v in vrows if v["heavy_matched"]) / weights
        if condition:
            for key in ("guest_promotion_core_s", "guest_handoff_core_s", "guest_system_core_s", "host_depart_core_s",
                        "host_return_core_s", "handoffs", "promotion_requests", "promotion_moved_pages",
                        "recording_rc_diverged", "recording_rc_unknown",
                        "demote_pv_bytes", "guest_copy_bytes", "demote_dropped_pages", "demote_fallback_pages",
                        "demote_pfn_probes", "demote_list_visits", "hint_fault_core_s", "promotion_worker_core_s",
                        "pgpromote_pages", "pgdemote_kswapd", "pgdemote_direct", "pgdemote_khugepaged", "urgent_quanta"):
                row[key] = sum_known(v[key] for v in vrows)
            row["host_move_thread_core_s"] = row["host_depart_core_s"] + row["host_return_core_s"]
            row["host_observed_core_s"] = sum_known(row[k] for k in ("daemon_total_core_s", "vcpu_replay_core_s", "host_move_thread_core_s"))
            if row["vcpu_replay_core_s"] is None:
                row["vcpu_replay_core_s_est"] = sum_known(v["vcpu_replay_core_s"] if v["vcpu_replay_core_s"] is not None
                                                          else v["vcpu_replay_core_s_est"] for v in vrows)
                row["host_observed_core_s_est"] = sum_known(row[k] for k in (
                    "daemon_total_core_s", "vcpu_replay_core_s_est", "host_move_thread_core_s"))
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
    comparison_report(out, fleets, guests, handoffs, cohorts, write_markdown)
    return fleets


def validate_campaign(path, rows):
    plan = json.loads(path.read_text())
    expected = {(p["directory"], p["condition"], p["rep"]) for p in plan["runs"]}
    actual = {(Path(r["run"]).name, r["condition"], r["rep"]) for r in rows}
    issues = []
    if len(rows) != len(plan["runs"]) or actual != expected:
        issues.append(f"{path}: missing or extra trials (missing={expected-actual}, extra={actual-expected})")
    for r in rows:
        name = Path(r["run"]).name
        if Path(r["run"]).resolve().parent != path.resolve().parent:
            issues.append(f"{name}: trial belongs to a different campaign")
            continue
        if r["state"] != "complete" or r["k"] != plan["k"] or r["tcg"] != plan["tcg"]:
            issues.append(f"{name}: state={r['state']}, {r['measured_vms']}/{plan['k']} VMs, tcg={r['tcg']} ({r.get('error')})")
            continue
        required = [k for k in FLEET_METRICS if k != "copy_queue_s" or r["mode"] == "shared"]
        if not r["heavy_matched"]:
            required.remove("heavy_tax_pct")
        missing = [k for k in required if r.get(k) is None]
        if r["vcpu_step_sampled_intervals"] < r["demote_steps"]:
            missing.append(f"demotion vCPU intervals ({r['vcpu_step_sampled_intervals']}/{r['demote_steps']} measured)")
        if not r["full_dram_match"] or r["heavy_commands"] != r["heavy_matched"] + r["heavy_rc_excluded"]:
            missing.append("paired DRAM commands")
        if not r["all_replays_overlap_s"]:
            missing.append("concurrent replay")
        if r["condition"] in HANDOFF and r["handoffs"] != r["planned_handoffs"]:
            missing.append("planned hand-offs")
        if not plan["tcg"] and r["mode"] == "shared" and r["copy_requests"] and not r["dsa_wait_s"]:
            missing.append("DSA completion")
        if missing:
            issues.append(f"{name}: missing {', '.join(missing)}")
        if plan["tcg"] and r["condition"] == "E2-hm1":
            manifest = json.loads((Path(r["run"]) / "manifest.json").read_text())
            if manifest["options"].get("align_handoff") and manifest["handoff_isolation"]["overlap_ns"] <= 0:
                issues.append(f"{name}: missing simultaneous hand-off validation")
    if issues:
        raise ValueError("\n".join(issues))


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
