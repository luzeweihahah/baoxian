"""Local scenario estimates. No estimate is written to a registration or a source table."""
from decimal import Decimal as D, localcontext, ROUND_HALF_UP
from copy import deepcopy

SUPPORTED = {16, 17, 20, 23, 164, 214, 215, 220, 264, 265, 360, 363, 364, 411, 412, 415}
DIRECT = {20, 214, 264, 411}


def curve(annual, cumulative, end, cash=False, rate=None):
    """Return year -> (annual, accumulated, left and right observations)."""
    extension_rate=rate
    years = sorted(annual.keys() & cumulative.keys())
    if len(years)<2 or years[0]!=1:
        raise ValueError('本场景缺少首年或后续可用红利。')
    values = {y:(annual[y], cumulative[y], y, y) for y in years}
    for a,b in zip(years,years[1:]):
        if b == a+1:
            continue
        # Interpolate the annual amount first. Zero endpoints require linear interpolation.
        gap = range(a+1,b)
        def annual_at(y):
            t = D(y-a)/(b-a)
            if annual[a] and annual[b]:
                return annual[a]*(annual[b]/annual[a])**t
            return annual[a]*(1-t)+annual[b]*t
        inside = {y:annual_at(y) for y in gap}
        opening = cumulative[a]
        if cash:
            # Estimate the growth of the balance between the two observations.
            # This does not assert a contractual rate.
            def balance(rate):
                value = opening
                for amount in (*inside.values(),annual[b]):
                    value = value*(1+rate)+amount
                return value
            low,high = D(0),D('0.2')
            if not balance(low)-1 <= cumulative[b] <= balance(high)+1:
                raise ValueError('本段累积红利存在跳变，请按原披露查看。')
            for _ in range(44):
                mid = (low+high)/2
                if balance(mid) < cumulative[b]: low=mid
                else: high=mid
            rate = (low+high)/2
        else:
            # The published end-year increment is already included in the end balance.
            total = cumulative[b]-opening-annual[b]
            weight = sum(inside.values())
            if total<0:
                raise ValueError('本段累计增额无法与年度增额衔接。')
            inside = {y:(total*v/weight if weight else total/len(inside)) for y,v in inside.items()}
            rate = D(0)
        for year,amount in inside.items():
            opening = opening*(1+rate)+amount
            values[year] = (amount,opening,a,b)
    # Beyond the last source year, use a flat annual amount, never extend the contract.
    last = years[-1]
    growth = (1+extension_rate if extension_rate is not None else balance_factor(values, last)) if cash else D(1)
    for year in range(last+1,end+1):
        values[year] = (annual[last], values[year-1][1]*growth+annual[last],last,None)
    return values


def balance_factor(values, year):
    previous = values[year-1][1] if year>1 else 0
    annual,total = values[year][:2]
    return max(D(1),(total-annual)/previous) if previous else D(1)


def payment_curve(values, source_pay, target_pay, cash=False):
    """Adjust each year's flow by paid instalments, never rescale past flows."""
    source, target = source_pay or 1, target_pay or 1
    if source==target:
        return values
    adjusted = {}
    total = D(0)
    for year in sorted(values):
        annual,original,left,right = values[year]
        annual = annual*min(year,target)/min(year,source)
        if year<=min(source,target):
            total = original
        else:
            if cash:
                total *= balance_factor(values,year)
            total += annual
        adjusted[year]=(annual,total,left,right)
    return adjusted


def amount(value, **extra):
    return dict(status='calculated',amount=format(value,'f'),**extra)


