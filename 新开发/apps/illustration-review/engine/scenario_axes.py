"""Admit reviewed extra axes before any lookup or formula evaluation."""
from .agent_runtime.numeric_table_model import iter_observations


def same(left,right):
    return type(left) is type(right) and left==right


def _contracts(snapshot):
    if not isinstance(snapshot,dict):return {}
    contracts=snapshot.get('scenario_axis_contracts',{})
    if contracts:return contracts
    # Previously reviewed cash scopes already admitted these finite formula facts.
    # Preserve their readback, but never infer numeric selection from that scope.
    from .illustration import RateConditions
    legacy={}
    for profile in snapshot.get('fixed_cash_profiles',[]):
        if not profile.get('scope_evidence_refs'):continue
        for name,value in profile.get('condition_scope',{}).items():
            if name in RateConditions.model_fields or type(value) not in (str,int,bool):continue
            contract=legacy.setdefault(name,dict(kind={str:'string',int:'integer',bool:'boolean'}[type(value)],required=True,allowed_values=[],numeric_uses=[]))
            if not any(same(value,v) for v in contract['allowed_values']):contract['allowed_values'].append(value)
    return legacy


def segment_axes(segment):
    names=set(segment['conditions'])
    for region in segment['regions']:
        names.update(region['row_axes'], region['column_axes'], region['column_conditions'])
    return names


def admit_axes(snapshot,data):
    data._scenario_admitted=False;data._scenario_numeric={};data._scenario_facts={};data._scenario_without_coverage_years={};data._scenario_target_years=None;data._scenario_whole_life=False
    contracts=_contracts(snapshot);axes=data.scenario_axes
    for name in axes:
        if name not in contracts:return dict(code='scenario_axis_unknown',axis=name)
    if not isinstance(snapshot,dict):data._scenario_admitted=True;return None
    base=data.rate_coordinates()
    if data.is_single:base['payment_years']=0
    uses={use:{} for use in ('rates','cash_values')}
    known={k:v for k,v in base.items() if v is not None and k!='payment_mode'}
    cells_by_use={use:[c for a in snapshot.get(use,[]) for c in iter_observations(a['result'],compatible=known)
        if not c.get('unknown_conditions') and all(k not in c['conditions'] or c['conditions'][k]==v
           for k,v in base.items() if v is not None and k!='payment_mode')
        and c['conditions'].get('payment_mode','annual')==base.get('payment_mode','annual')] for use in uses}
    ordinary={'age','sex','payment_years','payment_mode','coverage_years','care_max_years','policy_year','timing','cash_component','rate_role','valuation_role'}
    for use,cells in cells_by_use.items():
        for name in {k for c in cells for k in c['conditions']}-ordinary-contracts.keys():
            return dict(code='scenario_axis_native_dependency_unreviewed',axis=name,numeric_use=use)
    term=snapshot.get('contract_term')
    if term and term['kind']=='whole_life':
        if not term.get('evidence_refs'):return dict(code='contract_term_evidence_unverified',axis='contract_term')
        if data.coverage_years is not None or axes.get('coverage_to_age') is not None or any('coverage_years' in c['conditions'] or 'coverage_to_age' in c['conditions'] for cells in cells_by_use.values() for c in cells):
            return dict(code='whole_life_finite_axis_conflict',axis='coverage_years')
        data._scenario_whole_life=True
        data._scenario_without_coverage_years={use:True for use in uses}
    elif term:
        from .full_illustration_cash import cash_target_term
        verified=cash_target_term({'target_term':term},data)
        if verified['verified']:data._scenario_target_years=verified['years']
    if not contracts and not axes:data._scenario_admitted=True;return None
    for name,contract in contracts.items():
        if name not in axes or axes[name] is None:
            if contract['required'] or any(name in c['conditions'] for use in contract['numeric_uses'] for c in cells_by_use[use]):return dict(code='scenario_axis_missing',axis=name)
            continue
        value=axes[name];kind={'integer':int,'string':str,'boolean':bool}[contract['kind']]
        if type(value) is not kind:return dict(code='scenario_axis_type_mismatch',axis=name)
        if not any(same(value,v) for v in contract['allowed_values']):return dict(code='scenario_axis_value_unapproved',axis=name)
        for use in uses:
            cells=cells_by_use[use]
            native=[c for c in cells if name in c['conditions']]
            if use in contract['numeric_uses']:
                if not native:return dict(code='scenario_axis_native_axis_missing',axis=name,numeric_use=use)
                if not any(same(c['conditions'][name],value) for c in native):
                    return dict(code='scenario_axis_native_value_unavailable',axis=name,numeric_use=use)
                uses[use][name]=value
            elif native:return dict(code='scenario_axis_numeric_dependency_undeclared',axis=name,numeric_use=use)
    if data.age is not None and data.sex is not None and (data.is_single or data.payment_years is not None):
        from .numeric_illustration import original_identity
        for use,selected in uses.items():
            groups={}
            for artifact in snapshot.get(use,[]):
                for cell in iter_observations(artifact['result'],compatible=known):
                    if cell.get('unknown_conditions') or any(k not in cell['conditions'] or not same(cell['conditions'][k],v) for k,v in selected.items()):continue
                    if any(k in cell['conditions'] and cell['conditions'][k]!=v for k,v in base.items() if v is not None):continue
                    measure=cell['measure']
                    if use=='rates' and {measure['quantity'],measure['denominator']}!={'single_premium' if data.is_single else 'annual_premium','sum_assured'}:continue
                    if use=='cash_values' and cell['conditions'].get('cash_component')!='base':continue
                    key=repr(sorted(cell['conditions'].items())),repr(sorted(measure.items()))
                    groups.setdefault(key,set()).add(original_identity(artifact,cell))
            if any(len(items)>1 for items in groups.values()):return dict(code='scenario_axis_native_selection_ambiguous',axis=','.join(selected) or 'native_coordinates',numeric_use=use)
    data._scenario_numeric=uses;data._scenario_facts={k:v for k,v in axes.items() if v is not None}
    data._scenario_without_coverage_years={use:bool(data._scenario_whole_life or 'coverage_to_age' in selected and not any('coverage_years' in c['conditions'] for c in cells_by_use[use])) for use,selected in uses.items()}
    if data.coverage_years is not None and any(data._scenario_without_coverage_years.values()):return dict(code='scenario_axis_standard_axis_unsupported',axis='coverage_years')
    from .full_illustration_cash import approved_contract_years
    if term and term['kind']!='whole_life':
        from .full_illustration_cash import cash_target_term
        verified=cash_target_term({'target_term':term},data)
        if verified['verified']:data._scenario_target_years=verified['years']
    data._scenario_target_years=data._scenario_target_years or approved_contract_years(snapshot,data)
    data._scenario_admitted=True
    if data.is_single and data.coverage_years is None and data._scenario_target_years and term and term.get('kind')=='to_age' and term.get('evidence_refs'):
        axis=term.get('terminal_age_axis')
        for use in ('rates','cash_values'):
            selected=data._scenario_numeric[use]
            if axis and axis in selected and selected[axis]==data.scenario_axes.get(axis):
                groups=[segment_axes(segment) for asset in snapshot[use] for segment in asset['result']['segments']]
                if groups and all(axis in g and 'coverage_years' not in g for g in groups):
                    data._scenario_without_coverage_years[use]=True
    return None


