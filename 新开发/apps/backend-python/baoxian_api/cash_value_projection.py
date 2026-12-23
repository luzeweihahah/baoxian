"""Bounded projection over year-indexed age curves.

The stored points are authoritative.  Missing points are only produced when the
table opts in through ``parameters.projection``; there is no implicit
extrapolation and no extrapolation in both axes at once.
"""

from bisect import bisect_left
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import NamedTuple


DEFAULT_AXIS_POLICY = {
    'interpolation_max_gap': 0,
    'extrapolate_below': 0,
    'extrapolate_above': 0,
}
_AXIS_NAMES = ('age', 'year')


class CurvePoint(NamedTuple):
    value: Decimal
    method: str  # exact, interpolated, extrapolated


@dataclass(frozen=True)
class Projection:
    value: Decimal
    derivation: str
    estimated: bool
    boundary_age_method: str | None = None


def _policy(parameters):
    """Return validated, opt-in limits for both axes.

    Omitting ``projection`` keeps the safe behaviour: exact stored nodes only.
    The caller can allow interior gaps and/or bounded endpoint extension per
    axis.  Values are coordinate distances, never fractions or currency.
    """
    raw = parameters.get('projection')
    if raw is None:
        return {axis: dict(DEFAULT_AXIS_POLICY) for axis in _AXIS_NAMES}
    if not isinstance(raw, dict) or set(raw) - {'version', 'age', 'year'}:
        raise ValueError('Invalid cash value projection policy')
    if 'version' in raw and (type(raw['version']) is not int or raw['version'] != 1):
        raise ValueError('Unsupported cash value projection version')
    result = {}
    for axis in _AXIS_NAMES:
        configured = raw.get(axis, {})
        if not isinstance(configured, dict) or set(configured) - set(DEFAULT_AXIS_POLICY):
            raise ValueError('Invalid cash value projection axis policy')
        limits = {**DEFAULT_AXIS_POLICY, **configured}
        if any(type(value) is not int or value < 0 for value in limits.values()):
            raise ValueError('Cash value projection limits must be non-negative integers')
        result[axis] = limits
    return result


def _decimal(value):
    # Model values are decimal strings or integers.  Going through str avoids
    # importing binary floating point artefacts from JSON numbers.
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _linear(x, x0, y0, x1, y1):
    with localcontext() as context:
        context.prec = 34
        return y0 + (y1 - y0) * Decimal(x - x0) / Decimal(x1 - x0)


def _at_age(curve, age, limits, *, allow_extrapolation):
    """Evaluate one stored year curve at an integer issue age."""
    knots, stored = curve['ages'], curve['values']
    if len(knots) != len(stored) or not knots:
        raise ValueError('Invalid cash value age curve')
    index = bisect_left(knots, age)
    if index < len(knots) and knots[index] == age:
        return CurvePoint(_decimal(stored[index]), 'exact')

    if 0 < index < len(knots):
        left, right = knots[index - 1], knots[index]
        if right - left <= limits['interpolation_max_gap']:
            return CurvePoint(_linear(age, left, _decimal(stored[index - 1]),
                                      right, _decimal(stored[index])), 'interpolated')
        return None

    # A two-node line can always be drawn through a pair of anchors, but that
    # is not evidence that the curve continues.  Require at least three nodes
    # before extending an age curve beyond either endpoint.
    if not allow_extrapolation or len(knots) < 3:
        return None
    if index == 0:
        distance = knots[0] - age
        if distance > limits['extrapolate_below']:
            return None
        x0, x1 = knots[0], knots[1]
        y0, y1 = _decimal(stored[0]), _decimal(stored[1])
    else:
        distance = age - knots[-1]
        if distance > limits['extrapolate_above']:
            return None
        x0, x1 = knots[-2], knots[-1]
        y0, y1 = _decimal(stored[-2]), _decimal(stored[-1])
    # Cash value cannot become negative.  Clamping is explicit and the result
    # remains marked as an estimate.
    return CurvePoint(max(Decimal(0), _linear(age, x0, y0, x1, y1)), 'extrapolated')


def _years(parameters):
    parsed = []
    for key, curve in parameters['years'].items():
        try:
            year = int(key)
        except (TypeError, ValueError) as error:
            raise ValueError('Invalid cash value policy year') from error
        if str(year) != str(key) or year < 0:
            raise ValueError('Invalid cash value policy year')
        parsed.append((year, curve))
    return sorted(parsed, key=lambda item: item[0])


def _via_year(parameters, age, year, policy):
    """Interpolate or extrapolate along policy year using age-supported curves.

    A year that only contains partial anchors is allowed to be absent from the
    supporting set.  This is what lets dense key-frame years cover a skipped
    year without treating the partial anchors as a complete age curve.
    """
    usable = []
    for stored_year, curve in _years(parameters):
        point = _at_age(curve, age, policy['age'], allow_extrapolation=False)
        if point is not None:
            usable.append((stored_year, point))
    if len(usable) < 2:
        return None
    years = [item[0] for item in usable]
    index = bisect_left(years, year)
    if index < len(years) and years[index] == year:
        # The exact year was already tried and could not supply this age.
        index += 1
    left, right = index - 1, index
    if left >= 0 and right < len(usable):
        y0, p0 = usable[left]
        y1, p1 = usable[right]
        if y1 - y0 > policy['year']['interpolation_max_gap']:
            return None
        value = _linear(year, y0, p0.value, y1, p1.value)
        boundary = 'interpolated' if 'interpolated' in (p0.method, p1.method) else 'exact'
        derivation = 'year_age_interpolation' if boundary == 'interpolated' else 'year_interpolation'
        return Projection(max(Decimal(0), value), derivation, True, boundary)

    if left < 0:
        y0, p0 = usable[0]
        y1, p1 = usable[1]
        distance = y0 - year
        limit = policy['year']['extrapolate_below']
    elif right == len(usable):
        y0, p0 = usable[-2]
        y1, p1 = usable[-1]
        distance = year - y1
        limit = policy['year']['extrapolate_above']
    else:
        return None
    if distance > limit:
        return None
    value = _linear(year, y0, p0.value, y1, p1.value)
    boundary = 'interpolated' if 'interpolated' in (p0.method, p1.method) else 'exact'
    return Projection(max(Decimal(0), value), 'year_extrapolation', True, boundary)


def project_piecewise_linear_age(parameters, age, year):
    """Return a bounded estimate, or ``None`` when unsupported/untrusted.

    Order: exact node -> age interpolation (same year) -> year interpolation
    between supported curves -> single-axis age extrapolation (exact year) ->
    single-axis year extrapolation.  Joint age+year extrapolation is refused.
    """
    if not isinstance(parameters, dict) or 'years' not in parameters:
        raise ValueError('Invalid piecewise linear cash value parameters')
    policy = _policy(parameters)
    stored = parameters['years']
    exact_curve = stored.get(str(year))
    if exact_curve is not None:
        point = _at_age(exact_curve, age, policy['age'], allow_extrapolation=True)
        if point is not None:
            if point.method == 'exact':
                return Projection(point.value, 'exact_node', False)
            derivation = 'age_interpolation' if point.method == 'interpolated' else 'age_extrapolation'
            return Projection(max(Decimal(0), point.value), derivation, True)
    # A year curve may be absent or partial.  Bridge using only years that can
    # supply this age from exact nodes or explicitly allowed age interpolation.
    return _via_year(parameters, age, year, policy)
