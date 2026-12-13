"""Evidence rules used by the review and live illustration tool."""
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re


def _coordinates(fields, registry):
    if fields.get('age') is None or fields.get('sex') is None:
        return None
    single = fields.get('payment_mode') == 'single' or fields.get('single_premium') is not None
    count = 0 if single else fields.get('payment_years')
    if count is None:
        return None
    keys = ('age', 'sex', 'care_max_years')
    return ({k: fields[k] for k in keys if fields.get(k) is not None}
            | {'payment_years': count}
            | {k: v for k,v in fields.get('scenario_axes', {}).items()
               if registry.get(k, {}).get('numeric_uses') and v is not None})


def _contract_sources(registration, contract):
    refs = registration.get('evidence',{})
    sources = registration.get('sources',{})
    return [dict(document_id=sources[item['source_ref']]['document_id'],page=item.get('page'),kind='contract')
            for key in contract.get('evidence_refs',[]) if (item := refs.get(key)) and item['source_ref'] in sources]


def resolve_term(snapshot, fields):
    """Use a reviewed boundary or matching native coordinates, retaining evidence."""
    from baoxian_api.agent_runtime.numeric_table_model import iter_observations

    registration = (snapshot.get('full_illustration_registration') or {}).get('registration') or {}
    contract = registration.get('contract_term') or {}
    if contract.get('kind') == 'whole_life':
        return {'kind':'whole_life', 'sources':_contract_sources(registration,contract)}
    coords = _coordinates(fields, registration.get('scenario_axis_contracts', {}))
    if coords is None:
        return {'kind':'unknown'}
    inferred = None
    if contract.get('kind') == 'to_age':
        terminal = contract.get('terminal_age')
        if terminal is None:
            terminal = fields.get('scenario_axes',{}).get(contract.get('terminal_age_axis'))
        if type(terminal) is int:
            years = terminal - fields['age'] + (contract.get('boundary') == 'last_policy_year_start_age')
            if years > 0:
                inferred = {'kind':'to_age','age':terminal,'years':years,'sources':_contract_sources(registration,contract)}

    rate_terms = {}
    cash_terms = {}
    year_groups = {}
    mode = 'single' if coords['payment_years'] == 0 else 'annual'
    for kind in ('rates','cash_values'):
        for artifact in snapshot.get(kind, []):
            candidate = artifact['result']
            source = artifact['source']
            for cell in iter_observations(candidate, conditions=coords):
                axes = cell['conditions']
                if (axes.get('payment_mode',mode) != mode or cell.get('unknown_conditions')
                        or cell['status'] != 'value'):
                    continue
                # Do not choose across an unfilled native dimension or across roles.
                sibling_axes = {'payment_mode','coverage_years','policy_year','cash_component','timing','rate_role','valuation_role','table_type'}
                if axes.keys() - coords.keys() - sibling_axes:
                    continue
                if kind == 'rates' and ({cell['measure']['quantity'],cell['measure']['denominator']}
                                        != {f'{mode}_premium', 'sum_assured'} or Decimal(cell['value']) <= 0):
                    continue
                term = axes.get('coverage_years')
                ev = {'document_id':source['document_id'], 'page':cell['source'].get('page'), 'kind':kind}
                if kind == 'rates':
                    if type(term) is int:
                        rate_terms.setdefault(term,ev)
                    continue
                if (cell['measure']['quantity'] != 'cash_value' or axes.get('cash_component','base') != 'base'
                        or axes.get('timing','year_end') != 'year_end'):
                    continue
                year = axes.get('policy_year')
                if type(year) is not int or year < 1:
                    continue
                if type(term) is int:
                    cash_terms.setdefault(term,ev)
                group = (source['document_id'],artifact['artifact_id'],cell['segment'],term)
                year_groups.setdefault(group,{})[year] = ev

    if inferred:
        inferred['native_input'] = inferred['years'] in rate_terms and inferred['years'] in cash_terms
        if inferred['years'] in cash_terms:
            inferred['sources'].append(cash_terms[inferred['years']])
        return inferred
    if rate_terms and cash_terms:
        choices = sorted(rate_terms.keys() & cash_terms.keys())
        if len(choices) == 1:
            term = choices[0]
            return dict(kind='fixed',years=term,native_input=True,sources=[cash_terms[term],rate_terms[term]])
        if choices:
            return dict(kind='choices',choices=choices,sources=[cash_terms[term] for term in choices])
        return dict(kind='unknown')
    if cash_terms:
        choices = sorted(cash_terms)
        if len(choices) == 1:
            term = choices[0]
            return dict(kind='fixed',years=term,native_input=True,sources=[cash_terms[term]])
        return dict(kind='choices',choices=choices,sources=[cash_terms[term] for term in choices])

    # Cross tables can encode duration only as a run of populated years.  Use
    # such a run only when the same-version rated choices independently corroborate it.
    contiguous = {max(years):years[max(years)] for years in year_groups.values()
                  if years and len(years) == max(years)}
    if len(contiguous) == 1:
        term, evidence = next(iter(contiguous.items()))
        if set(rate_terms) == {term}:
            return dict(kind='fixed',years=term,native_input=True,from_year_grid=True,
                        sources=[evidence,rate_terms[term]])
        return dict(kind='source_horizon',years=term,sources=[evidence],choices=sorted(rate_terms))
    if len(rate_terms) == 1:
        term, evidence = next(iter(rate_terms.items()))
        return dict(kind='fixed',years=term,native_input=True,sources=[evidence])
    return dict(kind='choices',choices=sorted(rate_terms),sources=list(rate_terms.values())) if rate_terms else dict(kind='unknown')


