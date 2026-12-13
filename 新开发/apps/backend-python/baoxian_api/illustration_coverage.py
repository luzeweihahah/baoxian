"""Describe which published inputs can produce both a quote and annual cash values."""

from collections import Counter, defaultdict
from decimal import Decimal
from itertools import groupby
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .cash_value_model import KIND
from .external_cash_value import is_cash_model
from .illustration import Conditions, _legacy_single_table, _rate_observations, cash_value_basis, supported


class ProductCoverageQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')

    view: Literal['summary', 'catalog', 'illustration'] = 'summary'
    company_id: int | None = Field(default=None, strict=True, gt=0)
    product_id: int | None = Field(default=None, strict=True, gt=0)
    limit: int = Field(default=10, strict=True, ge=1, le=25)
    offset: int = Field(default=0, strict=True, ge=0)


def _rate_index(product_id, rates):
    indexed = defaultdict(list)
    for mode, filters in [('annual', {}), ('single', {'payment_mode': 'single'})]:
        observations = _rate_observations(product_id, rates, filters)
        for artifact, cell in observations:
            coordinates = cell['conditions']
            if cell['status'] != 'value' or coordinates.get('payment_mode', 'annual') != mode:
                continue
            indexed[tuple(sorted(coordinates.items()))].append((artifact, cell))
    return indexed


def _published_rate(rates, reference):
    matches = [(artifact, cell) for artifact, cell in rates if all(
        (artifact['artifact_id'] if key == 'artifact_id' else artifact['source'].get(key)) == value
        for key, value in reference.items()
    )]
    if len(matches) == 1 and Decimal(matches[0][1]['value']) > 0:
        return matches[0][0]['artifact_id']
    return None


def _available_years(lookup, definition, key, table, age):
    bounds = table['domain'].get(str(age), ())
    years = sorted({year for first, last in bounds for year in range(max(0, first), min(130, last) + 1)})
    available = []
    for year in years:
        try:
            result = lookup(definition, table_key=key, age=age, year=year)
        except (ValueError, KeyError, OverflowError):
            continue
        if result.get('status', 'value') == 'value' and result.get('value') is not None:
            available.append(year)
    intervals = []
    for _, part in groupby(enumerate(available), key=lambda item: item[1] - item[0]):
        values = [year for _, year in part]
        intervals.append((values[0], values[-1]))
    return tuple(intervals)


def _table_coordinates(definition, key, table, age):
    sex = {'男': 'male', '女': 'female'}.get(table.get('sex'))
    axes = dict(sex=sex, payment_years=table.get('payment_years'), age=age)
    axes.update(table.get('rate_conditions', {}))
    if _legacy_single_table(definition, key, table):
        axes.setdefault('payment_mode', 'single')
    if table.get('payment_mode', 'annual') == 'single' and axes.get('payment_mode') != 'single':
        return None
    try:
        coordinates = Conditions.model_validate(axes).rate_coordinates()
    except ValidationError:
        return None
    return coordinates if None not in coordinates.values() else None


def illustration_conditions(product_id, snapshot, lookup):
    """Return exact rate coordinates and usable year intervals for supported cash tables."""
    if isinstance(snapshot, list) or not snapshot['rates']:
        return []
    tables = defaultdict(list)
    for rule in snapshot['formulas']:
        definition = rule['definition']
        if is_cash_model(definition) and supported(product_id, rule):
            for key, table in definition['tables'].items():
                tables[key].append((rule, table))

    rates = _rate_index(product_id, snapshot['rates'])
    coverage = []
    for key, entries in sorted(tables.items()):
        if len(entries) != 1:
            continue
        rule, table = entries[0]
        if table.get('table_type') != '现金价值':
            continue
        definition = rule['definition']
        basis, amount = cash_value_basis(definition, table)
        if not basis or not amount or Decimal(amount) <= 0:
            continue
        reference = definition.get('rate_source', {}) if definition['kind'] == KIND else {}
        grouped = defaultdict(list)
        for age in sorted(map(int, table['domain'])):
            coordinates = _table_coordinates(definition, key, table, age)
            if coordinates is None:
                continue
            mode = coordinates.get('payment_mode', 'annual')
            if basis not in ('basic_amount', 'single_premium' if mode == 'single' else 'annual_premium'):
                continue
            rate_axes = {**coordinates, 'payment_years': 0} if mode == 'single' else coordinates
            rate_id = _published_rate(rates.get(tuple(sorted(rate_axes.items())), ()), reference)
            if rate_id is None:
                continue
            years = _available_years(lookup, definition, key, table, age)
            if years:
                coordinates.pop('age')
                coordinates['payment_mode'] = mode
                grouped[tuple(sorted(coordinates.items())), rate_id, years].append(age)
        for (conditions, rate_id, years), ages in grouped.items():
            coverage.append(dict(conditions=dict(conditions), ages=ages,
                                 policy_year_ranges=[list(interval) for interval in years], table_key=key,
                                 rate_artifact_id=rate_id, cash_formula_id=rule['id'], cash_basis=basis))
    return coverage


def catalog_coverage(products, read_snapshot, lookup, identity, query: ProductCoverageQuery):
    filters = {'company_id': query.company_id, 'product_id': query.product_id}
    rows = products.list(**{key: value for key, value in filters.items() if value is not None})
    candidates = products.illustration_candidate_ids() if rows else set()
    catalog, ready = [], []
    companies = {}
    sale_counts = Counter()
    for row in rows:
        product = identity(row)
        product_id = product['product_id']
        company_id = row['companyId']
        sales_status = product['sales_status'] or 'unknown'
        sale_counts[sales_status] += 1
        counts = companies.setdefault(company_id, dict(company_id=company_id, company=product['company'],
                                                         product_count=0, sales_status_counts=Counter(),
                                                         illustration_count=0))
        counts['product_count'] += 1
        counts['sales_status_counts'][sales_status] += 1
        conditions = illustration_conditions(product_id, read_snapshot(product_id), lookup) if candidates is None or product_id in candidates else []
        if conditions:
            counts['illustration_count'] += 1
            ready.append(dict(product, company_id=company_id, conditions=conditions))
        catalog.append(dict(product, company_id=company_id, illustration_available=bool(conditions)))

    items = catalog if query.view == 'catalog' else ready
    page = items[query.offset:query.offset + query.limit]
    end = query.offset + len(page)
    result = dict(product_count=len(catalog), company_count=len(companies), sales_status_counts=dict(sale_counts),
                  illustration_count=len(ready), view=query.view, items=page, total_items=len(items),
                  next_offset=end if end < len(items) else None,
                  illustration_scope='只统计同版费率和年度末现价均可用的条件。零覆盖仍可能已有原件、解析或单项数据。'
                                     '合同给付须另查责任绑定。')
    if query.view == 'summary':
        result['companies'] = sorted(companies.values(), key=lambda company: company['company_id'])
    return result
