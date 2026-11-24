from pathlib import Path
import argparse,json,os,re,subprocess,sys,time,tempfile
sys.path.insert(0,str(Path('implementation/virtual_machine').resolve()))
import metal,lab
p=argparse.ArgumentParser();p.add_argument('--bundle',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--cycles',type=int,default=1200);p.add_argument('--worker-pause',action='store_true');p.add_argument('--dwell-ms',type=float,default=0);p.add_argument('--verify-debug',action='store_true');a=p.parse_args()
b=a.bundle.resolve();
for n in ['kvm','kvm_intel']:
 assert Path('/sys/module',n,'srcversion').read_text().strip()==subprocess.check_output(['modinfo','-F','srcversion',n],text=True).strip(),'stock KVM required'
out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
sock='/tmp/fc33-'+str(os.getpid())+'.sock';(out/'api.sock').symlink_to(sock)
os.mkfifo(out/'input');keeper=os.open(out/'input',os.O_RDWR|os.O_NONBLOCK)
config={'drives':[{'drive_id':'data','path_on_host':str(b/'gin-gonic__gin-3741.raw'),'is_root_device':False,'is_read_only':True}],
 'boot-source':{'kernel_image_path':str(b/'l2-vmlinux'),'initrd_path':str(b/'gin-gonic__gin-3741-initramfs.cpio'),
 'boot_args':'console=ttyS0 reboot=k panic=1 pci=off rdinit=/init lab_node0_mib=1024'+metal.guest_debug_options()},
 'machine-config':{'vcpu_count':2,'mem_size_mib':2048,'smt':False,'track_dirty_pages':True}}
if a.verify_debug:
 with tempfile.TemporaryDirectory(dir=out) as tmp:
  root=Path(tmp)
  with (b/'gin-gonic__gin-3741-initramfs.cpio').open('rb') as f:subprocess.run(['cpio','-id','--quiet','--no-absolute-filenames'],cwd=root,stdin=f,check=True)
  init=root/'init';text=init.read_text();needle='mount -t sysfs sysfs /sys'
  text=text.replace(needle,needle+'''
for n in watchdog watchdog_thresh softlockup_panic softlockup_all_cpu_backtrace hung_task_timeout_secs hung_task_panic hung_task_all_cpu_backtrace; do
 printf 'DEBUG_SYSCTL %s=' "$n"; cat "/proc/sys/kernel/$n"
done
for n in rcu_cpu_stall_timeout rcu_cpu_stall_suppress; do
 printf 'DEBUG_RCU %s=' "$n"; cat "/sys/module/rcupdate/parameters/$n"
done
''',1);init.write_text(text)
  lab.pack_initramfs(root,out/'debug-inspect.cpio')
 config['boot-source']['initrd_path']=str(out/'debug-inspect.cpio')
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
  result['threads']={}
  for task in Path(f'/proc/{process.pid}/task').iterdir():
   status=(task/'status').read_text();allowed=re.search(r'Cpus_allowed_list:\s*(\S+)',status)[1]
   assert allowed=='24-31',allowed
   assert re.search(r'NoNewPrivs:\s*1',status),status
   result['threads'][task.name]={'name':(task/'comm').read_text().strip(),'cpus':allowed}
  nm=Path(f'/proc/{process.pid}/numa_maps').read_text();(out/'numa_maps.txt').write_text(nm)
  assert all('bind:0' in l and not re.search(r' N[1-9]\d*=\d+',l) for l in nm.splitlines() if 'anon=' in l)
  def command(op,token,event):
   os.write(keeper,(op+' '+token+'\n').encode());return tail.wait('guest',lambda r:r.get('event')==event and r.get('label')==token,30)
  result['identity_before']=command('identity','before','trace_identity')
  if a.worker_pause:
   os.write(keeper,b'heartbeat live dirty0:64:write@50\n');tail.wait('guest',lambda r:r.get('event')=='trace_heartbeat',30)
  pauses=[]
  for i in range(a.cycles):
   tick=time.monotonic_ns();metal.api(out,'/vm','PATCH',dict(state='Paused'));metal.api(out,'/vm','PATCH',dict(state='Resumed'));pauses.append(time.monotonic_ns()-tick)
   if a.dwell_ms:time.sleep(a.dwell_ms/1000)
   if (i+1)%200==0:command('identity','iteration'+str(i+1),'trace_identity')
  result['identity_after']=command('identity','after','trace_identity')
  assert result['identity_before']['boot_id']==result['identity_after']['boot_id']
  result['pause_resume_ns']=pauses
  # A missing real guest event exercises the actual timeout handler and lab action.
  agent=metal.Agent(out,'stress')
  try:agent.command(dict(op='event',event='missing_event_for_timeout_test',label='timeout',timeout=.05))
  except RuntimeError as e:assert str(e)=='Log event timeout: guest',str(e)
  else:raise AssertionError('Expected a guest event timeout')
  diag=json.loads((out/'timeout-diagnostics.json').read_text());assert diag['threads'] and diag['api']['status']==204,diag
  text=(out/'vmm.log').read_text();rows=[json.loads(l.split('VCPU_DIAGNOSTICS_JSON ',1)[1]) for l in text.splitlines() if 'VCPU_DIAGNOSTICS_JSON ' in l]
  stopped=[r for r in rows if r['phase']=='stopped'];assert len(stopped)==2 and all(isinstance(r['rip'],int) and r['lapic'] is not None for r in stopped),rows
  assert rows[0]['state']=='Running' and all(r['state']=='Paused' for r in stopped)
  if a.worker_pause:
   beats=[r for r in rows if r['phase']=='heartbeat'];assert len(beats)==1 and beats[0]['sequence_progress'],rows
  result['diagnostics']=rows
  serial=(out/'fc.log').read_text(errors='replace');assert not re.search(r'(Failed setting|unknown sysctl|invalid sysctl)',serial,re.I),serial[:5000]
  if a.verify_debug:
   observed={k:int(v) for k,v in re.findall(r'DEBUG_(?:SYSCTL|RCU) (\w+)=(\d+)',serial)}
   expected=dict(watchdog=1,watchdog_thresh=10,softlockup_panic=1,softlockup_all_cpu_backtrace=1,hung_task_timeout_secs=20,hung_task_panic=1,hung_task_all_cpu_backtrace=1,rcu_cpu_stall_timeout=10,rcu_cpu_stall_suppress=0)
   assert observed==expected,(observed,expected)
   result['guest_debug_settings']=observed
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