_YUAN = re.compile(r'(?P<number>[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?)\s*(?:元)?')


def yuan_value(value):
    """Accept a plain CNY amount or its printed yuan representation."""
    if not isinstance(value,str):
        return None
    match = _YUAN.fullmatch(value.strip().replace('，',','))
    return Decimal(match['number'].replace(',','')) if match else None


def canonical_yuan(value):
    parsed = yuan_value(value)
    if parsed is None or not 0 < parsed < Decimal('1e14'):
        return None
    plain = format(parsed,'f')
    if '.' in plain:
        plain = plain.rstrip('0').rstrip('.')
    if len(plain.partition('.')[2]) > 8:
        return None
    return plain


def _source_amount_precision(cell):
    amount = yuan_value(cell.get('raw'))
    if amount is None or cell.get('amount') is None or amount != Decimal(str(cell['amount'])):
        return None
    return max(0,-amount.as_tuple().exponent)


def display_precision(projected, table, column):
    label = re.sub(r'\s+', '', column.get('label',''))
    cash_column = bool(re.search('退保金|现金价值',label))
    if column.get('value_type') != 'amount' or column.get('rounding') or not (cash_column or column.get('rounding_required')):
        return None
    for source_table in (projected or {}).get('published_tables', []):
        if (source_table['table_key'],source_table['case_id']) != (table['table_key'],table['case_id']):
            continue
        precision = set()
        pages = set()
        for row in source_table['rows']:
            cell = row['cells'].get(column['column_key'], {})
            if (scale := _source_amount_precision(cell)) is not None:
                precision.add(scale)
                if page := (cell.get('location') or {}).get('page'):
                    pages.add(page)
        if len(precision) == 1 and (places := next(iter(precision))) <= 8:
            return dict(decimals=places,pages=sorted(pages),source_ref=source_table.get('source_ref'),mode='approximate_half_up',cash=cash_column)
    return None


def align_display_amount(cell, precision):
    if cell.get('status') == 'original' or cell.get('display_origin'):
        return None
    rounding_gap = cell.get('reason') == 'display_rounding_rule_unverified'
    exact = cell.get('calculated_amount') if rounding_gap else (
        cell.get('amount') if precision and precision.get('cash') and cell.get('status') in ('calculated','valid_zero') else None)
    if exact is None:
        return None
    original = cell.get('original') or {}
    places = _source_amount_precision(original)
    if places is not None and places <= 8:
        page = (original.get('location') or {}).get('page')
        precision = {**(precision or {}),'decimals':places,'pages':[page] if page else [],
                     'source_ref':original.get('source_ref') or cell.get('source_ref'),'mode':'approximate_half_up'}
    if not precision:
        return None
    with localcontext(prec=64):
        show = Decimal(str(exact)).quantize(Decimal(1).scaleb(-precision['decimals']),rounding=ROUND_HALF_UP)
    comparison = 'approximate_only' if places is None else (
        'matched' if show == Decimal(str(original['amount'])) else
        'within_yuan' if places == 0 and abs(show-Decimal(str(original['amount']))) <= 1 else 'different')
    return {**precision,'amount':format(show,'f'),'exact':str(exact),'comparison':comparison}
