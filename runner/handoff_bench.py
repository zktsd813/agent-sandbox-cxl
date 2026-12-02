"""Shared helpers for bare-metal EPT hand-off trials."""
from dataclasses import dataclass
import json
import re
import shlex
import time

MIB = 1024 * 1024
PAGE = 4096

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def source_fence_script(directory):
    # A zombie may be reaped between existence testing and reading /proc.
    # Read first; a failed read is safe only if that process entry is gone.
    return (f"read p expected < {directory}/fc.pid\n"
        "case \"$p:$expected\" in *[!0-9:]*|:|*:) exit 1 ;; esac\n"
        "[ \"$p\" -gt 1 ]\n[ \"$expected\" -gt 0 ]\n"
        "observed=0\nreason=missing\nif record=$(cat /proc/$p/stat 2>/dev/null); then\n"
        "record=${record##*) }\nset -- $record\nstate=$1\nshift 19\nobserved=$1\n"
        "case \"$observed\" in ''|*[!0-9]*) exit 1 ;; esac\n[ \"$observed\" -gt 0 ]\n"
        "if [ \"$observed\" != \"$expected\" ]; then reason=reused\n"
        "else case \"$state\" in Z|X) reason=$state ;; *) exit 1 ;; esac\nfi\n"
        "else [ ! -e /proc/$p/stat ] || exit 1\nfi\n"
        "printf 'FENCED %s %s\\nFENCE_STATE %s %s\\n' \"$p\" \"$expected\" \"$reason\" \"$observed\"")

@dataclass
class Grant:
    generation: int
    frames: set

def offset_ranges(offsets):
    result = []
    for offset in sorted(offsets):
        if result and result[-1]["offset"] + result[-1]["pages"] * PAGE == offset:
            result[-1]["pages"] += 1
        else:
            result.append({"offset": offset, "pages": 1})
    return result

