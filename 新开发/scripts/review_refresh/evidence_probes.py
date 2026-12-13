"""Check boundary values with the pinned candidate evaluator and independent source operands."""
from decimal import Decimal as D
import re


def clauses(pid, snapshot, layout, report):
    """Supplement weak primary references with reviewed normal-benefit clauses."""
    indexed={(b['page_number'],b['reading_order']):b for b in layout.blocks.values() if b['reading_order'] is not None}
    report['supplement']=[]
    if pid==17:
        extra={'normal.death':[(3,[3,4])]}
    elif pid==23:
        extra={'normal.adult_death':[(3,[3,4])], 'addition.adult_death':[]}
    elif pid==265:
        extra={k:[(4,[25,29,34,39])] for k in ('normal.adult_death','published.surrender')}
    elif pid==360:
        extra={'normal.surrender':[(3,[17,18,19,20])]}
    elif pid==363:
        extra={'normal.adult_death':[(3,[11,12])]}
    elif pid==317:
        extra={'normal.death':[]}
    elif pid==165:
        extra={
            'normal.death':[(3,[19,20])],
            'normal.basic_amount':[(2,[39]),(3,[0])],
            'normal.aviation_addition':[(3,[29,31,30])],
            'normal.rail_addition':[(3,[41,43,42])],
            'normal.disability':[(3,[57,58])]}
    elif pid==215:
        extra={'normal.cumulative_premium':[(2,[27,28,29,30])],
               'normal.annual_survival':[(2,[12,13,18,19,20])],
               'normal.annual_benefit':[(2,[12,13,18,19,20])],
               'normal.cumulative_benefit':[(2,[12,13,18,19,20])]}
        for name in ('normal.published_death','published.survival_total','published.death_total'):
            extra[name]=[(2,[12,13,18,19,20])]
    else:
        return
    for f in snapshot['formulas']:
        key=f['definition']['result_key']
        if key not in extra:
            continue
        entries=f['evidence']
        new=[]
        for page,lines in extra[key]:
            for line in lines:
                b=indexed[page,line]
                assert b['raw_text'].strip()
                new.append(dict(document_id=layout.id,page=page,quote=b['raw_text'],
                                reference=dict(block_id=b['block_id']),role='supporting'))
        if pid==317 or (pid==23 and key=='addition.adult_death'):
            table,=[t for t in layout.tables.values() if t['grid'] and
                    (('到达年龄' in str(t['grid'][0]) and '给付系数' in str(t['grid'][0]))
                     if pid==317 else ('系数' in str(t['grid'][0]) and '1.75%' in str(t['grid'])))]
            for i,row in enumerate(table['grid']):
                for j,cell in enumerate(row):
                    if isinstance(cell,list) and cell[0]:
                        new.append(dict(document_id=layout.id,page=table['page'],quote=cell[0],role='supporting',
                                reference=dict(table_id=table['table_id'],row=i,column=j)))
        if pid==215 and key=='normal.cumulative_premium':
            # The issued primary citation pointed only to the table of contents.
            primary=next(e for e in entries if e['role']=='primary')
            report['replaced_primary']=primary
            entries.remove(primary)
            new[0]['role']='primary'
            f['source_text']=new[0]['quote']
            entries[:]=new+[e for e in entries if e['reference'] not in [n['reference'] for n in new]]
        else:
            entries.extend(n for n in new if n['reference'] not in [e['reference'] for e in entries])
        report['supplement'].append(dict(result_key=key,document_id=layout.id,locations=extra[key]))


