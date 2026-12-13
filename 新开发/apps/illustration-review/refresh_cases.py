"""Rebuild the review cache from read-only sealed business snapshots. Keep source archives."""
import argparse
from functools import lru_cache
import json
from pathlib import Path
import traceback

from build import DEV, OUTPUT, read
import live
from audit_illustrations import request_for

CURRENT=OUTPUT/'review-current'

def use_snapshots(root):
    @lru_cache(maxsize=2)
    def record(pid):
        rec=read(root/f'published/{pid}.json.gz')
        s=rec['snapshot']
        r=s['full_illustration_registration']['receipt']
        if (s['product_id'],r['release_id'],r['id']) != (pid,*live.TARGETS[pid][1:]):
            raise ValueError(f'产品 {pid} 的存档版本与登记不一致')
        for k in ('coefficient_artifacts','coefficient_artifact_issues'):
            if k in s:
                s[k]={int(i):v for i,v in s[k].items()}
        return rec
    live.published_data=record
    live.options.cache_clear()
    live.snapshot=getattr(live.snapshot,'__wrapped__',live.snapshot)

def write(path,value):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False),encoding='utf8')
    tmp.replace(path)

def request(pid,index):
    fields=request_for(pid,index)
    spec=live.options(pid)['dividendPolicy']
    if spec:
        source=read(OUTPUT/f'data/{pid}.json')['scenarios'][index]['conditions']
        method=source.get('dividend_method') or spec['default']
        if method=='addition' and spec['distribution']=='现金红利':
            method='paid_up'
        if pid==415 and not source.get('dividend_scenario_id'):
            method=spec['default']
        fields['dividend_option']=method
    return fields

def counts(case):
    gaps=[sum(bool(c.get('gap')) for r in t['rows'] for c in r['cells']) for t in case['tables']]
    return dict(tables=len(gaps),main=gaps[0],all=sum(gaps),years=len(case['tables'][0]['rows']))

def refresh(pid,dest):
    item=read(OUTPUT/f'data/{pid}.json')
    results=[]
    for i,old in enumerate(item['scenarios']):
        fields=request(pid,i)
        response=live.run_trial(pid,fields)
        case=response['case']
        if not case['tables'] or not case['tables'][0]['rows']:
            raise ValueError((pid,i,response.get('missing'),response.get('issue')))
        case['archive']=old.get('archive')
        case['trialInputs']=fields
        item['scenarios'][i]=case
        results.append(dict(index=i,before=counts(old),after=counts(case),trace=response['trace']))
        for doc in response.get('documents',[]):
            if not any(d['id']==doc['id'] for d in item['documents']):
                item['documents'].append(doc)
    missing=sum(row['after']['main'] for row in results)
    item.update(refreshed=True,partial=bool(missing),note=(
        f'已重新试算，所选方案首表共 {missing} 格缺项，点击缺项可查看原因。' if missing else
        '已按当前规则重新试算，所选方案首表无缺项。'))
    write(dest/f'{pid}.json',item)
    report=dict(id=pid,engine=live.PINNED_ENGINE,scenarios=results)
    write(dest/f'{pid}.stats.json',report)
    print(pid,len(results),sum(v['before']['main'] for v in results),'->',missing,flush=True)

def catalog(dest):
    entries=read(OUTPUT/'data/catalog.json')
    report=[]
    for entry in entries:
        pid=entry['id']
        item=read(dest/f'{pid}.json')
        stats=read(dest/f'{pid}.stats.json')
        assert len(item['scenarios'])==entry['cases']==len(stats['scenarios'])
        assert stats['engine']==live.PINNED_ENGINE and item['id']==pid
        entry.update({key:item[key] for key in ('partial','note','refreshed')})
        report.append(stats)
    write(dest/'summary.json',report)
    write(dest/'catalog.json',entries)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--dest',type=Path,default=CURRENT)
    parser.add_argument('--catalog',action='store_true')
    parser.add_argument('products',type=int,nargs='*')
    args=parser.parse_args()
    args.dest.mkdir(exist_ok=True,parents=True)
    use_snapshots(args.root)
    failures=[]
    for pid in args.products or sorted(live.TARGETS):
        try:
            refresh(pid,args.dest)
        except Exception:
            traceback.print_exc(limit=5)
            failures.append(pid)
    if failures:
        raise SystemExit('Failed: '+str(failures))
    if args.catalog:
        catalog(args.dest)

