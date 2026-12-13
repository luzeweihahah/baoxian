"""Disclosure selection and local bindings used only by dividend_curve."""
from copy import deepcopy


def profiles_for(pid, frozen):
    profiles=[p for key in ('fixed_cash_profiles','direct_addition_profiles')
              for p in frozen.get(key) or [] if p['product_id']==pid]
    if pid==214:
        # The second disclosure is cash, not the first case's addition method.
        tables=frozen['full_illustration_registration']['registration']['tables']
        table=next((t for t in tables if t['case_id']=='case-2'),None)
        if table and not any(p['reference_case']['case_id']=='case-2' for p in profiles):
            source=profiles[0]['reference_case']['source'] if profiles else {}
            profiles.append(dict(product_id=pid,scenario_id='214-case2-cash',method='accumulate',
                reference_case=dict(table_key=table['table_key'],case_id=table['case_id'],
                    conditions=table['conditions'],source=source,annual_cash_column='c10'),
                cash_value=None,result_bindings={}))
    return profiles


def source_columns(profile, table):
    ref=profile['reference_case']
    annual=ref.get('annual_cash_column') or ref.get('annual_addition_column')
    cumulative=ref.get('cumulative_addition_column')
    if cumulative:return annual,cumulative
    # Registered semantic paths/keys take precedence over the printed label.
    for c in table['columns']:
        if c.get('scenario')=='guaranteed' or c.get('category') not in ('non_guaranteed','total'):continue
        path=c.get('binding',{}).get('path',[])
        key=c['column_key']
        if key in ('accumulated_cash_d','cumulative_addition_d') or (path and path[-1] in (
                'cumulative_addition','cumulative_cash_dividend','accumulated_cash_value')):
            return annual,key
    # Older registrations encode the metric only in the header.
    for c in table['columns']:
        label=''.join(c.get('headers',[]))+c['label']
        if c.get('scenario')!='guaranteed' and c.get('category')=='non_guaranteed' and ('累积红利' in label or '累计红利' in label):
            return annual,c['column_key']
    return annual,None


def curve_registration(projected, profile, pid):
    """Bind estimated inputs without changing any guaranteed column."""
    projected=deepcopy(projected)
    ref=profile['reference_case']
    cash=profile['curve_cash']
    for t in projected['registration']['tables']:
        if (t['table_key'],t['case_id'])!=(ref['table_key'],ref['case_id']):continue
        annual,total=profile['curve_columns']
        for col in t['columns']:
            if col.get('scenario')=='guaranteed' or col.get('category') not in ('non_guaranteed','total'):continue
            binding=col['binding']
            binding.pop('published_display',None)
            key=col['column_key']
            metric=None
            if key==annual:metric='annual_cash_dividend' if cash else 'new_addition'
            elif key==total:metric='accumulated_cash_value' if cash else 'cumulative_addition'
            elif key=='addition_cash_d':metric='addition_cash_value'
            elif key=='addition_death_d':metric='addition_death_benefit'
            elif key=='addition_maturity_d':metric='addition_maturity_benefit'
            if metric:
                col['binding']={**binding,'kind':'metric','path':['row','fixed_cash',metric],
                                'scenario_paths':{},'components':[],'reason':None}
            if cash and pid in (214,220) and key in ('c04','c06'):
                col['binding']={**binding,'kind':'sum','components':[{'c04':'c03','c06':'c05'}[key],total], 'reason':None}
    return projected
