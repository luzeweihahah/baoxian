"""Calculation families for source-bounded annual cash-value parameters."""

from bisect import bisect_left, bisect_right
from decimal import Decimal
from math import exp, fsum


def polynomial(x, coefficients):
    value = 0.0
    for coefficient in reversed(coefficients):
        value = value * x + float(coefficient)
    return value


def chebyshev(x, coefficients):
    first, second = 0.0, 0.0
    for coefficient in reversed(coefficients[1:]):
        first, second = 2 * x * first - second + float(coefficient), first
    return float(coefficients[0]) + x * first - second


def linear_weights(x, knots):
    left = max(0, min(len(knots) - 2, bisect_right(knots, x) - 1))
    fraction = (x - knots[left]) / (knots[left + 1] - knots[left])
    return left, fraction


def spline_weights(x, knots, cubic):
    if len(knots) == 1:
        return {0: 1.0}
    left, t = linear_weights(x, knots)
    right = left + 1
    if not cubic:
        return {left: 1 - t, right: t}
    width = knots[right] - knots[left]
    before, after = max(0, left - 1), min(len(knots) - 1, right + 1)
    t2, t3 = t*t, t*t*t
    weights = {left: 1 - 3*t2 + 2*t3, right: 3*t2 - 2*t3}
    for start, end, factor in ((before, right, (t - 2*t2 + t3)*width),
                               (left, after, (t3 - t2)*width)):
        delta = factor / (knots[end] - knots[start])
        weights[start] = weights.get(start, 0) - delta
        weights[end] = weights.get(end, 0) + delta
    return weights


def _spline_surface(spec, age, time=None):
    x = spline_weights(age, [float(knot) for knot in spec['age_knots']], spec['cubic_age'])
    coefficients = spec['coefficients']
    if time is None:
        return sum(weight * float(coefficients[i]) for i, weight in x.items())
    y = spline_weights(time, [float(knot) for knot in spec['time_knots']], False)
    return sum(w * z * float(coefficients[i][j]) for i, w in x.items() for j, z in y.items())


def growing_spline(parameters, age, year):
    max_year = parameters['end_age'] - age
    pivot = parameters['pivot']
    growth = float(parameters['growth']) ** (year - 1)
    level = parameters.get('late_level')
    if year < pivot:
        value = _spline_surface(parameters['early'][year - 1], age)
    elif level is not None:
        value = float(level[year == max_year])
    elif 'last_year' in parameters and year == max_year:
        value = _spline_surface(parameters['last_year'], age)
    else:
        span = max_year - ('last_year' in parameters) - pivot
        value = _spline_surface(parameters['late'], age, (year - pivot) / span if span > 0 else 0.0)
    value = max(0.0, value * growth)
    rule = parameters.get('terminal_adjustments', {}).get(str(age))
    if not value or rule is None or not rule['start'] <= year <= rule['end']:
        return value
    level = float(rule['level'])
    if year == rule['end'] and rule.get('terminal_ratio') is not None:
        return level * float(rule['terminal_ratio']) * growth
    x, width = float(rule['center']) - year, float(rule['width'])
    hinge = (x + width / 2)**2 / (2 * width) if width and -width / 2 < x < width / 2 else max(0.0, x)
    corrected = (level + float(rule['slope']) * hinge + float(rule['curvature']) * hinge**2) * growth
    blend = min(1.0, (year - rule['start'] + 1) / rule['blend_years'])
    return (1 - blend) * value + blend * corrected


def _transform(value, bounds):
    low, high = bounds
    return 0.0 if high == low else 2 * (value - low) / (high - low) - 1


def _local_adjustment(rule, value, age, term):
    width = rule['max_age'] - rule['min_age']
    x = (age - rule['min_age']) / width
    adjustment = polynomial(x, rule['age_coefficients'])
    if rule['duration_coefficients']:
        adjustment += polynomial(x, rule['duration_coefficients']) * (term - 5) / 5
    if rule['anchor_at_lower_age']:
        adjustment *= x
    for knot, coefficient in zip(rule['knots'], rule['hinge_coefficients']):
        adjustment += float(coefficient) * max(x - (knot - rule['min_age']) / width, 0)
    if rule['scale'] == 'relative':
        adjustment *= value
    return max(0.0, value + adjustment)


def segmented_chebyshev(parameters, age, year):
    for segment in parameters['segments']:
        time = age + year if segment['time'] == 'attained' else year
        low, high = segment['bounds']
        if low <= time <= high and segment['min_age'] <= age <= segment['max_age']:
            x = _transform(age, segment['age_scale'])
            t = _transform(time, segment['time_scale'])
            value = chebyshev(x, [chebyshev(t, line) for line in segment['coefficients']])
            value = max(0.0, exp(value) if segment['response'] == 'log' else value)
            if value:
                for rule in parameters['adjustments'].get(str(year), ()):
                    if rule['min_age'] <= age <= rule['max_age']:
                        return _local_adjustment(rule, value, age, parameters.get('term'))
            return value
    return None


def _discounted_pension(attained, last, pension_start, rate, anchor, payment):
    annuity = sum(rate**(attained - due) for due in range(max(attained + 1, pension_start), last + 1))
    return rate**(attained - last) * anchor + payment * annuity


def _addition_correction(attained, correction):
    if not correction:
        return 0.0
    knots = correction['knots']
    weights = correction['coefficients']
    upper = max(1, bisect_left(knots, attained))
    f = (attained - knots[upper-1]) / (knots[upper] - knots[upper-1])
    return ((1-f)*float(weights[upper-1]) + f*float(weights[upper])
            + f*(1-f)*float(weights[len(knots)+upper-1]))


