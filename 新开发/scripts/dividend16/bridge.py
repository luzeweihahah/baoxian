"""Read-only adapter for the independently sealed four-PDF products."""
from functools import lru_cache
from importlib import import_module
from decimal import Decimal as D, InvalidOperation
from collections import defaultdict
import json

KINDS={'terms':'clause','brochure':'prospectus','rate':'rate_table','cash':'cash_value_table'}
def number(x):
    try:
        if isinstance(x,bool) or len(str(x))>40: raise ValueError
        v=D(str(x))
        if not v.is_finite() or (v and abs(v.adjusted())>16):raise ValueError
        return v
    except (InvalidOperation,TypeError,ValueError):raise ValueError('请检查金额和数字条件。') from None
def integer(v):
    n=number(v)
    if n!=int(n):raise ValueError('年龄、期间和分红假设应为整数。')
    return int(n)

def supplied(ex,pid):
    pay=int(ex['pay'])
    ans=dict(age=ex['age'],sex=ex['sex'],scenario_axes={},dividend_option=ex['method'],dividend_factor=100,
             dividend_scenario_id=f'{pid}-example',payment_mode='single' if pay==1 else 'annual')
    if pay>1:ans['payment_years']=pay
    ans['single_premium' if pay==1 else 'annual_premium']=str(ex['premium'])
    if pid==528:ans['scenario_axes'].update(annuity_start_age=int(ex['term']),receipt_frequency=ex.get('frequency','annual'))
    elif str(ex['term']).isdigit() and int(ex['term'])<100:ans['coverage_years']=int(ex['term'])
    if ex.get('interest') is not None:ans['accumulation_rate']=str(number(ex['interest'])*100)
    return ans

