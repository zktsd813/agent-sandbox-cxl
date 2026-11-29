"""Boot real 49 and 50 mapper ioctls and the fleet CPU daemon inside unprivileged TCG."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import shutil
import subprocess
import sys
import time

repo=Path(__file__).resolve().parents[2]
v=repo/'implementation/virtual_machine'
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('root',type=Path)
p.add_argument('--handoff-checksums',action='store_true')
p.add_argument('--build-only',action='store_true')
a=p.parse_args()
area=a.root.resolve()
kern=area/'tcg-kernel'
src=kern/'linux-6.12.119'
build=kern/'build-turnend'
kern.mkdir(parents=True,exist_ok=True)
for path in (src,build):
    if not path.exists():
        subprocess.run(['cp','-a','--reflink=auto',Path('/Serverless/agent-sandbox-cxl/wt48/48/base42e')/path.name,path],check=True)
    assert not path.samefile(Path('/Serverless/agent-sandbox-cxl/wt48/48/base42e')/path.name)
subprocess.run(['ln','-sfn',src,build/'source'],check=True)

# Two drivers per revision have private slots, local caches and allocator
# bitmaps. Each pair shares only the media. Replace the physical device and
# cache instructions; keep the ioctls, locks, VMAs, alias removal and hashes.
for version in (49,50):
    path='implementation/virtual_machine/e2pool/e2pool.c'
    original=(repo/path).read_text() if version==50 else subprocess.check_output(
        ['git','-C',repo,'show','9980885:'+path],text=True)
    for side in ('A','B'):
        name=f'pool{version}{side}'
        s=original.replace('#include <asm/cacheflush.h>', '#include <asm/cacheflush.h>\n#include <linux/vmalloc.h>')
        s=s[:s.index('static struct dma_chan *scrub_chan;')]+s[s.index('static atomic64_t dma_pages'):]
        s=s[:s.index('/* Keep a reference')] + s[s.index('static u32 capacity'):]
        start=s.index('static void *address(u32 s)')
        end=s.index('static bool scrub_slots',start)
        s=s[:start]+f"""
{'extern ' if side=='B' else ''}char *media{version};
static char *cache;
static void *address(u32 slot) {{ return cache+(size_t)slot*PAGE_SIZE; }}
static bool dma_zero(u32 slot, size_t len) {{ return false; }}
#define MEDIA(p) (media{version} + ((char *)(p)-cache))
"""+s[end:]
        s=s.replace('clflush_cache_range(address(slot), len);','memcpy(MEDIA(address(slot)),address(slot),len);')
        # Scrub used a single local cache. Mapper faults insert a real ordinary
        # page for that cache, in place of devmap's mixed device PFN.
        pattern=r'pfn_t pfn = phys_to_pfn_t\(base \+.*?PFN_DEV \| PFN_MAP\);\s*ret = vmf_insert_mixed\(vmf->vma, vmf->address, pfn\);'
        s,count=re.subn(pattern,'ret = vmf_insert_page(vmf->vma, vmf->address, vmalloc_to_page(address(r->slot[i])));',s,flags=re.S)
        assert count==(2 if version==50 else 1)
        if version==49:
            s=s.replace('clflush_cache_range(address(slot), PAGE_SIZE);',
                        'if (r->frozen) memcpy(address(slot),MEDIA(address(slot)),PAGE_SIZE);\n'
                        'else memcpy(MEDIA(address(slot)),address(slot),PAGE_SIZE);')
        else:
            s=s.replace('clflushopt(p+off);','memcpy(p+off,MEDIA(p+off),64);').replace('clwb(p+off);','memcpy(MEDIA(p+off),p+off,64);')
        s=s[:s.index('static int __init pool_init')]+f"""
