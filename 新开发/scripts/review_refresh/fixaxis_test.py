"""Offline source-to-display proof for the candidate axis fixes."""
from decimal import Decimal, localcontext
from pathlib import Path
import gc
import sys
import json
import gzip
from collections import Counter
import numeric,brochure,evidence,fixaxis
from replay_run import guard,OLD,REL,APP,PREVIEW,read,sha,digest,install_cache
OUT=PREVIEW.parent/'review-refresh-31/fixaxis'
sys.addaudithook(guard)
sys.path.insert(0,str(APP))
import build
build.OUTPUT=PREVIEW
build.COHORT=REL/'citations'
evidence.install()
import live
import baoxian_api.illustration_tools
from baoxian_api.agent_runtime.numeric_table_model import iter_observations
clear=install_cache()


def merged(pid):
    file=OLD/f'{pid}.json.gz'
    assert sha(file)==read(REL/'seal.json')['published/'+file.name]
    rec=read(file)
    frozen=rec['snapshot']
    for module in (numeric,brochure,evidence):
        module.apply(pid,frozen)
    def record(i):
        assert i==pid
        return rec
    live.connection=lambda *_: (_ for _ in ()).throw(RuntimeError('offline only'))
    live.options.cache_clear()
    live.published_data=record
    live.snapshot=live.snapshot.__wrapped__ if hasattr(live.snapshot,'__wrapped__') else live.snapshot
    return frozen


def request(pid,number):
    req=next(t['request'] for t in read(OUT.parent/f'replay/inputs/{pid}.json') if t['id']==f'registered-{number}')
    return dict(req)


def trial(pid,req):
    # Capture the pre-display calculation in the same request.
    prev=live._calculate
    captured=[]
    def capture(*a,**kw):
        value=prev(*a,**kw)
        captured.append(value)
        return value
    live._calculate=capture
    try:
        response=live.run_trial(pid,req)
    finally:
        live._calculate=prev
    data,frozen,result,term,raw=captured[0]
    return response,data,result,raw

def check(value,*detail):
    if not value:
        raise ValueError(detail)


def sources(pid):
    # Read archive revisions independently of the engine's cell addresses.
    report=read(OUT.parent/f'numeric/{pid}.json')
    index={}
    evidence_map={}
    for collection,doc in report['documents'].items():
        rev=doc['source']['revision']
        path=numeric.ROOT/rev['path']
        check(sha(path)==rev['sha256'],path)
        evidence_map[collection]=doc['source']
        struct=read(numeric.ROOT/doc['source']['structure']['path']) if path.suffix=='.json' else {}
        for key,v,pos in numeric.source_cells(pid,collection=='cash_values',path,struct):
            if numeric.amount(v)=='blank':
                continue
            index[key]=(numeric.amount(v),pos)
    return index,evidence_map


def val(cell):
    v=cell.get('amount')
    return cell.get('value') if v is None else v


def summary(response,raw):
    case=response['case']
    return dict(status=response['status'],missing=response.get('missing'),publication=case['publication_status'],
        reason=case.get('scenario_reason'),raw_reason=raw.get('direct_addition',{}).get('reason'),
        gaps=raw.get('gaps'),single_premium=raw.get('single_premium'),basic_amount=raw.get('basic_amount'),
        tables=[dict(case=t['case_id'],years=len(t['rows']),missing=t['missing'],matched=t['conditions_match'],
                     display=digest([[(val(c),c['gap'],c['status']) for c in row['cells']] for row in t['rows']]))
                for t in case['tables']])


def printed(pid,table,doc):
    # Select the source grid using the mapped original location. Use the archive
    # grid (including tolerance differences) rather than trial metadata for amounts.
    locations={c['original']['location']['table_id'] for row in table['rows'] for c in row['cells']
               if (c.get('original') or {}).get('location')}
    grid,=[t for t in doc['tables'] if t['table_id'] in locations]
    rows={int(r[0][0].split('/')[0]):r for r in grid['grid'][2:]}
    amounts={};counts=Counter()
    for row in table['rows']:
        y=row['year']
        if y not in rows:
            continue
        for j,cell in enumerate(row['cells']):
            if j<(1 if pid==162 else 2):
                continue
            expected=numeric.amount(rows[y][j][0])
            amounts[y,j]=expected
            check(not cell['gap'],pid,y,j)
            got=Decimal(str(val(cell)))
            diff=abs(got-expected)
            counts['equal' if diff==0 else 'within_one' if diff<=1 else 'over_one']+=1
    return dict(page=grid['page'],table=grid['table_id'],years=list(rows),counts=counts),amounts