def select_source(pid, frozen, data):
    from dividend_curve_sources import profiles_for, source_columns
    profiles = profiles_for(pid,frozen)
    selected = getattr(data,'dividend_scenario_id',None)
    profile = next((p for p in profiles if p['product_id']==pid and p['scenario_id']==selected),None)
    if not selected:
        method = getattr(data,'dividend_method',None)
        profile = next((p for p in profiles if p.get('method')==method),None) or (profiles[0] if profiles else None)
    if not profile:
        raise ValueError('请选择一组已披露的红利作为曲线依据。')
    if pid==363 and profile.get('method')=='paid_up':
        raise ValueError('#363 额外交清对照请使用已登记的固定现金购买场景；现金红利曲线不替代交清对照。')
    target = 0 if data.is_single else data.payment_years
    if target is None or target<0:
        raise ValueError('请填写缴费年数或选择趸交。')
    # Prefer the selected source when equally suitable. Never switch dividend methods.
    def rank(p):
        pay = p['reference_case']['conditions']['payment_years']
        conditions=p['reference_case']['conditions']
        return (pay!=target, bool(pay)!=bool(target), abs(pay-target),
                conditions.get('sex')!=getattr(data,'sex',None),conditions.get('age')!=getattr(data,'age',None),p is not profile)
    profile = min((p for p in profiles if p['product_id']==pid and p.get('method')==profile.get('method')),key=rank)
    ref = profile['reference_case']
    projected = frozen['full_illustration_registration']
    table = next((t for t in projected['published_tables'] if
                 (t['table_key'],t['case_id'])==(ref['table_key'],ref['case_id'])),None)
    if table is None:
        raise ValueError(f'#{pid} 场景 {profile["scenario_id"]} 缺少同版披露表 {ref["table_key"]}/{ref["case_id"]}。')
    spec=next(t for t in projected['registration']['tables'] if
              (t['table_key'],t['case_id'])==(ref['table_key'],ref['case_id']))
    keys = source_columns(profile,spec)
    annual,cumulative = {},{}
    pages = {}
    for row in table['rows']:
        for key,series in zip(keys,(annual,cumulative)):
            cell = row['cells'].get(key,{})
            if cell.get('amount') is not None:
                year = row['policy_year']
                series[year] = D(cell['amount'])
                pages[year] = cell.get('location',{}).get('page')
    observed=set(annual)
    if not cumulative and annual:
        total=D(0)
        rate=D(str((profile.get('accumulation') or {}).get('annual_rate',0)))
        # Cash-only disclosures have no independent interest assumption.
        if sorted(annual)!=list(range(1,max(annual)+1)):
            observed=sorted(annual)
            if observed[0]!=1:raise ValueError('本场景缺少首年现金红利。')
            for a,b in zip(observed,observed[1:]):
                for y in range(a+1,b):
                    t=D(y-a)/(b-a)
                    annual[y]=(annual[a]*(annual[b]/annual[a])**t if annual[a] and annual[b]
                               else annual[a]*(1-t)+annual[b]*t)
        for y,v in sorted(annual.items()):
            total=total*(1+rate)+v
            cumulative[y]=total
    profile={**profile,'curve_cash':bool(ref.get('annual_cash_column')),
             'curve_columns':keys,'curve_balance_disclosed':bool(keys[1]),'curve_observed_years':observed}
    return profile,annual,cumulative,pages


