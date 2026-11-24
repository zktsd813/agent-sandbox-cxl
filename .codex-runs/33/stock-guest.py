#!/usr/bin/env python3
"""Boot the merged FC and complete 31c initramfs on stock KVM; clean only our PID."""
import argparse,json,os,re,subprocess,time
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--bundle',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--node0-mib',type=int,default=1024);p.add_argument('--bench-stride',type=int,choices=[64,4096],default=4096);a=p.parse_args()
b=a.bundle.resolve();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
config={'drives':[{'drive_id':'data','path_on_host':str(b/'gin-gonic__gin-3741.raw'),'is_root_device':False,'is_read_only':True}],
        'boot-source':{'kernel_image_path':str(b/'l2-vmlinux'),'initrd_path':str(b/'gin-gonic__gin-3741-initramfs.cpio'),
                       'boot_args':'console=ttyS0 reboot=k panic=1 pci=off loglevel=4 rdinit=/init lab_node0_mib='+str(a.node0_mib)+' lab_node0_bench_gpa=201326592 lab_node0_bench_bytes=268435456 memmap=256M$192M'},
        'machine-config':{'vcpu_count':2,'mem_size_mib':2048,'smt':False}}
(out/'config.json').write_text(json.dumps(config,indent=2)+'\n')
env={k:v for k,v in os.environ.items() if not k.startswith('FC_')};
if a.node0_mib:env['FC_GUEST_NODE0_BYTES']=str(a.node0_mib<<20);env['FC_GUEST_SLIT_REMOTE']='14'
cmd=['nice','-n','19','numactl','--cpunodebind=0','--membind=0','taskset','-c','24-31',str(b/'firecracker'),'--no-api','--no-seccomp','--config-file',str(out/'config.json')]
result={'command':cmd,'environment':{k:v for k,v in env.items() if k.startswith('FC_')},'loaded_modules':{n:Path('/sys/module',n,'srcversion').read_text().strip() for n in ['kvm','kvm_intel']}}
for n in result['loaded_modules']:
 assert result['loaded_modules'][n]==subprocess.check_output(['modinfo','-F','srcversion',n],text=True).strip(), 'stock KVM required'
start=time.monotonic();process=None
try:
 with (out/'serial.log').open('wb') as log:
  process=subprocess.Popen(cmd,env=env,stdin=subprocess.PIPE,stdout=log,stderr=subprocess.STDOUT,cwd=out)
  result['pid']=process.pid;(out/'pid').write_text(str(process.pid)+'\n')
  while True:
   serial=(out/'serial.log').read_text(errors='replace')
   assert process.poll() is None,'early FC exit: '+serial[-3000:]
   if '"event":"trace_ready"' in serial:break
   assert time.monotonic()-start<60,'boot timeout: '+serial[-3000:]
   time.sleep(.1)
  result['threads']={}
  for task in Path(f'/proc/{process.pid}/task').iterdir():
   status=(task/'status').read_text();allowed=re.search(r'Cpus_allowed_list:\s*(\S+)',status)[1]
   assert allowed=='24-31',allowed
   result['threads'][task.name]={'name':(task/'comm').read_text().strip(),'cpus':allowed}
  numa_maps=Path(f'/proc/{process.pid}/numa_maps').read_text();(out/'numa_maps.txt').write_text(numa_maps)
  anon=[line for line in numa_maps.splitlines() if 'anon=' in line]
  assert anon and all('bind:0' in line and not re.search(r' N[1-9]\d*=\d+',line) for line in anon)
  process.stdin.write(b'numa_meminfo stockprobe before\n');process.stdin.flush()
  while '"event":"trace_numa_meminfo"' not in (out/'serial.log').read_text(errors='replace'):
   assert time.monotonic()-start<65,'controller timeout';time.sleep(.1)
  serial=(out/'serial.log').read_text(errors='replace')
  rows=[json.loads(line.split('GUEST_NUMA_JSON ',1)[1]) for line in serial.splitlines() if 'GUEST_NUMA_JSON ' in line]
  assert len(rows)==1;nodes=rows[0]['nodes'];assert [n['node'] for n in nodes]==([0,1] if a.node0_mib else [0])
  assert nodes[0]['cpulist']=='0-1'
  if a.node0_mib:
   assert nodes[1]['cpulist']==''
   assert [n['distance'] for n in nodes]==[[10,14],[14,10]]
   assert 650000<nodes[0]['mem_total_kib']<800000 and 900000<nodes[1]['mem_total_kib']<1048576
  else:
   assert nodes[0]['distance']==[10] and 1900000<nodes[0]['mem_total_kib']<2097152
  process.stdin.write(f'node0_bench stockbench 0:10000:100:{a.bench_stride}\n'.encode());process.stdin.flush()
  while '"event":"trace_node0_bench"' not in (out/'serial.log').read_text(errors='replace'):
   assert process.poll() is None and time.monotonic()-start<70,'bench start timeout';time.sleep(.01)
  time.sleep(.2)
  process.stdin.write(b'node0_bench_collect stockbench\n');process.stdin.flush()
  while '"event":"trace_node0_bench_end"' not in (out/'serial.log').read_text(errors='replace'):
   assert process.poll() is None and time.monotonic()-start<80,'bench collect timeout';time.sleep(.01)
  serial=(out/'serial.log').read_text(errors='replace')
  bench=[json.loads(line.split('NODE0_BENCH_JSON ',1)[1]) for line in serial.splitlines() if 'NODE0_BENCH_JSON ' in line]
  windows=[r for r in bench if 'window' in r];summary=[r for r in bench if r.get('summary')]
  assert windows and len(summary)==1 and summary[0]['passes']==sum(r['passes'] for r in windows)
  assert all(r['bytes']==268435456*r['passes'] and r['ns']>0 and r['stride']==a.bench_stride for r in windows)
  result['node0_bench']={'windows':windows,'summary':summary[0]}
  result.update(result='passed',guest=rows[0],controller_meminfo=True,anonymous_memory_node0=True)
finally:
 if process is not None:
  if process.poll() is None:
   process.terminate()
   try:process.wait(timeout=5)
   except subprocess.TimeoutExpired:process.kill();process.wait()
  result.update(returncode=process.returncode,pid_reaped=process.poll() is not None,pid_gone=not Path(f'/proc/{process.pid}').exists())
 result['elapsed_s']=time.monotonic()-start;(out/'result.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps(result,indent=2))
