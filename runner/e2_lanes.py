"""Take an HPA-selected DAX window through prepare and restore under the two-host lab locks."""
import argparse
from bisect import insort
import json
import os
from pathlib import Path
import subprocess

DAX = Path("/sys/bus/dax")
MEM = Path("/sys/devices/system/memory")
MODULES = Path("/sys/module")
LANE = 2 << 30
PAGE = 4096


def metadata_sizes(mib, shared=True):
    """EPT and sparse Firecracker table bytes. Match kvm-dax-state and e2_handoff."""
    # The x86 GPA span includes the 1 GiB MMIO hole above 3 GiB.
    span = mib + (1024 if mib > 3072 else 0)
    # PTs, PDs, three higher levels, and room for pending frees and vCPU races.
    ept = (span//2 + (span+1023)//1024 + 3 + 32)*PAGE
    if not shared:
        return ept, PAGE
    pages = mib*256
    bitmap = pages//8
    # Marker page, u32 slots, eight epoch records, PRE/LATE and slot delta.
    tables = PAGE + pages*4 + 9*(64+bitmap) + bitmap
    return ept, (tables+PAGE-1)//PAGE*PAGE


class MetadataLane:
    """First-fit extent leases. The controller serializes allocation and return."""

    def __init__(self):
        self.used = []

    def claim(self, sizes):
        used = self.used.copy()
        slots = []
        for size in sizes:
            offset = 0
            for start, length in used:
                if start-offset >= size:
                    break
                offset = start+length
            if offset+size > LANE:
                return None
            insort(used, (offset, size))
            slots.append((0, offset, size))
        self.used = used
        return slots

    def release(self, slot):
        self.used.remove(slot[1:])


def number(path):
    return int(path.read_text().strip(), 0)


def inspect(name):
    dev = DAX/"devices"/name
    start, size = number(dev/"resource"), number(dev/"size")
    ranges = sorted((number(m/"page_offset") * 4096, number(m/"start"), number(m/"end"))
                    for m in dev.glob("mapping[0-9]*"))
    pos = 0
    for off, lo, hi in ranges:
        if off != pos or lo != start + pos or hi < lo:
            raise ValueError(f"{name} has a discontinuous HPA mapping")
        pos += hi + 1 - lo
    if size != LANE or pos != size:
        raise ValueError(f"{name} size or physical coverage differs from 2 GiB")
    driver = (dev/"driver").resolve().name if (dev/"driver").is_symlink() else None
    block = int((MEM/"block_size_bytes").read_text(), 16)
    states = {}
    for i in range(start//block, (start+size-1)//block+1):
        state = MEM/f"memory{i}/state"
        if state.exists():
            states[str(i)] = state.read_text().strip()
    return dict(name=name, start=start, size=size, driver=driver, align=number(dev/"align"), blocks=states)


def idle(row):
    if any(state != "offline" for state in row["blocks"].values()):
        raise ValueError(f"{row['name']} contains online memory: {row['blocks']}")
    if row["driver"] == "device_dax":
        dev = Path("/dev")/row["name"]
        result = subprocess.run(["fuser","-v",dev], capture_output=True)
        if not dev.is_char_device() or result.returncode != 1 or result.stdout or result.stderr:
            raise ValueError(f"{dev} is in use or unreadable")


def snapshot(start, mib, path, meta=1):
    n = (mib + 2047)//2048
    devices = {}
    for dev in (DAX/"devices").glob("dax*.*"):
        base = number(dev/"resource")
        if start <= base < start + (n+meta)*LANE:
            if base in devices:
                raise ValueError(f"duplicate lane HPA {base:#x}")
            devices[base] = dev.name
    rows = [inspect(devices[start+i*LANE]) for i in range(n+meta)]
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x") as f:
        json.dump(rows,f,indent=2)
        f.flush()
        os.fsync(f.fileno())
    return rows


def current(row):
    live = inspect(row["name"])
    if (live["start"], live["size"]) != (row["start"], row["size"]):
        raise ValueError(f"{row['name']} changed physical window")
    idle(live)
    return live


def admit(rows, restoring=False):
    for r in rows:
        live = current(r)
        if not restoring and live != r:
            raise ValueError(f"{r['name']} changed since snapshot")
        if r["driver"] not in ("kmem","device_dax"):
            raise ValueError(f"unbound or unknown driver for {r['name']}")
        if r["driver"] == "kmem" and (MEM/"auto_online_blocks").read_text().strip() != "offline":
            raise ValueError("kernel auto-online would prevent restoring offline kmem")


def configure(row, driver, align):
    name = row["name"]
    before = current(row)
    if before["driver"] == driver and before["align"] == align:
        return
    dev = DAX/"devices"/name
    if before["driver"] == "kmem":
        subprocess.run(["daxctl","reconfigure-device","--mode=devdax",name],check=True)
    elif before["driver"] not in (None,"device_dax"):
        raise ValueError(f"{name} has unexpected driver")
    if number(dev/"align") != align:
        if (dev/"driver").is_symlink():
            (dev/"driver/unbind").write_text(name)
        (dev/"align").write_text(str(align))
    if not (dev/"driver").is_symlink():
        (DAX/"drivers/device_dax/bind").write_text(name)
    if driver == "kmem":
        subprocess.run(["daxctl","reconfigure-device","--mode=system-ram","--no-online",name],check=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["snapshot","check","prepare","check-restore","restore"])
    p.add_argument("state", type=Path)
    p.add_argument("--base",type=lambda s:int(s,0),default=0x3900000000)
    p.add_argument("--data-mib",type=int,default=23808)
    p.add_argument("--meta-lanes",type=int,default=1,help="EPT/metadata lanes after the data lanes")
    args=p.parse_args()
    if any((MODULES/m).exists() for m in ("e2pool","pool_memory_module")):
        p.error("a pool mapper owns a DAX range")
    if args.action == "snapshot":
        if args.data_mib <= 0 or args.base % LANE:
            p.error("invalid data size or base HPA")
        if args.meta_lanes < 1:
            p.error("need at least one metadata lane")
        rows=snapshot(args.base,args.data_mib,args.state,args.meta_lanes)
        k=args.meta_lanes
        print(",".join(r["name"] for r in rows[:-k]),",".join(r["name"] for r in rows[-k:]))
        return
    rows=json.loads(args.state.read_text())
    admit(rows, restoring=args.action in ("check-restore", "restore"))
    if args.action == "prepare":
        for row in rows:
            configure(row, "device_dax", 4096)
    elif args.action == "restore":
        errors=[]
        for row in reversed(rows):
            try:
                configure(row,row["driver"],row["align"])
            except (OSError,ValueError,subprocess.CalledProcessError) as e:
                errors.append(f"{row['name']}: {e}")
        if errors: raise RuntimeError("\n".join(errors))


if __name__=="__main__":
    main()