def projected_table(pid,frozen,raw,data,profile,values,scale):
    from baoxian_api.fixed_cash_dividend import _cells,_value
    from baoxian_api.full_illustration_runtime import _benefit,render_tables
    ref = profile['reference_case']
    role = profile.get('cash_value')
    if role and data.is_single and role['conditions'].get('payment_mode')=='annual':
        # #20 splits the same measure into two segments. #17 uses a single matrix.
        role = {**role, 'conditions':dict(role['conditions'],payment_mode='single'),
                'segment':{'addition-annual':'addition-single','addition-cash-annual':'addition-cash-single'}.get(
                    role['segment'],role['segment'])}
        if role.get('coordinate_keys'):
            role['coordinate_keys']=list(dict.fromkeys([*role['coordinate_keys'],'payment_mode']))
    if role and not data.is_single and 'payment_mode' in (role.get('coordinate_keys') or []):
        # The base engine omits the implicit annual mode. Keep it in the actual lookup.
        role = {**role, 'conditions':dict(role['conditions'],payment_mode='annual'),
                'coordinate_keys':[k for k in role['coordinate_keys'] if k!='payment_mode']}
    prices,_ = _cells(frozen,pid,data,role) if role else ({},False)
    basis = D(str(role['measure']['basis'])) if role else D(1)
    fixed, direct, cache = [],[],{}
    for row in raw['rows']:
        y = row.get('policy_year',row.get('source_year'))
        if y not in values:
            continue
        annual,cumulative = values[y][:2]
        price,lookup = _value(prices,y,'addition_cash')
        cash = (amount(cumulative*scale*price/basis,valuation=lookup) if price is not None
                else dict(status='missing_input',reason=lookup.get('reason','addition_cash_cell_missing'),
                          missing_field='addition_cash_value',conditions=dict(age=data.age,sex=data.sex,
                          payment_years=0 if data.is_single else data.payment_years)))
        if profile['curve_cash']:
            item=dict(policy_year=y,annual_cash_dividend=amount(annual*scale),
                      cumulative_cash_dividend=amount(cumulative*scale),accumulated_cash_value=amount(cumulative*scale))
            fixed.append(item)
            row['fixed_cash']=item
        elif pid in DIRECT:
            item=dict(policy_year=y,annual_addition=amount(annual*scale),
                      cumulative_addition=amount(cumulative*scale),addition_cash_value=cash)
            row['direct_addition']=item
            row['fixed_cash']=dict(item,new_addition=item['annual_addition'])
            direct.append(item)
            fixed.append(row['fixed_cash'])
        else:
            item=dict(policy_year=y,new_addition=amount(annual*scale),
                      cumulative_addition=amount(cumulative*scale),addition_cash_value=cash)
            row['fixed_cash']=item
            for name,binding in profile.get('result_bindings',{}).items():
                item[name] = _benefit(binding,dict(product_id=pid),frozen,raw,
                                      {**row,'policy_year':y,'fixed_cash':item},cache)
            fixed.append(item)
    if fixed:
        raw['fixed_cash_dividend'] = dict(rows=fixed,method=profile.get('method'))
    # Do not let the same-condition publication fallback mask a changed factor.
    from dividend_curve_sources import curve_registration
    projected = curve_registration(frozen['full_illustration_registration'],profile,pid)
    if pid==17 or (pid==264 and not data.is_single and data.payment_years!=ref['conditions']['payment_years']):
        reg = projected['registration']
        tables = deepcopy(reg['tables'])
        for t in tables:
            if (t['table_key'],t['case_id'])!=(ref['table_key'],ref['case_id']):
                continue
            for col in t['columns']:
                binding=col['binding']
                if pid==17:
                    binding.pop('published_display',None)
                elif col['scenario']=='illustrated':
                    # Only update the source-case pay constraint, leaving the age,
                    # mode, normal-contract checks and all payout formulas intact.
                    eligible=binding.get('facts',{}).get('eligible',[])
                    for condition in eligible[1:]:
                        if condition==['eq',['fact','payment_years','integer'],ref['conditions']['payment_years']]:
                            condition[2]=data.payment_years
        projected = {**projected,'registration':{**reg,'tables':tables}}
    tables = render_tables(projected,frozen,raw,table_key=ref['table_key'],case_id=ref['case_id'])
    return tables,direct,fixed


