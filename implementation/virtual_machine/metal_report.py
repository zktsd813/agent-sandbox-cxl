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

MARKERS = ['RESTORE_TIMING', 'NONCOHERENT_JSON', 'METAL_HASH_JSON', 'GUEST_ACK_JSON']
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
            if 'METAL_HASH_REJECT' in line:faults.append('METAL_HASH_REJECT '+line.split('METAL_HASH_REJECT',1)[1].strip())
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
    return dict(case=name,result=case.get('result',report.get('result')),lane=case.get('lane'),
        hops=len(report.get('transitions',[])),hash_records=len(hashes),
        hash_mismatches=sum(row.get('equal') is False for row in hashes),
        guest_errors=sum(errors) if errors else None,
        fault_detection='; '.join(dict.fromkeys(faults)) or None,
        swe_verifier=read(verification).get('result') if verification.exists() else None,
        error=case.get('error') or report.get('verification_error') or report.get('error'))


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
    for label,row in [('ram_writeback',cache_export),('ram_invalidate',cache_import)]:
        if row:
            metrics[label+'_lines']=row.get('lines')
            metrics[label+'_ns']=row.get('writeback_ns' if label=='ram_writeback' else 'invalidate_ns')
    maintenance=hop.get('ram_maintenance',{})
    for key,label in [('export_lines','ram_writeback_lines'),('import_lines','ram_invalidate_lines'),('release_clean','ram_import_release_clean')]:
        if key in maintenance:metrics[label]=int(maintenance[key])
    for label,row in [('preclean',(hop.get('preclean') or {}).get('source',{})),
                      ('preinvalidate',(hop.get('preclean') or {}).get('peer',{}))]:
        for key in ['lines','release_clean','writeback_ns','invalidate_ns']:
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


def compare(directories):
    correct=[];groups=defaultdict(list);suites=[]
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
            if not args.get('measure',case['name'].startswith(('time-','v2-time-'))):
                correct.append(dict(suite=label,**correctness(case['name'],case,report,folder,records,faults)));continue
            arm='baseline' if report.get('baseline',args.get('baseline',False)) else 'adopt'
            options=dict(vcpus=args.get('vcpus'),flush_cpus=args.get('flush_cpus','4'),
                preclean=args.get('preclean',False),release_invalidate=args.get('release_invalidate',False),
                coherence=args.get('coherence','noncoherent'),heartbeat_poll_us=args.get('heartbeat_poll_us'))
            if 'dirty_mib' in args:options['dirty_mib']=args['dirty_mib']
            option_label=', '.join(f'{k}={v}' for k,v in options.items() if v is not None)
            for row in samples(report,records):
                for metric in set(row['metrics'])|set(OPTIONAL_METRICS):
                    values=groups[label,arm,option_label,row['direction'],row['cohort'],metric]
                    if metric in row['metrics']:values.append(row['metrics'][metric])
    timing=[]
    for (suite,arm,options,direction,cohort,metric),values in sorted(groups.items()):
        dirty=re.search(r'(?:^|, )dirty_mib=(\d+)(?:,|$)',options)
        timing.append(dict(**({'dirty_mib':int(dirty[1])} if dirty else {}),suite=suite,arm=arm,options=options,direction=direction,cohort=cohort,
            metric=metric,n=len(values),median=statistics.median(values) if values else None,p90=quantile(values,.9) if values else None))
    return dict(schema='metal-comparison-v1',suites=suites,correctness=correct,timing=timing,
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
                elif isinstance(value,float):value=f'{value:.3f}'
                values.append(str(value).replace('|','\\|').replace('\n',' '))
            lines.append('| '+' | '.join(values)+' |')
    table('Correctness',[('Suite','suite'),('Case','case'),('Lane','lane'),('Result','result'),('Hops','hops'),
        ('Hashes','hash_records'),('Mismatch','hash_mismatches'),('Guest errors','guest_errors'),
        ('Fault detection','fault_detection'),('SWE verifier','swe_verifier')],
        [dict(r,suite=labels[r['suite']]) for r in result['correctness']])
    # A metric table stays readable as timing instrumentation grows in later versions.
    options={};timing=[]
    for r in result['timing']:
        label=labels[r['suite']];key=label,r['options']
        if key not in options:options[key]=f'O{len(options)+1}'
        is_time=r['metric'].endswith('_ns');scale=1e6 if is_time else 1
        timing.append(dict(r,suite=label,options=options[key],metric=r['metric'][:-3] if is_time else r['metric'],
            unit='ms (host local)' if r['metric']=='guest_ack_monotonic_ns' else 'ms' if is_time else 'flag (0/1)' if r['metric'].endswith('release_clean') else 'lines',
            median=r['median']/scale if r['median'] is not None else None,p90=r['p90']/scale if r['p90'] is not None else None))
    lines.extend(['','Options:'])
    for (suite,description),label in options.items():lines.append(f'- {label} ({suite}): {description}')
    table('Timing',[('Suite','suite'),('Arm','arm'),('Options','options'),('Dirty MiB','dirty_mib'),('Direction','direction'),('Hops','cohort'),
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
        table('Dirty size comparison (median / p90)',[('Suite','suite'),('Arm','arm'),('Options','options'),
            ('Direction','direction'),('Hops','cohort'),('Metric','metric'),('Unit','unit')]+[(f'{size} MiB',str(size)) for size in sizes],pivot.values())
    return '\n'.join(lines)+'\n'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('suites',nargs='+',type=Path)
    parser.add_argument('--json',type=Path,required=True,help='JSON output with the same table data (ns and lines)')
    parser.add_argument('--markdown',type=Path,help='also save Markdown; always printed to stdout')
    args=parser.parse_args();result=compare(args.suites);text=markdown(result)
    args.json.write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')
    if args.markdown:args.markdown.write_text(text)
    print(text,end='')


if __name__=='__main__':main()
