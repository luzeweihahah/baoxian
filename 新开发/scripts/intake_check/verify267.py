"""Test the live candidate against independent physical-cell and brochure controls."""
from collections import Counter
from decimal import Decimal as D, localcontext
from hashlib import sha256
import json
from prepare267 import Preview, request, FILES
from reference267 import Reference, WORK, PID, ORIGINAL, ROLE, OUT, digest, read, save, yuan

DIVIDEND={7,9,11,13,15,17}


def check_assets(ref,preview):
    from baoxian_api.agent_runtime.numeric_table_model import iter_observations
    s=preview.live.snapshot(PID)
    remaining={role:dict(index) for role,index in zip(ROLE,(ref.rates,ref.net,ref.cash,ref.paid_cash))}
    counts=Counter()
    for item in s['rates']+s['cash_values']:
        for ob in iter_observations(item['result']):
            role=ref.table_roles[ob['source']['table_id']]
            c=ob['conditions']
            key=(c['sex'],c['age'],c['payment_years'])
            if role!=ROLE[0]:
                key+= (c['policy_year'],)
            expected=remaining[role].pop(key)
            assert D(str(ob['value']))==expected and D(str(ob['measure']['basis']))==1000,(role,key)
            counts[role]+=1
    assert not any(remaining.values()),{r:len(k) for r,k in remaining.items()}
    opts=preview.live.options(PID)
    choices=[(r['axes']['sex'],a,int(n)) for r in opts['paymentChoices']
             for n,ages in r['ages'].items() for a in ages]
    assert Counter(choices)==Counter(ref.rates.keys())
    policy=opts['dividendPolicy']
    assert policy['distribution']=='现金红利' and policy['default']=='paid_up'
    assert {m['id'] for m in policy['methods']}=={'paid_up'}
    assert policy['documentId']==1390 and policy['page']==5
    for doc in ref.docs.values():
        assert digest(FILES/f"originals/{doc['id']}.pdf")==doc['sha256']
    return counts


def cell_value(c):
    if c.get('gap'):
        return None
    v=(c.get('approximation') or {}).get('amount')
    if v is None:
        v=c.get('amount')
    if v is None:
        v=c.get('value')
    return D(str(v).replace(',','')) if v is not None else None


def control(ref,key,annual,factor):
    with localcontext() as ctx:
        ctx.prec=46
        rows={}
        for year,inc,balance in ref.illustration_curve(key[2],max(ref.years[key])):
            if factor is None:
                inc,balance=(D(ref.printed[year][j]) if year in ref.printed else D(0) for j in (7,9))
            else:
                scale=D(annual)*factor/100/100000
                inc,balance=inc*scale,balance*scale
            values=ref.amounts(key,annual,year,inc,balance)
            rows[year]=[None if factor is None and year not in ref.printed and j in DIVIDEND else yuan(v)
                        for j,v in enumerate(values)]
        return rows


def test_trial(preview,ref,test,key,annual,factor,use_basic=False):
    fields=request(key,annual,factor)
    if use_basic:
        del fields['annual_premium']
        fields['basic_amount']=str(ref.rates[key]*annual/1000)
    if test=='original':
        fields=read(preview.item_path(PID))['scenarios'][0]['trialInputs']
    result=preview.run_trial(PID,fields)
    case=result['case']
    assert case['guarantee_status']=='complete', (test,case['guarantee_status'],result.get('missing'))
    assert case['year_scope']['kind']=='whole_life' and case['year_scope']['contract_end_year'] is None
    table,=case['tables']
    assert len(table['columns'])==18 and [r['year'] for r in table['rows']]==ref.years[key]
    wanted=control(ref,key,annual,factor)
    assert len(wanted)==len(table['rows'])
    original=0
    expected_missing=0
    mismatches=[]
    data=[]
    for row in table['rows']:
        y=row['year']
        current=[]
        for j,(cell,expected) in enumerate(zip(row['cells'],wanted[y],strict=True)):
            seen=cell_value(cell)
            if expected is None:
                expected_missing+=1
                if not cell.get('gap') or not (cell.get('reason') or cell.get('missing_components')):
                    mismatches.append([y,j,'missing reason',cell.get('status')])
            if seen!=expected:
                mismatches.append([y,j,expected,seen,cell.get('status')])
            if test=='original' and y in ref.printed:
                assert seen==ref.printed[y][j],(test,y,j,seen,ref.printed[y][j])
                original+=1
            if test not in ('original','source') and cell.get('status')=='original' and j in DIVIDEND:
                mismatches.append([y,j,'unexpected original'])
            current.append(None if seen is None else str(seen))
        data.append(current)
    if mismatches:
        save(OUT/f'difference-{test}.json',mismatches)
        raise ValueError((test,len(mismatches),mismatches[:3]))
    assert table['missing']==expected_missing,(test,table['missing'],expected_missing)
    if test=='original':
        assert table==read(preview.item_path(PID))['scenarios'][0]['tables'][0]
        assert {n.get('page') for n in table['footnote_text']}>={7,8}
        notes=''.join(n['text'] for n in table['footnote_text']).replace(' ','')
        assert all('注'+str(i) in notes for i in range(1,8))
    if factor is None:
        assert expected_missing==294
    else:
        assert int(case['curve']['factor'])==factor
    return dict(name=test, fields=fields,rows=len(wanted),cells=len(wanted)*18,disclosed=original,
                gaps_expected=expected_missing,trace=result['trace'],state=case['publication_status'],
                first=data[0],last=data[-1],digest=sha256(json.dumps(data).encode()).hexdigest()),data


