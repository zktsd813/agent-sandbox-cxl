"""Reject guest disk/EPT failures and summarize request lifetimes around pauses."""
import argparse,json,re
from pathlib import Path


def analyze(root):
    failures=[];cases=[];ept=[];mismatches=[];requests=[];windows=[];ext4=[];drain_retries=[]
    for path in sorted(root.rglob('*final-*-log*')):
        text=path.read_text(errors='replace')
        for line in text.splitlines():
            if re.search(r'EXT4-fs (error|warning)',line):ext4.append(dict(file=str(path),line=line))
            for marker,rows in [('METAL_EPT_HVA_CHECK_JSON',ept),('METAL_EPT_HVA_MISMATCH',mismatches),
                                ('METAL_BLOCK_IO_JSON',requests),('METAL_PROMOTION_WINDOW_JSON',windows),('METAL_BLOCK_DRAIN_RETRY_JSON',drain_retries)]:
                if marker+' ' in line:
                    try:rows.append(dict(file=str(path),**json.loads(line.split(marker+' ',1)[1])))
                    except (ValueError,TypeError):failures.append(str(path)+': malformed '+marker)
    for path in sorted(root.rglob('report.json')):
        r=json.loads(path.read_text());args=r.get('arguments',{})
        if not args:continue
        checks=r.get('disk_checks',[]);hops=r.get('transitions',[])
        swe=not args.get('workload')
        logs=[x for x in ept if str(Path(x['file']).parent)==str(path.parent)]
        phases={phase:sum(x['phase']==phase for x in logs) for phase in
                ['after_background_promotion','after_stopped_promotion','before_demotion']}
        case=dict(file=str(path),swe=swe,engine=args.get('copy_engine','cpu'),mode='background' if args.get('bg_promote') else 'stopped',hops=len(hops),disk_checks=len(checks),ept_phases=phases,
                  ext4_errors=max([sum(Path(x['file']).parent==path.parent for x in ext4)]+[x['receipt'].get('ext4_errors',0) for x in checks]),
                  disk_equal=all(x['receipt'].get('equal') is True and x['receipt'].get('first_ok') is True for x in checks),
                  drop_caches_recovered=sum(x['receipt'].get('retry_equal') is True for x in checks))
        case['disk_by_hop']=[dict(phase=x.get('phase'),epoch=x.get('epoch'),role=x.get('role'),equal=x['receipt'].get('equal'),retry_equal=x['receipt'].get('retry_equal'),ext4_errors=x['receipt'].get('ext4_errors')) for x in checks]
        cases.append(case)
        if r.get('result')!='passed':failures.append(str(path)+': trial failed')
        if args.get('hashes') and args.get('node0_mib'):
            if phases['before_demotion']<len(hops):failures.append(str(path)+': missing pre-demotion EPT proof')
            key='after_background_promotion' if args.get('bg_promote') else 'after_stopped_promotion'
            if phases[key]<len(hops):failures.append(str(path)+': missing post-promotion EPT proof')
            if hops and sum(x.get('present',0) for x in logs if x['phase']==key)==0:
                failures.append(str(path)+': post-promotion EPT proof has no present leaves')
        if swe:
            if len(checks)<len(hops)+2:failures.append(str(path)+': missing baseline/hop/final disk checks')
            if not case['disk_equal']:failures.append(str(path)+': guest disk mismatch/read failure')
            if case['ext4_errors']:failures.append(str(path)+': guest EXT4 errors')
    if ext4:failures.append('guest EXT4 messages in final logs')
    if mismatches:failures.append('EPT/HVA PFN mismatch')
    if not cases:failures.append('no trial reports')
    # Pair each pause and resume in the same host clock/log domain.
    intervals=[]
    for filename in sorted({x['file'] for x in windows}):
        start=None
        for w in [x for x in windows if x['file']==filename]:
            if w['phase']=='pause_begin':start=w['mono_ns']
            elif w['phase'] in ['before_resume','window_end'] and start is not None:
                intervals.append((filename,start,w['mono_ns']));start=None
    overlapping=[]
    for filename,start,end in intervals:
        active={}
        for row in [x for x in requests if x['file']==filename]:
            if row['phase']=='submit_begin':
                for req in row['requests']:active.setdefault(req['id'],dict(req,submit_ns=row['mono_ns']))
            elif row['phase']=='cq_reap':
                req=row['request'];entry=active.pop(req['id'],dict(req,submit_ns=None))
                # queued time is a conservative lower bound when the request was
                # submitted before the logged promotion window opened.
                begin=entry['submit_ns'] or req['queued_ns']
                if begin<=end and row['mono_ns']>=start:
                    overlapping.append(dict(file=filename,pause_begin_ns=start,pause_end_ns=end,
                                            **entry,cq_reap_ns=row['mono_ns']))
    return dict(run=str(root),cases=cases,failures=failures,ext4_messages=ext4,ept_mismatches=mismatches,
                ept_checks=len(ept),present_leaf_comparisons=sum(x.get('present',0) for x in ept),
                absent_leaf_observations=sum(x.get('absent',0) for x in ept),
                block_time_semantics='same-host CLOCK_MONOTONIC; submit-call boundaries and CQ-reap upper bounds, not kernel write timestamps',drain_retries=drain_retries,block_events=len(requests),batch_pauses=len(intervals),block_requests_overlapping_pauses=overlapping)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('--check',action='store_true');a=p.parse_args()
    result=analyze(a.run);print(json.dumps(result,indent=2))
    if a.check and result['failures']:raise SystemExit(1)