class FrameAllocator:
    def __init__(self, start, end):
        require(0 <= start < end and (start | end) % PAGE == 0, "invalid allocator bounds")
        self.start, self.end = start, end
        self.free_ranges = [(start, end)]
        self.free_pages = (end-start)//PAGE
        self.grants = {}
        self.generation = 0
        self.events = []

    def allocate(self, owner, pages):
        require(type(pages) is int and 0 <= pages <= self.free_pages, "CXL private capacity exhausted")
        frames, remaining = [], pages
        while remaining:
            start, end = self.free_ranges[0]
            take = min(remaining, (end-start)//PAGE)
            stop = start + take*PAGE
            frames.extend(range(start, stop, PAGE))
            if stop == end:
                self.free_ranges.pop(0)
            else:
                self.free_ranges[0] = (stop, end)
            remaining -= take
        self.free_pages -= pages
        if owner not in self.grants:
            self.generation += 1
            self.grants[owner] = Grant(self.generation, set())
        grant = self.grants[owner]
        grant.frames.update(frames)
        self.events.append({"operation": "allocate", "owner": owner, "generation": grant.generation,
                            "pages": pages, "ranges": offset_ranges(frames)})
        return frames



    def summary(self):
        return {"capacity_bytes": self.end - self.start, "free_bytes": self.free_pages * PAGE,
                "allocated_bytes": sum(len(g.frames) * PAGE for g in self.grants.values()),
                "owners": {owner: {"generation": g.generation, "allocated_bytes": len(g.frames) * PAGE}
                           for owner, g in sorted(self.grants.items())}}

def promotion_layout(allocator, owner, memory_bytes):
    require(memory_bytes > 0 and memory_bytes % PAGE == 0, "invalid promotion RAM bytes")
    require(owner not in allocator.grants, "owner already has a promotion allocation")
    frames = allocator.allocate(owner, memory_bytes // PAGE)
    return {"mappings": [{"gpa": i * PAGE, "offset": offset} for i, offset in enumerate(frames)],
            "allocation_generation": allocator.grants[owner].generation}

def allocation_usage(allocator, owner, memory_bytes):
    return {"logical_bytes": memory_bytes, "private_mapped_bytes": memory_bytes,
            "allocated_private_bytes": len(allocator.grants[owner].frames) * PAGE}

@dataclass
class Sandbox:
    vm: int
    role: str = "A"
    tier: str = "dram"
    directory: str = ""
    epoch: int = 0
    plan: str = ""
    report: str = ""
    manifest: dict | None = None
    owner: str | None = None
    manifest_path: str = ""

class HandoffController:
    def raw(self, kind, text):
        name = f"{len(self.receipts):04d}-{kind}.txt"
        (self.out / name).write_text(text)
        self.receipts.append({"file": name, "kind": kind})
        return name
    def write_json(self, role, path, value, kind="write-json"):
        return self.write_bytes(role, path, json.dumps(value, separators=(",", ":")).encode(), kind)

    def event(self, s, event, label=None):
        pattern = f'"event":"{event}"' + (f',"label":"{label}"' if label else "")
        complete = re.escape(pattern)+r".*}[[:space:]]*$"
        raw, name = self.shell(s.role, f"n=0\nwhile ! grep -Eq {shlex.quote(complete)} {s.directory}/fc.log; do\n"
                   f"read p t < {s.directory}/fc.pid\nkill -0 \"$p\"\n"
                   f"! grep -Eq 'Kernel panic' {s.directory}/fc.log\n"
                   "n=$((n+1))\n[ $n -lt 9000 ]\nsleep .02\ndone\n"
                   f"grep -E {shlex.quote(complete)} {s.directory}/fc.log", "guest", 200)
        rows = [json.loads(line) for line in raw.splitlines() if line.startswith('{"event":')]
        rows = [r for r in rows if r["event"] == event and (not label or r.get("label") == label)]
        require(len(rows) == 1 and rows[0].get("ok", True), "Missing, duplicate or failed guest event")
        return {"file": name, "receipt": rows[0], "vm":s.vm, "role":s.role, "tier":s.tier, "epoch":s.epoch}

    def pause(self,s): self.api(s.role,s.directory,"/vm","PATCH",{"state":"Paused"})

    def resume(self,s): self.api(s.role,s.directory,"/vm","PATCH",{"state":"Resumed"})

    def wait_event(self, role, directory, event, label=None, timeout=120):
        pattern = f'"event":"{event}"'
        if label is not None:
            pattern += f',"label":"{label}"'
        complete = re.escape(pattern) + r'.*}[[:space:]]*$'
        raw, name = self.shell(role, f'n=0\nwhile ! grep -Eq {shlex.quote(complete)} {directory}/fc.log; do\n'
            f'read p s < {directory}/fc.pid\nkill -0 "$p"\n'
            f"! grep -Eq 'Kernel panic|TRACE_FATAL' {directory}/fc.log\n"
            f'n=$((n+1))\n[ $n -lt {timeout*50} ]\nsleep .02\ndone\n'
            f'grep -E {shlex.quote(complete)} {directory}/fc.log', 'guest', timeout+15)
        rows = [json.loads(line) for line in raw.splitlines() if line.startswith('{"event":')]
        rows = [r for r in rows if r.get('event') == event and (label is None or r.get('label') == label)]
        require(len(rows) == 1 and rows[0].get('ok', True), f'Guest event failed: {raw}')
        return {'file': name, 'receipt': rows[0]}

    def trace_command(self, s, operation, *args, event=None, timeout=180):
        self.serial_number += 1
        token = f'v{s.vm}e{s.epoch}c{self.serial_number}'
        command = f'{operation} {args[0]} {token}' if operation in ('run', 'run_async') else ' '.join([operation, token, *map(str,args)])
        sent_ns = time.monotonic_ns()
        self.shell(s.role, f"printf '%s\\n' {shlex.quote(command)} > {s.directory}/input", 'guest-input')
        row = self.wait_event(s.role, s.directory, event or 'trace_identity', token, timeout)
        row.update(vm=s.vm, role=s.role, tier=s.tier, epoch=s.epoch, operation=operation, arguments=list(args),
                   host_send_ns=sent_ns, host_receive_ns=time.monotonic_ns())
        self.commands.append(row)
        return row

    def frame(self, s, row, prefix, kind):
        raw = self.fetch_bytes(s.role, s.directory + '/fc.log', kind + '-serial')
        token = row['receipt']['label']
        match = re.search(rf'{prefix}_BEGIN {re.escape(token)} ([0-9]+)\r?\n(.*?){prefix}_END {re.escape(token)}', raw.decode(), re.S)
        require(match is not None, 'Missing guest export frame')
        data = base64.b64decode(''.join(match[2].split()), validate=True)
        require(len(data) == int(match[1]), 'Truncated guest export frame')
        name = f'{len(self.receipts):04d}-{kind}.bin'
        (self.out / name).write_bytes(data)
        self.receipts.append({'file': name, 'kind': kind})
        return data, name
