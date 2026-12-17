"""Offline proof and replay for #167. Run from 新开发 with the project venv."""
from collections import Counter
from decimal import Decimal as D, ROUND_HALF_UP, ROUND_CEILING
import gzip
import json
import re
import sys

sys.dont_write_bytecode=True
import pypdfium2 as pdf
import brochure as b
import fix167
from fix167 import OUT

sys.path.insert(0,str(b.ROOT/'apps/illustration-review'))
sys.path.insert(0,str(b.RUN/'illustration-review'/b.ENGINE))
import live
import evidence
import numeric
from replay_run import guard,install_cache

sys.addaudithook(guard)


def rounded(value):
    return D(value).quantize(1,rounding=ROUND_HALF_UP)


def original_inputs():
    docs=next(row['documents'] for row in b.read(b.SAVED/'catalog.json')['products'] if row['id']==167)
    pages={}
    for kind,doc in docs.items():
        file=b.SAVED/doc['pdf']
        assert b.sha(file.read_bytes())==doc['sha256']
        with pdf.PdfDocument(file) as original:
            pages[kind]=[page.get_textpage().get_text_bounded().splitlines() for page in original]
    rate=pages['rate_table'][0]
    assert any('每1000元年交保费' in s for s in rate)
    assert any(s.strip()=='男性 女性' for s in rate)
    assert any(s.endswith('趸交 3年交 5年交 10年交 趸交 3年交 5年交 10年交') for s in rate)
    rates={int(line.split()[0]):line.split()[1:] for line in rate if re.match(r'^\d+ \d+\.\d+',line)}
    cash={}
    sex=pay=None
    assert '每1000元基本保险金额' in pages['cash_value_table'][0]
    for no,lines in enumerate(pages['cash_value_table'],1):
        for line in lines:
            header=re.match(r'([男女])性，(趸交|(\d+)年交)',line)
            if header:
                sex='female' if header[1]=='女' else 'male'
                pay=int(header[3] or 0)
            if not re.match(r'^\d+ \d+\.\d+',line):
                continue
            age,*values=line.split()
            assert len(values)==105-int(age),(len(values),age,no)
            key=(int(age),sex,pay)
            assert key not in cash
            cash[key]=(no,values)
    assert b.sha((b.HAND/'manifest.json').read_bytes())==b.PIN
    meta=next(x for x in b.read(b.HAND/'manifest.json')['products'] if x['product_id']==167)
    layout=b.read(b.HAND/meta['file'])
    assert b.sha((b.HAND/meta['file']).read_bytes())==meta['merged_sha256']
    assert layout['source_sha256']==docs['prospectus']['sha256']
    ref=b.read(b.SAVED/f"independent-audit-release-v2/{meta['document_id']}.ref.json")
    assert b.sha(b.encode(ref))==meta['reference_sha256']
    brochure={}
    for no,lines in enumerate(pages['prospectus'],1):
        rows=[line.split() for line in lines if re.match(r'^\d+/\d+ ',line)]
        expected=[(t,r) for t in ref['tables'] if t['page']==no for r in t['rows']]
        for row,(t,r) in zip(rows,expected,strict=True):
            assert row==r
            key='case-'+t['facts']['case'][0]
            annual=brochure.setdefault(key,{})
            year,age=map(int,row[0].split('/'))
            assert year not in annual
            annual[year]=(no,age,[D(v.replace(',','')) for v in row[1:]])
    assert any('四舍五入的方式保留到整数位' in line for line in pages['prospectus'][8])
    return docs,rates,cash,brochure,meta


def expected(req,basic,units):
    age=req['age']
    first=max(age+1,req['scenario_axes']['receipt_age'])
    term=req['coverage_years']
    premium=D(req.get('annual_premium',req.get('single_premium')))
    years=req.get('payment_years',1)
    assert len(units)==term==105-age
    output={}
    for year,unit in enumerate(units,1):
        paid=premium*min(year,years)
        annuity=basic*min(year,years) if first<=age+year<105 else D(0)
        total=sum((basic*min(j,years) for j in range(first-age,min(year,term-1)+1)),D(0))
        maturity=paid+basic*years if year==term else D(0)
        value=basic*D(unit)/1000 if '#' not in unit else None
        death=max(paid,value+annuity+maturity) if value is not None else None
        output[year]=[None if v is None else rounded(v) for v in
                      (premium if year<=years else 0,paid,annuity,total,maturity,value,death)]
    return output