def main():
    ref=Reference()
    assert not ref.control()['errors']
    preview=Preview(WORK)
    assert preview.search('心意A款')==[preview.spec['entry']]
    counts=check_assets(ref,preview)
    save(OUT/'asset-counts.json',counts)
    tests=[
        ('original',ORIGINAL,100000,100),('source',ORIGINAL,100000,None),
        ('zero',ORIGINAL,100000,0),('double-factor',ORIGINAL,100000,200),
        ('double-premium',ORIGINAL,200000,100),
        ('pay3',('female',40,3),100000,100),('pay10',('female',40,10),100000,100),
        ('child',('male',0,5),80000,100),('age63',('male',63,3),120000,100),
        ('age62',('female',62,5),100000,100,True),('age60',('female',60,10),125000,100),
    ]
    passed=[]
    base=None
    for test in tests:
        record,rows=test_trial(preview,ref,*test)
        if test[0]=='original':
            base=rows
        if test[0] in ('source','zero','double-factor'):
            assert all(r[c]==s[c] for r,s in zip(base,rows,strict=True) for c in range(18) if c not in DIVIDEND)
        passed.append(record)
        save(OUT/'cases.json',passed)
        print(test[0],record['rows'],record['gaps_expected'],flush=True)
    invalid=[]
    for changes in (dict(payment_mode='single',payment_years=0),dict(payment_years=1),dict(age=64),
                    dict(age=63,payment_years=5),dict(age=61,payment_years=10),dict(dividend_option='cash'),
                    dict(dividend_option='accumulate'),dict(dividend_factor=201),dict(dividend_factor=-1),
                    dict(dividend_scenario_id='264-case2-direct')):
        try:
            response=preview.run_trial(PID,dict(request(),**changes))
        except ValueError as exc:
            reason=str(exc)[:150]
        else:
            assert not response['case']['tables'], changes
            reason=response.get('issue') or response.get('missing')
        assert reason
        invalid.append(dict(overrides=changes,reason=reason))
    save(OUT/'invalid.json',invalid)
    assert digest(preview.path)==preview.spec['snapshot_sha256']
    groups=[]
    for label,items in [('disclosed_only',passed[1:2]),('curve',[r for r in passed if r['name']!='source'])]:
        groups.append(dict(test=label,trials=len(items),rows=sum(r['rows'] for r in items),
                           cells=sum(r['cells'] for r in items),expected_gaps=sum(r['gaps_expected'] for r in items)))
    report=dict(product=PID,candidate=digest(preview.path),archive=digest(preview.item_path(PID)),
                base=preview.spec['base'],catalog=len(preview.catalog),assets=counts,conditions=len(ref.rates),
                original=passed[0]['disclosed'],differences=0,gaps=0,invalid_rejected=len(invalid),disjoint_trials=groups)
    save(OUT/'acceptance.json',report)
    print(groups)

if __name__=='__main__':
    main()
