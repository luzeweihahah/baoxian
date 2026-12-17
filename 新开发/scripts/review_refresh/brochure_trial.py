"""Offline exercise of the candidate's _calculate with exactly one local snapshot."""
from collections import Counter
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json


def _args(pid, t, options, template, live, reg):
    c = t['conditions']
    args = {k:v for k,v in c.items() if k in live.KEYS and v is not None}
    fields = ('single_premium','annual_premium','basic_amount')
    amount = next((k for k in fields if k in args and k in template),None)
    amount = amount or next(k for k in fields if k in args)
    for k in fields:
        if k != amount:
            args.pop(k,None)
    if c.get('payment_mode')=='single':
        args.pop('payment_years',None)
    axes = {k:c[k] for k in options['axes'] if k in c}
    if 'education_end_age' in options['axes']:
        axes['education_end_age'] = c['age']+c['coverage_years']
    if 'payment_term_kind' in options['axes'] and c['age']+c['payment_years']!=18:
        axes['payment_term_kind']='fixed_years'
    args['scenario_axes'] = axes
    if 'coverage_years' in template and 'coverage_years' not in args:
        terminal=(reg.get('contract_term') or {}).get('terminal_age')
        if terminal:
            args['coverage_years']=terminal-c['age']
    if not c.get('dividend_scenario_id'):
        for a in reg['cash_scenarios']+reg['addition_scenarios']:
            ref=a['reference_case']
            if (ref['case_id']==t['case_id'] and ref['table_key']==t['table_key'] and
                    a.get('method','addition') == c.get('dividend_method')):
                args['dividend_scenario_id']=a['scenario_id']
                break
        else:
            option = next((v for v in options['dividends'] if v.get('curveOnly') and
                           v['method']==c.get('dividend_method') and v['pay']==c.get('payment_years')),None)
            if option:
                args['dividend_scenario_id']=option['id']
    return args,amount


def _check(pid,live,idx,req,pt,witness):
    _,_,result,_ = live._calculate(pid,req)
    table = result['publication_tables']['tables'][idx]
    rows = {r['policy_year']:r for r in table['rows']}
    counts=Counter()
    sample=[]
    amounts=[]
    for r in table['rows']:
        for k,cell in r['cells'].items():
            amounts.append([r['policy_year'],k,cell.get('amount'),cell.get('calculated_amount'),cell.get('status')])
    for r in pt['rows']:
        y=r['policy_year']
        calculated=rows.get(y,{}).get('cells',{})
        for k,cell in r['cells'].items():
            output=calculated.get(k,{})
            if cell['amount'] is None:
                continue
            val=output.get('calculated_amount') or output.get('amount')
            if y not in rows:
                outcome='outside'
            elif val is None:
                outcome='gap'
            elif output.get('display_origin'):
                outcome='published'
            elif Decimal(val)==Decimal(cell['amount']):
                outcome='equal'
            elif abs(Decimal(val)-Decimal(cell['amount']))<=1:
                outcome='within_one'
            else:
                outcome='over_one'
            counts[outcome]+=1
            counts['attached']+=int(output.get('original',{}).get('raw')==cell['raw'])
            if outcome in ('outside','gap','over_one') and len(sample)<3:
                sample.append(dict(year=y,column=k,source=cell['amount'],result=val,outcome=outcome))
    f=witness['regions'][0]['facts']
    derived = {}
    for field,name in [('insured','basic_amount'),('premium','single_premium' if 'single_pay' in f else 'annual_premium')]:
        if field in f:
            val=result.get(name)
            derived[name]=dict(disclosed=f[field],calculated=str(val) if val is not None else None,
                               equal=val is not None and Decimal(str(val))==Decimal(f[field]))
    added=[]
    for region in witness['regions']:
        if not region['before']:
            for y in region['years']:
                row=rows.get(int(y),{})
                added.append(dict(year=y,cells={k:dict(amount=v.get('amount'),value=v.get('value'),
                                  original=(v.get('original') or {}).get('raw')) for k,v in row.get('cells',{}).items()}))
    def digest(values):
        return sha256(json.dumps(values,default=str).encode()).hexdigest()
    output=dict(match=table['conditions_match'],rows=len(rows),amounts_sha256=digest(amounts),
                counts=dict(counts),sample=sample,derived=derived,added=added)
    # A composite year label can change status when an original becomes
    # available. Keep that distinction separate from the amounts.
    if any(e['field']=='payment_years' for e in witness['edits']):
        numeric = {col['column_key'] for col in table['columns'] if col['value_type']=='amount'}
        output['money_sha256']=digest([a for a in amounts if a[1] in numeric])
        output['axis_statuses']=dict(Counter(a[-1] for a in amounts if a[1] not in numeric))
    if result.get('direct_addition',{}).get('reason'):
        output['direct_addition_reason']=result['direct_addition']['reason']
    if any(e['field']=='payment_years' for e in witness['edits']) and result.get('rows'):
        output['premium_status']=result['rows'][0].get('guaranteed',{}).get('premium')
    return output


def replay(data,report,apply):
    from brochure import REL,read,FIR
    import live
    pid=report['pid']
    template=read(REL/'manifest.json')['products'][str(pid)]['checks'][0]['request']
    snap=data['snapshot']
    old=snap[FIR]
    snap[FIR]=deepcopy(old)
    apply(pid,snap)
    new=snap[FIR]
    reg=new['registration']
    def local(key):
        if key!=pid:
            raise ValueError('other product outside this replay')
        return data
    live.published_data=local
    live.options.cache_clear()
    live.snapshot.cache_clear()
    try:
        options=live.options(pid)
        for idx,(t,pt,proof) in enumerate(zip(reg['tables'],new['published_tables'],report['tables'],strict=True)):
            req,amount=_args(pid,t,options,template,live,reg)
            trial=proof['candidate_trial']=dict(request=req)
            original=old['published_tables'][idx]
            for mode,registration,published in [('before',old,original),('after',new,pt)]:
                if mode=='before' and t==old['registration']['tables'][idx] and published==pt:
                    continue
                snap[FIR]=registration
                try:
                    trial[mode]=_check(pid,live,idx,req,published,proof)
                except (ValueError,KeyError,TypeError) as exc:
                    trial[mode]=dict(error=str(exc)[:250])
            if 'before' not in trial:
                trial['before']=dict(identical_projection=True)
            after=trial['after']
            if not after.get('match'):
                report['issues'].append(f"{t['case_id']} {t['table_key']} 候选引擎同案未命中 {after.get('error','')}")
            before=trial['before']
            key='money_sha256' if 'money_sha256' in before else 'amounts_sha256'
            if key in before and before[key]!=after.get(key):
                report['issues'].append(f"{t['case_id']} {t['table_key']} 候选引擎金额或状态变化")
            if any('before' in edit and edit['field']=='payment_years' for edit in proof['edits']) or after.get('added'):
                changed={**req,amount:str(Decimal(req[amount])*2)}
                trial['double']=_check(pid,live,idx,changed,pt,proof)
                if trial['double']['match'] or trial['double']['counts'].get('attached'):
                    report['issues'].append(f"{t['case_id']} 变额误挂原格")
    finally:
        snap[FIR]=old
        live.options.cache_clear()
        live.snapshot.cache_clear()
        live.published_data=None

