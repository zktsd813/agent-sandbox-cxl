#!/usr/bin/env python3
"""Summarize saved run21 evidence. No VM, device, or network access."""
import argparse
import ast
from collections import defaultdict
import difflib
import fcntl
import json
import math
from pathlib import Path
import re
import statistics
import subprocess


def distribution(values):
    values = sorted(values)
    if not values:
        return {"n": 0}
    return dict(n=len(values), min=values[0], median=statistics.median(values),
                p95=values[math.ceil(.95 * len(values)) - 1],
                p99=values[math.ceil(.99 * len(values)) - 1], max=values[-1])


def events(folder, marker):
    files = sorted(folder.glob("?-vmm.log"))
    if not files:
        files = sorted(folder.glob("*final-*-vmm.log.bin"))
    return [json.loads(line.split(marker, 1)[1]) for file in files
            for line in file.read_text().splitlines() if marker in line]


def summarize(folder, stage_samples):
    report = json.loads((folder / "report.json").read_text())
    hops = [h for h in report["transitions"] if h["kind"] in ("direct", "ept-adopt")]
    measured = [h for h in hops if h.get("measured", False)]
    host = report.get("measurement_host")
    parameters = ("mode", "name", "baseline", "memory_mib", "vcpus", "iterations", "warmup",
                  "dirty_mib", "dirty_lines", "resident_bench", "preclean", "clean_wait", "native", "fail")
    result = dict(result=report["result"], raw=str(folder), hops=len(hops),
        measured_hops=len(measured), arguments={k: report["arguments"][k] for k in parameters if k in report["arguments"]},
        source_commit=report.get("source_reference", {}).get("commit"),
        released_source_exit=report.get("released_source_exit"),
        host={k:v for k,v in host.items() if k not in ("processes", "numa_hardware")} if host else None,
        error=report.get("error"),
        payload_faults=[h["payload_ept_violations"] for h in hops if "payload_ept_violations" in h],
        measured_payload_faults=[h["payload_ept_violations"] for h in measured if "payload_ept_violations" in h],
        packet_bytes=distribution([h.get("packet_bytes", h.get("fast", {}).get("state_bytes", 0)) for h in hops]),
        pause_to_ack_ms=distribution([h["fast"]["guest_ack_ns"] / 1e6 for h in measured if "fast" in h]))
    # Join per-role log order to transitions, including warm-up before filtering.
    timings = events(folder, "RESTORE_TIMING ")
    result["stages_ms"] = {}
    for scope in sorted({t["scope"] for t in timings}):
        rows = [t for t in timings if t["scope"] == scope]
        # Logs are grouped by role. Each role exports/imports once per round.
        warmup = int(report["arguments"].get("warmup", 0))
        # Strip each role's warm-up separately, rather than a grouped prefix.
        selected = []
        logfiles = sorted(folder.glob("?-vmm.log")) or sorted(folder.glob("*final-*-vmm.log.bin"))
        for file in logfiles:
            role_rows = [json.loads(line.split("RESTORE_TIMING ", 1)[1])
                         for line in file.read_text().splitlines() if "RESTORE_TIMING " in line]
            role = re.search(r"(?:^|final-)([AB])-", file.name)[1]
            role_rows = [r for r in role_rows if r["scope"] == scope]
            direction = "source" if scope in ("ept_export", "direct_export") else "destination"
            expected = sum(h[direction] == role for h in hops)
            selected.extend(role_rows[:expected][warmup:])
        if not measured:
            selected = rows
        names = sorted({k for r in selected for k in r["stages_us"]})
        samples = {k: [r["stages_us"][k] / 1000 for r in selected if k in r["stages_us"]] for k in names}
        samples["total"] = [r["total_us"] / 1000 for r in selected]
        stage_samples[scope] = samples
        result["stages_ms"][scope] = {k: distribution(v) for k, v in samples.items()}
    result["table_pages"] = distribution([r["bytes"] // 4096 for r in events(folder, "EPT_CACHE_JSON ") if r["invalidate"]])
    commands = report.get("trace_commands", report.get("commands", []))
    result["heavy_commands"] = []
    for hop in hops:
        if "before_command" not in hop:
            continue
        index = hop["before_command"]
        command = next(c for c in commands if c.get("operation") == "run" and c["arguments"] == [index])
        receipt = command["receipt"]
        result["heavy_commands"].append(dict(index=index, rc=receipt["rc"],
            guest_s=receipt["end_s"] - receipt["start_s"],
            host_s=(command["host_receive_ns"] - command["host_send_ns"]) / 1e9))
    return result








def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=Path("implementation/virtual_machine/.local/run21"))
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("summary.json"))
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[3]
    with (repo / ".codex-runs/quiet.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        write_summary(args, repo)


def write_summary(args, repo):
    raw = args.raw.resolve()
    stage_samples = defaultdict(dict)
    trials = {p.parent.name: summarize(p.parent, stage_samples[p.parent.name]) for p in sorted(raw.glob("*/report.json"))}
    result = dict(schema="ept-adopt-results-v1", raw=str(raw), trials=trials)
    result["ept_violations"] = {}
    for mode in ("ept-adopt", "direct", "reuse-prepared"):
        tag = "observer-faults-"+mode
        if tag in trials and trials[tag]["result"] == "passed":
            result["ept_violations"][mode] = dict(trial=tag,
                all_hops=trials[tag]["payload_faults"], warm=distribution(trials[tag]["measured_payload_faults"]))
    result["scaling"] = {str(size): trials[f"adopt-{size}"] for size in (16, 256, 1024)
                         if f"adopt-{size}" in trials and trials[f"adopt-{size}"]["result"] == "passed"}
    result["latency_abab"] = {}
    for pair, other in (("direct", "direct"), ("reuse", "reuse-prepared")):
        blocks = []
        pooled = defaultdict(list)
        pooled_stages = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
        for arm, mode in enumerate(("ept-adopt", other, "ept-adopt", other)):
            tag = f"lat-{pair}-{arm}"
            if tag not in trials or trials[tag]["result"] != "passed":
                continue
            report = json.loads((raw/tag/"report.json").read_text())
            values = [h["fast"]["guest_ack_ns"] / 1e6 for h in report["transitions"] if h.get("measured")]
            pooled[mode].extend(values)
            for scope, columns in stage_samples[tag].items():
                for name, samples in columns.items():
                    pooled_stages[mode][scope][name].extend(samples)
            blocks.append(dict(arm=arm, mode=mode, trial=tag, pause_to_ack_ms=distribution(values), host=trials[tag]["host"]))
        result["latency_abab"][pair] = dict(blocks=blocks, pooled_ms={mode: distribution(v) for mode, v in pooled.items()},
            stages_ms={mode: {scope: {name: distribution(v) for name, v in columns.items()}
                             for scope, columns in scopes.items()} for mode, scopes in pooled_stages.items()})
    result["heavy_abab"] = {}
    result["heavy_pooled"] = {}
    result["heavy_blocks"] = {}
    for pair, other in (("direct", "direct"), ("reuse", "reuse-prepared")):
        groups = defaultdict(list)
        fixtures = defaultdict(list)
        blocks = defaultdict(list)
        for tag, trial in trials.items():
            match = re.fullmatch(r"heavy-"+pair+r"-([0-3])-\d+-([\w-]+)", tag)
            if not match or trial["result"] != "passed":
                continue
            mode = "ept-adopt" if int(match[1]) % 2 == 0 else other
            blocks[int(match[1])].append(tag)
            fixtures[mode, match[2]].extend(trial["heavy_commands"])
            fixtures[mode, "all"].extend(trial["heavy_commands"])
            for command in trial["heavy_commands"]:
                groups[(mode, match[2], command["index"])].append(command)
        result["heavy_abab"][pair] = [dict(mode=m, fixture=f, command=i,
            guest_s=distribution([v["guest_s"] for v in values]),
            host_s=distribution([v["host_s"] for v in values]))
            for (m, f, i), values in sorted(groups.items())]
        result["heavy_pooled"][pair] = [dict(mode=m, fixture=f,
            guest_s=distribution([v["guest_s"] for v in values]),
            host_s=distribution([v["host_s"] for v in values]))
            for (m, f), values in sorted(fixtures.items())]
        result["heavy_blocks"][pair] = [dict(arm=arm,
            mode="ept-adopt" if arm % 2 == 0 else other, trials=tags,
            measured_moves=sum(len(trials[tag]["heavy_commands"]) for tag in tags))
            for arm, tags in sorted(blocks.items())]
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(args.output)


if __name__ == "__main__":
    main()
