"""Join real command records to the one-second replay and train start-time predictors."""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
import json
import re
import shlex
from pathlib import Path

from a_common import LABELS, LATEST, NS, RUNS, STORE, library, ratio, read, records, series, write
import numpy as np

TB_RUNS = STORE / "tb2/runs"
TB_NATIVE = STORE / "step-locality/campaign-1128-062305-o8xc9khw/tb2rec"
PRICE = STORE / "wt48/64"
PILOTS = ("code-v4-chain", "code-v4", "code-v4-rl")
PATTERNS = {
    "test runner": r"^(?:(?:\./|vendor/bin/)?(?:pytest|py\.test|phpunit|rspec|nosetests|ctest|jest|vitest|mocha|busted|prove|tox|test\.sh|run[-_]tests(?:\.sh)?|bin/rails\s+test)|(?:python[\d.]*\s+-m\s+(?:pytest|unittest)|(?:go|cargo|npm|pnpm|yarn|mvnw?|gradlew?|bun)\s+(?:run\s+)?(?:test\w*|check|verify)|(?:make|gmake|ninja|rake)\b.*\b(?:test\w*|check|spec)|ruby\b.*\b(?:test|spec)/\S+|(?:ba)?sh\s+\S*(?:test|spec)\S*|php\s+\S*phpunit|\S*/test_[\w.-]+))\b",
    "package install": r"^(?:(?:apt(?:-get)?|apk|dnf|yum|pacman|pip[\d.]*|npm|pnpm|yarn|bundle|bundler|composer|gem|uv|conda|poetry|opam|cargo)\b.*\b(?:install|add|update|upgrade|sync|fetch|ci|init|dump-autoload)|python[\d.]*\s+-m\s+pip\b.*\b(?:install|download)|go\s+mod\s+download)\b",
    "build/compile": r"^(?:make|gmake|cmake|ninja|meson|gcc|g\+\+|cc|c\+\+|clang\+\+|clang|ld|rustc|ocaml(?:opt|c)|coqc|javac|configure|gradlew?|mvnw?|(?:go|cargo|npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:build|compile|package|clean|bench)|(?:ba)?sh\s+\S*build\S*|python[\d.]*\s+(?:-m\s+build|\S*setup\.py\s+(?:build\w*|bdist\w*)))(?=\s|$)",
    "edit": r"^(?:apply_patch|patch|tee|truncate|(?:sed|perl)\b.*(?:\s-i\S*)|(?:cat|echo|printf)\b.*(?:>>?|<<)|git\s+apply)(?=\s|$)",
    "python script": r"^python[\d.]*(?:\s|$)",
    "git": r"^git(?:\s|$)",
    "search/read": r"^(?:rg|grep|egrep|fgrep|ag|ack|find|fd|ls|cat|head|tail|nl|sed|awk|wc|pwd|stat|file|readlink|which|du|tree|less|more|diff)(?:\s|$)",
}
CATEGORIES = (*PATTERNS, "other", "unattributed")
CATEGORY = {k: i for i, k in enumerate(CATEGORIES)}
COMPILED = {k: re.compile(p, re.I) for k, p in PATTERNS.items()}
HEREDOC = re.compile(r"<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?")
KEYWORDS = {"time", "sudo", "env", "exec", "command", "nohup", "then", "do", "else", "if", "!", "{"}


@dataclass
class Command:
    source: str
    material: str
    trace: str
    vm: str
    index: int
    start: float
    end: float
    cpu: float
    text: str
    identity: str
    label: str
    bin_start: int
    actual_trace: str = ""


@dataclass
class Profile:
    cpu_by_class: np.ndarray
    commands: list
    identity: str
    vm: str


def shell_lines(text):
    pending = []
    for line in text.splitlines():
        if pending:
            if line.strip() == pending[0]:
                pending.pop(0)
            continue
        pending.extend(HEREDOC.findall(line))
        yield line


