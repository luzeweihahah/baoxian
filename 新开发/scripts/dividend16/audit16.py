"""Independent checks against sealed PDFs, blind numeric witnesses and source shapes."""
from freeze import *
import sys,traceback,itertools
from decimal import ROUND_HALF_UP
def require(test, msg):
    if not test:raise AssertionError(msg)
def per_product(pid,ref,ad):
    i=ref['source_id'] if 'source_id' in ref else ad.products[pid]['source_id']
    sid,mod,spec,source,axes=ad.data(pid)
    base=ad.options(pid)['example']
    cond=ref['conditions']
    price='single_premium' if cond['single_premium'] else 'annual_premium'
    require(base['age']==int(cond['age']) and base['sex']=={'男':'male','女':'female'}[cond['sex']] and
            D(base[price])==D(cond['first_row_premium_yuan']) and base.get('payment_years',1)==int(cond.get('pay_years',1)),base)
    if 'term' in cond and cond['term'].endswith('年'):require(base['coverage_years']==int(cond['term'][:-1]),cond)
    if 'pension_start_age' in cond and pid==528:require(base['scenario_axes']['annuity_start_age']==int(cond['pension_start_age']),cond)
    def witness(kind):
        with gzip.open(SRC/f'blind-{kind}/{i}.rows.tsv.gz','rt',encoding='utf8') as f:
            for line in f:yield line.rstrip().split('\t')
    basis=D(read(SRC/f'rate-revision/{i}/rate.metadata.json')['segments'][0]['basis'][0])
    unit=D(read(SRC/f'candidates/{i}/cash.metadata.json')['unit']['main'])
    rates={}
    for role,sex,age,pay,t,_,raw,*_ in witness('rate'):
        if role!='basic' or not raw.replace('.','').isdigit() or not D(raw):continue
        rates[{'男':'male','女':'female'}[sex],int(age),int(pay),'105' if t=='-' else t]=D(raw)
    proposed={(sex,age,pay,t) for (sex,age,pay),ts in axes.items() for t in ts}
    require(proposed==rates.keys(),('rates',len(rates),len(proposed),list(rates.keys()^proposed)[:3]))
    cash={}
    for role,t,pay,age,sex,yr,raw,*_ in witness('cash'):
        if role!='main' or not raw.replace('.','').isdigit():continue
        key=({'男':'male','女':'female'}[sex],int(age),int(pay),t)
        cash.setdefault(key,{})[int(yr)]=D(raw)
    def run(a):
        result=ad.trial(pid,a)
        c=result['case'];t=c['tables'][0]
        assert t['rows'] and [x['year'] for x in t['rows']]==list(range(1,len(t['rows'])+1))
        assert all(cell.get('reason') for row in t['rows'] for cell in row['cells'] if cell['gap'])
        return c,t
    original,table=run(base)
    headers=['/'.join(x['headers']) for x in table['columns']]
    require(headers==ref['cols'],(headers,ref['cols']))
    out=dict(name=ref['name'],inputs=base,coverage=ref['modes'],axes=len(proposed),years=len(table['rows']),differences=[],
        blanks=[],matched=0,methods={},negative=0,rate_cases=0,cash_cells=0,archive_gaps=table['missing'],variant_gaps={})
    def amount(c):return D(c['amount']) if c.get('amount')!=None else c.get('value')
    for yr,row in ref['rows'].items():
        for col,(v,cell) in enumerate(zip(row,table['rows'][int(yr)-1]['cells'],strict=True)):
            target=D(v) if v.replace('.','').isdigit() else v
            actual=amount(cell)
            if v=='' and cell.get('status')=='blank':out['blanks'].append([yr,col,v,'原表留空，试算应交0'])
            elif target==actual:out['matched']+=1
            elif v in ('-','—','') and actual in (0,'—','-',''):out['blanks'].append([yr,col,v,str(actual)])
            else:out['differences'].append([yr,col,v,str(actual)])
    require(not table['missing'],('unresolved baseline',table['missing']))
    for row in out['differences']:require(abs(D(row[2])-D(row[3]))<=1, row)
    def invariant(t,variant):
        for a,b in zip(t['rows'],variant['rows'],strict=True):
            for j,col in enumerate(t['columns']):
                if col['category']!='non_guaranteed':
                    require((D(0) if a['cells'][j]['status']=='blank' else amount(a['cells'][j]))==amount(b['cells'][j]),('guarantee',a['year'],j))
    for f in (0,200):
        _,variant=run(dict(base,dividend_factor=f));invariant(table,variant)
        j=next(j for j,h in enumerate(headers) if table['columns'][j]['category']=='non_guaranteed')
        for yr,source_row in ref['rows'].items():
            expected=D(source_row[j])*f/100
            v=amount(variant['rows'][int(yr)-1]['cells'][j])
            require(abs(v-expected)<=1,('factor',yr,j,f,v,expected))
    default,implicit=run({k:v for k,v in base.items() if k!='dividend_factor'})
    require(default['curve']['factor']==100 and implicit==table,'default curve must match the 100% scenario')
    out['default_curve_factor']=default['curve']['factor']
    for m in spec['methods']:
        mid=m['id']; request=dict(base,dividend_option=mid)
        _,t=run(request)
        gaps=t['missing']
        if mid in ('offset','accumulate'):
            _,t=run(dict(request,accumulation_rate=2))
        out['methods'][mid]=[gaps,t['missing']]
        if mid=='offset':
            j=next(j for j,c in enumerate(t['columns']) if '抵交' in c['label'] and '余额' not in c['label'])
            require(amount(t['rows'][0]['cells'][j])==0,('initial offset',j))
    if pid==528:
        _,t=run(dict(base,scenario_axes=dict(base['scenario_axes'],receipt_frequency='monthly')))
        out['monthly_gaps']=t['missing']
    tests=[dict(base,age=-1),dict(base,age=130),dict(base,sex='?'),dict(base,**{price:0}),dict(base,dividend_factor=201),
           dict(base,dividend_option='bogus'),dict(base,accumulation_rate=-1),dict(base,basic_amount='1234'),dict(base,coverage_years=345)]
    for a in tests:
        try:run(a)
        except ValueError:out['negative']+=1
        else:raise ValueError(('accepted invalid',a))
    groups=defaultdict(list)
    for sex,age,pay,t in rates:groups[sex,pay,t].append(age)
    selected={(sex,age,pay,t) for (sex,pay,t),ages in groups.items() for age in (min(ages),max(ages))}
    ex=spec['examples'][0]
    selected.add((ex['sex'],ex['age'],ex['pay'],ex['term']))
    for key in sorted(selected):
        sex,age,pay,t=key
        premium=D(base[price])*2
        q=dict(age=age,sex=sex,dividend_option=ex['method'],dividend_factor=100,
               payment_mode='single' if pay==1 else 'annual')
        if pay!=1:q.update(payment_years=pay,annual_premium=str(premium))
        else:q.update(single_premium=str(premium))
        if pid==528:q.update(scenario_axes={'annuity_start_age':int(t),'receipt_frequency':'annual'})
        elif t.isdigit() and int(t)<100:q['coverage_years']=int(t)
        c,tab=run(q)
        require(abs(D(c['conditions']['basic_amount'])-premium*rates[key]/basis)<=D('0.51'),('rate',key))
        out['rate_cases']+=1
        if tab['missing']:out['variant_gaps'][str(key)]=tab['missing']
        col=next(j for j,name in enumerate(headers) if '现金价值' in name)
        for row in tab['rows']:
            y=row['year']
            if y not in cash.get(key,{}):continue
            expected=premium*cash[key][y]/unit
            actual=amount(row['cells'][col])
            require(isinstance(actual,D) and abs(actual-expected)<=D('0.51'),('cash',key,y,actual,expected))
            out['cash_cells']+=1
    return out

if __name__=='__main__':
    from collections import defaultdict
    root=CUT/sys.argv[1]
    assert sha(root/'seal.json')==read(CUT/('checks-'+root.name)/'pin.json')['sha256']
    sys.path.insert(0,str(root/'app'))
    from dividend16.bridge import Adapter
    ad=Adapter(root,read(root/'manifest.json')['products'])
    report={}
    for i,ref in read(OUT/'independent/reference.json').items():
        if len(sys.argv)>2 and i not in sys.argv[2:]:continue
        try:
            x=per_product(public(i),ref,ad)
            print(i[:5],x['matched'],len(x['blanks']),x['differences'][:2],x['methods'],len(x['variant_gaps']),flush=True)
            report[i]=x
        except Exception:
            report[i]={'error':traceback.format_exc()}
            print(i,report[i]['error'][-350:],flush=True)
    write(OUT/'independent'/('audit-'+root.name+('-subset' if len(sys.argv)>2 else '')+'.json'),report)
    assert not any('error' in x for x in report.values())