def _pension_addition(parameters, age, year):
    attained, start = age + year, parameters['pension_start']
    late = year >= parameters['first_late_year']
    stage = parameters['late'] if late else parameters['early']
    last = parameters['maturity_age'] - 1 if late else age + stage['anchor_duration']
    anchor = stage['anchor'] if late else stage['anchors'][age]
    value = _discounted_pension(attained, last, start, float(stage['rate']), float(anchor),
                                float(stage['payment']))
    return value + _addition_correction(attained, stage.get('correction'))


def _discount_reserve(future, start, finish, total, pension, rate, mortality, *, first_due, stop_due):
    for age in range(start, finish - 1, -1):
        following = future + (pension if first_due <= age + 1 < stop_due else 0)
        future = (following + float(mortality[age]) * max(0.0, total - following)) / rate
    return future


def _pension_offset(parameters, age, year):
    adjustment = parameters['adjustment']
    coefficients = adjustment['coefs']
    if not coefficients:
        return 0.0
    attained, start = age + year, parameters['pension_start']
    first, second = adjustment['knots']
    knots, offset = (first, 0) if attained < start else (second, len(first))
    index, weight = linear_weights(attained, knots)
    width = len(first) + len(second)
    position = offset + index
    a = (age - 40) / 40
    p = (parameters['payment_count'] - 4) / 6
    powers = [1.0, a, p, a*a, a*p, p*p]
    # Keep fitted hat weights in their original summation order.
    return sum(float(coefficients[i * width + position + knot]) * basis * scale
               for i, scale in enumerate(powers[:len(coefficients) // width])
               for knot, basis in enumerate((1 - weight, weight)))


def _pension_reserve(parameters, age, year):
    attained = age + year
    start, maturity = parameters['pension_start'], parameters['maturity_age']
    first, paid = parameters['first_late_year'], parameters['payment_count']
    gross = float(parameters['gross'][age])
    if year >= first:
        adjustment = parameters['adjustment']
        total = (gross + float(adjustment['gross_shift'][age])) * paid
        stage = parameters['late']
        pension = float(stage['payment']) * paid
        value = _discount_reserve(total + pension, maturity - 1, attained, total,
                                  pension, float(stage['rate']), parameters['mortality'],
                                  first_due=start, stop_due=maturity)
        return value + _pension_offset(parameters, age, year)
    anchor = parameters['early_anchors'].get(str(age))
    if year >= paid and anchor is not None:
        stage = parameters['early']
        return _discount_reserve(float(anchor), age + first - 2, attained, gross * paid,
                                  float(stage['payment']) * paid, float(stage['rate']),
                                  parameters['mortality'], first_due=start, stop_due=maturity)
    block = next(entry for entry in parameters['early_surfaces'][str(year)] if age <= entry['max_age'])
    value = chebyshev((age - float(block['origin'])) / float(block['scale']), block['coefs'])
    return value * gross if parameters['early_surface_per_annual_premium'] else value


def tier_exposure(parameters, age, year):
    term = parameters['term']
    growth = float(parameters['growth'])
    scale, duration = growth**(year - 1), (year - 1) / 5
    base = float(parameters['base'])
    x = (age - 40) / 40
    splines = [1.0, x, x*x, x*x*x, *(max(0.0, (age-knot)/40)**3 for knot in parameters['knots'])]
    vector = [scale * value * duration**degree
              for degree in range(parameters['year_order'] + 1) for value in splines]
    edges, levels = parameters['tier_edges'], parameters['tier_levels']
    for affine in (False, True):
        elapsed, life = 0.0, 0.0
        for k in range(term):
            attained = age + k
            weight = exp((attained - 50) / parameters['age_scale'])
            if affine:
                weight *= (attained - 50) / 20
            benefit = levels[bisect_right(edges, attained)]
            factor = weight * (benefit - base * growth**k) / (100 * growth**k)
            if 1 <= k < year:
                elapsed += factor
            life += factor
        vector.extend([scale * elapsed, scale * life, scale * life * duration])
    vector.extend(scale * exp((age-50)/parameters['age_scale']) * (age >= boundary) * duration**degree
                  for boundary in edges for degree in (0, 1))
    amount = base * scale + fsum(value * float(weight)
                                for value, weight in zip(vector, parameters['coefficients'], strict=True))
    rule = parameters.get('adjustment')
    if rule and year == rule['year'] and age + year - 1 < rule['attained_before']:
        amount += float(rule['offset'])
    return amount


def piecewise_linear_age(parameters, age, year):
    """Interpolate within a validated age curve for a single policy year."""
    curve = parameters['years'].get(str(year))
    if curve is None:
        return None
    knots, values = curve['ages'], curve['values']
    index = bisect_left(knots, age)
    if index < len(knots) and knots[index] == age:
        return Decimal(values[index])
    if index == 0 or index == len(knots):
        return None
    left, right = Decimal(values[index - 1]), Decimal(values[index])
    return left + (right - left) * (age - knots[index - 1]) / (knots[index] - knots[index - 1])


CALCULATIONS = {
    'piecewise_linear_age': piecewise_linear_age,
    'growing_spline': growing_spline,
    'segmented_chebyshev': segmented_chebyshev,
    'pension_addition': _pension_addition,
    'pension_reserve': _pension_reserve,
    'tier_exposure': tier_exposure,
}
