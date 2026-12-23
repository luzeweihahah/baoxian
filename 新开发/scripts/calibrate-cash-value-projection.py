"""Backtest and persist conservative projection limits for cash value models.

The script only enables one-step endpoint extrapolation and a gap of at most
two coordinates when withheld original nodes meet the model's own tolerance.
It never fills or deletes stored nodes.  Run without ``--write`` to inspect the
decision counts, or with ``--write`` to update ``parameters.projection``.
"""

import argparse
from collections import defaultdict
from decimal import Decimal, localcontext
import json
from pathlib import Path


MIN_CASES = 3


def _decimal(value):
    return Decimal(str(value))


def _linear(x, x0, y0, x1, y1):
    with localcontext() as context:
        context.prec = 34
        return y0 + (y1 - y0) * Decimal(x - x0) / Decimal(x1 - x0)


def _within(predicted, actual, absolute, relative):
    difference = abs(predicted - actual)
    return difference <= absolute or difference <= relative * abs(actual)


def _backtest(rows, absolute, relative):
    age_interpolation = age_below = age_above = 0
    age_interpolation_fail = age_below_fail = age_above_fail = 0
    for curve in rows['years'].values():
        ages, values = curve['ages'], [_decimal(value) for value in curve['values']]
        if len(ages) < 3:
            continue
        # Withhold an interior age only when its two neighbours span two years.
        for index in range(1, len(ages) - 1):
            if ages[index + 1] - ages[index - 1] == 2:
                age_interpolation += 1
                predicted = _linear(ages[index], ages[index - 1], values[index - 1],
                                    ages[index + 1], values[index + 1])
                age_interpolation_fail += not _within(predicted, values[index], absolute, relative)
        # Backtest one coordinate beyond each end from three boundary nodes.
        predicted = _linear(ages[0], ages[1], values[1], ages[2], values[2])
        age_below += 1
        age_below_fail += not _within(predicted, values[0], absolute, relative)
        predicted = _linear(ages[-1], ages[-3], values[-3], ages[-2], values[-2])
        age_above += 1
        age_above_fail += not _within(predicted, values[-1], absolute, relative)

    by_age = rows['by_age']
    year_interpolation = year_below = year_above = 0
    year_interpolation_fail = year_below_fail = year_above_fail = 0
    for observations in by_age.values():
        if len(observations) < 3:
            continue
        years = sorted(observations)
        values = [observations[year] for year in years]
        for index in range(1, len(years) - 1):
            if years[index] - years[index - 1] == 1 and years[index + 1] - years[index] == 1:
                year_interpolation += 1
                predicted = _linear(years[index], years[index - 1], values[index - 1],
                                    years[index + 1], values[index + 1])
                year_interpolation_fail += not _within(predicted, values[index], absolute, relative)
        predicted = _linear(years[0], years[1], values[1], years[2], values[2])
        year_below += 1
        year_below_fail += not _within(predicted, values[0], absolute, relative)
        predicted = _linear(years[-1], years[-3], values[-3], years[-2], values[-2])
        year_above += 1
        year_above_fail += not _within(predicted, values[-1], absolute, relative)
    return {
        'age': {'interpolation_max_gap': (age_interpolation, age_interpolation_fail),
                'extrapolate_below': (age_below, age_below_fail),
                'extrapolate_above': (age_above, age_above_fail)},
        'year': {'interpolation_max_gap': (year_interpolation, year_interpolation_fail),
                 'extrapolate_below': (year_below, year_below_fail),
                 'extrapolate_above': (year_above, year_above_fail)},
    }


def calibrate(model):
    absolute = _decimal(model['tolerance']['absolute_tolerance'])
    relative = _decimal(model['tolerance']['relative_tolerance'])
    summary = {}
    for key, table in model['tables'].items():
        rows = {'years': table['parameters']['years'], 'by_age': defaultdict(dict)}
        for year, curve in rows['years'].items():
            for age, value in zip(curve['ages'], curve['values']):
                rows['by_age'][age][int(year)] = _decimal(value)
        checks = _backtest(rows, absolute, relative)
        policy = {'version': 1}
        evidence = {}
        for axis in ('age', 'year'):
            limits = {}
            for name, (cases, failures) in checks[axis].items():
                if cases >= MIN_CASES and failures == 0:
                    limits[name] = 2 if name == 'interpolation_max_gap' else 1
                evidence[f'{axis}.{name}'] = {'cases': cases, 'failures': failures}
            if limits:
                policy[axis] = limits
        summary[key] = {'policy': policy if len(policy) > 1 else None, 'evidence': evidence}
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='Persist calibrated policies in model JSON files')
    parser.add_argument('--check', action='store_true', help='Fail when persisted policies differ from a fresh backtest')
    parser.add_argument('--models', type=Path, default=Path(__file__).resolve().parents[1] / 'models' / 'cash-value')
    args = parser.parse_args()
    totals = defaultdict(int)
    drift = []
    for path in sorted(args.models.glob('product-*.json'), key=lambda item: int(item.stem.split('-')[1])):
        data = json.loads(path.read_text(encoding='utf-8'))
        changed = False
        for formula in data['formulas']:
            definition = formula['definition']
            if definition.get('kind') != 'cash_value_model':
                continue
            decisions = calibrate(definition)
            totals['products'] += 1
            for key, decision in decisions.items():
                totals['tables'] += 1
                policy = decision['policy']
                if policy is None:
                    totals['exact_only'] += 1
                else:
                    totals['projection'] += 1
                    for axis in ('age', 'year'):
                        for name in policy.get(axis, {}):
                            totals[f'{axis}.{name}'] += 1
                parameters = definition['tables'][key]['parameters']
                if parameters.get('projection') != policy:
                    if args.check:
                        drift.append(f'{path.name}:{key}')
                    if policy is None:
                        parameters.pop('projection', None)
                    else:
                        parameters['projection'] = policy
                    changed = True
        if args.write and changed:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'write': args.write, 'check': args.check, 'drift': len(drift), **dict(sorted(totals.items()))}, indent=2))
    if args.check and drift:
        for item in drift:
            print(f'policy drift: {item}')
        raise SystemExit(1)


if __name__ == '__main__':
    main()
