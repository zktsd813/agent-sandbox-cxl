from pathlib import Path
import argparse,json,os,subprocess,sys,time
sys.path.insert(0,str(Path('implementation/virtual_machine').resolve()))
import metal
p=argparse.ArgumentParser();p.add_argument('--bundle',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--cycles',type=int,default=1200);p.add_argument('--worker-pause',action='store_true');p.add_argument('--dwell-ms',type=float,default=0);a=p.parse_args()
b=a.bundle.resolve();
out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
sock='/tmp/fc33-'+str(os.getpid())+'.sock';(out/'api.sock').symlink_to(sock)
os.mkfifo(out/'input');keeper=os.open(out/'input',os.O_RDWR|os.O_NONBLOCK)
config={'drives':[{'drive_id':'data','path_on_host':str(b/'gin-gonic__gin-3741.raw'),'is_root_device':False,'is_read_only':True}],
 'boot-source':{'kernel_image_path':str(b/'l2-vmlinux'),'initrd_path':str(b/'gin-gonic__gin-3741-initramfs.cpio'),
 'boot_args':'console=ttyS0 reboot=k panic=1 pci=off rdinit=/init lab_node0_mib=1024'+metal.guest_debug_options()},
 'machine-config':{'vcpu_count':2,'mem_size_mib':2048,'smt':False,'track_dirty_pages':True}}
(out/'config.json').write_text(json.dumps(config,indent=2)+'\n')
env={k:v for k,v in os.environ.items() if not k.startswith('FC_')};env.update(FC_GUEST_NODE0_BYTES=str(1024<<20),FC_GUEST_SLIT_REMOTE='14')
if a.worker_pause:
 env['FC_EPT_ADOPT']='1';env['FC_BENCH_EPOCH_GPA']=str(64<<20)
 config['boot-source']['boot_args']+=' memmap=2M$64M'
 (out/'config.json').write_text(json.dumps(config,indent=2)+'\n')
result={'cycles':a.cycles,'worker_io_drain':a.worker_pause,'dwell_ms':a.dwell_ms,'scope':'ordinary local KVM, real FC pause/resume, no CXL/EPT adoption','started_utc':time.strftime('%Y-%m-%d %H:%M:%S UTC',time.gmtime())}
process=None;start=time.monotonic()
try:
 with (out/'fc.log').open('wb') as log:
  process=subprocess.Popen([str(b/'firecracker'),'--no-seccomp','--api-sock',sock,'--log-path',str(out/'vmm.log'),'--config-file',str(out/'config.json')],env=env,stdin=keeper,stdout=log,stderr=subprocess.STDOUT)
  stat=Path(f'/proc/{process.pid}/stat').read_text();(out/'fc.pid').write_text(f'{process.pid} '+stat[stat.rfind(')')+2:].split()[19]+'\n')
  tail=metal.LogTail(out/'fc.log');tail.wait('guest',lambda r:r.get('event')=='trace_ready',90)
  if a.worker_pause:
   os.write(keeper,b'heartbeat live dirty0:64:write@50\n');tail.wait('guest',lambda r:r.get('event')=='trace_heartbeat',30)
  pauses=[]
  for i in range(a.cycles):
   tick=time.monotonic_ns();metal.api(out,'/vm','PATCH',dict(state='Paused'));metal.api(out,'/vm','PATCH',dict(state='Resumed'));pauses.append(time.monotonic_ns()-tick)
   if a.dwell_ms:time.sleep(a.dwell_ms/1000)
  result['pause_resume_ns']=pauses
  result['result']='passed'
finally:
 if process is not None:
  if process.poll() is None:process.terminate()
  try:process.wait(timeout=5)
  except subprocess.TimeoutExpired:process.kill();process.wait()
  result['returncode']=process.returncode;result['pid_gone']=not Path(f'/proc/{process.pid}').exists()
 os.close(keeper);Path(sock).unlink(missing_ok=True)
 result['elapsed_s']=time.monotonic()-start;(out/'result.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps({k:v for k,v in result.items() if k not in ['pause_resume_ns','threads','diagnostics']},indent=2))