@lru_cache(maxsize=16384)
def segments(text):
    out = []
    lexer = shlex.shlex("\n;".join(shell_lines(text)), posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    tokens = []
    try:
        for token in lexer:
            if token and all(c in ";&|()\n" for c in token):
                if tokens:
                    out.append(tokens)
                    tokens = []
            else:
                tokens.append(token)
    except ValueError:
        pass
    if tokens:
        out.append(tokens)
    result = []
    for words in out:
        i = 0
        while i < len(words) and (words[i] in KEYWORDS or re.match(r"^\w+=", words[i])):
            i += 1
        if words[i:i+2] in (["bundle", "exec"], ["bundler", "exec"]):
            i += 2
        if i + 1 < len(words) and words[i] == "timeout" and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", words[i+1]):
            i += 2
        if i < len(words):
            tail = words[i:]
            result.append((Path(tail[0]).name, *tail[1:]))
    return tuple(result)


def classify(text):
    parts = [" ".join(x) for x in segments(text)]
    return next((k for k, regex in COMPILED.items() if any(regex.search(s) for s in parts)), "other")


def features(text):
    keys = []
    for command in segments(text):
        exe = command[0].lower()
        if exe in ("cd", "export", "set", "exit", "true", "echo"):
            continue
        arg = next((x.lower() for x in command[1:3] if re.fullmatch(r"[a-zA-Z][\w-]{0,22}", x)), "")
        keys.append((exe, arg))
    return tuple(dict.fromkeys(keys)) or (("", ""),)


def identity(material, trace):
    # Split SWE repositories as a unit because later tasks in a chain share a VM.
    return "tb/" + trace if material == "tb" else "swe/" + trace.rsplit("-", 1)[0]


def attribution(c, weights):
    assigned = weights.sum(axis=0)
    weights[-1] = np.maximum(c - assigned, 0)
    total = weights.sum(axis=0)
    np.divide(c, total, out=total, where=total > 0)
    weights *= total
    return weights


def cpu_sampler(path, col, width_ns):
    t, vm, cpu = np.loadtxt(path, delimiter=",", skiprows=1, usecols=(0, 1, col),
                            dtype=np.int64, unpack=True)
    grid = np.unique(t)
    order = np.lexsort((t, vm))
    t, vm, cpu = t[order], vm[order], cpu[order]
    first = np.r_[0, np.flatnonzero((np.diff(vm) != 0) | (np.diff(t) != 0)) + 1]
    cpu, t, vm = np.add.reduceat(cpu, first), t[first], vm[first]
    left_grid = np.r_[grid[0] - width_ns, grid[:-1]]
    left = left_grid[np.searchsorted(grid, t)]
    intervals = {}
    cuts = np.r_[0, np.flatnonzero(np.diff(vm)) + 1, len(vm)]
    for a, b in zip(cuts[:-1], cuts[1:]):
        intervals[int(vm[a])] = left[a:b], t[a:b], cpu[a:b]
    return intervals


@lru_cache(maxsize=None)
def inventory(path):
    return {e["name"]: e for e in read(path)["traces"]}


@lru_cache(maxsize=None)
def swe_text(path):
    raw = read(path)
    return [a["command"] for m in raw["messages"] if m["role"] == "assistant"
            for a in (m.get("extra") or {}).get("actions", [])]


def swe_source(entries, trace, chain):
    path = Path(entries[trace]["trace"])
    if not path.is_absolute():
        path = LATEST / path
        if not path.is_file():
            path = LATEST.with_name("agent-sandbox-cxl") / entries[trace]["trace"]
    siblings = [path]
    if chain:
        repo = re.match(r"(.+?)-\d", path.name)[1]
        order = sorted(p for p in path.parent.iterdir() if re.match(re.escape(repo) + r"-\d", p.name))
        i = order.index(path)
        siblings = (order[i:] + order[:i])[:8]
    return [(source_name(p), text) for p in siblings for text in swe_text(p)]


@lru_cache(maxsize=None)
def source_name(path):
    return read(path).get("instance_id") or path.name.removesuffix(".traj.json")


def swe_profiles(run):
    root = RUNS / run
    chain = run == "code-v4-chain"
    material = "coding" if chain else "rl"
    meta = read(root / "run.json")
    entries = inventory(Path(meta["candidates"]))
    vcpu = cpu_sampler(root / "vcpu.csv", 2, int(meta["sample_ms"] * 1e6))
    vmm = cpu_sampler(root / "vm.csv", 2, NS)
    boxes = {str(b["vm"]): b for b in records(root / "sandboxes.jsonl") if b.get("start_ns")}
    out = {}
    with np.load(root / "sim.npz") as sim:
        for vm, item in json.loads(str(sim["index"])).items():
            c = sim[f"{vm}_cpu_s"]
            if not len(c):
                continue
            box = boxes[vm]
            origin = box["start_ns"]
            trace = item["trace"]
            tc = swe_source(entries, trace, chain)
            if len(tc) != box["commands_total"]:
                raise ValueError(f"{run}/{vm} command-count mismatch {len(tc)} != {box['commands_total']}")
            weights = np.zeros((len(CATEGORIES), len(c)), np.float32)
            commands = []
            for row in box["commands"]:
                a, b = row["host_start_ns"], row["host_end_ns"]
                if a is None or b is None or b <= a:
                    continue
                actual_trace, text = tc[row["index"]]
                label = classify(text)
                cpu = 0.
                for sampler in (vcpu, vmm):
                    if int(vm) not in sampler:
                        continue
                    left, right, ns = sampler[int(vm)]
                    i, j = np.searchsorted(right, a, side="right"), np.searchsorted(left, b)
                    sl = slice(i, j)
                    overlap = np.minimum(b, right[sl]) - np.maximum(a, left[sl])
                    energy = ns[sl] * (overlap / (right[sl] - left[sl])) / NS
                    dest = ((right[sl] - origin) // NS).clip(0, len(c) - 1)
                    np.add.at(weights[CATEGORY[label]], dest, energy)
                    cpu += energy.sum()
                commands.append(Command(run, material, trace, vm, row["index"], (a-origin)/NS,
                                        (b-origin)/NS, cpu, text, identity(material, trace), label,
                                        max(0, (a-origin)//NS), actual_trace))
            out[vm] = (item, c, sim[f"{vm}_rss_kib"], sim[f"{vm}_cmd_s"],
                       Profile(attribution(c, weights), commands, identity(material, trace), vm))
    return out, boxes


def tb_commands(path, vm, source, origin=0):
    data = read(path)
    trace = data["task"]
    run = data["model"] + "/" + trace
    chunks, commands = [], []
    ongoing = False
    for c in data["commands"]:
        cmd = Command(source, "tb", trace, vm or run, c["idx"], (c["t0_ns"]-origin)/NS,
                      (c["t1_ns"]-origin)/NS, c["busy_ticks"]/100, c["raw"], identity("tb", trace),
                      classify(c["raw"]), (c["t0_ns"]-origin)//NS, run)
        if not cmd.text.strip() and ongoing:
            previous = commands[-1]
            cmd = replace(cmd, label=previous.label)
            commands[-1] = replace(previous, cpu=previous.cpu+cmd.cpu, end=cmd.end)
        else:
            commands.append(cmd)
        chunks.append(cmd)
        ongoing = not c["fg_shell"]
    return chunks, commands, data


def terminal_profiles(z):
    sources = defaultdict(list)
    for path in sorted(TB_RUNS.glob("Terminus2__*/*/result.json")):
        task = path.parent.name
        t = np.loadtxt(path.parent / "out/samples.tsv", usecols=0, skiprows=1, dtype=np.int64, ndmin=1)
        sources[task].append((path, t[0], int((t[-1]-t[0])//NS+1)))
    raw_ids = np.flatnonzero(z["wl"] == "tb2")
    rec_ids = np.flatnonzero(z["wl"] == "tb2rec")
    out, all_commands = {}, []
    for i, j in zip(raw_ids, rec_ids, strict=True):
        trace = str(z["trace"][i])
        c = series(z, i)
        assert trace == z["trace"][j]
        matches = sources[trace]
        index = next(k for k, (p, t, n) in enumerate(matches) if n == len(c))
        path, origin, _ = matches.pop(index)
        chunks, commands, data = tb_commands(path, None, "tb2-1125", origin)
        weights = np.zeros((len(CATEGORIES), len(c)), np.float32)
        for cmd in chunks:
            bins = np.arange(int(np.floor(cmd.start)), int(np.ceil(cmd.end)))
            overlap = np.minimum(cmd.end, bins+1) - np.maximum(cmd.start, bins)
            np.add.at(weights[CATEGORY[cmd.label]], bins, cmd.cpu * overlap / (cmd.end-cmd.start))
        np.testing.assert_allclose(weights.sum(0), c, atol=1e-5)
        last = {r["step"]: r for r in data["commands"]}
        idle = np.zeros(len(c)+1, dtype=int)
        for row in last.values():
            idx = np.clip((row["t1_ns"]-origin)//NS+1, 1, len(c))
            idle[idx] += max(0, round(row["allow"] - row["wall_ns"]/NS))
        bins = np.arange(len(c)) + np.cumsum(idle[:-1])
        spread = np.zeros((len(CATEGORIES), len(series(z, j))), np.float32)
        spread[:, bins] = weights
        np.testing.assert_allclose(spread.sum(0), series(z, j), atol=1e-5)
        shifted = [replace(cmd, bin_start=int(bins[cmd.bin_start])) for cmd in commands]
        out[int(j)] = Profile(spread, shifted, identity("tb", trace), str(path))
        all_commands.extend(commands)
    return out, all_commands


def primary_profiles(z):
    chain, _ = swe_profiles(PILOTS[0])
    single, _ = swe_profiles(PILOTS[1])
    direct, direct_boxes = swe_profiles(PILOTS[2])
    out = {}
    train = []
    chain_ids = np.flatnonzero(z["wl"] == LABELS["coding"])
    for i, (_, c, rss, _, prof) in zip(chain_ids, (p for p in chain.values() if len(p[1]) >= 30), strict=True):
        assert np.array_equal(c, series(z, i)) and np.array_equal(rss/1024, series(z, i, "rss"))
        out[int(i)] = prof
        train.extend(prof.commands)
    by_trace = defaultdict(list)
    for item, c, rss, ev, prof in single.values():
        if len(c) < 30 or not len(ev) or not item["completed"]:
            continue
        repeats = np.full(len(c), 4)
        for a, b in ev:
            repeats[max(int(a), 0):min(int(b)+1, len(c))] = 1
        by_trace[item["trace"]].append((c, rss, repeats, prof))
    ordinal = Counter()
    used = {}
    rl_ids = np.flatnonzero(z["wl"] == LABELS["rl"])
    for i in rl_ids:
        trace = str(z["trace"][i])
        key = (trace, ordinal[trace] % len(by_trace[trace]))
        c, rss, repeats, prof = by_trace[trace][key[1]]
        assert np.array_equal(np.repeat(c, repeats), series(z, i))
        assert np.array_equal(np.repeat(rss/1024, repeats), series(z, i, "rss"))
        if key not in used:
            bins = np.cumsum(repeats) - repeats
            shifted = [replace(cmd, bin_start=int(bins[cmd.bin_start]))
                       for cmd in prof.commands if cmd.bin_start < len(bins)]
            used[key] = Profile(np.repeat(prof.cpu_by_class, repeats, axis=1), shifted,
                                prof.identity, prof.vm)
            train.extend(prof.commands)
        out[int(i)] = used[key]
        ordinal[trace] += 1
    tb, tb_train = terminal_profiles(z)
    return out | tb, train + tb_train, direct, direct_boxes


def split_traces(profiles):
    ids = sorted({p.identity for p in profiles.values()})
    shuffle = np.random.default_rng(1).permutation(ids)
    return {k: ("train" if i < len(ids)//2 else "held-out") for i, k in enumerate(shuffle)}


def record_sources(z, profiles, split):
    material = {label: name for name, label in LABELS.items()}
    write("record_sources", (dict(record_id=i, material=material[z["wl"][i]], trace=z["trace"][i],
                                  group=z["group"][i], split=split[p.identity], source=p.commands[0].source
                                  if p.commands else None, source_vm_or_result=p.vm)
                             for i, p in profiles.items()))


def indicators(commands, cutoff, global_rate):
    # Only completed commands in the same VM contribute. A repeat signature has
    # priority; otherwise use the VM's aggregate history with a training prior.
    by_vm = defaultdict(list)
    for i, c in enumerate(commands):
        by_vm[c.source, c.vm].append((i, c))
    history = np.zeros(len(commands))
    for group in by_vm.values():
        hit, n = Counter(), Counter()
        all_hits = 0
        last_end = -np.inf
        for seen, (i, cmd) in enumerate(sorted(group, key=lambda r: (r[1].start, r[1].index))):
            if cmd.start < last_end:
                raise ValueError(f"Overlapping command history in {cmd.source}/{cmd.vm}")
            last_end = cmd.end
            key = features(cmd.text)
            history[i] = ((hit[key] + 2*global_rate)/(n[key]+2) if n[key] else
                          (all_hits+5*global_rate)/(seen+5))
            n[key] += 1
            positive = cmd.cpu >= cutoff
            hit[key] += positive
            all_hits += positive
    return history


def score_string(commands, rates, prior):
    broad, detail = rates
    return np.array([max(detail.get(k, broad.get(k[0], prior)) for k in features(c.text)) for c in commands])


def fit(commands, split):
    result, rows = {}, []
    is_train = np.array([split[c.identity] == "train" for c in commands])
    for cutoff in (2, 5):
        truth = np.array([c.cpu >= cutoff for c in commands])
        prior = truth[is_train].mean()
        broad, detail = ({}, {})
        for level, rates in enumerate((broad, detail)):
            n, hit = Counter(), Counter()
            for i in np.flatnonzero(is_train):
                keys = {k[0] if level == 0 else k for k in features(commands[i].text)}
                for k in keys:
                    n[k] += 1
                    hit[k] += truth[i]
            for k in n:
                parent = prior if level == 0 else broad[k[0]]
                rates[k] = (hit[k] + 12*parent) / (n[k]+12)
        scores = {"string": score_string(commands, (broad, detail), prior),
                  "history": indicators(commands, cutoff, prior)}
        for name, p in scores.items():
            order = np.argsort(-p[is_train])
            val, y = p[is_train][order], truth[is_train][order]
            ends = np.flatnonzero(np.r_[val[:-1] != val[1:], True])
            f1 = 2*np.cumsum(y)[ends]/(ends+1+y.sum())
            threshold = val[ends[np.argmax(f1)]]
            for label, mask in (("train", is_train), ("held-out", ~is_train)):
                rows.append(metrics(name, label, cutoff, truth[mask], p[mask] >= threshold, threshold))
            result[cutoff, name] = ((broad, detail), prior, threshold)
    write("prediction", rows)
    return result


def metrics(name, subset, cutoff, truth, pred, threshold):
    tp = (truth & pred).sum()
    return dict(rule=name, split=subset, heavy_core_s=cutoff, score_threshold=threshold, commands=len(truth),
                actual_heavy=truth.sum(), predicted_heavy=pred.sum(), true_positive=tp,
                precision=ratio(tp, pred.sum()), recall=ratio(tp, truth.sum()))


@lru_cache(maxsize=None)
def price_tb(path):
    chunks, _, _ = tb_commands(path, None, "pricecard")
    return {c.index: c for c in chunks}


def external_commands(z, direct):
    out = [c for _, _, _, _, prof in direct.values() for c in prof.commands]
    markers = {}
    for f in (TB_NATIVE / "steps").glob("*.jsonl"):
        ls = list(records(f))
        if ls:
            markers[tuple((r["k"], r["label"].strip()) for r in ls)] = f
    matches = []
    for f in sorted((TB_NATIVE / "native").glob("*/result.json")):
        vm = f.parent.name
        chunks, commands, data = tb_commands(f, vm, "tb2-1128-native")
        lookup = tuple((c.index, c.text.strip()) for c in chunks)
        steps = markers[lookup]
        matches.append(dict(native_vm=vm, task=data["task"], model=data["model"], commands=len(commands), chunks=len(chunks),
                            completed=data["completed"], matching_steps_vm=steps.stem,
                            steps_path=str(steps), native_result=str(f)))
        out.extend(commands)
    write("tb_native_join", matches)
    for f in sorted((PRICE / "physical/20261130T071838Z").glob("pricecard-*/*/events.jsonl")):
        condition = f.parent.parent.name
        manifest = read(PRICE / (condition + ".json"))
        active = {}
        for row in records(f):
            if row["event"] == "session_start":
                active.update(zip(row["slots"], row["records"]))
            if row["event"] != "command":
                continue
            vm = row["vm"]
            p = manifest["vms"][vm]
            if p["kind"] not in ("coding", "rl", "terminal"):
                continue
            material = "tb" if p["kind"] == "terminal" else p["kind"]
            record = active.get(vm, p["record_id"])
            trace = str(z["trace"][record]) if isinstance(record, int) else Path(record).parent.name
            # Some terminal sessions carry a log sequence path with task in the result.
            duration, text = row["exec_s"], row["command"]
            label = classify(text)
            if material == "tb":
                native = price_tb(Path(record))
                trace = native[row["source_index"]].trace
                text, label = native[row["source_index"]].text, native[row["source_index"]].label
            out.append(Command(condition, material, trace, f"{vm}/{row['session_id']}", row["index"],
                               row["s"]-duration, row["s"], row["cpu_s"], text, identity(material, trace),
                               label, int(row["s"]-duration), row.get("source") or trace))
    return out


def command_tables(z, profiles, primary, external):
    counters = defaultdict(Counter)
    for c in primary + external:
        counters[c.source, c.material, c.label].update(commands=1, cpu_core_s=c.cpu)
    write("command_cpu", (dict(source=s, material=m, command_class=k, **v,
                               cpu_share=ratio(v["cpu_core_s"], sum(counters[s, m, j]["cpu_core_s"] for j in CATEGORIES)))
                          for (s, m, k), v in sorted(counters.items())))
    burst = defaultdict(Counter)
    library_cpu = defaultdict(lambda: np.zeros(len(CATEGORIES)))
    names = {v: k for k, v in LABELS.items()}
    for i, p in profiles.items():
        m = names[z["wl"][i]]
        cpu = series(z, i)
        library_cpu[m] += p.cpu_by_class.sum(axis=1, dtype=np.float64)
        top = np.argmax(p.cpu_by_class, axis=0)
        for threshold in (2, 4):
            burst[m, threshold].update(top[cpu >= threshold])
    write("library_command_cpu", (dict(material=m, command_class=k, core_s=values[j],
                                       total_core_s=values.sum(), share=ratio(values[j], values.sum()))
                                  for m, values in library_cpu.items() for j, k in enumerate(CATEGORIES)))
    write("command_burst", (dict(material=m, threshold_logical=th, command_class=k, burst_vm_s=counts[j],
                                 total_burst_vm_s=counts.total(), share=ratio(counts[j], counts.total()))
                            for (m, th), counts in sorted(burst.items()) for j, k in enumerate(CATEGORIES)))
    ranking = sorted((c for c in primary + external if c.end > c.start), key=lambda c: -c.cpu)[:20]
    write("top_commands", (dict(rank=i, source=c.source, material=c.material, trace=c.trace,
                                 command_trace=c.actual_trace, vm=c.vm, command_index=c.index,
                                 command=" ".join((c.text.strip().splitlines() or ["<PTY input only>"])[0].split())[:160], command_class=c.label,
                                 cpu_core_s=c.cpu, duration_s=c.end-c.start, mean_logical=c.cpu/(c.end-c.start))
                            for i, c in enumerate(ranking, 1)))
    tasks = defaultdict(Counter)
    for c in primary + external:
        if c.material != "tb":
            continue
        row = tasks[c.source, c.trace]
        row["total_core_s"] += c.cpu
        if c.label == "build/compile":
            row.update(compile_core_s=c.cpu, compile_commands=1)
    write("tb_compile", (dict(source=s, task=t, compile_core_s=v["compile_core_s"],
                              compile_commands=v["compile_commands"], total_core_s=v["total_core_s"],
                              compile_share=ratio(v["compile_core_s"], v["total_core_s"]))
                         for (s, t), v in sorted(tasks.items(), key=lambda item: (item[0][0], -item[1]["compile_core_s"]))))


def load():
    z = library()
    profiles, primary, direct, direct_boxes = primary_profiles(z)
    split = split_traces(profiles)
    command_tables(z, profiles, primary, external_commands(z, direct))
    fit_result = fit(primary, split)
    record_sources(z, profiles, split)
    write("trace_split", (dict(trace_unit=k, split=v) for k, v in sorted(split.items())))
    return z, profiles, split, fit_result, direct, direct_boxes


if __name__ == "__main__":
    load()
