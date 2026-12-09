"""Reviewed schedules keyed by canonical formula and citation digests."""
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import json

from .external_cash_value import is_cash_model


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    return sha256(raw).hexdigest()


@lru_cache(maxsize=1)
def _registry():
    return json.loads(Path(__file__).with_name('illustration_rules.json').read_bytes())


def binding(rule):
    definition = rule['definition']
    if is_cash_model(definition):
        return None
    key = digest(definition)
    plan = _registry().get(key)
    if plan is None:
        return None
    evidence = [{k:v for k,v in citation.items() if k not in ('layout_key', 'document_id')}
                for citation in rule.get('evidence', [])]
    return (key, plan) if digest(evidence) == plan['evidence_sha256'] else None


def due(event, month, end, age, term):
    if event.get('payment_term', term) != term or (event.get('installments') and term == 1):
        return False
    if event.get('at_maturity'):
        return month == end
    if event.get('exclude_last') and month == end:
        return False
    start = event.get('start_year', 1)
    if 'start_by_term' in event:
        start = event['start_by_term'].get(str(term))
        if start is None:
            return False
    return (event.get('min_age', 0) <= age <= event.get('max_age', 130)
            and month >= start*12 and (month-start*12) % event.get('every_months', 12) == 0)


def apply_reviewed(result, active, age, term, premium, basic, *, through_year=None):
    if age is None or not any(plan.get('events') for _, _, plan in active):
        return
    available = {plan['provides'] for _, _, plan in active if 'provides' in plan}
    rows = {r.get('policy_year', r['source_year']):r for r in result['rows']}
    unresolved_years = set()
    for rule, key, plan in active:
        if 'events' not in plan:
            continue
        end = (plan['term_age'] - age) * 12
        last_month = end if through_year is None else min(end, through_year * 12)
        for month in range(1, last_month + 1):
            year = (month+11)//12
            row = rows.setdefault(year, dict(source_year=None, policy_year=year, attained_age=age+year,
                                             cash_value=None, death_benefit=None))
            for event in plan['events']:
                if ('start_by_term' in event or 'payment_term' in event or event.get('installments')) and term is None:
                    unresolved_years.add(year)
                    continue
                if not due(event, month, end, age+month//12, term):
                    continue
                amounts = dict(sum_assured=basic, annual_premium=premium,
                               cumulative_premium=premium*min(term, year) if premium is not None and term else None)
                basis = amounts.get(event.get('basis'))
                ratio = event.get('ratio_by_term', {}).get(str(term), event.get('ratio'))
                missing_dependency = 'requires' in plan and plan['requires'] not in available
                value = None
                if basis is not None and ratio is not None and not missing_dependency:
                    value = basis * Decimal(ratio)
                if value is None:
                    unresolved_years.add(year)
                row.setdefault('events', []).append(dict(
                    formula_id=rule['id'], document_id=rule['document_id'], title=event.get('title', rule['title']),
                    pages=sorted({p['page_number'] for p in rule['evidence_pages']}), definition_sha256=key,
                    evidence_sha256=plan['evidence_sha256'], month=month, scenario='survival',
                    basis=event.get('basis'), ratio=ratio, amount=format(value,'f') if value is not None else None,
                    gap=event.get('unresolved')))
                if event.get('unresolved') and event['unresolved'] not in result['gaps']:
                    result['gaps'].append(event['unresolved'])
    cumulative = Decimal(0)
    for year, row in sorted(rows.items()):
        if year == 0:
            continue
        amount = sum((Decimal(e['amount']) for e in row.get('events', []) if e['amount'] is not None), Decimal(0))
        row['benefit'] = None if year in unresolved_years else format(amount, 'f')
        cumulative = None if cumulative is None or year in unresolved_years else cumulative+amount
        row['cumulative_benefit'] = format(cumulative,'f') if cumulative is not None else None
    result['rows'] = [rows[y] for y in sorted(rows)]