def estimate(pid,frozen,data,raw,result,factor):
    from build import format_case
    if pid not in SUPPORTED or type(factor) is not int or not 0<=factor<=200:
        raise ValueError('请选择支持曲线演示的产品，假设比例为 0 至 200 的整数。')
    profile,annual,cumulative,pages=select_source(pid,frozen,data)
    ref=profile['reference_case']['conditions']
    premium='single_premium' if data.is_single else 'annual_premium'
    source_pay = ref['payment_years']
    target_pay = 0 if data.is_single else data.payment_years
    source_premium = 'annual_premium' if source_pay else 'single_premium'
    paid=raw.get(premium) or getattr(data,premium)
    if not paid or D(str(paid))<=0 or not result.get('rows'):
        raise ValueError('缺少本次试算的有效保费或保证年度。')
    with localcontext(prec=48):
        scale=D(str(paid))/D(str(ref[source_premium]))*factor/100
        years=[r['policy_year'] for r in result['rows']]
        cash=profile['curve_cash']
        rate=(profile.get('accumulation') or {}).get('annual_rate')
        values=curve(annual,cumulative,max(years),cash=cash,rate=D(str(rate)) if rate is not None else None)
        # Effective interval rates are reference estimates, not announced rates.
        implied = {}
        if cash and profile.get('curve_balance_disclosed') and rate is None:
            for y in values:
                if y>1 and y-1 in values and values[y-1][1]>0:
                    r=(values[y][1]-values[y][0])/values[y-1][1]-1
                    if 0<=r<=1:implied[str(y)]=format(r,'.10f')
        values=payment_curve(values,source_pay,target_pay,cash=cash)
        observed=profile['curve_observed_years']
        for y in annual.keys()-observed:
            if y in values:
                left=max(z for z in observed if z<y)
                right=min(z for z in observed if z>y)
                values[y]=(*values[y][:2],left,right)
        publication,direct,fixed=projected_table(pid,frozen,raw,data,profile,values,scale)
        result={**result,'publication_tables':publication}
        if direct:result['direct_addition']=dict(rows=direct)
        if fixed:result['fixed_cash_dividend']=dict(rows=fixed)
        case=format_case(result,projected=frozen['full_illustration_registration'])
        table=case['tables'][0]
        prices={r['policy_year']:r['addition_cash_value'].get('valuation') or {} for r in (direct or fixed) if 'addition_cash_value' in r}
        unchanged=table['conditions_match'] and scale==1 and factor==100 and source_pay==target_pay
        for row in table['rows']:
            y=row['year']
            if y not in values:continue
            inc,total,a,b=values[y]
            cells={col['column_key']:v for col,v in zip(table['columns'],row['cells'])}
            for cell in cells.values():
                if cell.get('gap') and cell.get('missing_components'):
                    absent=[key for key in cell['missing_components'] if key in cells and
                            cells[key].get('amount') is None and cells[key].get('calculated_amount') is None]
                    if absent:cell['missing_components']=absent
            if pid==220:
                for key,base in [('c13',None),('c15',None),('c04','c03'),('c06','c05')]:
                    x=(inc if key=='c13' else total)*scale
                    if base:
                        cell=cells[base]
                        guaranteed=cell.get('amount') or cell.get('calculated_amount')
                        if guaranteed is None:continue
                        x+=D(str(guaranteed))
                    cells[key].update(amount=amount(x)['amount'],gap=False)
            for col,v in zip(table['columns'],row['cells']):
                if col.get('scenario')=='guaranteed' or col.get('category') not in ('non_guaranteed','total'):
                    continue
                source=v.get('original') or {}
                if unchanged and a==b and source.get('amount') is not None:
                    keep={k:v[k] for k in ('original_cell','formula','evidence_refs','calculation','calculated_amount') if k in v}
                    v.clear()
                    v.update(keep,status='original',amount=source['amount'],original=source,gap=False)
                    continue
                exact=v.get('amount') if v.get('amount') is not None else v.get('calculated_amount')
                if exact is None:continue
                keep={k:v[k] for k in ('original','original_cell','formula','evidence_refs') if k in v}
                price=prices.get(y,{})
                if price.get('source') and '现金价值' in col['label'] and col['category']=='non_guaranteed':
                    src=price['source']
                    keep['original_cell']=dict(kind='addition_cash',document_id=src['document_id'],page=src['page'])
                    basis=profile['cash_value']['measure']['basis']
                    keep['formula']=f'累计增额 × 当年增额现价系数 ÷ {basis}。本年系数为 {price["amount"]}。'
                if pid==220 and col['column_key'] in ('c04','c06'):
                    keep['formula']='对应的保证总利益 ＋ 累积红利。'
                v.clear()
                v.update(keep,status='estimated',amount=str(D(str(exact)).quantize(D(1),rounding=ROUND_HALF_UP)),
                         gap=False,estimate=dict(left=a,right=b,pages=list(dict.fromkeys(pages[z] for z in (a,b) if z in pages))))
        table['missing']=sum(c['gap'] for row in table['rows'] for c in row['cells'])
        estimated_cells=sum('estimate' in c for row in table['rows'] for c in row['cells'])
        case['curve']=dict(factor=factor,referenceId=profile['scenario_id'],estimatedCells=estimated_cells,reference=ref[source_premium],referencePay=source_pay,targetPay=target_pay,premium=str(paid),age=ref['age'],sex=ref['sex'],
                           years=len(values.keys() & observed & set(years)),
                           interpolated=sum(a!=b and b is not None for y,(_,_,a,b) in values.items() if y in years),
                           extended=max(0,max(years)-max(annual)),cash=cash,
                           accumulationRate=str(rate) if rate is not None else None,
                           accumulationRateSource='disclosed_assumption' if rate is not None else
                           ('fitted_disclosure_balance' if cash and profile['curve_balance_disclosed'] else 'no_interest_cash_sum' if cash else None))
        if implied:case['curve']['impliedRates']=implied
        case['scenario_reason']=None
        case['pending']=[x for x in case['pending'] if x.get('reason') not in (
            'direct_addition_original_conditions_only','source_integer_rounding_mode_unverified')]
        case['publication_status']='partial' if table['missing'] else ('estimated' if estimated_cells else 'complete')
        case['non_guaranteed_status']=case['publication_status']
        if pid==17:
            from product17 import add_calculation_trace
            add_calculation_trace(case,result)
        return case
