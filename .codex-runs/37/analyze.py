"""Summarize guest kernel errors and block request lifetimes."""
import argparse,json,re
from pathlib import Path


def analyze(root):
    failures=[];cases=[];requests=[];windows=[];ext4=[];drain_retries=[]
    for path in sorted(root.rglob('*final-*-log*')):
        text=path.read_text(errors='replace')
        for line in text.splitlines():
            if re.search(r'EXT4-fs (error|warning)',line):ext4.append(dict(file=str(path),line=line))
            for marker,rows in [('METAL_BLOCK_IO_JSON',requests),('METAL_PROMOTION_WINDOW_JSON',windows),('METAL_BLOCK_DRAIN_RETRY_JSON',drain_retries)]:
                if marker+' ' in line:
                    try:rows.append(dict(file=str(path),**json.loads(line.split(marker+' ',1)[1])))
                    except (ValueError,TypeError):failures.append(str(path)+': malformed '+marker)
    for path in sorted(root.rglob('report.json')):
        r=json.loads(path.read_text());args=r.get('arguments',{})
        if not args:continue
        case=dict(file=str(path),swe=not args.get('workload'),engine=args.get('copy_engine','cpu'),
                  mode='background' if args.get('bg_promote') else 'stopped',hops=len(r.get('transitions',[])),
                  ext4_errors=sum(Path(x['file']).parent==path.parent for x in ext4))
        cases.append(case)
        if r.get('result')!='passed':failures.append(str(path)+': trial failed')
    if ext4:failures.append('guest EXT4 messages in final logs')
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
    return dict(run=str(root),cases=cases,failures=failures,ext4_messages=ext4,
                block_time_semantics='same-host CLOCK_MONOTONIC; submit-call boundaries and CQ-reap upper bounds, not kernel write timestamps',drain_retries=drain_retries,block_events=len(requests),batch_pauses=len(intervals),block_requests_overlapping_pauses=overlapping)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);a=p.parse_args()
    result=analyze(a.run);print(json.dumps(result,indent=2))
