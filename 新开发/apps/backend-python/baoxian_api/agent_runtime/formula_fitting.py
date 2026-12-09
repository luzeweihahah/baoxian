"""Check a one-axis cash-value approximation against held-out source cells."""

from bisect import bisect_left
from decimal import Decimal, InvalidOperation, localcontext
from math import isfinite


def _finite_decimal(value):
    if type(value) not in (str, int, float) or (isinstance(value, float) and not isfinite(value)):
        raise ValueError('invalid_decimal')
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError('invalid_decimal') from None
    if not amount.is_finite():
        raise ValueError('invalid_decimal')
    return amount


def check_interpolation(observations, segment, axis, conditions, holdout, absolute_tolerance):
    if not isinstance(conditions, dict) or axis in conditions or not isinstance(holdout, list) or not holdout:
        raise ValueError('fixed_conditions_and_holdout_required')
    tolerance = _finite_decimal(absolute_tolerance)
    if tolerance < 0:
        raise ValueError('nonnegative_tolerance_required')
    points = {}
    measure = None
    for item in observations:
        if item['segment'] != segment:
            continue
        unknown = set(item.get('unknown_conditions', ()))
        fixed = {key: value for key, value in item['conditions'].items() if key != axis}
        if (conditions.keys() - fixed.keys() - unknown or fixed.keys() - conditions.keys()
                or any(value != conditions[key] or isinstance(value, bool) != isinstance(conditions[key], bool)
                       for key, value in fixed.items())):
            continue
        if axis not in item['conditions'] and axis not in unknown:
            continue
        if item['status'] != 'value':
            raise ValueError('unresolved_source_point')
        x = _finite_decimal(item['conditions'][axis])
        if x in points or (measure is not None and measure != item['measure']):
            raise ValueError('ambiguous_source_series')
        points[x] = item
        measure = item['measure']

    test_values = {_finite_decimal(x) for x in holdout}
    if not test_values <= points.keys():
        raise ValueError('holdout_source_point_missing')
    train = sorted(points.keys() - test_values)
    if len(train) < 2 or min(test_values) <= train[0] or max(test_values) >= train[-1]:
        raise ValueError('holdout_requires_bracketing_training_points')

    knots = [{'axis_value': str(x), 'value': points[x]['value'], 'source': points[x]['source']} for x in train]
    checks = []
    with localcontext() as ctx:
        ctx.prec = 34
        for x in sorted(test_values):
            hi = bisect_left(train, x)
            left, right = train[hi - 1], train[hi]
            start, end = Decimal(points[left]['value']), Decimal(points[right]['value'])
            prediction = start + (end - start) * (x - left) / (right - left)
            actual = Decimal(points[x]['value'])
            residual = prediction - actual
            checks.append({'axis_value': str(x), 'predicted': str(prediction), 'actual': str(actual),
                           'raw': points[x]['raw'], 'residual': str(residual),
                           'bracket': [str(left), str(right)],
                           'relative_error': str(abs(residual / actual)) if actual else None,
                           'source': points[x]['source']})
    error = max(Decimal(item['residual']).copy_abs() for item in checks)
    return {'status': 'within_tolerance' if error <= tolerance else 'outside_tolerance',
            'method': 'piecewise_linear_interpolation', 'segment': segment, 'axis': axis, 'conditions': conditions,
            'measure': measure, 'fit_range': [str(train[0]), str(train[-1])], 'knots': knots, 'checks': checks,
            'max_absolute_error': str(error), 'absolute_tolerance': str(tolerance)}
