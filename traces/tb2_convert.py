#!/usr/bin/env python3
"""Terminal-Bench 2.0 Terminus-2 trajectories (ATIF, harborframework/terminal-bench-2-leaderboard) -> keystroke chunks
for `trx pty` (trx3.c). Untrusted text: nothing here executes it; chunks are only typed into a shell inside the VM.

Per bash_command call: keys = the keystrokes with tmux key names mapped to bytes (C-x -> control byte, Enter, Escape,
Tab, BSpace, arrows), allow = how long the agent let it run before typing the next chunk: its own `duration` for a
call that is not the last of its step, and for the last call the time to the next step's timestamp minus the earlier
calls' durations (at least `duration`, at most CAP s). gap = 1 s before the first call of a step, 0.1 s otherwise.

  tb2_convert.py summary RAW_DIR           per agent run: chunks, interactive starts, sum of allow
  (tb2.py imports chunks())
"""
import datetime, json, os, re, sys

CAP = 1800.0
KEYS = {"Enter": "\r", "C-m": "\r", "Escape": "\x1b", "Tab": "\t", "BSpace": "\x7f", "Space": " ", "Up": "\x1b[A",
        "Down": "\x1b[B", "Right": "\x1b[C", "Left": "\x1b[D", "Home": "\x1b[H", "End": "\x1b[F", "PageUp": "\x1b[5~",
        "PageDown": "\x1b[6~", "DC": "\x1b[3~"}
INTERACTIVE = re.compile(r"^\s*(vim?|nano|emacs|less|more|top|htop|ipython|ssh|telnet|nc|tmux|screen|gdb|mysql|psql|"
                         r"python3?|node|R|irb|sqlite3|bc|ghci|julia|redis-cli|mongo|ftp)\s*(\S+\.db)?\s*$")

def ts(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()

def key_bytes(k):
    if k in KEYS:
        return KEYS[k]
    m = re.fullmatch(r"C-([a-z\\\]\[@^_])", k)
    if m:
        c = m.group(1)
        return chr(ord(c) - 96) if c.isalpha() else chr({"\\": 28, "]": 29, "[": 27, "@": 0, "^": 30, "_": 31}[c])
    return k

def chunks(t, full_labels=False):
    steps = [s for s in t.get("steps", []) if s.get("source") == "agent"]
    out = []
    for i, st in enumerate(steps):
        calls = [c for c in st.get("tool_calls") or [] if c.get("function_name") == "bash_command"]
        nxt = ts(steps[i + 1]["timestamp"]) if i + 1 < len(steps) and steps[i + 1].get("timestamp") else None
        here = ts(st["timestamp"]) if st.get("timestamp") else None
        used = 0.0
        for j, c in enumerate(calls):
            a = c.get("arguments") or {}
            k = a.get("keystrokes")
            if not isinstance(k, str):
                continue
            d = float(a.get("duration") or 1.0)
            if j == len(calls) - 1 and nxt is not None and here is not None:
                allow = max(d, nxt - here - used)
            else:
                allow = d
            allow = min(max(allow, 0.1), CAP)
            used += d
            first_line = k.split("\n")[0]
            out.append({"step": i, "call": j, "keys": key_bytes(k), "raw": k if full_labels else k[:300], "duration": d,
                        "allow": round(allow, 3), "gap": 1.0 if j == 0 and out else (0.1 if out else 0.0),
                        "interactive_start": bool(INTERACTIVE.match(first_line)) and k.endswith("\n")})
    return out

def summary(raw):
    for agent in sorted(os.listdir(raw)):
        if not agent.lower().startswith("terminus"):
            continue
        n = inter = 0
        allow = []
        for f in sorted(os.listdir(os.path.join(raw, agent))):
            try:
                t = json.load(open(os.path.join(raw, agent, f)))
            except Exception:
                continue
            cs = chunks(t)
            n += len(cs)
            inter += sum(c["interactive_start"] for c in cs)
            allow.append((sum(c["allow"] for c in cs) / 60, f.split("__")[0]))
        allow.sort()
        tot = sum(a for a, _ in allow)
        print(f"{agent:38} chunks {n:6} interactive starts {inter:4}  allow sum {tot/60:6.1f} h  per task p50 {allow[len(allow)//2][0]:5.1f} p90 {allow[9*len(allow)//10][0]:5.1f} max {allow[-1][0]:6.1f} min")

if __name__ == "__main__" and sys.argv[1] == "summary":
    summary(sys.argv[2])
