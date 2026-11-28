"""Boot the SWE guest and compare node 0 reservations on the QEMU and Firecracker GPA layouts."""
import fcntl
import json
import os
import re
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import tempfile

repo=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(repo/'implementation/virtual_machine'))
from e2_host import Worker, stop, wait_socket
sys.path.insert(0,str(repo/"experiments/pv-demote"))
from fleetvm import control

def srat(mib,n0,high,low):
    boundary=mib-n0 if high else n0
    cuts=sorted({0,boundary,low,mib})
    entries=[struct.pack('<BBBBIB3sI',0,16,0,cpu,1,0,bytes(3),0) for cpu in (0,1)]
    for begin,end in zip(cuts,cuts[1:]):
        node=int((begin<boundary)==high)
        gpa=begin if begin<low else begin+4096-low
        entries.append(struct.pack('<BBIHQQIIQ',1,40,node,0,gpa<<20,(end-begin)<<20,0,3 if high and node==0 else 1,0))
    table=bytearray(struct.pack('<4sIBB6s8sI4sIIQ',b'SRAT',48+sum(map(len,entries)),3,0,b'FIRECK',b'FCVMSRAT',0,b'FCVM',1,1,0)+b''.join(entries))
    table[9]=(-sum(table))&255
    return table

class NetworkProbe(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'e2-net-ok\n')

    def log_message(self, *args):
        pass


def boot(area, v, method, variant, command, port, low=3072):
    mib, n0 = v['mib'], v['n0']
    d = Path(tempfile.mkdtemp(dir=area/'checks', prefix=f'tcg-{mib}-{low}-{variant}-'))
    table = d/'srat'
    table.write_bytes(srat(mib, n0, method == 2, low))
    cid, pvport = 24948, 24948
    args = f'mem={mib+4096-low}M console=ttyS0 panic=1 loglevel=4 nokaslr rdinit=/init fc_rootfs=1 pv_copy.port={pvport}'
    if method == 2: args += ' movable_node'
    if variant != 'original': args += ' swiotlb=noforce'
    if variant == 'remote': args += ' pv_remote_memmap=1'
    w = object.__new__(Worker)
    w.directory, w.vm, w.role, w.seq, w.pos = d, v['name'], 'tcg', 0, 0
    with ExitStack() as close:
        ram = os.memfd_create('e2-large-tcg')
        close.callback(os.close, ram)
        os.ftruncate(ram, (mib+64)<<20)
        short = Path(close.enter_context(tempfile.TemporaryDirectory()))
        sock = short/'ctl'
        daemon = subprocess.Popen([repo/'experiments/pv-demote/.local/pvcopyd-fleet', '--engine','cpu',
                                   '--control',sock,'--log',d/'pv.jsonl'])
        close.callback(stop, daemon)
        wait_socket(daemon, sock)
        boundary = mib-n0 if method == 2 else n0
        cuts = sorted({0, boundary, low, mib})
        regions = [dict(node=int((lo<boundary)==(method==2)), gpa=(lo+(4096-low)*(lo>=low))<<20,
                        size=(hi-lo)<<20, fd_offset=lo<<20, fd=0, backing='memfd') for lo,hi in zip(cuts,cuts[1:])]
        control(sock, dict(op='register', vm='tcg', guest=dict(transport='vsock',cid=cid,port=pvport),regions=regions), [ram])
        machine = 'pc' if low == 3072 else 'q35'
        argv = ['qemu-system-x86_64','-machine',f'{machine},accel=tcg,max-ram-below-4g={low}M,memory-backend=ram',
                '-object',f'memory-backend-file,id=ram,size={mib+64}M,mem-path=/proc/self/fd/{ram},share=on,prealloc=off',
                '-cpu','max','-nodefaults','-display','none','-monitor','none','-serial','stdio','-no-reboot','-smp','2',
                '-m',str(mib+64),'-kernel',area/'out/bzImage','-initrd',area/'bundle/initramfs.cpio',
                '-acpitable','file='+str(table),'-append',args,'-drive','id=swe,if=none,format=raw,readonly=on,file='+v['image'],
                '-device','virtio-blk-pci,drive=swe','-netdev','user,id=net','-device','virtio-net-pci,netdev=net',
                '-device',f'vhost-vsock-pci,guest-cid={cid}']
        with (d/'serial.log').open('wb') as log:
            w.proc = subprocess.Popen(argv, stdin=subprocess.PIPE,stdout=log,stderr=subprocess.STDOUT,pass_fds=(ram,))
        close.callback(stop, w.proc)
        w.wait('E2_READY ',60)
        assert w.serial('zones') == 0
        # Linux prints virtio feature bits in ascending order. Check bit 33.
        probe = """
exec >/dev/ttyS0 2>&1
set -eu
B=/microvm/busybox
for dev in /sys/bus/virtio/devices/*; do
    echo "DEVICE $($B cat "$dev/device") $($B cut -c34 "$dev/features")" > /dev/ttyS0
done
$B dd if=/dev/zero of=/tmp/e2-device-check bs=1M count=8
$B ip addr add 10.0.2.15/24 dev eth0
$B ip link set eth0 up
test "$($B wget -qO- http://10.0.2.2:PORT/)" = e2-net-ok
$B dmesg | $B grep -E 'software IO TLB: mapped|node 0 vmemmap boot buffer' > /dev/ttyS0 || true
""".replace('PORT', str(port))
        assert w.serial('exec',probe,35) == 0, d
        run = 'cd '+shlex.quote(v['cwd'])+' && exec '+shlex.join([*v['argv'],command])
        assert w.serial('exec',run,60) == 0
        disk = w.disk_check('baseline',150)
        assert disk['equal'] and disk['files'] and not disk['ext4_errors']
        disk = w.disk_check(disk['content_sha256']+':'+disk['metadata_sha256'],150)
        assert disk['first_ok'] and disk['equal'] and not disk['ext4_errors']
        demote = w.serial('demote',timeout=60)
        assert demote['rc']==0
        w.seq += 1
        w.proc.stdin.write(f'{w.seq} bitmap 0\n'.encode()); w.proc.stdin.flush()
        row = w.wait('E2_BITMAP ',30)
        assert w.wait(f'E2_DONE {w.seq} ',5).endswith(' 0')
        stats = control(sock, dict(op='unregister',vm='tcg'))['stats']
        assert stats['copy_bytes'] and not stats['errors'], stats
        log = (d/'serial.log').read_text(errors='replace')
        assert 'E2_OPTIONS scan=Y batch=0' in log
        devices = dict((int(i,0), int(bit)) for i,bit in re.findall(r'^DEVICE (0x[0-9a-f]+) ([01])',log,re.M))
        assert devices == {1:0,2:0,19:0}, devices
        pool = re.search(r'software IO TLB: mapped .*?\((\d+)MB\)',log)
        pool_mib = int(pool[1]) if pool else 0
        assert pool_mib == (64 if variant=='original' and mib>low else 0), (mib, variant, pool_mib)
        if variant=='remote': assert f'node 0 vmemmap boot buffer: {n0*16} KiB on node 1' in log
        zone = next(l for l in log.splitlines() if l.startswith('E2_ZONES '))
        zones = {k:int(x) for k,x in (f.split('=') for f in zone.split()[1:])}
        if method==2: assert zones['fixed']==0 and zones['movable']>0
        assert sum(zones.values())*4096 > (mib-384)*(1<<20),zones
        bitmap = {k:int(x,0) for k,x in (f.split('=') for f in row.split()[1:])}
        return dict(trace=v['name'], mib=mib, n0=n0, low_mib=low, method=method, variant=variant, reserved=bitmap['reserved'],
                    pool_mib=pool_mib, net=True, feature33=devices, vsock_copy_bytes=stats['copy_bytes'],
                    disk=disk, zones=zones, bitmap=bitmap, command=command, log=str(d))