def blocked(product_id,data,issue,display):
    missing=[issue['axis']] if issue['code']=='scenario_axis_missing' else []
    result=dict(product_id=product_id,conditions=data.model_dump(mode='json',exclude={'years','metrics'} if display=='years' else set()),status='needs_conditions' if missing else 'partial',
        missing=missing,issue=issue['code'],axis_issue=issue,rows=[],display=display,annual_premium=None,basic_amount=None)
    if display=='premium':result.update(total_premium=None,rate_conversion=None)
    if display=='years':result.update(years=list(dict.fromkeys(data.years)),metrics=data.metrics or [],calculation={})
    if display=='full':result.update(guarantee_status='unverified',non_guaranteed_status='unverified',guarantee_sources={},annual_adapters={},non_guaranteed_gaps=[],assumptions=[])
    return result,result.copy()


def role_coordinates(snapshot,data,role):
    """A reviewed role may omit only axes proven independent of its matrix."""
    from .illustration import RateConditions
    from .numeric_illustration import input_coordinates
    if (role.get('collection')=='cash_values' and role.get('conditions',{}).get('cash_component')=='paid_up_addition'
            and 'payment_mode' in (role.get('coordinate_keys') or ())
            and isinstance(data,RateConditions) and not data.is_single
            and data.payment_mode in (None,'annual') and data.payment_years):
        selected=data._scenario_numeric.get('cash_values',{})
        if 'payment_mode' not in selected:
            data=data.model_copy()
            data._scenario_numeric={**data._scenario_numeric,'cash_values':{**selected,'payment_mode':'annual'}}
    if not isinstance(data,RateConditions):
        values=vars(data);inputs={k:v for k,v in values.items() if k in RateConditions.model_fields}
        axes={k:v for k,v in values.items() if k in _contracts(snapshot)}
        inputs['scenario_axes']={**inputs.get('scenario_axes',{}),**axes}
        if inputs.get('payment_mode')=='single' and inputs.get('payment_years')==0:inputs['payment_years']=None
        data=RateConditions.model_validate(inputs)
    # Roles select only from their bound source, separately from base collections.
    coords=input_coordinates(data);coords.update(data.scenario_axes)
    keys=role.get('coordinate_keys')
    if keys is None:
        # Legacy v2: preserve original role semantics; new extra axes require review.
        if data.scenario_axes:return {},'numeric_role_axis_projection_unreviewed'
        return coords,None
    native=set()
    for artifact in snapshot.get(role['collection'],[]):
        if not all(artifact['source'].get(k)==v for k,v in role['source'].items()):
            continue
        source=artifact['result']
        if source.get('unresolved'):
            native.update(k for c in iter_observations(source,role['segment']) for k in c['conditions'])
        else:
            for segment in source['segments']:
                if segment['id']==role['segment']:
                    native.update(segment_axes(segment))
    for key in keys:
        if key not in coords or coords[key] is None:return {},'numeric_role_axis_missing:'+key
        if key not in native:return {},'numeric_role_native_axis_missing:'+key
    for key,value in coords.items():
        if key in keys or value is None:continue
        if key in native:return {},'numeric_role_dependency_omitted:'+key
        if not role.get('independent_axes',{}).get(key):return {},'numeric_role_independence_unreviewed:'+key
    return {k:coords[k] for k in keys},None
