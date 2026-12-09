"""Evaluate externally fitted cash values in the denomination printed on the source table."""
from bisect import bisect_right
from math import exp, isfinite

from .cash_value_model import KIND, evaluate


LEGACY_KIND = 'external_cash_value_fit'


def is_cash_model(definition):
    return definition.get('kind') in (KIND, LEGACY_KIND) and definition.get('version') == 1


def _hybrid(p, a, t):
    n = p['payment_years']
    end = p['term_age'] - a
    split = max(n, 5)
    i, annuity = p['i'], p['A']
    maturity = p['premium'][a]
    remaining = max(end - max(t, split), 0)
    growth = (1 + i) ** remaining
    value = (maturity + annuity * (growth - 1) / i) / growth
    premium = maturity / p['c'] / n
    c1, c2 = p['h_coef']
    for j in reversed(range(t, min(split, end))):
        credit = 0
        if j < n and p['kappa']:
            credit = p['kappa'][j] * exp((c1*a + c2*a*a) * p['theta'][j])
        value = (value + (annuity if j >= 5 else 0)) / (1+i) - credit * premium
    if t == 0 and p['zero']:
        value = 0
    r = p['residual']
    if r and t in r['rows']:
        value += r['scale'][a] * sum(x*y for x,y in zip(r['U'][r['rows'].index(t)], r['V'][a], strict=True))
    return value


def _f3(p, a, t):
    if t in p['zero_rows']:
        return 0
    if t in p['head_rows']:
        return sum(x*y for x,y in zip(p['head_U'][p['head_rows'].index(t)], p['head_V'][a], strict=True))
    s = p['seq']
    k = t - s['t0']
    value = s['C'] * s['lam']**k + s['g'][k % s['p']]
    tilt = p.get('tilt')
    if tilt:
        value *= 1 + tilt['beta0'] + tilt['beta1'] * (a / tilt['amax'])**tilt['gamma']
    return value


def _f4(p, a, t):
    if p['zero_t0'] and t == 0:
        return 0
    if t < p['q']:
        return exp(p['beta'] * a) * p['chi'][t-1]
    end = min(t, p['S'] - a)
    return exp(p['c'] + p['beta'] * a + p['alpha'] * end) * p['D'][t-end]


def _weights(nodes, x):
    i = max(0, min(bisect_right(nodes, x)-1, len(nodes)-2))
    f = max(0, min(1, (x-nodes[i]) / (nodes[i+1]-nodes[i])))
    return ((i, 1-f), (i+1, f))


def _f5(p, a, t):
    override = p['exceptions'].get(f'{t},{a}')
    if override is not None:
        return override
    if t == 0 and p['n'] > 1:
        return 0
    nodes = p['nodes']
    if t+a == p['terminal']:
        values = p['blocks']['T']
        log_value = sum(w * values[i] for i,w in _weights(nodes['ta'], a))
    else:
        early = 1 <= t < p['n']
        x,y = ('pa','pt') if early else ('s','t')
        values = p['blocks']['P' if early else 'M']
        log_value = sum(w*v*values[i*len(nodes[y])+j]
                        for i,w in _weights(nodes[x], a if early else t+a)
                        for j,v in _weights(nodes[y], t))
    return round(exp(log_value))


_PREDICT = {'hybrid': _hybrid, 'F3': _f3, 'F4': _f4, 'F5': _f5}


def lookup(definition, *, table_key, age, year):
    if definition.get('kind') == KIND:
        return evaluate(definition, table_key=table_key, age=age, year=year)
    table = definition['tables'].get(table_key)
    if table is None or type(age) is not int or type(year) is not int:
        raise ValueError('Unknown table or non-integer coordinates')
    ranges = table['domain'].get(str(age), ())
    if not any(start <= year <= stop for start, stop in ranges):
        raise ValueError('Cell outside verified external model domain')
    value = _PREDICT[definition['form']](table['parameters'], age, year)
    if not isfinite(value):
        raise ValueError('Nonfinite external model prediction')
    return dict(value=value, quality='external_fit', unit=table['unit'],
                absolute_tolerance=2.0, relative_tolerance=0.005)
