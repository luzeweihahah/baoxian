"""Project an observed Xinshu cash-value result into the shared numeric vocabulary."""

from decimal import Decimal, InvalidOperation


def _nonnegative_int(value):
    return type(value) is int and value >= 0


def adapt_xinshu_cash_value(artifact, *, external_product, confirmed, annual_premium, scenario,
                            coverage_dimension, version_evidence=None):
    """Bind a single returned scenario to an already verified local artifact.

    The caller resolves the external product and states the meaning of pt for
    this series. Version evidence is optional for exploratory comparisons.
    """
    result = artifact['result']
    if result['schema'] != 'numeric-table-v1' or result['document_type'] != 'cash_value':
        raise ValueError('cash_value_artifact_required')
    if coverage_dimension not in ('coverage_years', 'coverage_to_age'):
        raise ValueError('unknown_xinshu_coverage_dimension')
    gender = {0: 'male', 1: 'female'}
    if type(confirmed.get('gd')) is not int or confirmed['gd'] not in gender:
        raise ValueError('unknown_xinshu_sex')
    if not all(_nonnegative_int(confirmed.get(key)) for key in ('ia', 'ppp', 'pt')):
        raise ValueError('invalid_xinshu_condition')
    conditions = {'sex': gender[confirmed['gd']], 'age': confirmed['ia'],
                  'payment_years': confirmed['ppp'], coverage_dimension: confirmed['pt']}
    try:
        premium = Decimal(str(annual_premium))
    except InvalidOperation as error:
        raise ValueError('invalid_xinshu_annual_premium') from error
    if not premium.is_finite() or premium <= 0:
        raise ValueError('invalid_xinshu_annual_premium')

    rows = []
    seen = set()
    for line in scenario['data']:
        year, reached_age, raw = line[:3]
        if not _nonnegative_int(year) or not _nonnegative_int(reached_age) or year in seen:
            raise ValueError('invalid_xinshu_annual_axis')
        seen.add(year)
        try:
            value = Decimal(str(raw))
        except InvalidOperation as error:
            raise ValueError('invalid_xinshu_cash_value') from error
        if not value.is_finite():
            raise ValueError('invalid_xinshu_cash_value')
        rows.append({'policy_year': year, 'attained_age': reached_age, 'value': format(value, 'f')})
    return {
        'artifact_id': artifact['artifact_id'], 'source': artifact['source'],
        'provider': 'xinshu', 'external_product': external_product,
        'comparison_scope': 'version_confirmed' if version_evidence else 'candidate',
        'version_evidence': version_evidence, 'source_conditions': dict(confirmed),
        'conditions': conditions, 'annual_premium': format(premium, 'f'),
        'measure': {'quantity': 'cash_value', 'denominator': None, 'basis': None, 'unit': 'CNY'},
        'observations': rows,
    }
