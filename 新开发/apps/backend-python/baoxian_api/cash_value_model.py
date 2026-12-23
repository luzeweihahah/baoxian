"""Pure evaluation of versioned, source-bounded annual cash-value models."""
from bisect import bisect_left, bisect_right
from math import exp, isfinite, log


from .cash_value_calculations import CALCULATIONS, polynomial as _polynomial
from .cash_value_projection import project_piecewise_linear_age


KIND = 'cash_value_model'


def _contains(ranges, coordinate):
    return any(lo <= coordinate <= hi for lo, hi in ranges)


def _slice(chart, coordinate, age):
    entry = chart['slices'].get(str(coordinate))
    if entry is None:
        return None
    index = bisect_right(entry['starts'], age) - 1
    if index < 0:
        return None
    end, center, width, coefficients = entry['segments'][index]
    if age > end:
        return None
    value = _polynomial((age - float(center)) / float(width), coefficients)
    return exp(value) if chart.get('output') == 'exp' else value


def _interpolate(year, points):
    result = 0.0
    for x, y in points:
        factor = 1.0
        for other, _ in points:
            if x != other:
                factor *= (year - other) / (x - other)
        result += factor * y
    return result


def _bridge(chart, year, age):
    bridge = chart['interpolation']
    phase = next((phase for phase in bridge['phases'] if phase[0] <= year <= phase[1]), None)
    if phase is None:
        return None
    _, _, low, high, extrapolate_log = phase
    nodes = bridge['nodes']
    i = bisect_left(nodes, year)
    before = [(y, _slice(chart, y, age)) for y in nodes[max(0, i-4):i] if y >= low]
    after = [(y, _slice(chart, y, age)) for y in nodes[i:i+4] if y <= high]
    before = [(y, max(0.0, v)) for y, v in before if v is not None]
    after = [(y, max(0.0, v)) for y, v in after if v is not None]
    if before and after:
        points = [before[-1], after[0]]
        extra = before[-2:-1] + after[1:2]
        if bridge['points'] == 3 and extra:
            points.append(min(extra, key=lambda point: abs(point[0] - year)))
        return _interpolate(year, points)
    points = before[-2:] or after[:2]
    if len(points) < 2:
        return None
    if extrapolate_log and all(value > 0 for _, value in points):
        return exp(_interpolate(year, [(y, log(value)) for y, value in points]))
    return _interpolate(year, points)


def _correction(parameters, age, year):
    attained = age + year
    if attained not in parameters.get('uncorrected_attained', ()):
        for lo, hi, center, width, scale, weight, coefficients in parameters.get('by_age', {}).get(str(age), ()):
            if lo <= attained <= hi:
                return (_polynomial((attained - float(center)) / float(width), coefficients) * float(scale),
                        float(weight))
    segment = parameters.get('by_year', {}).get(str(year))
    if segment is not None:
        lo, hi, center, width, weight, coefficients = segment
        if lo <= age <= hi:
            return _polynomial((age - float(center)) / float(width), coefficients), float(weight)
    return None


def _sliced_polynomial(parameters, age, year):
    axes = {'policy_year': year, 'attained_age': age + year}
    for chart in parameters['charts']:
        coordinate = axes[chart['axis']]
        if not _contains(chart['intervals'], coordinate):
            continue
        value = _slice(chart, coordinate, age)
        if str(coordinate) not in chart['slices'] and chart.get('interpolation'):
            value = _bridge(chart, coordinate, age)
        if value is None:
            return None
        value = max(0.0, value)
        if value and (correction := _correction(parameters.get('correction', {}), age, year)):
            fitted, weight = correction
            value = max(0.0, value + weight * (fitted - value))
        return value
    return None


_CALCULATIONS = {**CALCULATIONS, 'sliced_polynomial': _sliced_polynomial}


def evaluate(definition, *, table_key, age, year, use_original=True):
    """Return the table-unit value or an explicit source-domain status."""
    if definition.get('kind') != KIND or definition.get('version') != 1:
        raise ValueError('Unsupported cash value model version')
    if type(age) is not int or type(year) is not int:
        raise ValueError('Non-integer cash value coordinates')
    table = definition['tables'].get(table_key)
    if table is None:
        return dict(value=None, status='unknown_table')
    result = dict(value=None, status='outside_domain', unit=table['unit'], basis=table['basis'],
                  timing=table['timing'], quality=None, source=table['source'],
                  source_sha256=definition['source_sha256'], parameter_sha256=definition['parameter_sha256'],
                  **definition['tolerance'])
    if _contains(table.get('blanks', {}).get(str(age), ()), year):
        return dict(result, status='blank')
    if not _contains(table['domain'].get(str(age), ()), year):
        # The observed domain still bounds ordinary lookup.  Projection is the
        # only path allowed to step outside it, and only when this table opted
        # in through a calibrated policy.  Every such result is estimated.
        if table['calculation'] != 'piecewise_linear_age':
            return result
        projected = project_piecewise_linear_age(table['parameters'], age, year)
        if projected is None or not projected.estimated:
            return result
        extra = dict(derivation=projected.derivation, estimated=True)
        if projected.boundary_age_method is not None:
            extra['boundary_age_method'] = projected.boundary_age_method
        return dict(result, value=projected.value, status='value', quality='external_fit', **extra)
    if _contains(table.get('zero_cells', {}).get(str(age), ()), year) or any(_contains(rule['intervals'], coordinate)
           for axis, coordinate in (('attained_age', age + year), ('policy_year', year))
           for rule in table.get('printed_zero', ()) if rule['axis'] == axis):
        return dict(result, value=0, status='value', quality='printed_zero', derivation='printed_zero', estimated=False)
    original = table.get('original_cells', {}).get(f'{age},{year}') if use_original else None
    if original is not None:
        return dict(result, value=original['value'], status='value', quality='original_cell',
                    original_cell=original, derivation='original_cell', estimated=False)
    if table['calculation'] == 'piecewise_linear_age':
        projected = project_piecewise_linear_age(table['parameters'], age, year)
        if projected is None:
            return dict(result, status='prediction_unavailable')
        extra = dict(derivation=projected.derivation, estimated=projected.estimated)
        if projected.boundary_age_method is not None:
            extra['boundary_age_method'] = projected.boundary_age_method
        return dict(result, value=projected.value, status='value', quality='external_fit', **extra)
    calculate = _CALCULATIONS.get(table['calculation'])
    if calculate is None:
        raise ValueError('Unsupported cash value calculation')
    value = calculate(table['parameters'], age, year)
    if value is None or not isfinite(value):
        return dict(result, status='prediction_unavailable')
    return dict(result, value=value, status='value', quality='external_fit', derivation='calculation_fit', estimated=True)
