"""One worker, 100 objects per variant: who spends the time when a device appears in the host namespace.
CPU of systemd-udevd (with reaped workers) and systemd-networkd is read from /proc before and after. Root; cleans up cb*."""
import os, subprocess, time
os.sched_setaffinity(0, {0})
IP, TICK = "/usr/sbin/ip", os.sysconf("SC_CLK_TCK")
def daemon_cpu(comm):
    total = 0.0
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)
            if f[0].split("(", 1)[1] in comm:
                v = f[1].split()
                total += sum(int(v[i]) for i in (11, 12, 13, 14)) / TICK   # utime stime cutime cstime
        except (FileNotFoundError, ProcessLookupError):
            pass
    return total
def run(*cmd):
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    _, status, ru = os.wait4(p.pid, 0)
    if status: raise RuntimeError(f"{cmd}: {p.stderr.read()}")
    p.returncode = 0
    return ru.ru_utime + ru.ru_stime
def settle():
    t = time.monotonic(); subprocess.run(["udevadm", "settle", "--timeout=120"]); return time.monotonic() - t
def cleanup():
    for line in subprocess.run([IP, "netns", "list"], capture_output=True, text=True).stdout.split("\n"):
        if line.startswith("cbn"): subprocess.run([IP, "netns", "del", line.split()[0]], capture_output=True)
    t = time.monotonic()
    while any(n.startswith("cbv") for n in os.listdir("/sys/class/net")) and time.monotonic() - t < 60: time.sleep(0.05)
    for n in os.listdir("/sys/class/net"):
        if n.startswith("cb") and n != "cbbr0": subprocess.run([IP, "link", "del", n], capture_output=True)
    settle()
V = {
 "TAP in host ns": lambda i: run(IP, "tuntap", "add", "dev", f"cbt{i}", "mode", "tap"),
 "dummy in host ns": lambda i: run(IP, "link", "add", f"cbd{i}", "type", "dummy"),
 "veth pair, both ends in host ns": lambda i: run(IP, "link", "add", f"cbv{i}", "type", "veth", "peer", "name", f"cbp{i}"),
 "netns + veth, host end in host ns + bridge": lambda i: run(IP, "netns", "add", f"cbn{i}") + run(IP, "link", "add", f"cbv{i}", "type", "veth", "peer", "name", "eth0", "netns", f"cbn{i}") + run(IP, "link", "set", f"cbv{i}", "master", "cbbr0", "up"),
 "netns + veth, both ends inside the ns": lambda i: run(IP, "netns", "add", f"cbn{i}") + run(IP, "-n", f"cbn{i}", "link", "add", "a0", "type", "veth", "peer", "name", "b0"),
 "netns only": lambda i: run(IP, "netns", "add", f"cbn{i}"),
}
N = 100
subprocess.run([IP, "link", "add", "cbbr0", "type", "bridge"], check=True); subprocess.run([IP, "link", "set", "cbbr0", "up"], check=True)
settle()
print(f"{'variant':44s} {'wall':>7s} {'ip cpu':>7s} {'udevd cpu':>9s} {'networkd':>8s} {'settle after':>12s}   (ms per object; settle in s)")
try:
    for name, fn in V.items():
        u0, n0, t0 = daemon_cpu(("systemd-udevd", "udev-worker")), daemon_cpu(("systemd-network",)), time.monotonic()
        cpu = sum(fn(i) for i in range(N))
        wall = time.monotonic() - t0
        s = settle()
        u1, n1 = daemon_cpu(("systemd-udevd", "udev-worker")), daemon_cpu(("systemd-network",))
        print(f"{name:44s} {wall/N*1e3:7.2f} {cpu/N*1e3:7.2f} {(u1-u0)/N*1e3:9.2f} {(n1-n0)/N*1e3:8.2f} {s:12.2f}", flush=True)
        cleanup()
finally:
    cleanup(); subprocess.run([IP, "link", "del", "cbbr0"], capture_output=True)
