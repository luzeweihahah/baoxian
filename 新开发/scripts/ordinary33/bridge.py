"""Application adapter for the non-participating, four-document candidate."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import lru_cache
from importlib import import_module
import json

def decimal(value):
    try:
        if isinstance(value,bool) or len(str(value))>32:raise ValueError
        d=Decimal(str(value))
        if not d.is_finite() or (d!=0 and abs(d.adjusted())>18):raise ValueError
        return d
    except (ValueError,InvalidOperation):
        raise ValueError('请填写有效的数字。') from None

def integer(v):
    d=decimal(v)
    if d!=int(d):raise ValueError('年龄和期间应为整数。')
    return int(d)

def labelled(t):
    if t.get('label'):return t['label']
    if t['kind']=='whole_life':return '终身'
    if t['kind']=='to_age':return f"至 {t['age']} 岁"
    if t['kind']=='fixed':return f"{t['years']} 年"
    raise ValueError('未给出期间说明。')

def term_info(t,age):
    info=dict(t)
    if t['kind']=='to_age':info['years']=int(t['age'])-age
    return info

def example_input(ex):
    single=ex['pay']==1
    a=dict(sex=ex['sex'],age=ex['age'],payment_mode='single' if single else 'annual',
           scenario_axes={'plan':str(ex['term'])})
    if not single:a['payment_years']=ex['pay']
    if 'frequency' in ex:a['scenario_axes']['receipt_frequency']=ex['frequency']
    if 'premium' in ex:a['single_premium' if single else 'annual_premium']=str(ex['premium'])
    else:a['basic_amount']=str(ex['basic_amount'])
    return a

def source_doc(r,docs):
    out=dict(r)
    if out.get('kind') in docs:out['document_id']=docs[out['kind']]
    return out

class Candidate:
    def __init__(self,folder,records):
        self.folder=folder
        self.records=records
    @lru_cache(maxsize=33)
    def load(self,i):
        item=self.records[i]
        mod=import_module('ordinary33.'+item['module']+'.module')
        spec=mod.spec(i,self.folder)
        grouped=defaultdict(lambda:defaultdict(set))
        valid=set()
        for r in spec['axes']:
            term=str(r['term'])
            sex,age,pay=r['sex'],r['age'],r['pay']
            grouped[term,sex][0 if pay==1 else pay].add(age)
            valid.add((term,sex,age,pay))
        periods=[dict(axes=dict(sex=sex,plan=t),ages={str(n):sorted(v) for n,v in sorted(pays.items())})
                 for (t,sex),pays in sorted(grouped.items())]
        plans={str(k):v for k,v in spec['terms'].items()}
        axes={'plan':dict(allowed_values=list(plans),required=True,
                         label=spec.get('term_label','保障期间'),labels={k:labelled(v) for k,v in plans.items()})}
        if spec.get('frequencies'):
            axes['receipt_frequency']=dict(required=True,allowed_values=spec['frequencies'],label='领取频率')
        default_amount='premium' if 'premium' in spec['examples'][0] else 'basic_amount'
        options=dict(axes=axes,paymentChoices=periods,terms=plans,examples=[example_input(e) for e in spec['examples']],
                     dividendPolicy=None,dividends=[],curve=False,native_amount=default_amount)
        return mod,spec,valid,options
    def options(self,i):return self.load(str(i))[3]
    def _selection(self,i,a):
        mod,spec,valid,opts=self.load(i)
        mode=a.get('payment_mode')
        if mode not in ('single','annual',None):raise ValueError('不支持此交费方式。')
        single=mode=='single' or (not mode and 'single_premium' in a)
        pay=1 if single else integer(a.get('payment_years'))
        if single and a.get('payment_years') not in (None,0,1) or not single and pay<=1:raise ValueError('请核对交费方式和交费期。')
        sex=a.get('sex')
        age=integer(a.get('age'))
        if sex not in ('male','female'):raise ValueError('请选择性别。')
        axes=a.get('scenario_axes',{})
        if not isinstance(axes,dict) or set(axes)-set(opts['axes']):raise ValueError('产品条件不适用。')
        plans=opts['terms']
        t=str(axes.get('plan',''))
        if not t and len(plans)==1:t=next(iter(plans))
        if not t and a.get('coverage_years') is not None:
            fits=[k for k,v in plans.items() if term_info(v,age).get('years')==integer(a['coverage_years'])]
            if len(fits)==1:t=fits[0]
        if (t,sex,age,pay) not in valid:raise ValueError('请核对年龄、性别、交费期与所选方案，该组合无适用的同版费率。')
        term=term_info(plans[t],age)
        if 'coverage_years' in a and integer(a['coverage_years'])!=term.get('years'):
            raise ValueError('保障年数与所选期间不一致。')
        q=dict(age=age,sex=sex,pay=pay,term=t)
        if spec.get('frequencies'):
            q['frequency']=axes.get('receipt_frequency',spec.get('default_frequency','annual'))
            if q['frequency'] not in spec['frequencies']:raise ValueError('领取频率不适用。')
        return q,term
    def term(self,i,a):
        return self._selection(str(i),a)[1]
    def _compute(self,i,a):
        if set(a)-{'age','sex','payment_mode','payment_years','scenario_axes','coverage_years',
                   'single_premium','annual_premium','basic_amount'}:raise ValueError('存在不适用的条件。')
        mod,spec,valid,opts=self.load(i)
        req,term=self._selection(i,a)
        price='single_premium' if req['pay']==1 else 'annual_premium'
        keys=set(a)&{'single_premium','annual_premium','basic_amount'}
        if len(keys)!=1 or not keys<={price,'basic_amount'}:raise ValueError('请按交费方式填写一项保费或基本保额。')
        field='premium' if price in a else 'basic_amount'
        amount=decimal(a[next(iter(keys))])
        if amount<=0:raise ValueError('试算金额必须大于零。')
        native=opts['native_amount']
        if field!=native:
            unit=Decimal('1000000')
            basis=mod.compute(i,self.folder,dict(req,**{native:unit}))
            equivalent=decimal(basis[field])
            if equivalent<=0:raise ValueError('没有可反算的正费率。')
            req[native]=(amount*unit/equivalent).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
            if req[native]<=0:raise ValueError('金额过小，无法按分反算。')
        else:req[native]=amount
        raw=mod.compute(i,self.folder,req)
        if field!=native:
            if abs(decimal(raw[field])-amount)>Decimal('1'):
                raise ValueError('按分反算后无法还原目标金额，请用原表计价方式输入。')
            raw=dict(raw,notes=[*raw.get('notes',[]),'所填金额按同版费率反算至分，展示金额按产品规则重新计算。'])
        return req,term,raw
    def trial(self,i,a):
        i=str(i)
        req,term,raw=self._compute(i,a)
        item=self.records[i]
        mod,spec,valid,opts=self.load(i)
        docs={d['role']:d['id'] for d in item['documents']}
        def score(ex):
            return tuple(str(ex.get(k,'annual'))==str(req.get(k,'annual')) for k in ['term','pay','frequency','sex','age'])
        idx=max(range(len(spec['examples'])),key=lambda n:score(spec['examples'][n]))
        ex=spec['examples'][idx]
        native=opts['native_amount']
        same=all(score(ex)) and decimal(req[native])==decimal(ex[native])
        pg=item['cases'][idx]['page']
        columns=[];evidence={}
        for j,header in enumerate(raw['headers']):
            h=[header] if isinstance(header,str) else list(header)
            key='column-'+str(j)
            label='／'.join(h)
            col=raw.get('evidence',{}).get(str(j),{})
            rule=source_doc(col,docs)
            rule.setdefault('source_ref',rule.get('kind','brochure'))
            if rule['source_ref']=='brochure':rule.setdefault('page',pg)
            evidence[key]=rule
            axis=(not j or '年龄' in label)
            precision=raw.get('decimals',{})
            columns.append(dict(column_key=f'c{j:02}',headers=h,label=label,category='axis' if axis else 'guaranteed',
                                unit='year' if axis else 'yuan',evidence_refs=[key],
                                display_decimals=int(precision.get(str(j),precision.get(j,0)))))
        rows=[];missing=0
        for values in raw['rows']:
            year=integer(values[0])
            cells=[]
            for j,(v,col) in enumerate(zip(values,columns,strict=True)):
                key=col['evidence_refs'][0];loc=f'{year}:{j}'
                cell=dict(gap=v is None,formula=evidence[key].get('formula',''),formulaRef=key,evidence_refs=[key])
                if v is None:
                    missing+=1
                    cell.update(status='missing_input',reason=raw['gaps'][loc])
                elif v in ('','-','—','–','/'):
                    cell.update(status='blank' if v=='' else 'not_applicable',value=v or '—')
                else:
                    cell.update(status='calculated',amount=format(decimal(v),'f'))
                src=raw.get('sources',{}).get(loc)
                if isinstance(src,dict):cell['original_cell']=source_doc(src,docs)
                cause=raw.get('calculation_gaps',{}).get(loc)
                if cause:
                    cell.update(status='original',calculation={'status':'missing_input','reason':cause},
                                formula='仅展示说明书同条件披露值。'+cause)
                cells.append(cell)
            rows.append(dict(year=year,cells=cells))
        if not rows:raise ValueError('该组合暂无年度记录。')
        notes=list(dict.fromkeys([*spec.get('notes',[]),*raw.get('notes',[])]))
        for loc,reason in raw.get('calculation_gaps',{}).items():
            year,col=map(int,loc.split(':'))
            notes.append(f"第{year}年{columns[col]['label']}仅展示同案披露值。{reason}")
        if same:
            for delta in item.get('rounding',[]):
                notes.append(f"开发自测发现第{delta['row']}年{columns[delta['column']]['label']}与原案相差 1 元。"
                             f"原件 {delta['published']} 元，公式 {delta['computed']} 元，展示公式值。")
        note_rows=[dict(kind='method_assumption',text=text) for text in notes if text]+item['footnotes'][idx]
        table=dict(title='年度利益演示',columns=columns,rows=rows,table_key='annual',case_id=f'{i}-{idx+1}',
                   source_ref='brochure',missing=missing,conditions_match=same,footnote_text=note_rows)
        price='single_premium' if req['pay']==1 else 'annual_premium'
        cond=dict(a,basic_amount=str(raw['basic_amount']),**{price:str(raw['premium'])})
        cond['plan_label']=labelled(term)
        cond['scenario_axes']={'plan':req['term']}
        if 'frequency' in req:cond['scenario_axes']['receipt_frequency']=req['frequency']
        status='partial' if missing or raw.get('calculation_gaps') else 'complete'
        case=dict(conditions=cond,trialInputs=a,guarantee_status=status,publication_status='unverified',calculation_gaps=raw.get('calculation_gaps',{}),
                  non_guaranteed_status='not_applicable',scenario_page=pg,tables=[table],pending=[],
                  sources={k:dict(document_id=v) for k,v in docs.items()},evidence=evidence,
                  amount_source=source_doc(raw.get('basic_amount_source') or {},docs))
        return dict(product_id=int(i),case=case,term=term,missing=[],status='partial' if missing else 'ok',
                    trace=dict(source='ordinary33',candidate=True,documents=docs,reference_example=idx+1))
