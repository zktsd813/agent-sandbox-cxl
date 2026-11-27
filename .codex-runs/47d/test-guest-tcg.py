"""Short guest-only boot of both Firecracker SRAT layouts with a serial bitmap read."""
import fcntl
import json
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import time

D = Path(sys.argv[1])
area = D/'tcg'
area.mkdir(exist_ok=True)
initrd = Path(sys.argv[2])
kernel = D/'base42e/build-turnend/arch/x86/boot/bzImage'

def boot(method):
    # Keep QEMU's own SeaBIOS tables above the two SRAT ranges. FC places its
    # ACPI data below 1 MiB. A top-of-node BIOS reservation clears Linux's
    # hotplug flag for the entire node (numa_clear_kernel_node_hotplug).
    srat=bytearray(struct.pack('<4sIBB6s8sI4sIIQ',b'SRAT',160,3,0,b'FIRECK',b'FCVMSRAT',0,b'FCVM',1,1,0))
    for cpu in (0,1):
        srat+=struct.pack('<BBBBIB3sI',0,16,0,cpu,1,0,bytes(3),0)
    ranges=[(1,0,320,1),(0,320,192,3)] if method==2 else [(0,0,192,1),(1,192,320,1)]
    for node,start,size,flags in ranges:
        srat+=struct.pack('<BBIHQQIIQ',1,40,node,0,start<<20,size<<20,0,flags,0)
    srat[9]=(-sum(srat))&255
    table=area/f'm{method}.srat'
    table.write_bytes(srat)
    args='mem=512M console=ttyS0 loglevel=4 panic=1 rdinit=/init nokaslr'
    if method==2: args+=' movable_node'
    acpi=['-acpitable',f'file={table}'] if method else []
    if not method: args+=' fc_legacy=1'
    proc=subprocess.Popen(['qemu-system-x86_64','-machine','q35,accel=tcg','-cpu','max','-nodefaults',
        '-display','none','-monitor','none','-serial','stdio','-no-reboot','-smp','2','-m','576',
        '-kernel',kernel,'-initrd',initrd,*acpi,'-append',args],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    data=b''
    sent=False
    try:
        end=time.monotonic()+40
        while time.monotonic()<end:
            if not select.select([proc.stdout],[],[],1)[0]: continue
            block=os.read(proc.stdout.fileno(),65536)
            if not block: break
            data+=block
            if not method and b'FC_LEGACY 6.12.119 nodes=1 srat=0' in data: break
            if not sent and b'E2_READY 6.12.119 0-1' in data:
                proc.stdin.write(b'1 zones 0\n2 demote 0\n3 bitmap 0\n')
                proc.stdin.flush()
                sent=True
            if b'E2_DONE 3 0' in data: break
    finally:
        proc.terminate()
        proc.wait(5)
        (area/f'm{method}.log').write_bytes(data)
    if not method:
        assert b'FC_LEGACY 6.12.119 nodes=1 srat=0' in data
        return {'method':0,'nodes':1,'srat':False}
    assert b'E2_DONE 3 0' in data, (area/f'm{method}.log')
    def fields(tag):
        line=next(x for x in data.decode(errors='replace').splitlines() if x.startswith(tag+' '))
        return {k:int(v,0) for k,v in (p.split('=') for p in line.split()[1:])}
    zones=fields('E2_ZONES')
    bitmap=fields('E2_BITMAP')
    assert zones['cxl'] and bitmap['gen'] and bitmap['bytes']==(bitmap['nbits']+7)//8
    if method==2:
        assert zones['movable'] and not zones['fixed'] and bitmap['base_pfn']>=320*256
    else:
        assert zones['fixed'] and bitmap['base_pfn']<192*256
    line=next(x for x in data.decode().splitlines() if x.startswith('E2_DEMOTE 2 '))
    return {'method':method,'zones':zones,'bitmap':bitmap,'demote':list(map(int,line.split()[2:]))}

with open('/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock','rb') as lock:
    fcntl.flock(lock,fcntl.LOCK_SH)
    rows=[boot(m) for m in (0,1,2)]
    print(json.dumps(rows,indent=2))
