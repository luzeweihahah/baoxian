"""Exact annual cash values from registered native matrices, without model fitting."""

from decimal import Decimal

from .agent_runtime.numeric_table_model import iter_observations, require_numeric_v2


def cash_table_values(product_id, artifacts, conditions, years):
    tables = {}
    for artifact in artifacts:
        if artifact['source']['product_id'] != product_id:
            continue
        result = require_numeric_v2(artifact['result'])
        if result['document_type'] != 'cash_value':
            continue
        for segment in result['segments']:
            if segment['conditions'].get('timing') == 'year_end':
                tables[f"numeric:{artifact['artifact_id']}:{segment['id']}"] = (artifact, segment)
    output = dict(product_id=product_id, table_keys=sorted(tables), missing=[], rows=[], gaps=[], status='partial')
    key = conditions.table_key
    if key is None and len(tables) == 1:
        key = next(iter(tables))
    if key not in tables:
        output['missing'].append('table_key')
    output['missing'].extend(name for name in ('age', 'sex', 'payment_years')
                             if getattr(conditions, name) is None and not (name == 'payment_years' and conditions.is_single))
    if output['missing']:
        output['status'] = 'needs_conditions'
        return output
    artifact, segment = tables[key]
    measure = segment['measure']
    component = segment['conditions'].get('cash_component')
    table_type = {'total': '现金价值', 'base': '基础现金价值', 'dividend': '增额红利现金价值',
                  'paid_up_addition': '交清增额现金价值'}.get(component, '现金价值组成待核')
    output['source'] = dict(artifact['source'], artifact_id=artifact['artifact_id'], unit=measure['unit'],
                            table_type=table_type, timing='year_end', segment=segment['id'],
                            cash_component=component, cash_value_complete=component == 'total')
    field = dict(sum_assured='basic_amount', annual_premium='annual_premium', single_premium='single_premium',
                 increased_dividend='bonus_amount').get(measure['denominator'])
    amount = getattr(conditions, field) if field else None
    scale = Decimal(1) if measure['denominator'] is None else None
    if field:
        output['source']['cash_value_basis'] = dict(
            input=field, amount=format(amount, 'f') if amount is not None else None,
            table_unit_amount=str(measure['basis']))
        if amount is None:
            output['missing'].append(field)
            output['status'] = 'needs_conditions'
        else:
            scale = amount / Decimal(str(measure['basis']))
    elif measure['denominator'] is not None:
        output['gaps'].append('现价表计量基数未识别')
    coords = {key: value for key, value in conditions.rate_coordinates().items() if value is not None}
    if conditions.is_single:
        coords['payment_years'] = 0
    seen = set()
    for cell in iter_observations(artifact['result'], segment['id'], conditions=coords):
        year = cell['conditions'].get('policy_year')
        if type(year) is not int or years is not None and year not in years:
            continue
        if year in seen:
            output.update(rows=[], issue='cash_value_ambiguous')
            output['gaps'].append('所选年度有多个现价格，需明确完整条件')
            return output
        seen.add(year)
        source = dict(artifact['source'], **cell['source'], artifact_id=artifact['artifact_id'],
                      raw=cell['raw'], axis_sources=cell['axis_sources'], evidence=cell['evidence'])
        value = cell['value'] if cell['status'] == 'value' else None
        output['rows'].append(dict(
            source_year=year, attained_age=conditions.age + year, cash_value_status=cell['status'],
            cash_value=format(Decimal(value) * scale, 'f') if value is not None and scale is not None else None,
            source_value=value, quality='original_cell' if value is not None else None,
            original_cash_value_cell=source, source_absolute_tolerance='0', absolute_tolerance='0',
            relative_tolerance='0', benefit=None, death_benefit=None, cumulative_benefit=None))
    output['rows'].sort(key=lambda row: row['source_year'])
    output['cash_value_domain'] = [[year, year] for year in sorted(seen)]
    return output