class Adapter:
    def __init__(self,root,products):
        self.root=root
        self.products={int(k):v for k,v in products.items() if v.get('schema')=='dividend-20261213-v1'}
        self.material=root/'materials'
        path=root/'app/annual_rates.json'
        if not path.exists() and not (root/'seal.json').exists():
            path=Path(__file__).resolve().parents[2]/'apps/illustration-review/annual_rates.json'
        self.baselines=json.loads(path.read_bytes())
    @lru_cache(None)
    def data(self,pid):
        item=self.products[pid]
        sid=item['source_id']
        mod=import_module(f"dividend16.{item['module']}.module")
        spec=mod.spec(sid,self.material)
        sem=json.loads((self.material/f'candidates/{sid}/brochure.semantics.json').read_bytes())
        source={int(row[0]):(t['page'],j,row) for t in sem for j,row in enumerate(t['rows'])}
        axes=defaultdict(set)
        for x in spec['axes']:axes[x['sex'],int(x['age']),int(x['pay'])].add(str(x['term']))
        return sid,mod,spec,source,axes
    def _methods(self,pid):
        """Keep book assumptions, fitted balances and trial inputs distinct."""
        _,_,spec,_,_=self.data(pid)
        methods=[dict(m) for m in spec['methods']]
        choice=next((m for m in methods if m['id']=='accumulate'),None)
        if not choice:return methods
        item=self.products[pid]
        policy=self.baselines[str(pid)]
        if policy['documentId']!=item['ids']['brochure'] or policy['sha256']!=item['documents'][str(policy['documentId'])]:
            raise ValueError('本产品红利基准未绑定当前说明书。')
        mode=policy['rateMode']
        choice.update(rateMode=mode,rate=policy.get('rate'),ratePage=policy.get('ratePage'),
            rateSource={'disclosed':'说明书演示假设','implied':'依据同版披露余额推算','assumption':'试算假设'}[mode])
        return methods

    def options(self,pid):
        sid,mod,spec,source,axes=self.data(pid)
        choices=defaultdict(lambda:defaultdict(set))
        for (sex,age,pay),terms in axes.items():
            for term in terms:choices[sex,term][0 if pay==1 else pay].add(age)
        pensions=pid==528
        rows=[]
        for (sex,term),valid in sorted(choices.items()):
            extra={'annuity_start_age':int(term)} if pensions else {}
            rows.append(dict(axes=dict(sex=sex,**extra),ages={str(k):sorted(v) for k,v in valid.items()}))
        options=dict(annuity_start_age=dict(allowed_values=sorted({int(k[1]) for k in choices}),required=True)) if pensions else {}
        if pensions:options['receipt_frequency']=dict(allowed_values=['annual','monthly'],required=True)
        ex=spec['examples'][0]
        methods=self._methods(pid)
        note=' '.join(spec.get('notes',[]))
        if any(m.get('rateMode')=='assumption' for m in methods):
            note+=' 若原件未给出适用的累息率，可输入年累息率假设。'
        policy=dict(methods=methods,default=spec['default'],distribution=spec['distribution'],
                    documentId=self.products[pid]['ids']['brochure'],page=methods[0].get('page'),
                    quote=methods[0].get('quote',''),note=note)
        return dict(paymentChoices=rows,axes=options,dividendPolicy=policy,curve=True,
                    dividends=[dict(id=f'{pid}-example',method=ex['method'],pay=0 if ex['pay']==1 else ex['pay'])],
                    defaultDividend=f'{pid}-example',example=supplied(ex,pid))
    def select(self,pid,a,probe=False):
        axes=self.data(pid)[4]
        sex=a.get('sex')
        age=integer(a.get('age'))
        mode=a.get('payment_mode')
        if mode not in (None,'annual','single') or not isinstance(sex,str): raise ValueError
        single=mode=='single' or (not mode and 'single_premium' in a)
        pay=1 if single else integer(a.get('payment_years'))
        if (single and a.get('payment_years') not in (None,0,1)) or (not single and pay<=1):raise ValueError
        terms=axes.get((sex,age,pay))
        if not terms:raise ValueError('该年龄、性别与交费期间没有适用费率。')
        extra=a.get('scenario_axes') or {}
        if not isinstance(extra,dict) or set(extra)-({'annuity_start_age','receipt_frequency'} if pid==528 else set()):raise ValueError
        cover=a.get('coverage_years')
        meta=dict(sources=[dict(document_id=self.products[pid]['ids']['rate'],kind='rates')])
        if pid==528:
            t=str(extra.get('annuity_start_age',''))
            if t not in terms:raise ValueError('请选择适用的养老金起领年龄。')
            meta.update(kind='to_age',age=106,years=106-age)
        elif terms=={'终身'}:
            t='终身'
            meta.update(kind='whole_life')
        elif terms=={'105'}:
            t='105'
            meta.update(kind='to_age',age=105,years=105-age)
        else:
            if len(terms)>1 and cover is None:
                if probe:return dict(kind='choice',choices=sorted(map(int,terms)),**meta)
                raise ValueError('请选择保障期间。')
            t=str(integer(cover)) if cover is not None else next(iter(terms))
            if t not in terms:raise ValueError('保障期间与本次交费条件不符。')
            meta.update(kind='fixed',years=int(t),native_input=True)
        if cover is not None and integer(cover)!=meta.get('years'):raise ValueError
        if probe:return meta
        return dict(age=age,sex=sex,pay=pay,term=t),meta
    def run(self,pid,a):
        sid,mod,spec,source,axes=self.data(pid)
        item=self.products[pid]
        ex=spec['examples'][0]
        req,term=self.select(pid,a)
        allowed={'age','sex','payment_mode','payment_years','single_premium','annual_premium','basic_amount',
                 'scenario_axes','coverage_years','dividend_option','dividend_factor','accumulation_rate','dividend_scenario_id'}
        if set(a)-allowed:raise ValueError('存在不适用的试算参数。')
        if not isinstance(a.get('scenario_axes',{}),dict):raise ValueError
        if a.get('dividend_scenario_id') not in (None,'',f'{pid}-example'):raise ValueError
        price='single_premium' if req['pay']==1 else 'annual_premium'
        if len(set(a)&{'single_premium','annual_premium','basic_amount'})!=1:raise ValueError
        amount=number(a.get('basic_amount',a.get(price)))
        if amount<=0:raise ValueError
        method=a.get('dividend_option',spec['default'])
        m=next((v for v in self._methods(pid) if v['id']==method),None)
        if not m or (req['pay']==1 and method=='offset'):raise ValueError('红利实现方式不适用。')
        factor=100 if a.get('dividend_factor') is None else integer(a['dividend_factor'])
        if not 0<=factor<=200:raise ValueError
        rate_policy=next((v for v in self._methods(pid) if v['id']=='accumulate'),{}) if method in ('accumulate','offset') else {}
        rate=a.get('accumulation_rate')
        if rate_policy.get('rate') is not None:
            if rate is not None and number(rate)!=number(rate_policy['rate']):
                raise ValueError('本产品已确定演示年累息率，不接受其他利率。')
            rate=None
        elif rate_policy and rate is None:
            rate=1.75
        if rate_policy.get('rateMode')=='implied':
            req['baseline_rate']=number(rate_policy['rate'])/100
        if rate is not None and (method not in ('accumulate','offset') or not 0<=number(rate)<=100):raise ValueError
        req.update(factor=factor,method=method,interest=None if rate is None else float(number(rate)/100))
        if 'basic_amount' in a:
            reference=number(ex['premium'])
            unit=mod.compute(sid,self.material,dict(req,premium=float(reference)))
            rate_cell=unit['basic_amount_source']
            basis=json.loads((self.material/f'rate-revision/{sid}/rate.metadata.json').read_bytes())['segments'][0]['basis'][0]
            base=reference*number(rate_cell['raw'])/number(basis)
            if not base:raise ValueError('无法按该条件反算保费。')
            amount=(amount*reference/base).quantize(D('0.01'))
            if not amount:raise ValueError
        if pid==528:
            req['frequency']=a.get('scenario_axes',{}).get('receipt_frequency','annual')
            if req['frequency'] not in ('annual','monthly'):raise ValueError
        req['premium']=float(amount)
        res=mod.compute(sid,self.material,req)
        if 'basic_amount' in a and abs(number(res['basic_amount'])-number(a['basic_amount']))>D('1'):
            raise ValueError('该保额按费率反算后无法按原件精度还原，请直接填保费。')
        same=all(str(req[k])==str(ex[k]) for k in ('age','sex','pay','term','method')) and amount==number(ex['premium'])
        same=bool(same and req.get('frequency','annual')=='annual' and factor==100 and (rate is None or req['interest']==ex.get('interest')))
        ng=set(map(int,res['nonguaranteed']))
        headers=[h if isinstance(h,list) else [h] for h in res['headers']]
        columns=[]; evidence={}; ids=item['ids']
        for j,h in enumerate(headers):
            label='／'.join(h)
            kind='axis' if not j or '年龄' in label else 'non_guaranteed' if j in ng else 'guaranteed'
            rule=dict(res['evidence'].get(str(j),{}))
            rule['source_ref']=rule.get('kind','brochure')
            rule['document_id']=ids.get(rule['source_ref'],ids['brochure'])
            key=f'column-{j}'
            evidence[key]=rule
            columns.append(dict(headers=h,column_key=f'c{j:02}',label=label,category=kind,unit='year' if kind=='axis' else 'yuan',evidence_refs=[key]))
        rows=[]; gaps=guarantee_gaps=0
        display_notes=set()
        for values in res['rows']:
            yr=int(values[0]); cells=[]
            if len(values)!=len(headers):raise ValueError('表格列数不一致。')
            for j,v in enumerate(values):
                key=f'column-{j}'; loc=f'{yr}:{j}'; rule=evidence[key]
                reason=res.get('gaps',{}).get(loc)
                blank=v in ('','-','—','–','/')
                gap=v is None
                c=dict(gap=gap,evidence_refs=[key],formulaRef=key,formula=rule.get('formula',''))
                if gap:
                    c.update(reason=reason or '当前条件缺少可验证的取值依据。',status='missing_input')
                    gaps+=1;guarantee_gaps+=int(j not in ng)
                elif blank:c.update(value=v or '—',status='not_applicable')
                else:
                    val=number(v)
                    c.update(amount=format(val,'f'),status='estimated' if j in ng else 'calculated')
                src=res.get('sources',{}).get(loc)
                if isinstance(src,dict) and src.get('kind') in ids:
                    c['original_cell']=dict(src,document_id=ids[src['kind']])
                if same and yr in source and j<len(source[yr][2]):
                    page,row,original=source[yr]
                    if not original[j].strip() and c.get('amount')=='0':
                        c.update(calculation={'amount':'0'},value='—',status='blank')
                        c.pop('amount')
                        display_notes.add('说明书原格留空，显示为横线。趸交后无应交保费，计算时按零处理。')
                    if original[j].isdigit() and 'amount' in c and abs(number(c['amount'])-number(original[j]))>0:
                        display_notes.add(f"第{yr}年{columns[j]['label']}按公式计算为{c['amount']}元，说明书展示{original[j]}元。未披露中间取整规则，保留公式值。")
                    c['original']=dict(source_ref='brochure',location=dict(page=page,row=row,column=j),raw=original[j])
                cells.append(c)
            rows.append(dict(year=yr,cells=cells))
        notes=list(dict.fromkeys([*spec.get('notes',[]),*res.get('notes',[])]))
        notes.extend(sorted(display_notes))
        if 'basic_amount' in a:notes.append('按目标保额反算交费金额至分，实际基本保险金额按产品规则重新计算。')
        table=dict(columns=columns,rows=rows,missing=gaps,source_ref='brochure',conditions_match=same,
                   table_key='annual',case_id='example',title='年度利益演示',
                   footnote_text=[dict(kind='method_assumption',text=s) for s in notes if s]+item.get('footnotes',[]))
        status='partial' if gaps else 'estimated'
        curve=dict(factor=factor,age=ex['age'],sex=ex['sex'],reference=ex['premium'],
            referencePay=ex['pay'] if ex['pay']>1 else 0,targetPay=req['pay'] if req['pay']>1 else 0,
            referenceId=f'{pid}-example',cash=method not in ('paid_up','addition'),estimatedCells=True)
        if method=='accumulate':
            if rate is not None:
                m=dict(m,rateSource='试算假设')
            used=rate if rate is not None else m.get('rate')
            curve.update(accumulationRate=None if used is None else str(number(used)/100),
                         accumulationRateSource=m['rateSource'])
        if method=='offset' and rate_policy:
            m=dict(m,rate=rate_policy.get('rate'),rateMode=rate_policy['rateMode'],rateSource=rate_policy['rateSource'])
        cond=dict(a,**{price:str(amount)},basic_amount=str(res['basic_amount']))
        case=dict(conditions=cond,trialInputs=a,dividendMethod=dict(m,documentId=ids['brochure'],rate=rate if rate is not None else m.get('rate')),dividend_option=method,
            sources={k:dict(document_id=v) for k,v in ids.items()},tables=[table],curve=curve,pending=[],
            guarantee_status='partial' if guarantee_gaps else 'complete',publication_status=status,
            non_guaranteed_status=status,evidence=evidence,release_id=item['release'])
        # 'annual' identifies the result table. It is not an input to the cash lookup.
        return dict(case=case,term=term,status='partial' if gaps else 'ok',product_id=pid,missing=[],table_keys=[])


    def term(self,pid,data):
        return self.select(pid,data,True)

    def trial(self,pid,data):
        return self.run(pid,data)