def prove(snap):
    docs,rates,cash,brochure,meta=original_inputs()
    reg=snap[b.FIR]['registration']
    assert reg['sources']['brochure']['layout_sha256']==meta['merged_sha256']
    for doc in docs.values():
        assert doc['sha256'] in [s['source_sha256'] for s in reg['sources'].values()]+[
            a['source']['source_sha256'] for a in snap['cash_values']+snap['rates']]
    projection={}; coordinates={}
    for group in ('cash_values','rates'):
        p=snap[group][0]['verified_mapping']['projection']
        projection[group]=p['sha256']
        compressed=(b.ROOT/p['path']).read_bytes()
        assert b.sha(compressed)==p['sha256']
        for _,key,loc,value in json.loads(gzip.decompress(compressed)):
            coordinates[tuple(key)]=[loc,value]
    cases=[]
    for case,rows in brochure.items():
        tables=[t for t in reg['tables'] if t['case_id']==case]
        c=tables[0]['conditions']
        assert all(t['conditions']==c for t in tables)
        age,sex,pay=c['age'],c['sex'],c['payment_years']
        key=(age,sex,pay)
        req=dict(age=age,sex=sex,coverage_years=105-age,scenario_axes={
            k:c[k] for k in ('receipt_frequency','receipt_age')})
        if pay:
            req.update(annual_premium=c['annual_premium'],payment_years=pay)
        else:
            req.update(single_premium=c['single_premium'],payment_mode='single')
        premium=D(req.get('annual_premium',req.get('single_premium')))
        j=(0 if sex=='male' else 4)+(0,3,5,10).index(pay)
        rate=D(rates[age][j])
        loc,amount=coordinates['rate',*key,None]
        assert D(amount)==rate and loc==[1,0,age+2,j+1]
        exact=premium*rate/1000
        no,units=cash[key]
        for year,unit in enumerate(units,1):
            where,raw=coordinates['cash',*key,year]
            assert where[0]==no and D(raw)==D(unit)
        # Infer a unique integral case basis from two different benefit
        # columns before checking cumulative, cash value and death amounts.
        paid_years=max(pay,1)
        first=max(1,c['receipt_age']-age)
        annuity=rows[first][2][2]
        terminal=rows[105-age][2][4]
        implied=annuity/min(first,paid_years)
        from_end=(terminal-premium*paid_years)/paid_years
        assert implied==from_end==implied.to_integral_value()==exact.to_integral_value(ROUND_CEILING)
        check=expected(req,implied,units)
        for year,(page,attained,source) in rows.items():
            assert age+year==attained and source==check[year],(case,year)
        cases.append(dict(id=case,conditions=c,request=req,rate=str(rate),rate_location=loc,
                          rate_basis=str(exact),verified_basis=str(implied),cash_page=no,
                          pages=sorted({p for p,_,_ in rows.values()}),year_count=len(rows),
                          first_receipt=dict(year=first,page=rows[first][0],amount=str(annuity)),
                          maturity=dict(year=105-age,page=rows[105-age][0],amount=str(terminal))))
    assert len(cases)==8 and sum(c['year_count'] for c in cases)==136
    missing=[]
    for k,(loc,unit) in coordinates.items():
        if unit=='#':
            _,age,sex,pay,year=k
            p,amounts=cash[age,sex,pay]
            assert p==loc[0] and set(amounts[year-1])=={'#'}
            missing.append(dict(key=k,page=p,coordinates=loc,original=amounts[year-1]))
    assert len(missing)==2
    report=dict(edition=snap['edition'],layout_sha256=meta['merged_sha256'],numeric_projection=projection,
                docs={k:{key:d[key] for key in ('pdf','sha256','id')} for k,d in docs.items()},
                cases=cases,missing=missing)
    b.dump(OUT/'cases.json',report)
    return report,cash,brochure