def compare_reservations(area, v, low, port):
    reserved = []
    for variant in ("original", "noforce", "remote"):
        row = boot(area, v, 1, variant, "true", port, low)
        print(json.dumps(row), flush=True)
        reserved.append(row["reserved"])
    mib, n0 = v["mib"], v["n0"]
    assert reserved[1] - reserved[2] == n0*4, (mib, low, reserved)
    # With a 3 GiB low window, a 2 GiB node 0 leaves the pool on node 1.
    expected = 64 if mib > low and n0 == low else 0
    assert reserved[0] - reserved[1] == expected*256, (mib, low, reserved)


def main():
    area = Path(sys.argv[1])
    manifest = json.loads((area/'swe-pair.json').read_text())
    with open('/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/quiet.lock','rb') as lock, HTTPServer(('127.0.0.1',0),NetworkProbe) as http:
        fcntl.flock(lock,fcntl.LOCK_SH | fcntl.LOCK_NB)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        for vm, method in enumerate([1,2]):
            v=manifest['vms'][vm]
            command=next(r['command'] for r in manifest['commands'] if r['vm']==vm)
            print(json.dumps(boot(area,v,method,'noforce',command,http.server_port)),flush=True)
        # Q35's low two GiB are exactly guest node 0 in the 47p fleet.
        # Firecracker also has node 1 RAM below its three-GiB PCI hole.
        for mib, n0, low in [(2048,1536,2048), (4608,2048,2048), (5632,2048,2048),
                             (8192,2048,2048), (8192,2048,3072)]:
            compare_reservations(area, dict(manifest['vms'][0], mib=mib, n0=n0), low, http.server_port)


if __name__=='__main__':
    main()
