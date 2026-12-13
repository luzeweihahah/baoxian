"""Candidate-only numeric axis adapter. Call install() after configuring build.OUTPUT."""
from functools import wraps


def axes(segment):
    names=set(segment['conditions'])
    for region in segment['regions']:
        names.update(region['row_axes'], region['column_axes'], region['column_conditions'])
    return names


def install():
    import live  # installs the pinned candidate engine import path
    from baoxian_api import scenario_axes
    from baoxian_api.illustration import RateConditions
    if getattr(scenario_axes,'_review_fixaxis',False):
        return
    admit=scenario_axes.admit_axes
    project=scenario_axes.role_coordinates

    @wraps(admit)
    def admit_native_term(snapshot,data):
        issue=admit(snapshot,data)
        if issue or not isinstance(snapshot,dict) or snapshot.get('product_id')!=162:
            return issue
        if not data.is_single or data.coverage_years is not None:
            return issue
        # A selected contract end AGE already locates both grids. Never omit a
        # real duration axis or ignore a user-supplied duration.
        term=snapshot.get('contract_term') or {}
        axis=term.get('terminal_age_axis')
        if term.get('kind')!='to_age' or not term.get('evidence_refs') or not axis:
            return issue
        if not data._scenario_admitted or not data._scenario_target_years:
            return issue
        for use in ('rates','cash_values'):
            selected=data._scenario_numeric.get(use,{})
            if axis not in selected or selected[axis]!=data.scenario_axes.get(axis):
                continue
            groups=[axes(s) for a in snapshot[use] for s in a['result']['segments']]
            if groups and all(axis in g and 'coverage_years' not in g for g in groups):
                data._scenario_without_coverage_years[use]=True
        return issue

    @wraps(project)
    def explicit_annual(snapshot,data,role):
        # Carry the implicit annual default only into a role requesting that
        # exact coordinate. The curve code binds it as a fixed condition.
        if (isinstance(snapshot,dict) and snapshot.get('product_id')==264 and role.get('collection')=='cash_values'
                and role.get('conditions',{}).get('cash_component')=='paid_up_addition'
                and 'payment_mode' in (role.get('coordinate_keys') or ())
                and isinstance(data,RateConditions) and not data.is_single
                and data.payment_mode in (None,'annual') and data.payment_years):
            selected=data._scenario_numeric.get('cash_values',{})
            if 'payment_mode' not in selected:
                data=data.model_copy()
                data._scenario_numeric={**data._scenario_numeric,
                                        'cash_values':{**selected,'payment_mode':'annual'}}
        return project(snapshot,data,role)

    scenario_axes.admit_axes=admit_native_term
    scenario_axes.role_coordinates=explicit_annual
    scenario_axes._review_fixaxis=True

def apply(pid,snapshot):
    """Re-derive direct profiles after brochure and evidence projection, in memory."""
    from copy import deepcopy
    if pid!=264:
        return snapshot
    projected=snapshot['full_illustration_registration']
    reg=projected['registration']
    old={p['scenario_id']:p for p in snapshot['direct_addition_profiles']}
    if pid!=reg['product_id'] or pid!=snapshot['product_id'] or snapshot['edition']!=reg['edition']:
        raise ValueError('mismatched registration')
    profiles=[]
    for binding in reg['addition_scenarios']:
        profile=deepcopy(binding)
        ref=profile['reference_case']
        table,=[t for t in reg['tables'] if (t['case_id'],t['table_key'])==(ref['case_id'],ref['table_key'])]
        source=reg['sources'][table['source_ref']]
        previous=old[profile['scenario_id']]['reference_case']
        if (ref['source_ref']!=table['source_ref'] or
                any(previous['source'][k]!=source[k] for k in ('document_id','source_sha256','document_version_id')) or
                previous['conditions']!=table['conditions']):
            raise ValueError('direct reference edition or conditions changed')
        ref.update(conditions=table['conditions'],source=source)
        profile['timing_evidence']=[reg['evidence'][k] for k in profile['timing_evidence_refs']]
        profiles.append(profile)
    if len(old)!=len(profiles):
        raise ValueError('direct profile mismatch')
    snapshot['direct_addition_profiles']=profiles
    return snapshot