def prepare():
    OUT.mkdir(parents=True,exist_ok=True)
    evidence.install()
    key='published/167.json.gz'
    assert b.sha((b.REL/key).read_bytes())==b.read(b.REL/'seal.json')[key]
    with gzip.open(b.REL/key) as stream:
        data=json.load(stream)
    snapshot=data['snapshot']
    for module in (numeric,b,evidence):
        module.apply(167,snapshot)
    def local(pid):
        assert pid==167
        return data
    live.published_data=local
    return snapshot


def display(cell):
    if cell.get('approximation'):
        return D(cell['approximation']['amount'])
    if cell.get('gap'):
        return None
    return D(cell['amount'])


def replay(case,cash,original,corrected,scale):
    req=dict(case['request'])
    premium='single_premium' if 'single_premium' in req else 'annual_premium'
    req[premium]=str(D(req[premium])*scale)
    idx=case['id']
    c=case['conditions']
    key=(c['age'],c['sex'],c['payment_years'])
    cash_page,units=cash[key]
    result=live.run_trial(167,req)['case']
    scope=scale==1 and corrected
    assert bool(result.get('brochure_case_basis'))==scope
    basis=D(case['verified_basis']) if scope else D(case['rate_basis'])*scale
    theory=expected(req,basis,units)
    assert len(result['tables'])==11
    assert scale!=1 or result['tables'][0]['conditions_match']
    visible=[]
    linked={}
    for table in result['tables']:
        assert len(table['rows'])==len(theory)
        assert bool(table['conditions_match'])==(scale==1 and table['case_id']==idx)
        if scope:
            assert '整数基本保额' in table['footnote_text'][-1]['text']
        for y,row in enumerate(table['rows'],1):
            assert row['year']==y
            assert row['cells'][0]['value']==f"{y}/{y+c['age']}"
            for j,(cell,amount) in enumerate(zip(row['cells'][1:],theory[y],strict=True),1):
                actual=display(cell)
                assert actual==amount,(idx,scale,y,j,actual,amount)
                assert cell.get('display_origin') is None and not cell['gap']
                visible.append((y,j,str(actual)))
                source=cell.get('original')
                if source:
                    assert scale==1 and table['case_id']==idx
                    where=source['location']
                    assert (where['page'],where['column'])==(original[y][0],j)
                    assert D(source['amount'])==original[y][2][j-1]
                    assert (y,j) not in linked
                    linked[y,j]=dict(page=where['page'],row=where['row'],column=j,
                                     table_id=where['table_id'],year=y,label=table['columns'][j]['label'],
                                     amount=str(actual),pdf=source['amount'])
    assert len(linked)==(len(original)*7 if scale==1 else 0)
    return dict(request=req,annual_rows=len(theory),all_table_cells=len(visible),
                basis=str(basis),display_sha256=b.sha(b.encode(visible)),linked=len(linked)),linked


def scope_test(snapshot,proof):
    from baoxian_api.illustration import Conditions
    counts=Counter()
    for case in proof['cases']:
        req=case['request']
        field='annual_premium' if 'annual_premium' in req else 'single_premium'
        data=Conditions.model_validate(req)
        assert fix167._select(proof,snapshot,data)==case
        counts['matched']+=1
        for key,change in [
            ('amount_plus',{field:getattr(data,field)+1}),
            ('amount_minus',{field:getattr(data,field)-1}),
            ('inverse',{field:None,'basic_amount':D(case['verified_basis'])}),
            ('age',{'age':data.age+1}),
            ('sex',{'sex':'female' if data.sex=='male' else 'male'}),
            ('coverage',{'coverage_years':data.coverage_years-1}),
            ('frequency',{'scenario_axes':dict(data.scenario_axes,receipt_frequency='monthly')}),
            ('start',{'scenario_axes':dict(data.scenario_axes,receipt_age=data.scenario_axes['receipt_age']+1)}),
            ('claim',{'scenario':'death','exit_year':1})]:
            assert fix167._select(proof,snapshot,data.model_copy(update=change)) is None,key
            counts[key]+=1
        assert fix167._select(proof,dict(snapshot,edition='other'),data) is None
        counts['edition']+=1
    b.dump(OUT/'guards.json',dict(selection_tests=counts,scope='仅核对输入是否选中案例修正，不把筛选测试计入完整试算。'))
    print(dict(counts),flush=True)