static int __init pool_init(void)
{{
    capacity = 16384;
    cache = vzalloc((size_t)capacity*PAGE_SIZE);
    {f'media{version} = vzalloc((size_t)capacity*PAGE_SIZE);' if side=='A' else ''}
    available=bitmap_zalloc(capacity,GFP_KERNEL);
    busy=bitmap_zalloc(capacity,GFP_KERNEL);
    virgin=bitmap_zalloc(capacity,GFP_KERNEL);
    if (!cache || !media{version} || !available || !busy || !virgin) return -ENOMEM;
    first={0 if side=='A' else 8192}; count=free_pages_count=capacity/2;
    bitmap_set(available,first,count); bitmap_set(virgin,first,count);
    return misc_register(&device);
}}
device_initcall(pool_init);
MODULE_LICENSE("GPL");
"""
        s=s.replace('.name="fc-e2pool"',f'.name="{name}"')
        out=src/'drivers/misc'/(name+'.c')
        if not out.exists() or out.read_text()!=s: out.write_text(s)
        mk=out.with_name('Makefile')
        line=f'obj-y += {name}.o\n'
        if line not in mk.read_text():
            with mk.open('a') as f: f.write(line)
subprocess.run(['make','-s','-C',src,'O='+str(build),'-j6','bzImage'],check=True)
if a.build_only: sys.exit()
image=area/'tcg-init'
image.mkdir(exist_ok=True)
for path in ('bin','dev','sys','proc','tmp','usr/bin','usr/lib','lib64'): (image/path).mkdir(parents=True,exist_ok=True)
def copy(path):
    target=image/str(path).lstrip('/')
    target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(path,target)
copy('/bin/busybox')
copy('/usr/bin/python3.12')
shutil.copytree('/usr/lib/python3.12',image/'usr/lib/python3.12',dirs_exist_ok=True,
                ignore=shutil.ignore_patterns('__pycache__','test','tests','idlelib','dist-packages'))
guest=image/'opt/fc/bundle'
guest.mkdir(parents=True,exist_ok=True)
# Compile the FC write-log routines into the guest. Only cache maintenance
# is substituted: each local cache can reach shared media through this hook.
fc=(area/'fc/src/vmm/src/e2_handoff.rs').read_text()
log_code=r'''
use std::io;
fn invalid(msg: &str) -> io::Error { io::Error::other(msg) }
mod cxl_ram {
    use std::cell::Cell;
    pub struct View { pub ptr: *mut u8, pub bytes: usize }
    thread_local! { pub static BASES: Cell<(usize,usize)> = const {Cell::new((0,0))}; }
    pub fn cache(p:usize, size:usize, invalidate:bool) {
        let (local,media)=BASES.get();
        let peer=(media+(p-local)) as *mut u8;
        let here=p as *mut u8;
        unsafe {
            if invalidate { std::ptr::copy_nonoverlapping(peer,here,size); }
            else { std::ptr::copy_nonoverlapping(here,peer,size); }
        }
    }
}
'''
log_code+=re.search(r'const LOG_DEPTH:.*?;',fc)[0]+'\n'
log_code+=fc[fc.index('fn fnv('):fc.index('fn meta(')]
log_code+=fc[fc.index('fn log_record('):fc.index('fn words(')]
log_code+=r'''
#[no_mangle]
pub unsafe extern "C" fn exchange(write:u32, cache:*mut u8, media:*mut u8, size:usize,
                                  last:u64, epoch:u64, pages:usize, bitmap:*mut u64) -> i32 {
    cxl_ram::BASES.set((cache as usize,media as usize));
    let view=cxl_ram::View{ptr:cache,bytes:size};
    let bits=std::slice::from_raw_parts_mut(bitmap,pages.div_ceil(64));
    let op=if write!=0 {publish_log(&view,epoch,pages,bits)}
           else {consume_log(&view,last,epoch,pages).map(|union|bits.copy_from_slice(&union))};
    i32::from(op.is_err())
}
'''
subprocess.run([area/'rust/bin/rustc','--edition=2021','--crate-type=cdylib','-O','-',
                '-o',guest/'owner-log.so'],input=log_code,text=True,check=True)
# Include the runtime dependencies of the standard library extension modules.
bins=[Path('/usr/bin/python3.12'),guest/'owner-log.so',*Path('/usr/lib/python3.12/lib-dynload').glob('*.so')]
libs=subprocess.check_output(['ldd',*bins],text=True)
for lib in set(re.findall(r'(/[^ \n]+) \(0x',libs)): copy(lib)
for name in ('e2_host','metal','handoff_bench','lab','nfs_bench','experiment_sources'):
    shutil.copy2(v/(name+'.py'),guest)
shutil.copy2(Path(__file__).with_name('mapper-guest.py'),guest)
shutil.copy2(area/'native/pvcopyd-fleet',image/'bin')
init=image/'init'
init.write_text('''#!/bin/busybox sh
set -eu
/bin/busybox --install -s /bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mount -t tmpfs tmpfs /tmp
exec </dev/ttyS0 >/dev/ttyS0 2>&1
stty -echo
/usr/bin/python3.12 -B /opt/fc/bundle/mapper-guest.py '''+('--handoff-checksums' if a.handoff_checksums else '')+'''
poweroff -f
''')
init.chmod(0o755)
ramdisk=area/'tcg-init.cpio'
with ramdisk.open('wb') as out:
    subprocess.run(['bash','-o','pipefail','-c','find . -print0 | cpio --quiet --null -o -H newc --owner=0:0'],cwd=image,stdout=out,check=True)
log=area/'checks/mapper-tcg.log'
with Path('/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock').open('rb') as lock:
    print('Waiting for shared quiet.lock to boot the TCG mapper test',flush=True)
    fcntl.flock(lock,fcntl.LOCK_SH)
    sock_path=str(area/'checks/tcg-timing.sock')
    Path(sock_path).unlink(missing_ok=True)
    rows=[]
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as listener, log.open('wb') as out:
        listener.bind(sock_path)
        listener.listen(1)
        listener.settimeout(10)
        cmd=['qemu-system-x86_64','-machine','q35,accel=tcg','-m','1280','-smp','2','-cpu','max',
             '-display','none','-nodefaults','-no-reboot','-serial','stdio','-monitor','none','-kernel',build/'arch/x86/boot/bzImage',
             '-initrd',ramdisk,'-append','console=ttyS0 panic=1 rdinit=/init nokaslr loglevel=3',
             '-device','virtio-serial-pci','-chardev','socket,id=timing,path='+sock_path,
             '-device','virtserialport,chardev=timing,name=fc50.timing']
        with subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.STDOUT) as proc:
            # All QEMU threads are charged by Linux's per-process CPU clock.
            # Each raw virtio-serial ACK brackets one guest phase. The UART
            # carries diagnostics outside the interval.
            clock=((~proc.pid)<<3)|2  # MAKE_PROCESS_CPUCLOCK(pid, CPUCLOCK_SCHED)
            deadline=time.monotonic()+240
            active={}
            try:
                conn,_=listener.accept()
                with conn, conn.makefile('rb') as stream:
                    while True:
                        conn.settimeout(max(.01,deadline-time.monotonic()))
                        line=stream.readline()
                        if not line: break
                        wall,cpu=time.monotonic_ns(),time.clock_gettime_ns(clock)
                        event,*tag=line.decode().split()
                        key=tuple(tag)
                        if event=='BEGIN':
                            assert not active
                            active[key]=wall,cpu
                        else:
                            assert event=='END'
                            w,c=active.pop(key)
                            v,trial,audit,negative,epoch,phase=tag
                            rows.append(dict(version=int(v),trial=int(trial),checksums=bool(int(audit)),negative=bool(int(negative)),
                                             epoch=int(epoch),phase=phase,wall_ns=wall-w,host_cpu_ns=cpu-c))
                        conn.sendall(b'go\n')
                proc.wait(timeout=max(1,deadline-time.monotonic()))
            finally:
                if proc.poll() is None: proc.kill()
                Path(sock_path).unlink(missing_ok=True)
        for row in rows: out.write(('TCG_HOST '+json.dumps(row)+'\n').encode())
data=log.read_text(errors='replace')
if proc.returncode or 'TCG_MAPPER_PASS' not in data or (a.handoff_checksums and 'TCG_NEGATIVE rejected_' not in data):
    sys.exit(data[-4000:])
print(log)
