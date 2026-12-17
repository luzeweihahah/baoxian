"""Annual statistics and cumulative disclosures over retained official query options."""

from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from .chinalife import CATALOG_KEY, YEARS_KEY
from .queries import _percent, _sample, _source, dividend_blocks, dividend_snapshots, snapshot_kind, validate_report_year


THRESHOLD = Decimal('100')
QUANTILES = {'p25': Decimal('.25'), 'p50': Decimal('.5'), 'p75': Decimal('.75')}
DIMENSIONS = ('scope', 'kind', 'basis', 'policy_effective_year', 'account', 'bonus_source')


def _option_sample(option, evidence):
    name, code = option
    present = [cell for cell in evidence if cell['source_field_present']]
    if present:
        sample = _sample(name, present)
        status, percent = sample['status'], sample['percent']
    else:
        status, percent = 'missing_field', None
    return {
        'name': name, 'product_code': code, 'status': status, 'percent': percent,
        'disclosed': any(cell['rate']['status'] == 'published' for cell in present),
        'included': status == 'published', 'evidence': evidence,
    }


def _quantile(values, fraction):
    if not values:
        return None
    index = fraction * (len(values) - 1)
    left = int(index)
    right = min(left + 1, len(values) - 1)
    return _percent(values[left] + (values[right] - values[left]) * (index - left))


def _year_statistics(year, options):
    samples = [_option_sample(option, evidence) for option, evidence in options.items()]
    values = sorted(Decimal(sample['percent']) for sample in samples if sample['included'])
    attaining = sum(value >= THRESHOLD for value in values)
    with localcontext() as context:
        context.prec = 28
        return {
            'report_year': year,
            'status': 'available' if values else 'no_eligible_samples' if samples else 'coverage_unknown',
            'observed_count': len(samples), 'disclosed_count': sum(sample['disclosed'] for sample in samples),
            'sample_count': len(values), 'attaining_count': attaining,
            'attainment_rate_percent': _percent(Decimal(attaining) * 100 / len(values)) if values else None,
            'quantile_percent': {name: _quantile(values, fraction) for name, fraction in QUANTILES.items()},
            'exclusions': dict(Counter(sample['status'] for sample in samples if not sample['included'])),
            'samples': samples,
        }


def annual_dividend_analytics(store, company_id, start_year, end_year, *, snapshot_id=None,
                              series_name=None, product=None, identities=None, load_snapshots=None):
    bounded = start_year is not None or end_year is not None
    if bounded:
        if (type(start_year) is not int or type(end_year) is not int
                or not 1000 <= start_year <= end_year <= 9999):
            raise ValueError('expected ordered four-digit dividend report years')
        years = [validate_report_year(year) for year in range(start_year, end_year + 1)]
    snapshots = (load_snapshots() if load_snapshots is not None else
                 dividend_snapshots(store, company_id, snapshot_id, series_name=series_name))
    metadata = snapshots if series_name is None and product is None else ()
    catalogs = [{**_source(item), 'option_count': len(item['rows'])} for item in metadata
                if snapshot_kind(item) in ('aia-catalog', CATALOG_KEY)]
    year_catalogs = [{**_source(item), 'available_report_years': item['rows']} for item in metadata
                     if snapshot_kind(item) == YEARS_KEY]
    sources = {}
    cumulative = []
    groups = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for source, association, rows, matched in dividend_blocks(
            snapshots, company_id, series_name=series_name, product=product, identities=identities):
        if product is not None and matched is None:
            continue
        option = association['productName'], association.get('officialProductCode')
        for row in rows:
            if row['period_kind'] != 'annual':
                sources[source['snapshot_id']] = source
                cumulative.append({**row, 'snapshot_id': source['snapshot_id'], 'association': association,
                                   'matched_product': matched})
                continue
            year = row['report_year']
            if bounded and not start_year <= year <= end_year:
                continue
            sources[source['snapshot_id']] = source
            for kind, rate in row['rates'].items():
                group = (association['scope'], kind, row['layout'], row.get('policy_effective_year'),
                         row.get('account'), row.get('bonus_source'))
                groups[group][year][option].append({
                    'snapshot_id': source['snapshot_id'], 'locator': row['locator'], 'rate': rate,
                    'source_field_present': row['source_field_present'], 'denominator': row.get('denominator'),
                    'association': association, 'matched_product': matched,
                })

    if not bounded:
        observed = [year for by_year in groups.values() for year in by_year]
        years = list(range(min(observed), max(observed) + 1)) if observed else []
    result = []
    products = defaultdict(list)
    observed_years = set()
    for classification, by_year in groups.items():
        index = len(result)
        result.append({**dict(zip(DIMENSIONS, classification)),
                       'years': [_year_statistics(year, by_year.get(year, {})) for year in years]})
        for year, options in sorted(by_year.items()):
            observed_years.add(year)
            for name, code in options:
                products[name, code, classification[0]].append({'group_index': index, 'report_year': year})
    return {
        'company_id': company_id,
        'coverage': 'selected_snapshot_only' if snapshot_id is not None else 'stored_current_snapshots_only',
        'sample_rule': {'unit': 'official_query_option_per_classification',
                        'threshold_percent': _percent(THRESHOLD), 'operator': '>=',
                        'weighting': 'equal', 'quantile_method': 'linear_interpolation',
                        'population_denominator': None},
        'years': [{'report_year': year, 'status': 'observed' if year in observed_years else 'coverage_unknown'}
                  for year in years],
        'catalogs': catalogs, 'year_catalogs': year_catalogs, 'sources': list(sources.values()),
        'products': [{'name': name, 'product_code': code, 'scope': scope, 'observations': observations}
                     for (name, code, scope), observations in products.items()],
        'groups': result, 'cumulative_disclosures': cumulative,
    }
