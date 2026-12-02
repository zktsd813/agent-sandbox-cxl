"""Measure synchronous e2pool return bursts. Called with both lab locks by root-lab.sh."""
import ctypes
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
import json
import mmap
import os
from pathlib import Path
import struct
import sys
import threading
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"implementation/virtual_machine"))
from e2_host import PAGE, core_seconds, free_pages, memory, pool_smoke

libc = ctypes.CDLL(None,use_errno=True)
libc.fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong]


def count(ctl):
    return struct.unpack("=2Q",fcntl.ioctl(ctl,0x8010450e,bytes(16)))


def irq_threads():
    vectors = (Path("/sys/bus/dsa/devices/dsa0").resolve().parent/"msi_irqs").glob("[0-9]*")
    names = tuple("irq/"+v.name+"-" for v in vectors)
    threads = []
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            if comm.read_text().startswith(names):
                threads.append(comm.with_name("schedstat"))
        except FileNotFoundError:
            continue
    return threads


def irq_ns(threads):
    return sum(int(p.read_text().split()[0]) for p in threads)


def burst(vms, slots, ctl, irqs):
    offset = 512*PAGE
    size = slots*PAGE
    with ExitStack() as close:
        fds = []
        for _ in range(vms):
            pages = 512 + ((slots+511)//512)*512
            fd = memory(pages,512,False,True)
            close.callback(os.close,fd)
            view = close.enter_context(mmap.mmap(fd,size,offset=offset))
            view[:] = b'Q'*size
            fds.append(fd)
        barrier = threading.Barrier(vms+1)
        def punch(fd):
            barrier.wait()
            begin = time.monotonic_ns(), time.thread_time_ns()
            if libc.fallocate(fd,3,offset,size):
                raise OSError(ctypes.get_errno(),"fallocate")
            return begin[0],time.monotonic_ns(),time.thread_time_ns()-begin[1]
        with ThreadPoolExecutor(vms) as workers:
            futures = [workers.submit(punch,fd) for fd in fds]
            initial = count(ctl)
            host, irq, process = core_seconds(),irq_ns(irqs),time.process_time_ns()
            barrier.wait()
            times = [f.result() for f in futures]
            process = (time.process_time_ns()-process)/1e9
            irq = (irq_ns(irqs)-irq)/1e9
            host = core_seconds()-host
            dma,cpu = (b-a for a,b in zip(initial,count(ctl)))
        if dma+cpu != vms*slots:
            raise RuntimeError(f"incomplete scrub {dma}+{cpu} for {vms}x{slots}")
        return dict(vms=vms,slots_per_vm=slots,dsa_slots=dma,cpu_slots=cpu,
                    wall_s=(max(t[1] for t in times)-min(t[0] for t in times))/1e9,
                    caller_core_s=sum(t[2] for t in times)/1e9,irq_thread_core_s=irq,process_core_s=process,
                    allocated_host_core_s=host)


def main():
    free = free_pages()
    irqs = irq_threads()
    print(json.dumps(pool_smoke()),flush=True)
    with open("/dev/fc-e2pool","rb+",buffering=0) as ctl:
        for n in (1,16,512,4096):
            for k in (1,8):
                for rep in range(1,6):
                    print(json.dumps(dict(rep=rep,**burst(k,n,ctl,irqs))),flush=True)
    if free != free_pages():
        raise RuntimeError("scrub benchmark lost pool capacity")


if __name__=="__main__":
    main()