def probes(s,layouts):
    from baoxian_api.benefits import Evaluation,_execute
    pid=s['product_id']
    a=layouts['clause']
    plans={p['result_key']:p for p in s['benefit_registry']['bindings']}
    out=[]
    def test(key,facts,expected):
        actual=_execute(plans[key],facts,None,None,[])[0]
        if actual!=expected:
            raise ValueError((pid,key,facts,actual,expected))
        out.append(dict(result_key=key,facts=facts,value=str(actual),expected=str(expected)))
    if pid in (215,220):
        # The two products have distinct single-payment anniversaries.
        tables=[t for t in a.tables.values() if t['grid'] and '领取日' in str(t['grid'][0])]
        assert len(tables)==2
        periods=[]
        for table in tables:
            periods.append({int(re.search(r'\d+',r[0][0])[0]):int(re.search(r'\d+',r[1][0])[0])
                            for r in table['grid'][1:]})
        assert periods[0]==periods[1]
        line=next(b['raw_text'] for b in a.blocks.values() if '%给付生存保险金' in b['raw_text'])
        rate=D(re.search(r'(\d+\.\d+)%',line)[1])/100
        for payment,start in periods[0].items():
            for year in (start-1,start,start+1):
                facts=dict(year=str(year),pay=str(payment),paid='10000',basic='1250')
                if pid==215:
                    facts={'215_'+k:v for k,v in dict(facts,normal=True,issue_age='50').items()}
                else:
                    facts.update(eligible=True)
                expected=(10000*rate if year>=start else D(0))+(1250 if year==start else 0)
                test('normal.annual_survival' if pid==215 else 'normal.survival',facts,expected)
    if pid in (17,20,214,264):
        grid=next(t['grid'] for t in a.tables.values() if '到达年龄' in str(t['grid'][:1]) and
                  '比例' in str(t['grid'][:1]))
        tiers=[(list(map(int,re.findall(r'\d+',row[0][0]))),D(row[1][0].strip('%'))/100)
               for row in grid[1:4]]
        low=max(tiers[0][0])
        high=max(map(int,re.findall(r'\d+',grid[2][0][0])))
        texts=[b['raw_text'] for b in a.blocks.values() if '保险金额' in b['raw_text'] or '额的' in b['raw_text']]
        texts+=[str(t['grid']) for t in a.tables.values() if '系数' in str(t['grid'][:1])]
        growth=D(re.search(r'(\d+\.\d+)%',' '.join(texts))[1])/100
        key='normal.adult_death' if pid==20 else 'normal.death'
        for age,idx in [(low,0),(low+1,1),(high,1),(high+1,2)]:
            for year in (2,3,4):
                issue=age-year+1
                facts=dict(age=issue,year=year,pay=3,cash='50',paid='100',basic='1000',eligible=True)
                ratio=tiers[idx][1]
                if pid==17:
                    expr=next(x for x in s['illustration_adapters'] if x['result_key']==key)['facts']['ratio']
                    val=Evaluation(dict(issue_age=issue,policy_year=year),None,None,assumptions=[]).evaluate(expr)
                    assert val==ratio
                    facts.update(age=age,ratio=str(val),payment_years=3)
                if pid==20:
                    facts={'20_'+k:v for k,v in dict(facts,issue_age=issue,event_age=age).items()}
                # Policy-year end valuation convention differs across contract families.
                paid_up=year>=3 if pid in (17,20) else year>3
                test(key,facts,max(D(50),100*ratio,1000*(1+growth)**(year-1) if paid_up else 0))
        if pid==17:
            for age in (17,18):
                test(key,dict(age=age,year=1,payment_years=3,cash='40',paid='100',basic='1250',
                              ratio=str(tiers[0][1])),D(100) if age<18 else 100*tiers[0][1])
    if pid==114:
        # Distinguish the clause witness from the separately frozen coefficient asset.
        for e in next(f for f in s['formulas'] if f['definition']['result_key']=='normal.maturity')['evidence']:
            ref=e['reference']
            if 'table_id' not in ref:
                continue
            grid=a.tables[ref['table_id']]['grid']
            row,col=ref['row'],ref['column']
            age=int(grid[row][0][0])
            term=int(re.search(r'\d+',grid[0][0][0])[0])-age
            factor=D(grid[row][col][0])
            assert factor==D(e['quote'])
            for year in (term-1,term):
                test('normal.maturity',dict(eligible=True,year=year,term=term,basic='10000',ratio=str(factor)),
                     factor*10000 if term==year else D(0))
    if pid==165:
        for key,kind in [('normal.aviation_addition','航空'),('normal.rail_addition','轨道交通')]:
            block=next(b for b in a.blocks.values() if '%给付“'+kind in b['raw_text'])
            rate=D(re.search(r'(\d+)%',block['raw_text'])[1])/100
            test(key,dict(eligible=True,event=True,basic='10000'),10000*rate)
    return out


def operands(s,report):
    """Index published percentages/multiples against the actual constant operands.
    This checks numerical provenance, not the sufficiency of a whole formula.
    """
    by_id={f['id']:f for f in report['formulas']}
    for f in s['formulas']:
        target=by_id[f['id']]
        values={D(x) for x in re.findall(r"\['decimal', '([0-9.]+)'\]",str(f['definition']['branches']))
                if D(x)!=int(D(x))}
        refs={}
        for value in sorted(values):
            matches=[]
            for n,e in zip(target['citations'],f['evidence'],strict=True):
                text=e['quote']
                rates={D(x)/100 for x in re.findall(r'(\d+(?:\.\d+)?)\s*[%％]',text)}
                multiples={D(x) for x in re.findall(r'(\d+\.\d+)\s*(?:倍|\^)',text)}
                if value in rates or value in multiples or (value>1 and value-1 in rates):
                    matches.append(n)
            refs[str(value)]=matches
            if not matches:
                if s['product_id']==364 and value==D('1.2'):
                    r=s['full_illustration_registration']['registration']
                    paths=r['annual_adapters']+[c['binding'] for t in r['tables'] for c in t['columns']]
                    facts=[p['facts'] for p in paths if p.get('result_key')==target['result_key']]
                    assert facts and all(x.get('late') is False or x.get('later_count')==0 for x in facts)
                    target['excluded']='1.2 倍未获本款支持。当前年度适配或列事实均锁定 late=false 或 later_count=0，该分支不参与演示。'
                else:
                    report['issues'].append(f"{target['result_key']} 小数操作数 {value} 未能自动与同公式比例或倍数对应，需复核。")
        target['decimal_sources']=refs