def run(pid,ui=False):
    x=merged(pid)
    reg=x['full_illustration_registration']['registration']
    brochure_source=reg['sources']['brochure']
    doc=evidence.loaded(pid,'brochure')
    index,refs=sources(pid)
    req=request(pid,2 if pid==162 else 1)
    if ui:
        req['dividend_option']=live.options(pid)['dividendPolicy']['default']
    field='basic_amount' if pid==162 else 'annual_premium'
    double=dict(req,**{field:str(int(req[field])*2)})
    scenarios={'original':req,'double':double}
    if pid==264:
        scenarios.update(direct={k:v for k,v in req.items() if k!='dividend_factor'},
                         direct_double={k:v for k,v in double.items() if k!='dividend_factor'})
    else:
        alternate={**req,'scenario_axes':dict(req['scenario_axes'],term_age=85)}
        scenarios.update(to85=alternate)
    before={}
    for name,q in scenarios.items():
        response,data,result,raw=trial(pid,q)
        before[name]=summary(response,raw)
        print(pid,name,'before',before[name]['tables'][0]['missing'],before[name]['raw_reason'],flush=True)
    old_profiles=[p['reference_case']['source']['layout_sha256'] for p in x.get('direct_addition_profiles',[])]
    fixaxis.install()
    fixaxis.apply(pid,x)
    if pid==264:
        from baoxian_api.direct_addition import registered_addition_profiles
        check(x['direct_addition_profiles']==registered_addition_profiles(x['full_illustration_registration']),'profile projection')
    fixaxis.install()
    fixaxis.apply(pid,x)
    after={}
    for name,q in scenarios.items():
        response,data,result,raw=trial(pid,q)
        t=response['case']['tables'][0]
        z=after[name]=summary(response,raw)
        z['coordinates']=data.rate_coordinates()
        print(pid,name,'after',z['tables'][0]['missing'],z['raw_reason'],flush=True)
        pay=0 if data.is_single else data.payment_years
        extra=(q['scenario_axes']['term_age'],True) if pid==162 else ()
        def lookup(role,year):
            return index[role,data.age,data.sex,pay,year,*extra]
        rate,where=lookup('rate',None)
        z['rate']=dict(unit_value=str(rate),coord=where,selected=raw['rate_source']['cell'])
        check(Decimal(raw['rate_source']['rate'])==rate,name,'rate')
        check(raw['rate_source']['cell']['page']==where[0],name,'rate page')
        expected=Decimal(q[field])*rate/1000
        check(Decimal(raw['single_premium' if pid==162 else 'basic_amount'])==expected,name,expected)
        z['cash_checks']=0
        for row in raw['rows']:
            y=row['source_year']
            price,loc=lookup('cash',y-1 if pid==162 else y)
            check(Decimal(row['cash_value'])==price*Decimal(q[field])/1000,name,y,'cash')
            check(row['original_cash_value_cell']['page']==loc[0],name,y,'cash page')
            z['cash_checks']+=1
            if y==2:
                z['cash_sample']=dict(year=y,price=str(price),location=loc,actual=row['cash_value'])
        if pid==162:
            check(all(not tt['missing'] for tt in response['case']['tables']),name,'missing')
            check(len(t['rows'])==extra[0]-data.age+1 and 'coverage_years' not in data.rate_coordinates(),name)
            check(data.rate_coordinates()['term_age']==extra[0] and data.rate_coordinates()['annuity_first']=='after_cooling_off',name)
            if name=='original':
                z['source_check'],_=printed(pid,t,doc)
            if name=='double':
                check(not t['conditions_match'] and not any(c['status']=='original' and c.get('amount') is not None
                      for row in t['rows'] for c in row['cells']),name,'original fallback')
            z['first']=[val(c) for c in t['rows'][0]['cells']]
        elif name=='direct_double':
            check(z['raw_reason']=='direct_addition_conditions_outside_registered_scope',name)
            check(not t['conditions_match'],name)
        else:
            direct=name=='direct'
            if direct:
                z['source_check'],originals=printed(pid,t,doc)
                check(not z['raw_reason'] and t['conditions_match'],name)
                disclosed=z['source_check']['years']
                check(all(sum(c['gap'] for c in row['cells'])==(0 if row['year'] in disclosed else 6)
                          for row in t['rows']),name,'undisclosed year handling')
            else:
                check(not t['missing'],name)
                check(z['tables'][0]['display']==before[name]['tables'][0]['display'],name,'curve changed')
                if name=='double':
                    check(not t['conditions_match'],name)
                    check(all(row['cells'][j]['status']=='estimated' for row in t['rows'] for j in (7,9,11,13,15,17)),
                          'changed premium must use estimates')
            z['addition_checks']=0
            for row in raw['rows']:
                y=row['source_year']
                if direct and y not in disclosed:
                    continue
                v=row['direct_addition']
                coefficient,loc=lookup('addition',y)
                cum=Decimal(v['cumulative_addition']['amount'])
                if direct:
                    check(cum==originals[y,9] and Decimal(v['annual_addition']['amount'])==originals[y,7],name,y)
                value=v['addition_cash_value']
                with localcontext(prec=64 if direct else 48):
                    expected=cum*coefficient/1000
                    check(Decimal(value['amount'])==expected,name,y,value['amount'],expected)
                check(value['valuation']['source']['page']==loc[0],name,y,'page')
                if y==1:
                    z['addition_sample']=dict(year=y,coefficient=str(coefficient),source=loc,cumulative=str(cum),
                                             cash=value['amount'],display=val(t['rows'][0]['cells'][11]))
                z['addition_checks']+=1
    if pid==162:
        hashes=sum(v=='#' for v,_ in index.values())
        check(hashes==len(x['cash_values'][0]['result']['unresolved']) and hashes>0,'hash preservation')
        check(after['original']['single_premium']!=after['to85']['single_premium'],'term axis')
        note='趸交查询曾多要求空的保障年数。按合同至龄及首领方式选择原生费率和现价，原件井号仍保留缺值。'
    else:
        hashes=0
        note='默认曲线展示前后一致。无曲线时显式补齐年交轴并从最新登记重建增额来源，原额只恢复已披露年度。变额仅在曲线下估算。'
    report=dict(pid=pid,requests=scenarios,before=before,after=after,notes=note,retained_hashes=hashes,
                old_profile_layouts=old_profiles,brochure=brochure_source,numeric=refs,
                hooks=sha(Path(fixaxis.__file__)),engine=live.PINNED_ENGINE)
    OUT.mkdir(exist_ok=True,parents=True)
    filename=f'{pid}-ui.json' if ui else f'{pid}.json'
    (OUT/filename).write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf8')


if __name__=='__main__':
    # Each product uses a fresh interpreter so that no hook enters its before test.
    run(int(sys.argv[1]),'--ui' in sys.argv)
