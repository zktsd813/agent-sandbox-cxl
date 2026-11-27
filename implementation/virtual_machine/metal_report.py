#!/usr/bin/env python3
"""Compare metal suites, including pre-26 logs. No DAX/KVM access.

Median and p90 (linear interpolation) are per arm/options/direction. The first
hop of EACH trial is excluded from steady samples and shown separately. Missing
measurements stay null/blank; TCP ACK is never relabelled as guest ACK or stop.
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import statistics

MARKERS = ['RESTORE_TIMING', 'NONCOHERENT_JSON', 'METAL_HASH_JSON', 'GUEST_ACK_JSON', 'EPT_TIER_JSON', 'EPT_BGPROMOTE_JSON', 'EPT_BGPROMOTE_BATCH_JSON', 'METAL_BGPROMOTE_VERIFY_JSON', 'NODE0_BENCH_JSON', 'GUEST_NUMA_JSON','OLD_HOME_CLEAN_JSON','DEMOTE_COPY_JSON','RELEASE_INVALIDATE_JSON','DSA_WAIT_JSON','DSA_OPERATION_JSON','THREAD_CPU_JSON', 'METAL_EPT_HVA_CHECK_JSON', 'METAL_EPT_HVA_MISMATCH']
OPTIONAL_METRICS = ['stop_ns','source_pause_to_sent_ns','transport_estimate_ns','receiver_packet_to_ack_ns',
                    'guest_ack_monotonic_ns','resume_to_guest_ack_ns']


def read(path):
    return json.loads(Path(path).read_text())


def log_records(directory, report):
    """Cleanup receipts identify the host even when a failed run has only one log."""
    result=[];faults=[]
    cleanups=[(int(Path(r['file']).name.split('-')[0]),r['role']) for r in report.get('cleanup',[]) if r.get('file')]
    launches=report.get('launches',[])
    for path in sorted(directory.glob('*final-vmm-log*')):
        text=path.read_text(errors='replace');number=int(path.name.split('-')[0])
        preceding=[(n,role) for n,role in cleanups if n<number]
        role=max(preceding)[1] if preceding else None
        if role is None:
            role=next((r['role'] for r in launches if r['directory'] in text),None)
        for line in text.splitlines():
            for marker in ['METAL_HASH_REJECT','METAL_HOMES_REJECT']:
                if marker in line:faults.append(marker+' '+line.split(marker,1)[1].strip())
            for marker in MARKERS:
                prefix=marker+' '
                if prefix in line:
                    payload=line.split(prefix,1)[1]
                    try:row=json.JSONDecoder().raw_decode(payload)[0]
                    except (ValueError,TypeError):continue
                    result.append((role,marker,row));break
    return result,faults


def correctness(name, case, report, directory, records, faults):
    hashes=[row for _,marker,row in records if marker=='METAL_HASH_JSON']
    errors=[h['guest']['receipt']['status']['errors'] for h in report.get('transitions',[])
            if 'errors' in h.get('guest',{}).get('receipt',{}).get('status',{})]
    verification=directory/'verification.json'
    result=dict(case=name,result=case.get('result',report.get('result')),lane=case.get('lane'),
        hops=len(report.get('transitions',[])),hash_records=len(hashes),
        hash_mismatches=sum(row.get('equal') is False for row in hashes),
        guest_errors=sum(errors) if errors else None,
        fault_detection='; '.join(dict.fromkeys(faults)) or None,
        swe_verifier=read(verification).get('result') if verification.exists() else None,
        error=case.get('error') or report.get('verification_error') or report.get('error'))
    if 'node0_mib' in report.get('arguments',{}):
        checks=[h.get('pool_conservation') for h in report.get('transitions',[])]
        result.update(node0_mib=report['arguments']['node0_mib'],
            conservation_checks=sum(bool(c and c.get('ok')) for c in checks),
            numa_region_errors=sum(region['errors'] for h in report.get('transitions',[])
                for region in h.get('numa_guest',{}).get('receipt',{}).get('status',{}).get('regions',[])))
    disk=report.get('disk_checks',[])
    ept=[row for _,marker,row in records if marker=='METAL_EPT_HVA_CHECK_JSON']
    mismatch=[row for _,marker,row in records if marker=='METAL_EPT_HVA_MISMATCH']
    if disk or ept or mismatch:
        ext4=sum(len(re.findall(r'EXT4-fs (?:error|warning)',p.read_text(errors='replace')))
                 for p in directory.glob('*final-guest-log*'))
        result.update(ext4_errors=max([ext4]+[x['receipt'].get('ext4_errors',0) for x in disk]),
            disk_checks=len(disk),disk_equal=(all(x['receipt'].get('equal') is True and x['receipt'].get('first_ok') is True for x in disk) if disk else None),
            ept_checks=len(ept),ept_hva_mismatches=len(mismatch),
            ept_present=sum(x['present'] for x in ept),ept_absent=sum(x['absent'] for x in ept))
        if result['ext4_errors'] or mismatch or (disk and not result['disk_equal']):
            result.update(result='failed',error=result.get('error') or 'guest disk/EXT4/EPT proof failed')
    return result



def timing_metrics(hop, export, imported, cache_export, cache_import):
    metrics={}
    for key in ['stop_ns','source_pause_to_sent_ns','rtt_median_ns','transport_estimate_ns',
                'receiver_packet_to_ack_ns','controller_pause_to_verified_ns','ack_wait_ns','send_ns']:
        if hop.get(key) is not None:metrics['tcp_ack_wait_ns' if key=='ack_wait_ns' else key]=hop[key]
    for label,row in [('export',export),('import',imported)]:
        if not row:continue
        if 'total_us' in row:
            metrics[label+'_ns']=row['total_us']*1000
            stages=row.get('stages_us',{})
            # Timing marks are successive stage durations, not cumulative times.
            metrics[label+'_tail_ns']=(row['total_us']-sum(stages.values()))*1000
            for stage,value in stages.items():metrics[label+'.'+stage+'_ns']=value*1000
    if imported:
        for key in ['homes','map_calls']:
            if key in imported:metrics['import_'+key]=imported[key]
    for operation in ['demotion','promotion']:
        tier=hop.get(operation)
        if not tier:continue
        for key in ['control_ns','paused_ns']:
            if key in tier:metrics[operation+'_'+key]=tier[key]
        receipt=tier['receipt']
        for key,value in receipt.items():
            if isinstance(value,(int,float)):metrics[operation+'_'+key]=value
        count=receipt.get('node0_demoted' if operation=='demotion' else 'node0_promoted',0)
        if count:metrics[operation+'_per_chunk_ns']=receipt['total_ns']/count
    bg=hop.get('bg_promotion')
    if bg:
        for key in ['total_ns','copy_ns','prepare_ns','dsa_fallbacks','recopy_pages','promoted','chunks','batches','pause_max_ns','cancelled']:
            if key in bg:metrics['bg_'+key]=int(bg[key])
        if bg.get('pause_ns'):metrics['bg_pause_median_ns']=statistics.median(bg['pause_ns'])
    if 'bg_cancel_control_ns' in hop:metrics['bg_cancel_control_ns']=hop['bg_cancel_control_ns']
    if 'pf_fixed' in hop:metrics['pf_fixed']=hop['pf_fixed']['delta']
    if 'homes' in hop.get('cxl_import',{}):metrics['vm_homes']=hop['cxl_import']['homes']
    for key in ['cxl_import','cxl_promote']:
        if key in hop:metrics[key+'_bytes']=hop[key]['cxl_bytes']
    for label,row in [('ram_writeback',cache_export),('ram_invalidate',cache_import)]:
        if row:
            metrics[label+'_lines']=row.get('lines')
            metrics[label+'_ns']=row.get('writeback_ns' if label=='ram_writeback' else 'invalidate_ns')
    maintenance=hop.get('ram_maintenance',{})
    for key,label in [('export_lines','ram_writeback_lines'),('import_lines','ram_invalidate_lines'),('release_clean','ram_import_release_clean')]:
        if key in maintenance:metrics[label]=int(maintenance[key])
    for label,row in [('preclean',(hop.get('preclean') or {}).get('source',{})),
                      ('preinvalidate',(hop.get('preclean') or {}).get('peer',{}))]:
        for key in ['lines','release_clean','writeback_ns','invalidate_ns','premapped']:
            if key in row:metrics[label+'_'+key]=int(row[key])
    if cache_import and 'release_clean' in cache_import:
        metrics['ram_import_release_clean']=int(cache_import['release_clean'])
    ack=hop.get('receiver',{}).get('guest_ack')
    if ack:
        metrics['guest_ack_monotonic_ns']=ack.get('ack')
        if ack.get('ack') is not None and ack.get('resume') is not None:
            metrics['resume_to_guest_ack_ns']=ack['ack']-ack['resume']
    return {k:v for k,v in metrics.items() if v is not None}


def samples(report,records):
    timings=defaultdict(list);cache={}
    for role,marker,row in records:
        if marker=='RESTORE_TIMING':timings[role,row.get('scope')].append(row)
        elif marker=='NONCOHERENT_JSON':cache[role,row.get('event'),row.get('epoch')]=row
    positions=defaultdict(int)
    def next_timing(role,scope):
        key=role,scope;index=positions[key];positions[key]+=1
        return timings[key][index] if index<len(timings[key]) else {}
    result=[]
    for index,hop in enumerate(report.get('transitions',[])):
        source=hop['source'];dest=hop.get('destination','B' if source=='A' else 'A');epoch=hop.get('epoch')
        export=next_timing(source,'ept_export');imported=next_timing(dest,'ept_import')
        export=hop.get('export_timing') or export
        imported=hop.get('receiver',{}).get('import_timing') or imported
        result.append(dict(direction=source+'→'+dest,cohort='first' if index==0 else 'steady',
            metrics=timing_metrics(hop,export,imported,hop.get('ram_export') or cache.get((source,'export',epoch)),hop.get('receiver',{}).get('ram_import') or cache.get((dest,'import',epoch)))))
    return result


def quantile(values,p):
    ordered=sorted(values);position=(len(ordered)-1)*p;lo=int(position);hi=min(lo+1,len(ordered)-1)
    return ordered[lo]+(ordered[hi]-ordered[lo])*(position-lo)


def bench_samples(hop):
    """Conservative clock alignment from a guest-ready round trip on ONE host.

    A window crossing the uncertain boundary is retained as boundary, never silently
    assigned to the faster phase. Host and guest clocks are not subtracted raw.
    """
    bench=hop.get('receiver',{}).get('node0_bench')
    if not bench or 'rows' not in bench:return []
    ready=bench['ready']['start_ns'];result=[]
    bg=hop.get('bg_promotion');tier=hop.get('promotion')
    for row in bench['rows']:
        if 'window' not in row and 'pass' not in row:continue
        lo=row['start_ns']-ready+bench['host_before_ns']
        hi=row['start_ns']-ready+bench['host_after_ns']+row['ns']
        phase='boundary'
        if bg:
            if lo>=bg['start_mono_ns'] and hi<=bg['end_mono_ns']:phase='during'
            elif lo>=bg['end_mono_ns']:phase='after_cancel' if bg['cancelled'] else 'after'
        elif tier and 'started_ns' in tier:
            if hi<=tier['started_ns']:phase='all_cxl'
            elif lo>=tier['resumed_ns']:phase='after'
        elif not tier:phase='all_cxl'
        result.append(dict(row,gib_s=row['bytes']/(1024**3)/(row['ns']/1e9) if row['ns'] else None,phase=phase,alignment_bound_ns=bench['host_after_ns']-bench['host_before_ns']))
    return result


def compare(directories):
    cpu_hops=[];cpu_stages=[];cpu_details=[];bench_hops=[]
    correct=[];groups=defaultdict(list);suites=[];capacity=[];background=[];benches=defaultdict(list)
    for directory in map(lambda p:Path(p).resolve(),directories):
        suite=read(directory/'suite.json');label=str(directory);suites.append(dict(suite=label,result=suite.get('result')))
        for case in suite['cases']:
            # Prefer local relative paths after an archived suite is moved to another host.
            raw=Path(case.get('report',case['name']+'/report.json'))
            candidates=[directory/raw.parent.name/'report.json',directory/f"lane{case.get('lane',0)}"/case['name']/'report.json']
            if not raw.is_absolute():candidates.insert(0,directory/raw)
            path=next((p for p in candidates if p.exists()),None)
            report=read(path) if path else {};folder=path.parent if path else directory/case['name']
            records,faults=log_records(folder,report)
            args=report.get('arguments',{})
            for index,hop in enumerate(report.get('transitions',[])):
                usage=hop.get('cpu_usage')
                if not usage:continue
                meta=dict(suite=label,case=case['name'],hop=index,source=hop['source'])
                cpu_hops.append(dict(meta,**{k:v for k,v in usage.items() if k!='stages'},stop_ms=hop.get('stop_ns',0)/1e6))
                cpu_stages.extend(dict(meta,**r) for r in usage['stages'])
                destination=hop.get('destination','B' if hop['source']=='A' else 'A')
                for operation,host,receipt in [('demotion',hop['source'],(hop.get('demotion') or {}).get('receipt',{})),
                        ('export',hop['source'],hop.get('export_timing') or {}),
                        ('import',destination,hop.get('receiver',{}).get('import_timing') or {})]:
                    for stage,cpu_ns in receipt.get('stages_cpu_ns',{}).items():
                        cpu_details.append(dict(meta,host=host,stage=operation+'.'+stage,cpu_ns=cpu_ns,core_seconds=cpu_ns/1e9))
                bg=hop.get('bg_promotion') or {}
                for phase in ['prepare','copy','release']:
                    if phase+'_cpu_ns' in bg:
                        cpu_ns=bg[phase+'_cpu_ns'];cpu_details.append(dict(meta,host=destination,stage='promoter.'+phase,cpu_ns=cpu_ns,core_seconds=cpu_ns/1e9))
                for host,receipts in hop.get('cpu_receipts',{}).items():
                    for r in receipts:
                        if 'cpu_ns' in r:cpu_details.append(dict(meta,host=host,stage=r['marker']+('.'+r['phase'] if 'phase' in r else ''),**{k:v for k,v in r.items() if k!='marker'},core_seconds=r['cpu_ns']/1e9))
                        if r['marker']=='EPT_BGPROMOTE_BATCH_JSON':
                            for stage,cpu_ns in r.get('stages_cpu_ns',{}).items():
                                cpu_details.append(dict(meta,host=host,stage='promotion_commit.'+stage,cpu_ns=cpu_ns,core_seconds=cpu_ns/1e9,total_ns=r.get(stage+'_ns')))
                points=bench_samples(hop)
                reference=[p for p in points if p['phase']=='after']
                rate=lambda rows:sum(r['bytes'] for r in rows)/(sum(r['ns'] for r in rows)/1e9)/(1024**3) if rows and sum(r['ns'] for r in rows)>0 else None
                reference_rate=rate(reference)
                for phase in sorted({p['phase'] for p in points}):
                    selected=[p for p in points if p['phase']==phase];observed=rate(selected)
                    bench_hops.append(dict(meta,phase=phase,gib_s=observed,after_gib_s=reference_rate,
                        loss_percent=100*(1-observed/reference_rate) if reference_rate and observed is not None else None,
                        reference='same-hop after promotion whole windows; boundary windows excluded from loss' if phase!='boundary' else 'boundary: loss not attributed'))
                    if phase=='boundary':bench_hops[-1]['loss_percent']=None
            capacity.extend(dict(point,suite=label,case=case['name']) for point in report.get('cxl_timeline',[]))
            bg_hops=[h for h in report.get('transitions',[]) if h.get('bg_promotion')]
            if bg_hops:
                pauses=[ns for h in bg_hops for ns in h['bg_promotion']['pause_ns']]
                stops=[h['stop_ns'] for h in bg_hops if 'stop_ns' in h]
                demotion=[h['demotion']['receipt']['total_ns']/h['demotion']['receipt']['node0_demoted'] for h in bg_hops
                          if h.get('demotion',{}).get('receipt',{}).get('node0_demoted')]
                background.append(dict(suite=label,case=case['name'],engine=bg_hops[0]['bg_promotion'].get('engine',args.get('copy_engine','cpu')),dsa_fallbacks=sum(h['bg_promotion'].get('dsa_fallbacks',0) for h in bg_hops),node0_mib=args.get('node0_mib'),hops=len(bg_hops),
                    stop_median_ns=statistics.median(stops) if stops else None,
                    demotion_per_chunk_ns=statistics.median(demotion) if demotion else None,
                    completion_median_ns=statistics.median(h['bg_promotion']['total_ns'] for h in bg_hops),
                    pause_median_ns=statistics.median(pauses) if pauses else None,pause_max_ns=max(pauses) if pauses else None,
                    recopy_pages=sum(h['bg_promotion']['recopy_pages'] for h in bg_hops),
                    cancelled=sum(h['bg_promotion']['cancelled'] for h in bg_hops)))
            for hop in report.get('transitions',[]):
                for point in bench_samples(hop):
                    mode='background' if args.get('bg_promote') else 'stopped' if args.get('promote_node0') else 'all_cxl'
                    key=label,case['name'],args.get('copy_engine','cpu'),args.get('node0_mib'),mode,point['phase'],point.get('stride',4096)
                    benches[key].append(point)
            if not args.get('measure',case['name'].startswith(('time-','v2-time-','numa-time-','numa-bg-time-'))):
                correct.append(dict(suite=label,engine=args.get('copy_engine','cpu'),**correctness(case['name'],case,report,folder,records,faults)));continue
            arm='baseline' if report.get('baseline',args.get('baseline',False)) else 'adopt'
            options=dict(engine=args.get('copy_engine','cpu'),vcpus=args.get('vcpus'),flush_cpus=args.get('flush_cpus','4'),
                preclean=args.get('preclean',False),release_invalidate=args.get('release_invalidate',False),
                coherence=args.get('coherence','noncoherent'),heartbeat_poll_us=args.get('heartbeat_poll_us'))
            for key in ['demote_engine','flush_engine','dsa_wait','copy_threads','dirty_mib','node0_mib','dirty_node','demote_before_hop','promote_node0','bg_promote','bg_promote_batch','bg_promote_wait']:
                if key in args:options[key]=args[key]
            option_label=', '.join(f'{k}={v}' for k,v in options.items() if v is not None)
            for row in samples(report,records):
                for metric in set(row['metrics'])|set(OPTIONAL_METRICS):
                    values=groups[label,arm,option_label,row['direction'],row['cohort'],metric]
                    if metric in row['metrics']:values.append(row['metrics'][metric])
    timing=[]
    for (suite,arm,options,direction,cohort,metric),values in sorted(groups.items()):
        dirty=re.search(r'(?:^|, )dirty_mib=(\d+)(?:,|$)',options)
        node0=re.search(r'(?:^|, )node0_mib=(\d+)(?:,|$)',options)
        engine=re.search(r'(?:^|, )engine=(cpu|dsa)(?:,|$)',options)
        timing.append(dict(engine=engine[1] if engine else 'cpu',**({'node0_mib':int(node0[1])} if node0 else {}),**({'dirty_mib':int(dirty[1])} if dirty else {}),suite=suite,arm=arm,options=options,direction=direction,cohort=cohort,
            metric=metric,n=len(values),median=statistics.median(values) if values else None,p90=quantile(values,.9) if values else None))
    bench_table=[dict(suite=suite,case=case,engine=engine,node0_mib=node0,mode=mode,phase=phase,stride=stride,n=len(points),passes=sum(p.get('passes',1) for p in points),
                      bytes=sum(p['bytes'] for p in points),
                      gib_s=sum(p['bytes'] for p in points)/(1024**3)/(sum(p['ns'] for p in points)/1e9) if sum(p['ns'] for p in points) else None,
                      median_ns=statistics.median(p['ns'] for p in points),p90_ns=quantile([p['ns'] for p in points],.9),
                      alignment_max_ns=max(p['alignment_bound_ns'] for p in points))
                 for (suite,case,engine,node0,mode,phase,stride),points in sorted(benches.items())]
    # Chunk/thread receipts remain raw in report.json; readable tables aggregate
    # only within one host, hop and named phase, never across overlapping totals.
    detail_groups={}
    for row in cpu_details:
        keys=['suite','case','hop','source','host','stage'];key=tuple(row[k] for k in keys)
        group=detail_groups.setdefault(key,dict({k:row[k] for k in keys},n=0))
        group['n']+=1
        for field in ['cpu_ns','core_seconds','total_ns','wait_ns','expected_ns','over_expected_ns','bytes','dsa_fallbacks']:
            if row.get(field) is not None:group[field]=group.get(field,0)+row[field]
        for field in ['engine','mode']:
            if field in row:group[field]=row[field]
    cpu_details=list(detail_groups.values())
    return dict(**(dict(cpu_hops=cpu_hops,cpu_stages=cpu_stages,cpu_details=cpu_details,bench_hops=bench_hops) if cpu_hops else {}),**({'background_promotion':background} if background else {}),**({'node0_bench':bench_table} if bench_table else {}),**({'cxl_timeline':capacity} if capacity else {}),schema='metal-comparison-v1',suites=suites,correctness=correct,timing=timing,
        semantics='first = first hop of each trial; steady excludes those hops; p90 = linear interpolation; ns use host-local monotonic clocks; old tcp_ack_wait_ns is TCP ACK wait, not guest ACK or stop; absent metrics are blank')


def markdown(result):
    labels={s['suite']:f'S{i+1}' for i,s in enumerate(result['suites'])}
    lines=['# Metal suite comparison','',result['semantics'],'']
    for row in result['suites']:lines.append(f"{labels[row['suite']]}: `{row['suite']}` ({row['result']})  ")
    def table(title,columns,rows):
        lines.extend(['','## '+title,'','| '+' | '.join(c[0] for c in columns)+' |','|'+'|'.join('---' for _ in columns)+'|'])
        for row in rows:
            values=[]
            for _,key in columns:
                value=row.get(key)
                if value is None:value=''
                elif isinstance(value,float):value=f'{value:.6f}' if key.endswith('core_seconds') else f'{value:.3f}'
                values.append(str(value).replace('|','\\|').replace('\n',' '))
            lines.append('| '+' | '.join(values)+' |')
    if result.get('cpu_hops'):
        table('CPU per hop (core-seconds)',[('Suite','suite'),('Case','case'),('Hop','hop'),('Source','source'),('Source core-s','source_core_seconds'),('Destination core-s','destination_core_seconds'),('Sum core-s','total_core_seconds'),('VM stop ms','stop_ms'),('Complete','complete')],
              [dict(r,suite=labels[r['suite']]) for r in result['cpu_hops']])
        table('CPU by stage per hop',[('Suite','suite'),('Case','case'),('Hop','hop'),('Host','host'),('Stage','stage'),('Core-s','core_seconds'),('Wall ns','wall_ns')],
              [dict(r,suite=labels[r['suite']]) for r in result['cpu_stages']])
    if result.get('cpu_details'):
        table('CPU subphases (nested diagnostics; excluded from hop sums)',[('Suite','suite'),('Case','case'),('Hop','hop'),('Host','host'),('Stage','stage'),('Receipts','n'),('Core-s','core_seconds'),('Wall sum ns','total_ns'),('Wait ns','wait_ns'),('Expected ns','expected_ns'),('Over expected ns','over_expected_ns'),('Fallbacks','dsa_fallbacks')],
              [dict(r,suite=labels[r['suite']]) for r in result['cpu_details']])
    if result.get('bench_hops'):
        table('Guest node0_bench loss per hop (relative to same-hop after promotion)',[('Suite','suite'),('Case','case'),('Hop','hop'),('Phase','phase'),('GiB/s','gib_s'),('After GiB/s','after_gib_s'),('Loss %','loss_percent')],
              [dict(r,suite=labels[r['suite']]) for r in result['bench_hops']])
    table('Correctness',[('Suite','suite'),('Case','case'),('Engine','engine'),('Lane','lane'),('Result','result'),('Hops','hops'),('N0 MiB','node0_mib'),('Pool checks','conservation_checks'),('NUMA errors','numa_region_errors'),
        ('Hashes','hash_records'),('Mismatch','hash_mismatches'),('Guest errors','guest_errors'),
        ('EXT4','ext4_errors'),('Disk equal','disk_equal'),('EPT mismatch','ept_hva_mismatches'),('Fault detection','fault_detection'),('SWE verifier','swe_verifier')],
        [dict(r,suite=labels[r['suite']]) for r in result['correctness']])
    # A metric table stays readable as timing instrumentation grows in later versions.
    options={};timing=[]
    for r in result['timing']:
        label=labels[r['suite']];key=label,r['options']
        if key not in options:options[key]=f'O{len(options)+1}'
        is_time=r['metric'].endswith('_ns');scale=1e6 if is_time else 1
        timing.append(dict(r,suite=label,options=options[key],metric=r['metric'][:-3] if is_time else r['metric'],
            unit='core-ms' if r['metric'].endswith('_cpu_ns') else 'ms (host local)' if r['metric']=='guest_ack_monotonic_ns' else 'ms' if is_time else 'flag (0/1)' if r['metric'].endswith('release_clean') else 'bytes' if r['metric'].endswith('_bytes') else 'count' if r['metric'] in ['pf_fixed','vm_homes'] or r['metric'].endswith(('_homes','_map_calls','_premapped','_demoted','_promoted','_free','_eager_pages')) else 'lines',
            median=r['median']/scale if r['median'] is not None else None,p90=r['p90']/scale if r['p90'] is not None else None))
    lines.extend(['','Options:'])
    for (suite,description),label in options.items():lines.append(f'- {label} ({suite}): {description}')
    table('Timing',[('Suite','suite'),('Arm','arm'),('Engine','engine'),('Options','options'),('Dirty MiB','dirty_mib'),('Direction','direction'),('Hops','cohort'),
        ('Metric','metric'),('Unit','unit'),('N','n'),('Median','median'),('p90','p90')],timing)
    sizes=sorted({r['dirty_mib'] for r in timing if r.get('dirty_mib') is not None})
    if sizes:
        pivot={}
        for r in timing:
            if r.get('dirty_mib') is None:continue
            description=next(desc for (suite,desc),label in options.items() if label==r['options'])
            description=re.sub(r', dirty_mib=\d+','',description)
            key=tuple(r[k] for k in ['suite','arm','direction','cohort','metric','unit'])+(description,)
            row=pivot.setdefault(key,dict(r,options=description))
            row[str(r['dirty_mib'])]=f"{r['median']:.3f} / {r['p90']:.3f} (n={r['n']})" if r['median'] is not None else ''
        table('Dirty size comparison (median / p90)',[('Suite','suite'),('Arm','arm'),('Engine','engine'),('Options','options'),
            ('Direction','direction'),('Hops','cohort'),('Metric','metric'),('Unit','unit')]+[(f'{size} MiB',str(size)) for size in sizes],pivot.values())
    numa={}
    columns=[('N0 MiB','node0_mib'),('Stop ms','stop'),('Demote ms/chunk','demotion_per_chunk'),
             ('Mapping ms','import.map_homes'),('mmap calls','import_map_calls'),('VM homes','vm_homes'),
             ('Premapped','preinvalidate_premapped'),('Promote ms','promotion_total'),('pf_fixed','pf_fixed'),
             ('CXL at import MiB','cxl_import_bytes'),('CXL after promote MiB','cxl_promote_bytes'),('BG completion ms','bg_total'),
             ('Batch pause median ms','bg_pause_median'),('Batch pause max ms','bg_pause_max'),
             ('Recopy pages','bg_recopy_pages'),('Cancelled','bg_cancelled')]
    for r in timing:
        if 'node0_mib' not in r:continue
        key=tuple(r[k] for k in ['suite','arm','options','direction','cohort'])
        row=numa.setdefault(key,{k:r[k] for k in ['suite','arm','engine','options','direction','cohort','node0_mib']})
        value=r['median']
        if value is not None and r['metric'].startswith('cxl_') and r['metric'].endswith('_bytes'):value/=1024**2
        row[r['metric']]=value
    if numa:
        table('NUMA (medians; demotion and promotion separate from VM stop)',
              [('Suite','suite'),('Arm','arm'),('Engine','engine'),('Options','options'),('Direction','direction'),('Hops','cohort')]+columns,numa.values())
    if result.get('background_promotion'):
        rows=[]
        for r in result['background_promotion']:
            row=dict(r,suite=labels[r['suite']])
            for key,value in r.items():
                if key.endswith('_ns'):row[key]=value/1e6 if value is not None else None
            rows.append(row)
        table('Background promotion (all batch pauses pooled; completion includes cancellation)',
              [('Suite','suite'),('Case','case'),('Engine','engine'),('N0 MiB','node0_mib'),('Hops','hops'),('Stop ms','stop_median_ns'),
               ('Demote ms/chunk','demotion_per_chunk_ns'),('Completion median ms','completion_median_ns'),
               ('Batch pause median ms','pause_median_ns'),('Batch pause maximum ms','pause_max_ns'),
               ('Recopy pages total','recopy_pages'),('DSA fallbacks','dsa_fallbacks'),('Cancelled','cancelled')],rows)
    if result.get('node0_bench'):
        table('node0_bench (whole windows; boundary includes clock uncertainty; GiB/s = covered span per second)',
              [('Suite','suite'),('Case','case'),('Engine','engine'),('N0 MiB','node0_mib'),('Mode','mode'),('Phase','phase'),
               ('Covered MiB','mib'),('Stride B','stride'),('Windows','n'),('Passes','passes'),('GiB/s','gib_s'),('Median ms','median_ms'),('p90 ms','p90_ms'),('Clock bound ms','bound_ms')],
              [dict(r,suite=labels[r['suite']],mib=r['bytes']/1024**2,median_ms=r['median_ns']/1e6,
                    p90_ms=r['p90_ns']/1e6,bound_ms=r['alignment_max_ns']/1e6) for r in result['node0_bench']])
    if result.get('cxl_timeline'):
        origin={}
        points=[]
        for point in result['cxl_timeline']:
            key=point['suite'],point['case'];start=origin.setdefault(key,point['monotonic_ns'])
            points.append(dict(point,suite=labels[point['suite']],elapsed_ms=(point['monotonic_ns']-start)/1e6,cxl_mib=point['cxl_bytes']/1024**2))
        table('CXL usage timeline (controller samples)',[('Suite','suite'),('Case','case'),('Epoch','epoch'),
              ('Host','role'),('Event','event'),('Elapsed ms','elapsed_ms'),('Homes','homes'),('CXL MiB','cxl_mib')],points)
    return '\n'.join(lines)+'\n'


def cpu_saving_failures(result):
    failures=[];hops=[h for h in result.get('cpu_hops',[]) if 'cpu-saving' in h['case']]
    if not hops:failures.append('No CPU-saving hop receipts')
    for h in hops:
        if not h['complete']:failures.append(f"{h['case']} hop{h['hop']}: incomplete CPU accounting")
    for row in result.get('cpu_details',[]):
        if 'cpu-saving' in row['case'] and row.get('dsa_fallbacks',0):
            failures.append(f"{row['case']} hop{row['hop']} {row['host']} {row['stage']}: DSA fallback {row['dsa_fallbacks']}")
    for suite in result['suites']:
        if suite['result']!='passed':failures.append('Suite failed: '+suite['suite'])
    return failures


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('suites',nargs='+',type=Path)
    parser.add_argument('--json',type=Path,required=True,help='JSON output with the same table data (ns and lines)')
    parser.add_argument('--markdown',type=Path,help='also save Markdown; always printed to stdout')
    parser.add_argument('--check-cpu-saving',action='store_true',help='fail on incomplete CPU receipts or DSA fallback in CPU-saving cases')
    args=parser.parse_args();result=compare(args.suites)
    if args.check_cpu_saving:result['cpu_saving_failures']=cpu_saving_failures(result)
    text=markdown(result)
    args.json.write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')
    if args.markdown:args.markdown.write_text(text)
    print(text,end='')
    if args.check_cpu_saving and result['cpu_saving_failures']:raise SystemExit(1)


if __name__=='__main__':main()
