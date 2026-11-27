#!/usr/bin/env python3
"""Summarize single-VM E2 and E2-mov replays against the matching runs44 DRAM trace."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import struct

import pvmem
import pvreport as pv

BASE42E = "12ba9df0abff2030152575f1be3bd63d18e24c6af776f4b5f05cdc344f103742"
PAGE_KIB = 4


def boot_memory(run, out):
    maps = json.loads((out.parent / "pv-maps.json").read_text())
    ranges = defaultdict(list)
    for backend in run["host_memory"]["backends"]:
        for index in backend["maps"]:
            gpa, size, _, offset = maps[index].split(":")
            ranges[backend["node"]].append(tuple(int(x, 0) for x in (gpa, size, offset)))
    sections = re.findall(r"^\s*([\da-f]+)-([\da-f]+) : Kernel (code|rodata|data|bss)$",
                          (out / "iomem-boot.txt").read_text(), re.M)
    if {part for _, _, part in sections} != {"code", "rodata", "data", "bss"}:
        raise ValueError(f"{out}: incomplete kernel image in iomem")
    image = [0, 0]
    for lo, hi, part in sections:
        start, end = int(lo, 16), int(hi, 16) + 1
        nodes = [n for n, regions in ranges.items()
                 if any(gpa <= start < end <= gpa + size for gpa, size, _ in regions)]
        if len(nodes) != 1:
            raise ValueError(f"{out}: cannot locate kernel {part} in FlatView")
        image[nodes[0]] += end - start
    return ranges, image


def verify_movable(run, out, ranges, image):
    """Cross-check guest CPU affinity, memory tiers and kernel image against QMP GPA ranges."""
    layout = run["layout"]
    ncpu = run["vcpus"]
    cpulist = "0" if ncpu == 1 else f"0-{ncpu-1}"
    tiers = {int(n): int(t) for t, n in re.findall(r"^tier memory_tier(\d+) nodes (\d+)$", layout, re.M)}
    if (f"node0 cpus [{cpulist}]" not in layout or "node1 cpus []" not in layout
            or tiers.keys() != {0, 1} or tiers[0] >= tiers[1]):
        raise ValueError(f"{out}: unexpected CPU affinity or memory tiers")
    if not run["samples"] or any(s.get(k) != 0 for s in run["samples"]
            for k in ("n0_Slab", "n0_PageTables", "n0_KernelStack")):
        raise ValueError(f"{out}: missing or nonzero node 0 kernel counters during replay")

    srat = (out / "SRAT.bin").read_bytes()
    if srat[:4] != b"SRAT" or struct.unpack_from("<I", srat, 4)[0] != len(srat) or sum(srat) % 256:
        raise ValueError(f"{out}: invalid SRAT")
    cpus, hot = [], []
    pos = 48  # ACPI header and SRAT reserved fields
    while pos < len(srat):
        kind, length = struct.unpack_from("BB", srat, pos)
        if length < 2 or pos + length > len(srat):
            raise ValueError(f"{out}: invalid SRAT entry length")
        entry = srat[pos:pos + length]
        if kind == 0 and entry[4] & 1:  # Local APIC affinity
            pxm = int.from_bytes(entry[2:3] + entry[9:12], "little")
            cpus.append((entry[3], pxm))
        elif kind == 2 and entry[12] & 1:  # x2APIC affinity
            pxm, apic = struct.unpack_from("<II", entry, 4)
            cpus.append((apic, pxm))
        elif kind == 1 and entry[28] & 3 == 3 and int.from_bytes(entry[2:6], "little") == 1:
            hot.append(struct.unpack_from("<QQ", entry, 8))
        pos += length
    if len(cpus) != ncpu or len(set(cpus)) != ncpu or any(pxm != 1 for _, pxm in cpus):
        raise ValueError(f"{out}: SRAT APIC/PXM affinities {cpus}")

    [(dimm, size, offset)] = ranges[0]
    if (size != run["node0_mib"] << 20 or offset != 0
            or not any(base <= dimm and dimm + size <= base + length for base, length in hot)):
        raise ValueError(f"{out}: node 0 DIMM and SRAT hotplug range disagree")
    if image[0]:
        raise ValueError(f"{out}: kernel image on node 0")


def placement(run, ident):
    out = Path(run["path"]) / "out"
    ranges, image = boot_memory(run, out)
    if run.get("node0_movable"):
        verify_movable(run, out, ranges, image)
    zones = defaultdict(dict)
    for z in pv.table(out / "zones.tsv"):
        group = zones[z["idx"], z["phase"], z["node"]]
        if z["zone"] in group or z["reserved"] != z["present"] - z["managed"]:
            raise ValueError(f"{out}: inconsistent zone row {z}")
        group[z["zone"]] = z
    rows = []
    for n in pv.table(out / "kernel-memory.tsv"):
        key = n["idx"], n["phase"], n["node"]
        group = zones.pop(key)
        if not group or sum(z["managed"] for z in group.values()) * PAGE_KIB != n["total_kib"]:
            raise ValueError(f"{out}: zone and meminfo totals disagree at {key}")
        used = n["total_kib"] - n["free_kib"]
        pcp = sum(z["pcp_free"] for z in group.values()) * PAGE_KIB
        reserved = sum(z["reserved"] for z in group.values()) * PAGE_KIB
        counted = n["slab_kib"] + n["pt_kib"] + n["stack_kib"]
        if run.get("node0_movable") and n["node"] == 0:
            populated = [name for name, z in group.items() if z["present"]]
            if populated != ["Movable"] or n["total_kib"] != run["node0_mib"] * 1024 or reserved or counted:
                raise ValueError(f"{out}: node 0 placement failed at {key}")
        rows.append(dict(**ident, **n, used_kib=used, pcp_free_kib=pcp,
                         used_less_pcp_kib=used-pcp, reserved_kib=reserved, counted_kernel_kib=counted))
    phases = [(-1, "boot"), (-1, "ready"), *((c["idx"], "post-demote") for c in run["commands"]), (-1, "complete")]
    if zones or any([(r["idx"], r["phase"]) for r in rows if r["node"] == node] != phases for node in (0, 1)):
        raise ValueError(f"{out}: incomplete placement sequence")
    return rows, image[1]


def ref_key(run):
    accel = pvmem.accelerator(run)
    modules = tuple(run["kvm"][m]["loaded"] for m in ("kvm", "kvm_intel")) if accel == "kvm" else ()
    return accel, modules, run["vcpus"], run["vcpu_cpus"], run["vmm_cpus"], run["pv_42"], pv.identity(run)


def report(paths, out, runs44=None, configured_kernel=None):
    runs = [r for r in pv.load(paths) if r.get("pv_condition") == "E2"]
    if not runs:
        raise ValueError("no E2 or E2-mov result.json")
    configured_sha = hashlib.sha256(configured_kernel.read_bytes()).hexdigest() if configured_kernel else None
    refs = {}
    if runs44:
        for name in {r["name"] for r in runs}:
            for ref in pv.load([runs44 / name / "DRAM"]):
                if (pv.is_dram(ref) and ref["pv_42_configured"] and not pvmem.replay_issue(ref)
                        and not ref["host"]["other_vmms_max"]):
                    data = pv.references([ref], 1).get(pv.identity(ref))
                    if data:
                        refs[ref_key(ref)] = data, ref["path"]

    summaries, snapshots = [], []
    for run in runs:
        key = ref_key(run)
        if key not in refs and key[0] == "kvm" and run["kernel_sha256"] == configured_sha:
            # Explicit comparison of the rebuilt guest with the original runs44 binary.
            key = (*key[:-1], (*key[-1][:-1], BASE42E))
        ref, ref_path = refs.get(key, (None, None))
        r, boundaries, _ = pvmem.summarize(run, ref)
        if not (r["valid"] and run["pv_valid"] and run["pv_42_configured"]):
            raise ValueError(f"{run['path']}: invalid replay, COPY or E2 policy: {r['replay_issue']}")
        if any(r[k] is None for k in ("host_replay_s", "guest_kernel_s", "demote_cpu_s")):
            raise ValueError(f"{run['path']}: missing replay or demotion clocks")
        if key[0] == "kvm":
            if run["host"]["other_vmms_max"]:
                raise ValueError(f"{run['path']}: another VMM was active during the single-VM run")
            with (Path(run["path"]) / "pvcopyd.jsonl").open() as log:
                engines = {row.get("engine") for row in map(json.loads, log) if row.get("kind") == "request"}
            if engines != {"dsa"}:
                raise ValueError(f"{run['path']}: expected DSA COPY, got {engines}")
        if [d["idx"] for d in run["demotions"]] != [c["idx"] for c in run["commands"]]:
            raise ValueError(f"{run['path']}: missing command demotion")
        if runs44 and not r["tax_valid"]:
            raise ValueError(f"{run['path']}: missing compatible DRAM heavy commands")
        ident = dict(trace=run["name"], condition="E2-mov" if run.get("node0_movable") else "E2",
                     rep=run["rep"], accelerator=r["accelerator"])
        rows, node1_image_bytes = placement(run, ident)
        moves = {b["idx"]: b for b in boundaries if b.get("move_op") == "demote"}
        for row in rows:
            if row["node"] == 0 and row["phase"] == "post-demote":
                move = moves[row["idx"]]
                row.update(demote_cpu_s=move["move_cpu_s"], demoted_mib=move["moved_pages"] * PAGE_KIB / 1024,
                           demote_failed_pages=move["failed_pages"], step_end_total_cpu_s=move["step_end_total_cpu_s"])
        snapshots.extend(rows)
        boot, end = (next(n for n in rows if n["node"] == 1 and n["phase"] == phase) for phase in ("boot", "complete"))
        on_cxl = not run["node1_dram"]
        if run["host_memory"].get("residency_source"):
            for b in run["host_memory"]["boundaries"]:
                for name, host_node in (("m0", "0"), ("m1", "2" if on_cxl else "0")):
                    resident = (b.get("residency") or {}).get(name, {})
                    if not resident.get(host_node) or any(v for k, v in resident.items() if k != host_node):
                        raise ValueError(f"{run['path']}: {name} residency at {b['phase']}: {resident}")
        summaries.append(dict(**ident, heavy_tax_pct=r["heavy_tax_pct"], host_replay_s=r["host_replay_s"],
            guest_system_s=r["guest_kernel_s"], demote_cpu_s=r["demote_cpu_s"],
            step_end_total_cpu_s=r["step_end_total_cpu_s"],
            demoted_mib=r["demote_moved_pages"] * PAGE_KIB / 1024,
            cxl_end_counted_mib=end["counted_kernel_kib"]/1024 if on_cxl else None,
            cxl_boot_reserved_mib=boot["reserved_kib"]/1024 if on_cxl else None,
            cxl_image_mib=node1_image_bytes/(1 << 20) if on_cxl else None,
            kernel_sha256=run["kernel_sha256"], reference_sha256=key[-1][-1] if ref else None,
            reference_path=ref_path, path=run["path"]))

    out.mkdir(parents=True, exist_ok=True)
    pv.write_csv(out / "runs.csv", summaries)
    pv.write_csv(out / "placement.csv", snapshots)
    labels = ["trace", "condition", "rep", "accelerator"]
    panels = []
    for field, title in (("heavy_tax_pct", "DRAM 대비 heavy 명령 wall tax (%)"),
                         ("host_replay_s", "전체 replay (host ready–complete, 초)"),
                         ("guest_system_s", "guest system time (core-초)"),
                         ("demote_cpu_s", "명령 끝 demote_all 호출자 system + COPY daemon CPU (core-초)"),
                         ("step_end_total_cpu_s", "명령 end–post-demote 전체 host CPU (core-초)"),
                         ("demoted_mib", "명령 끝 migration 성공량 (MiB)"),
                         ("cxl_end_counted_mib", "끝 시점 CXL Slab + PageTables + KernelStack (MiB)"),
                         ("cxl_boot_reserved_mib", "CXL 부팅 예약량 (present − managed, MiB)"),
                         ("cxl_image_mib", "CXL의 kernel code + rodata + data + bss (MiB)")):
        panels.append(f"## {title}\n\n" + pv.markdown(summaries, labels+[field]))
    steps = [n for n in snapshots if n["node"] == 0 and n["phase"] == "post-demote"]
    for field, title in (("used_kib", "node 0 MemTotal − MemFree (KiB)"), ("pcp_free_kib", "node 0 PCP free (KiB)"),
                         ("used_less_pcp_kib", "node 0 잔여에서 PCP free를 뺀 관측값 (KiB)"),
                         ("demote_cpu_s", "demote_all 호출자 system + COPY daemon CPU (core-초)"),
                         ("demoted_mib", "migration 성공량 (MiB)"), ("demote_failed_pages", "migration 실패 (4 KiB 페이지)")):
        panels.append(f"## Step별 {title}\n\n" + pv.markdown(steps, labels+["idx", field]))
    (out / "summary.md").write_text("\n\n".join(panels)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--runs44", type=Path, help="directory containing TRACE/DRAM/result.json")
    parser.add_argument("--configured-kernel", type=Path, help="rebuilt guest explicitly paired with runs44's base42e hash")
    args = parser.parse_args()
    report(args.runs, args.out, args.runs44, args.configured_kernel)