def run():
    if not __debug__:
        raise RuntimeError('Assertions required')
    snapshot=prepare()
    proof,cash,brochure=prove(snapshot)
    scope_test(snapshot,proof)
    if '--scope' in sys.argv:
        return
    cache_clear=install_cache() if '--fast' in sys.argv else lambda:None
    results={}
    prior={}
    for corrected in (False,True):
        if corrected:
            fix167.install()
            fix167.install()
        for case in proof['cases']:
            idx=case['id']
            entry=results.setdefault(idx,dict(differences=[],counts={},by_column={}))
            for scale in (1,2):
                record,linked=replay(case,cash,brochure[idx],corrected,scale)
                mode=('after' if corrected else 'before')+('_double' if scale==2 else '')
                entry[mode]=record
                if not corrected:
                    if scale==1:
                        prior[idx]=linked
                elif scale==2:
                    assert record==entry['before_double']
                else:
                    counts=Counter()
                    cols=Counter()
                    for pos,v in linked.items():
                        assert v['amount']==v['pdf']
                        previous=prior[idx][pos]
                        diff=D(previous['amount'])-D(v['pdf'])
                        if diff:
                            kind='over_one' if abs(diff)>1 else 'one'
                            counts[kind]+=1
                            if kind=='over_one':
                                cols[v['label']]+=1
                            entry['differences'].append({**v,'before':previous['amount'],'difference_before':str(diff),
                                                         'bucket':kind})
                        else:
                            counts['equal']+=1
                    entry['counts']=dict(counts)
                    entry['by_column']=dict(cols)
            print(idx,mode,entry['counts'],flush=True)
    hash_checks=[]
    for gap in proof['missing']:
        _,age,sex,pay,year=gap['key']
        req=dict(age=age,sex=sex,payment_years=pay,annual_premium='12000',coverage_years=105-age,
                 scenario_axes=dict(receipt_age=63 if sex=='male' else 58,receipt_frequency='annual'))
        trial=live.run_trial(167,req)['case']
        assert not trial.get('brochure_case_basis')
        for t in trial['tables']:
            r=t['rows'][year-1]
            assert r['year']==year
            assert all(v['gap'] and display(v) is None for v in r['cells'][6:8])
        hash_checks.append(dict(**gap,test=req,protected_tables=len(trial['tables'])))
    cache_clear()
    counts=Counter()
    cols=Counter()
    for r in results.values():
        counts.update(r['counts'])
        cols.update(r['by_column'])
    assert counts['over_one']==267 and sum(counts.values())==952
    summary=dict(before=dict(counts),over_one_by_column=dict(cols),after_equal=sum(counts.values()),
                 full_cells_each_pass=sum(r['after']['all_table_cells'] for r in results.values()),
                 variant_cells_unchanged=sum(r['after_double']['all_table_cells'] for r in results.values()),
                 hash_checks=hash_checks,cases=results,cache='--fast' in sys.argv,
                 code={file.name:b.sha(file.read_bytes()) for file in (
                      b.ROOT/'apps/illustration-review/live.py',b.ROOT/'apps/illustration-review/app.js',
                      b.ROOT/'scripts/review_refresh/fix167.py',OUT/'cases.json')})
    b.dump(OUT/'comparison.json',summary)
    print(dict(counts),dict(cols),summary['full_cells_each_pass'],flush=True)


if __name__=='__main__':
    run()


